"""Explicitly budgeted, journaled SSH bridge to isolated Slurm DFTB jobs.

No credentials, automatic retries of ambiguous sbatch, or writes to templates.
One evaluate call polls once and fills available slots; it never sleeps.
"""

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
import base64
import datetime as dt
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import sqlite3
import subprocess
import uuid

from .dftb_results import parse_slurm_accounting, validate_result
from .domain import Candidate, Evaluation, Observation


SOURCE_FILES = ("job.sh", "dftb_in.hsd", "gen2contcar.sh")


class SubmissionUncertain(RuntimeError):
    """A durable sbatch intent cannot yet be reconciled; do not resubmit."""


class RemoteTransportError(subprocess.SubprocessError):
    """Safe transport diagnostic without the remote command or encoded inputs."""


@dataclass(frozen=True)
class RemoteConfig:
    account: str
    work_root: str
    template_dir: str
    partition: str
    walltime_minutes: int = 0
    max_jobs: int = 0
    max_concurrent: int = 1
    expected_steps: int = 90
    source_sha256: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]*@[a-zA-Z0-9_-]+", self.account):
            raise ValueError("Invalid platform account")
        # Deployment-owned anchor, never inferred from an untrusted work_root.
        prefix = os.environ.get("CK_DFTB_HOME_PREFIX", "")
        if not re.fullmatch(r"/[A-Za-z0-9_-]+/home", prefix):
            raise ValueError("Set the deployment storage anchor before loading a remote config")
        home = PurePosixPath(prefix) / self.account.split("@")[0]
        # Deliberately disallow choosing a historical project directory as root.
        if self.work_root != str(home / "dftb_bo_runs"):
            raise ValueError("work_root must be the dedicated account home/dftb_bo_runs directory")
        template = PurePosixPath(self.template_dir)
        if not template.is_absolute() or ".." in template.parts or not template.is_relative_to(home):
            raise ValueError("template_dir must be an absolute path inside this account home")
        if template == home or template.is_relative_to(PurePosixPath(self.work_root)):
            raise ValueError("Template and run directories must be separate")
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", self.partition):
            raise ValueError("Invalid partition")
        for name in ("walltime_minutes", "max_jobs", "max_concurrent", "expected_steps"):
            value = getattr(self, name)
            if type(value) is not int or value < (0 if name in {"walltime_minutes", "max_jobs"} else 1):
                raise ValueError(f"Invalid {name}")
        for name, digest in self.source_sha256.items():
            if name not in SOURCE_FILES or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("source_sha256 must contain exact lowercase SHA256 template hashes")

    @classmethod
    def load(cls, path: str | Path):
        return cls(**json.loads(Path(path).read_text(encoding="utf-8")))


def load_remote_config(path: str | Path) -> RemoteConfig:
    return RemoteConfig.load(path)


class PappTransport:
    def __init__(self, account: str, timeout: int = 60):
        self.account, self.timeout = account, timeout

    def run(self, command: str) -> str:
        try:
            result = subprocess.run(
                ["papp_cloud", "ssh", self.account, command], capture_output=True,
                text=True, timeout=self.timeout, check=True,
            )
        except FileNotFoundError:
            raise RemoteTransportError("papp_cloud is not installed or not on PATH") from None
        except subprocess.TimeoutExpired:
            raise RemoteTransportError("papp_cloud SSH timed out; remote submission state is unknown") from None
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").lower()
            if "decryption failed" in stderr or "database purged" in stderr:
                message = "papp_cloud login cache is unavailable; log in with the official client and retry"
            else:
                message = f"papp_cloud SSH failed (exit {exc.returncode}); verify client login and remote availability"
            raise RemoteTransportError(message) from None
        return result.stdout


# This remote helper owns only a new run leaf. Scientific files are copied as-is.
# All transmitted data is one base64 JSON argument; no user input becomes code.
_REMOTE_HELPER = r'''
import base64, hashlib, json, os, pathlib, re, shutil, subprocess, sys
p = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
def safe(path):
    x = pathlib.Path(path)
    if not x.is_absolute() or ".." in x.parts:
        raise ValueError("Unsafe nonabsolute or parent-traversal path")
    for component in [*reversed(x.parents), x]:
        if component.is_symlink():
            raise ValueError("Symlink path prohibited: " + str(component))
    if str(x.resolve()) != str(x):
        raise ValueError("Noncanonical path prohibited")
    return x
def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()
action = p["action"]
if action == "preflight":
    template = safe(p["template_dir"])
    hashes, exists = {}, {}
    for name in p["sources"]:
        path = safe(str(template / name))
        exists[name] = path.is_file()
        if exists[name]:
            hashes[name] = digest(path)
    resources = subprocess.run(["sinfo", "-h", "-o", "%P|%G|%D|%a"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    print(json.dumps({"source_sha256": hashes, "files_exist": exists,
        "commands": {name: shutil.which(name) for name in ["python3", "bash", "sbatch", "squeue", "sacct", "vaspkit"]},
        "sinfo": resources.stdout, "sinfo_error": resources.stderr,
        "sinfo_returncode": resources.returncode, "python": sys.version}))
elif action == "prepare":
    root, template, leaf = safe(p["work_root"]), safe(p["template_dir"]), safe(p["leaf"])
    if root not in leaf.parents or len(leaf.relative_to(root).parts) != 3:
        raise ValueError("Leaf is outside the isolated run/batch/candidate hierarchy")
    for name, expected in p["source_sha256"].items():
        src = safe(str(template / name))
        if not src.is_file() or digest(src) != expected:
            raise ValueError("Scientific template hash mismatch: " + name)
    poscar = base64.b64decode(p["poscar"])
    wrapper = p["wrapper"].encode("utf-8")
    manifest = {"job_name": p["job_name"], "source_sha256": p["source_sha256"],
                "poscar_sha256": hashlib.sha256(poscar).hexdigest(),
                "wrapper_sha256": hashlib.sha256(wrapper).hexdigest()}
    if leaf.exists():
        marker = safe(str(leaf / "manifest.json"))
        if not marker.is_file() or json.loads(marker.read_text()) != manifest:
            raise ValueError("Existing leaf is unowned, incomplete or inconsistent; refusing overwrite")
        expected_files = {"scientific.sh": p["source_sha256"]["job.sh"],
                          "dftb_in.hsd": p["source_sha256"]["dftb_in.hsd"],
                          "gen2contcar.sh": p["source_sha256"]["gen2contcar.sh"],
                          "POSCAR": manifest["poscar_sha256"], "wrapper.sh": manifest["wrapper_sha256"]}
        for name, expected in expected_files.items():
            if digest(safe(str(leaf / "work" / name))) != expected:
                raise ValueError("Existing prepared input changed: " + name)
    else:
        leaf.parent.mkdir(parents=True, exist_ok=True)
        safe(str(leaf.parent))
        leaf.mkdir()  # exclusive; a competing creator must never be overwritten
        work = leaf / "work"
        work.mkdir()
        for name, target in [("job.sh", "scientific.sh"), ("dftb_in.hsd", "dftb_in.hsd"), ("gen2contcar.sh", "gen2contcar.sh")]:
            with safe(str(template / name)).open("rb") as src, (work / target).open("xb") as dst:
                shutil.copyfileobj(src, dst)
            if digest(work / target) != p["source_sha256"][name]:
                raise ValueError("Source changed during copy; leaf quarantined")
        with (work / "POSCAR").open("xb") as f: f.write(poscar)
        with (work / "wrapper.sh").open("xb") as f: f.write(wrapper)
        with (leaf / "manifest.json").open("x") as f: json.dump(manifest, f, sort_keys=True)
    print(json.dumps({"prepared": True, "leaf": str(leaf)}))
elif action == "collect":
    leaf = safe(p["leaf"])
    root = safe(p["work_root"])
    if root not in leaf.parents:
        raise ValueError("Collection outside owned root prohibited")
    work = safe(str(leaf / "work"))
    def converged(path):
        path = safe(str(path))
        if not path.is_file(): return False
        good, bad = False, False
        with path.open(errors="replace") as f:
            for line in f:
                low = line.lower()
                if "geometry converged" in low: good = True
                if "scc" in low and any(x in low for x in ("not converged", "did not converge", "failed to converge")): bad = True
        return good and not bad
    curve = safe(str(work / "froce_nN.txt"))
    if curve.is_file() and curve.stat().st_size > 1024 * 1024:
        raise ValueError("Curve unexpectedly large")
    print(json.dumps({"curve_text": curve.read_text() if curve.is_file() else "",
        "initial_converged": converged(work / "log"),
        "converged_steps": [i for i in range(1, p["expected_steps"] + 1) if converged(work / str(i) / "log")]}))
else:
    raise ValueError("Unknown action")
'''


def _helper(transport, payload: dict) -> dict:
    encoded = base64.b64encode(json.dumps(payload).encode()).decode()
    output = transport.run(f"python3 -c {shlex.quote(_REMOTE_HELPER)} {shlex.quote(encoded)}")
    result = json.loads(output)
    if not isinstance(result, dict):
        raise ValueError("Remote helper returned a non-object response")
    return result


def preflight(config: RemoteConfig, transport=None) -> dict:
    """Read-only discovery. Never updates hashes, authorizes spending or submits."""
    transport = transport or PappTransport(config.account)
    result = _helper(transport, {"action": "preflight", "template_dir": config.template_dir, "sources": SOURCE_FILES})
    result["pinned_hashes_match"] = bool(config.source_sha256) and result.get("source_sha256") == config.source_sha256
    result["submission_enabled"] = False
    return result


def _poscar(path: Path) -> bytes:
    if path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("POSCAR exceeds the prototype's 2 MiB input limit")
    content = path.read_bytes()
    lines = content.decode("utf-8").splitlines()
    if len(lines) < 9:
        raise ValueError("POSCAR is incomplete")
    scale = float(lines[1].strip())
    if not math.isfinite(scale) or not math.isclose(scale, 1.0, rel_tol=0, abs_tol=1e-12):
        raise ValueError("This scientific template requires POSCAR scale=1; other scales need review")
    vectors = []
    for line in lines[2:5]:
        row = [float(x) for x in line.split()]
        if len(row) != 3 or not all(math.isfinite(x) for x in row):
            raise ValueError("Invalid POSCAR lattice")
        vectors.append(row)
    if any(vectors[i][i] <= 0 for i in range(3)) or any(abs(vectors[i][j]) > 1e-10 for i in range(3) for j in range(3) if i != j):
        raise ValueError("This scientific template requires a positive diagonal orthogonal lattice")
    a, b, c = vectors
    determinant = a[0]*(b[1]*c[2]-b[2]*c[1])-a[1]*(b[0]*c[2]-b[2]*c[0])+a[2]*(b[0]*c[1]-b[1]*c[0])
    if not math.isfinite(determinant) or abs(determinant) < 1e-12:
        raise ValueError("Singular POSCAR lattice")
    elements = lines[5].split()
    counts = [int(x) for x in lines[6].split()]
    if not elements or len(set(elements)) != len(elements) or set(elements) - {"C", "H", "N", "O"}:
        raise ValueError("Only CHNO is approved; other elements require scientific template review")
    if len(counts) != len(elements) or any(x <= 0 for x in counts):
        raise ValueError("Invalid POSCAR atom counts")
    index = 7
    if lines[index].strip().lower().startswith("s"):
        index += 1
    if lines[index].strip().lower() not in {"direct", "cartesian", "d", "c"}:
        raise ValueError("POSCAR coordinate mode must be Direct or Cartesian")
    atoms = lines[index + 1:index + 1 + sum(counts)]
    if len(atoms) != sum(counts):
        raise ValueError("POSCAR atom coordinates are missing")
    for line in atoms:
        xyz = [float(x) for x in line.split()[:3]]
        if len(xyz) != 3 or not all(math.isfinite(x) for x in xyz):
            raise ValueError("Non-finite or incomplete POSCAR coordinates")
    return content


class RemoteDFTB:
    mode = "remote_dftb"

    @property
    def identity_key(self) -> str:
        settings = asdict(self.config)
        # Keep the strict default's identity compatible with existing runs.
        if self.peak_policy != "confirmed_peak":
            settings["peak_policy"] = self.peak_policy
        return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()

    def __init__(self, config: RemoteConfig, journal_path: Path | str,
                 structure_paths: dict[str, Path], allow_submit: bool = False, transport=None,
                 peak_policy: str = "confirmed_peak"):
        if peak_policy not in {"confirmed_peak", "observed_window_max"}:
            raise ValueError("Unknown peak policy")
        self.config, self.journal_path = config, Path(journal_path)
        self.peak_policy = peak_policy
        self.structure_paths = {key: Path(value) for key, value in structure_paths.items()}
        self.allow_submit = allow_submit
        self.transport = transport or PappTransport(config.account)
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _journal(self):
        with self.journal_path.with_suffix(self.journal_path.suffix + ".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("Remote journal is already in use") from exc
            db = sqlite3.connect(self.journal_path)
            db.row_factory = sqlite3.Row
            try:
                db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                db.execute("CREATE TABLE IF NOT EXISTS jobs (key TEXT PRIMARY KEY, data TEXT NOT NULL)")
                identity = json.dumps(asdict(self.config), sort_keys=True)
                row = db.execute("SELECT value FROM meta WHERE key='config'").fetchone()
                if row and row[0] != identity:
                    raise ValueError("Remote config changed: old journal cannot be reused")
                if not row:
                    entries = [("config", identity), ("run_id", uuid.uuid4().hex)]
                    if self.peak_policy != "confirmed_peak":
                        entries.append(("peak_policy", self.peak_policy))
                    db.executemany("INSERT INTO meta VALUES (?, ?)", entries)
                    db.commit()
                policy_row = db.execute("SELECT value FROM meta WHERE key='peak_policy'").fetchone()
                if policy_row and policy_row[0] != self.peak_policy:
                    raise ValueError("Remote peak policy changed: old journal cannot be reused")
                if not policy_row and self.peak_policy != "confirmed_peak":
                    raise ValueError("Cannot change an existing strict journal to observed-window policy")
                yield db
            finally:
                db.close()
                fcntl.flock(lock, fcntl.LOCK_UN)

    @staticmethod
    def _save(db, item):
        db.execute("INSERT OR REPLACE INTO jobs VALUES (?, ?)", (item["key"], json.dumps(item, sort_keys=True)))
        db.commit()  # durable intent BEFORE the remote submission call

    def _reconcile(self, item):
        name = shlex.quote(item["job_name"])
        outputs = [self.transport.run(f"squeue -h --name={name} -o '%i|%j'")]
        outputs.append(self.transport.run(
            f"sacct -n -X -S {shlex.quote(item['since'])} --name={name} --format=JobIDRaw,JobName%100 --parsable2"))
        ids = set()
        for output in outputs:
            for line in output.splitlines():
                if not line.strip():
                    continue
                fields = [x.strip() for x in line.split("|")]
                if len(fields) != 2:
                    raise SubmissionUncertain("Malformed name reconciliation; refusing resubmission")
                if fields[1] == item["job_name"] and re.fullmatch(r"\d+", fields[0]):
                    ids.add(fields[0])
        if len(ids) != 1:
            raise SubmissionUncertain(f"Expected one job for {item['job_name']}, found {len(ids)}; never auto-resubmit")
        item.update(status="submitted", job_id=ids.pop())

    def _poll(self, item):
        output = self.transport.run(
            f"sacct -n -X -j {shlex.quote(item['job_id'])} -S {shlex.quote(item['since'])} "
            "--format=JobIDRaw,State%40,ExitCode --parsable2")
        accounting = parse_slurm_accounting(output, item["job_id"])
        if accounting is None:
            return None
        # Avoid collecting logs while the job is active. validate_result alone
        # determines which states are unconfirmed; no guessing on missing sacct.
        try:
            preliminary = validate_result(item["candidate_id"], accounting, "", [], self.config.expected_steps)
        except ValueError:
            return None
        if accounting["state"] != "COMPLETED" or accounting["exit_code"] != "0:0":
            return preliminary
        payload = _helper(self.transport, {"action": "collect", "leaf": item["leaf"],
                          "work_root": self.config.work_root, "expected_steps": self.config.expected_steps})
        return validate_result(item["candidate_id"], accounting, payload["curve_text"],
                               payload["converged_steps"], self.config.expected_steps,
                               initial_converged=payload["initial_converged"],
                               accept_right_boundary=self.peak_policy == "observed_window_max")

    def evaluate(self, candidates: list[Candidate], batch_id: str) -> list[Evaluation]:
        if len({c.candidate_id for c in candidates}) != len(candidates):
            raise ValueError("Duplicate candidates in remote batch")
        with self._journal() as db:
            run_id = db.execute("SELECT value FROM meta WHERE key='run_id'").fetchone()[0]
            all_items = {row["key"]: json.loads(row["data"]) for row in db.execute("SELECT * FROM jobs")}
            requested = []
            for candidate in candidates:
                key = hashlib.sha256(json.dumps([batch_id, candidate.candidate_id]).encode()).hexdigest()
                item = all_items.get(key)
                if item and item["smiles"] != candidate.smiles:
                    raise ValueError("Candidate SMILES changed for an existing remote intent")
                if item is None:
                    token = hashlib.sha256((run_id + key).encode()).hexdigest()[:32]
                    item = {"key": key, "candidate_id": candidate.candidate_id, "smiles": candidate.smiles,
                            "status": "planned", "attempted": False, "job_name": "df_" + token,
                            "leaf": str(PurePosixPath(self.config.work_root) / run_id / hashlib.sha256(batch_id.encode()).hexdigest()[:16] / key[:16]),
                            "since": (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).date().isoformat()}
                    all_items[key] = item
                    self._save(db, item)
                requested.append(item)

            # Reconcile/poll all journal jobs first, including other batches.
            for item in all_items.values():
                if item["status"] == "submitting":
                    try:
                        self._reconcile(item)
                    except (subprocess.SubprocessError, OSError) as exc:
                        raise SubmissionUncertain("Cannot reconcile sbatch intent; no resubmission performed") from exc
                    self._save(db, item)
                if item["status"] == "submitted":
                    result = self._poll(item)
                    if result:
                        item.update(status="terminal", result=asdict(result))
                        self._save(db, item)

            todo = [item for item in requested if item["status"] in {"planned", "prepared"}]
            if todo:
                if not self.allow_submit:
                    raise PermissionError("Real submission disabled; explicit allow_submit is required")
                if self.config.max_jobs <= 0 or self.config.walltime_minutes <= 0:
                    raise PermissionError("Real submission requires an explicitly positive job and walltime budget")
                if set(self.config.source_sha256) != set(SOURCE_FILES):
                    raise ValueError("All scientific template SHA256 hashes must be pinned before submission")
                if sum(item["attempted"] for item in all_items.values()) + len(todo) > self.config.max_jobs:
                    raise PermissionError("This batch exceeds the journal's cumulative max_jobs budget")
            active = sum(item["status"] in {"submitting", "submitted"} for item in all_items.values())
            for item in todo:
                if active >= self.config.max_concurrent:
                    break
                try:
                    path = self.structure_paths[item["candidate_id"]]
                    content = _poscar(path)
                except (KeyError, OSError, ValueError, IndexError) as exc:
                    result = Evaluation(item["candidate_id"], "failed", error=f"invalid_structure: {exc}")
                    item.update(status="terminal", result=asdict(result))
                    self._save(db, item)
                    continue
                digest = hashlib.sha256(content).hexdigest()
                if "poscar_sha256" in item and item["poscar_sha256"] != digest:
                    raise ValueError("POSCAR changed for an existing remote intent")
                item["poscar_sha256"] = digest
                self._save(db, item)
                wrapper = ("#!/bin/bash\n"
                           f"#SBATCH --job-name={item['job_name']}\n#SBATCH --partition={self.config.partition}\n"
                           f"#SBATCH --time={self.config.walltime_minutes}\n"
                           "#SBATCH --nodes=1\n#SBATCH --ntasks=1\n#SBATCH --cpus-per-task=1\n#SBATCH --no-requeue\n"
                           "set -e\nexport OMP_NUM_THREADS=1\nexport MKL_NUM_THREADS=1\nbash -e scientific.sh\n")
                prepared = _helper(self.transport, {"action": "prepare", "work_root": self.config.work_root,
                                   "template_dir": self.config.template_dir, "leaf": item["leaf"],
                                   "source_sha256": self.config.source_sha256, "job_name": item["job_name"],
                                   "poscar": base64.b64encode(content).decode(), "wrapper": wrapper})
                if prepared.get("prepared") is not True or prepared.get("leaf") != item["leaf"]:
                    raise ValueError("Preparation not verified; no submission performed")
                item.update(status="submitting", attempted=True)
                self._save(db, item)
                try:
                    # Command-line constraints override any inherited SBATCH_*
                    # environment defaults as well as scientific.sh's old headers.
                    response = self.transport.run(
                        f"cd {shlex.quote(item['leaf'] + '/work')} && sbatch --parsable "
                        f"--job-name={item['job_name']} --partition={self.config.partition} "
                        f"--time={self.config.walltime_minutes} --nodes=1 --ntasks=1 "
                        "--cpus-per-task=1 --no-requeue wrapper.sh")
                except (subprocess.SubprocessError, OSError) as exc:
                    raise SubmissionUncertain("sbatch response unknown; durable intent retained, reconcile before proceeding") from exc
                match = re.fullmatch(r"\s*(\d+)(?:;[a-zA-Z0-9_.-]+)?\s*", response)
                if not match:
                    raise SubmissionUncertain("Unrecognized sbatch response; intent retained, never auto-resubmit")
                item.update(status="submitted", job_id=match.group(1))
                self._save(db, item)
                active += 1
            results = []
            for item in requested:
                if item["status"] == "terminal":
                    record = dict(item["result"])
                    if record["observation"] is not None:
                        record["observation"] = Observation(**record["observation"])
                    results.append(Evaluation(**record))
            return results
