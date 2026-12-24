"""Slurm/Apptainer planning, durable submission intent and file collection.

No subprocess or network transport is included. A trusted host must supply a
runner and explicitly enable dispatch. Commands are argv tuples, never shell
strings supplied by the model. Files are exchanged via a shared staging root.
"""

import hashlib
import json
import re
import shlex
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Optional, Tuple

from .registry import Registry, Software, fingerprint, trusted_file


class UncertainSubmission(RuntimeError):
    """Resolve the scheduler identity before taking any further submit action."""


def _validate_token(text):
    if not isinstance(text, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", text):
        raise ValueError("invalid site identifier")
    return text


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def render_script(software: Software, image: Path, partition: str, cpus: int,
                  minutes: int, name: str) -> str:
    """Only a pre-approved in-image driver may read the staged input bundle."""
    _validate_token(partition)
    _validate_token(name)
    if type(cpus) is not int or not 1 <= cpus <= software.max_cpus:
        raise ValueError("CPU cap exceeded")
    if type(minutes) is not int or not 1 <= minutes <= software.max_minutes:
        raise ValueError("walltime cap exceeded")
    if any(ch in str(image) for ch in ("\r", "\n")):
        raise ValueError("invalid host image path")
    quoted = shlex.quote(str(image))
    driver = shlex.quote(software.executable)
    return f"""#!/bin/bash
#SBATCH --job-name={name}
#SBATCH --partition={partition}
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task={cpus}
#SBATCH --time={minutes}
#SBATCH --output=slurm-%j.out
set -euo pipefail
umask 077
test -n "${{SLURM_JOB_ID:-}}" || exit 64
cd -- "$SLURM_SUBMIT_DIR"
test "$(sha256sum -- {quoted} | cut -d' ' -f1)" = "{software.sha256}" || exit 65
sha256sum --check inputs.sha256
export APPTAINERENV_OMP_NUM_THREADS="$SLURM_CPUS_PER_TASK"
exec srun --ntasks=1 apptainer exec --containall --cleanenv \\
  --bind "$PWD/input:/input:ro" --bind "$PWD/output:/output:rw" \\
  --pwd /output {quoted} {driver} /input /output
"""


def parse_accounting(raw: str, job: str, name: str) -> dict:
    """Match the allocation itself, excluding job steps and similarly named jobs."""
    rows = [line.split("|") for line in raw.splitlines()]
    exact = [row for row in rows if len(row) == 4 and row[:2] == [job, name]]
    unknown = {"status": "unknown", "scheduler_state": None, "exit_code": None, "signal": None}
    if len(exact) != 1:
        return unknown
    _, _, state, code = exact[0]
    state = state.strip().split(" ", 1)[0].rstrip("+")
    if state in {"PENDING", "CONFIGURING", "RUNNING", "COMPLETING", "SUSPENDED", "REQUEUED"}:
        status = "running" if state in {"RUNNING", "COMPLETING"} else "queued"
        return {**unknown, "status": status, "scheduler_state": state}
    if state not in {"COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "OUT_OF_MEMORY",
                     "NODE_FAIL", "BOOT_FAIL", "DEADLINE"} or not re.fullmatch(r"\d+:\d+", code):
        return unknown
    exit_code, signal = map(int, code.split(":"))
    success = state == "COMPLETED" and exit_code == signal == 0
    return {"status": "completed" if success else "failed", "scheduler_state": state,
            "exit_code": exit_code, "signal": signal}


class SlurmGateway:
    """Host-scoped scheduler. Bundle IDs refer only to host-approved file sets."""

    def __init__(self, root: Path, registry: Registry, partition: str,
                 runner: Optional[Callable[[Tuple[str, ...], Path], str]] = None,
                 *, enabled: bool = False, simulation: bool = True):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.registry, self.partition = registry, _validate_token(partition)
        self.runner, self.enabled, self.simulation = runner, enabled, simulation
        self.bundles = {}
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS attempts (
                key TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, request TEXT NOT NULL,
                scheduler_id TEXT, final TEXT, receipt TEXT)""")

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.root / "intent.sqlite")
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def approve_bundle(self, bundle: str, directory: Path, manifest: dict):
        """Host operation. The caller of tools/call cannot choose an input path."""
        _validate_token(bundle)
        if not manifest:
            raise ValueError("empty input manifest")
        for name, expected in manifest.items():
            if fingerprint(trusted_file(directory, name)) != expected:
                raise ValueError("input digest mismatch")
        binding = (Path(directory).resolve(), dict(manifest))
        if bundle in self.bundles and self.bundles[bundle] != binding:
            raise ValueError("bundle is already bound")
        self.bundles[bundle] = binding

    def _lookup(self, key: str):
        with self._db() as db:
            row = db.execute("SELECT * FROM attempts WHERE key=?", (key,)).fetchone()
        if row is None:
            raise ValueError("unknown submission")
        return row

    def _command(self, argv, cwd):
        if self.enabled is not True or self.runner is None:
            raise PermissionError("scheduler disabled by host")
        return self.runner(tuple(argv), cwd)

    def plan(self, software: str, bundle: str, cpus: int, minutes: int):
        app, image = self.registry.resolve(software)
        if bundle not in self.bundles:
            raise ValueError("bundle is not approved")
        _, files = self.bundles[bundle]
        request = {"software": app.describe(), "executable": app.executable, "bundle": bundle,
                   "files": dict(files), "partition": self.partition, "cpus": cpus,
                   "minutes": minutes, "simulation": self.simulation}
        key = _digest(request)
        name = "ck-" + key[:24]
        script = render_script(app, image, self.partition, cpus, minutes, name)
        return {"key": key, "name": name, "request": request, "script": script}

    def submit(self, software: str, bundle: str, cpus: int, minutes: int):
        plan = self.plan(software, bundle, cpus, minutes)
        if self.enabled is not True or self.runner is None:
            raise PermissionError("planning only, scheduler disabled")
        key, name = plan["key"], plan["name"]
        # Claim before the first external action. Even a process crash retains
        # the reservation. An unknown result never authorises a second sbatch.
        with self._db() as db:
            claimed = db.execute("INSERT OR IGNORE INTO attempts(key,name,request) VALUES(?,?,?)",
                                 (key, name, json.dumps(plan["request"]))).rowcount
        if not claimed:
            row = self._lookup(key)
            if not row["scheduler_id"]:
                raise UncertainSubmission(f"reconcile existing intent {key}")
            return {"key": key, "job_id": row["scheduler_id"], "reused": True}
        work = self.root / key
        try:
            staged = Path(tempfile.mkdtemp(prefix="staging-", dir=self.root))
            (staged / "input").mkdir()
            (staged / "output").mkdir()
            source, files = self.bundles[bundle]
            lines = []
            for name_in, expected in sorted(files.items()):
                target = staged / "input" / name_in
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(trusted_file(source, name_in), target)
                if fingerprint(target) != expected:
                    raise ValueError("staged input changed")
                lines.append(f"{expected}  input/{name_in}\n")
            (staged / "inputs.sha256").write_text("".join(lines), encoding="utf-8")
            (staged / "submit.sh").write_text(plan["script"], encoding="utf-8")
            if work.exists() or work.is_symlink():
                raise FileExistsError("existing workspace requires host review")
            staged.rename(work)
        except Exception:
            # Nothing was dispatched. Keep the damaged staging area for review.
            with self._db() as db:
                db.execute("DELETE FROM attempts WHERE key=? AND scheduler_id IS NULL", (key,))
            raise
        try:
            raw = self._command(("sbatch", "--parsable", "submit.sh"), work).strip()
            if not re.fullmatch(r"[1-9][0-9]*", raw):
                raise ValueError("ambiguous scheduler response")
            self._bind(key, raw)
        except Exception as exc:
            raise UncertainSubmission(f"submission response unknown, reconcile {key}") from exc
        return {"key": key, "job_id": raw, "reused": False}

    def _bind(self, key, job):
        with self._db() as db:
            changed = db.execute("UPDATE attempts SET scheduler_id=? WHERE key=? "
                                 "AND (scheduler_id IS NULL OR scheduler_id=?)",
                                 (job, key, job)).rowcount
            if changed != 1:
                raise UncertainSubmission("conflicting scheduler identities")

    def reconcile(self, key: str):
        """Read accounting once by the deterministic name. No automatic retry."""
        row = self._lookup(key)
        if row["scheduler_id"]:
            return {"key": key, "job_id": row["scheduler_id"]}
        raw = self._command(("sacct", "-X", "-n", "-P", "--name=" + row["name"],
                             "--format=JobIDRaw,JobName%64"), self.root / key)
        matches = [parts[0] for parts in (line.split("|") for line in raw.splitlines())
                   if len(parts) == 2 and parts[1] == row["name"] and parts[0].isdigit()]
        if len(matches) != 1:
            raise UncertainSubmission("no unique allocation, manual check required")
        self._bind(key, matches[0])
        return {"key": key, "job_id": matches[0]}

    def status(self, key: str):
        row = self._lookup(key)
        if row["final"]:
            return json.loads(row["final"])
        if not row["scheduler_id"]:
            raise UncertainSubmission("resolve the submission before polling")
        job = row["scheduler_id"]
        raw = self._command(("sacct", "-X", "-n", "-P", "-j", job,
                             "--format=JobIDRaw,JobName%64,State%40,ExitCode"), self.root / key)
        status = {"key": key, "job_id": job, **parse_accounting(raw, job, row["name"])}
        if status["status"] in {"completed", "failed"}:
            with self._db() as db:
                db.execute("UPDATE attempts SET final=? WHERE key=? AND final IS NULL",
                           (json.dumps(status), key))
            return json.loads(self._lookup(key)["final"])
        return status

    def collect(self, key: str):
        status = self.status(key)
        if status["status"] not in {"completed", "failed"}:
            raise RuntimeError("job is not terminal")
        row = self._lookup(key)
        request = json.loads(row["request"])
        if _digest(request) != key:
            raise ValueError("intent integrity check failed")
        output = self.root / key / "output"
        if output.resolve() != output:
            raise ValueError("redirected outputs")
        artifacts, missing = {}, []
        for name in request["software"]["outputs"]:
            if not (output / name).exists():
                missing.append(name)
                continue
            file = trusted_file(output, name)
            artifacts[file.relative_to(self.root).as_posix()] = fingerprint(file)
        receipt = {**status, "simulation": request["simulation"], "software": request["software"],
                   "bundle": request["bundle"], "artifacts": artifacts, "missing": missing,
                   "ready_for_validation": status["status"] == "completed" and not missing}
        with self._db() as db:
            db.execute("UPDATE attempts SET receipt=? WHERE key=? AND receipt IS NULL",
                       (json.dumps(receipt), key))
        if json.loads(self._lookup(key)["receipt"]) != receipt:
            raise ValueError("output set changed after first collection")
        return receipt
