"""File-backed, deterministic compute adapter for a local walkthrough.

The poll operation advances an offline state machine. No binaries, network,
scheduler calls or electronic structure calculations are involved. All numeric
forces and convergence flags here are synthetic. Only the quality layer may
turn the returned raw evidence into a *demonstration* observation.
"""

import hashlib
import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Protocol

from .structures import AXES, Geometry, build_geometry, guarded_job_script, hsd_template


ENGINE = "offline-chain-fixture-v1"
UNITS = {"force": "nN", "strain": "fraction", "length": "angstrom"}
TERMINAL = {"failed", "completed"}
FAULTS = {"none", "missing_step", "unconverged", "failed"}


class ComputeService(Protocol):
    """Boundary shared by the orchestrator and a future reviewed adapter."""

    def submit(self, candidate: dict, protocol: dict, fault: str = "none") -> str:
        ...

    def poll(self, job_id: str) -> str:
        ...

    def collect(self, job_id: str) -> dict:
        ...


def _encode(value: object) -> str:
    """A stable encoding for both request identifiers and archived evidence."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _job_id(request: dict) -> str:
    fingerprint = hashlib.sha256(_encode(request).encode("utf-8")).hexdigest()
    return "sim-" + fingerprint[:24]


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, text: str) -> None:
    """Publish complete artifacts only. State is committed after its files."""
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as tmp:
        tmp.write(text)
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def _validate_request(candidate: dict, protocol: dict, fault: str) -> None:
    identifier = candidate.get("id")
    if not isinstance(identifier, str) or not identifier.strip():
        raise ValueError("candidate id is required")
    if fault not in FAULTS:
        raise ValueError("unsupported injection scenario")
    if protocol.get("axis") not in AXES:
        raise ValueError("unsupported axis")
    if type(protocol.get("steps")) is not int or not 1 <= protocol["steps"] <= 1000:
        raise ValueError("steps must be an integer from 1 to 1000")
    increment = protocol.get("increment")
    if type(increment) not in (int, float) or not math.isfinite(increment) or not 0 < increment <= 1:
        raise ValueError("increment must be a positive fractional strain up to 1")


def _fixture_force(smiles: str, strain: float) -> float:
    """A smooth example curve with no physical interpretation.

    Depend only on the chain and the absolute strain, never the campaign's
    requested window, candidate ID, predicted scores or the injected fault.
    The same molecule therefore yields an identical prefix in a longer run.
    Reversing the chain does not change this fixture.
    """
    chain = min(smiles, smiles[::-1])
    code = hashlib.sha256(chain.encode("ascii")).digest()
    scale = 2.0 + 0.34 * len(chain) + 0.52 * chain.count("N") + code[0] / 250
    # Include slowly rising curves to demonstrate right-censoring.
    location = 1.15 if chain[0] == chain[-1] else 0.15 + 0.48 * code[1] / 255
    t = strain / location
    return round(scale * t * math.exp(1.0 - t), 9)


def _simulate(request: dict, geometry: Geometry):
    """Generate an independent trace plus an exported force table.

    For missing_step the trace remains intact and only the export is damaged.
    For unconverged the scheduler completes but convergence evidence fails.
    For failed the scheduler exits midway and the prefix is retained.
    """
    protocol = request["protocol"]
    n = protocol["steps"]
    fault = request["fault"]
    mid = (n + 1) // 2
    initial = {
        "scc": True,
        "geometry": True,
        "reference_angstrom": round(geometry.span, 9),
        "simulation": True,
    }
    trace, points = [], []
    frame = geometry
    for step in range(1, n + 1):
        if fault == "failed" and step == mid:
            break
        strain = step * protocol["increment"]
        frame = geometry.stretched(strain)
        point = {
            "step": step,
            "strain": strain,
            "force_nN": _fixture_force(geometry.smiles, strain),
            "scc": not (fault == "unconverged" and step == mid),
            "geometry": True,
        }
        trace.append({
            **point,
            "simulation": True,
            "span_angstrom": round(frame.span, 9),
            "geometry_sha256": hashlib.sha256(frame.gen().encode("utf-8")).hexdigest(),
        })
        if not (fault == "missing_step" and step == mid):
            points.append(point)
    return initial, trace, points, frame


class LocalCompute:
    """Single-writer queue with reloadable state and idempotent submissions.

    An interrupted write does not replace the committed state. Re-opening a
    completed request neither replays work nor refreshes its evidence hashes.
    Use one controller per run directory, not a shared multi-process queue.
    """

    def __init__(self, root: Path):
        self.root = Path(root)
        self.jobs = self.root / "jobs"
        self.jobs.mkdir(parents=True, exist_ok=True)
        if self.jobs.is_symlink():
            raise ValueError("the job directory must not be a symlink")

    def _path(self, job_id: str) -> Path:
        if not re.fullmatch(r"sim-[0-9a-f]{24}", job_id):
            raise ValueError("invalid local job id")
        path = self.jobs / job_id
        if path.is_symlink():
            raise ValueError("job directory must not be a symlink")
        return path

    def _load(self, job_id: str):
        path = self._path(job_id)
        state = _read(path / "state.json")
        request = _read(path / "request.json")
        if _job_id(request) != job_id or state["job_id"] != job_id:
            raise ValueError("job identity differs from submitted request")
        if request["engine"] != ENGINE or request["simulation"] is not True:
            raise ValueError("wrong engine or evidence origin")
        return path, state, request

    def _publish(self, path: Path, state: dict, files: dict) -> None:
        for name, body in files.items():
            artifact = path / name
            _write(artifact, body)
            key = artifact.relative_to(self.root).as_posix()
            state["artifacts"][key] = _digest(artifact)
        _write(path / "state.json", _encode(state))

    def submit(self, candidate: dict, protocol: dict, fault: str = "none") -> str:
        _validate_request(candidate, protocol, fault)
        geometry = build_geometry(candidate.get("smiles"), protocol["axis"])
        request = {
            "engine": ENGINE,
            "simulation": True,
            "id": candidate["id"],
            "smiles": geometry.smiles,
            "protocol": protocol,
            "fault": fault,
        }
        job_id = _job_id(request)
        path = self._path(job_id)
        if (path / "state.json").exists():
            _, _, prior = self._load(job_id)
            if prior != request:
                raise ValueError("job key collision")
            return job_id
        # Refuse to overwrite an uncommitted job directory after a crash.
        path.mkdir()
        state = {"job_id": job_id, "events": ["submitted"], "artifacts": {}}
        self._publish(path, state, {
            "request.json": _encode(request),
            "POSCAR": geometry.poscar(),
            "geometry.gen": geometry.gen(),
            "atom_map.json": _encode(geometry.atom_map()),
            "dftb_in.hsd": hsd_template(geometry),
            "job.sh": guarded_job_script(
                protocol["steps"], protocol["increment"], protocol["axis"]
            ),
        })
        return job_id

    def poll(self, job_id: str) -> str:
        path, state, request = self._load(job_id)
        events = state["events"]
        status = events[-1]
        if status in TERMINAL:
            return status
        if status in ("submitted", "queued"):
            events.append("queued" if status == "submitted" else "running")
            self._publish(path, state, {})
            return events[-1]
        if status != "running":
            raise ValueError("unknown scheduler state")
        geometry = build_geometry(request["smiles"], request["protocol"]["axis"])
        initial, trace, points, frame = _simulate(request, geometry)
        failed = request["fault"] == "failed"
        events.append("failed" if failed else "completed")
        accounting = {
            **request,
            "job_id": job_id,
            "events": events,
            "status": events[-1],
            "exit_code": 1 if failed else 0,
            "units": UNITS,
        }
        outputs = {
            "accounting.json": _encode(accounting),
            "initial.json": _encode(initial),
            "steps.jsonl": "".join(_encode(entry) for entry in trace),
            "curve.json": _encode(points),
        }
        if not failed:
            outputs["last.gen"] = frame.gen()
        self._publish(path, state, outputs)
        return events[-1]

    def collect(self, job_id: str) -> dict:
        """Read raw files and their *original* checksums, even for failed jobs."""
        path, state, request = self._load(job_id)
        if state["events"][-1] not in TERMINAL:
            raise RuntimeError("evidence is unavailable until the job terminates")
        accounting = _read(path / "accounting.json")
        if any(accounting.get(k) != v for k, v in request.items()):
            raise ValueError("accounting does not match submitted request")
        if accounting["job_id"] != job_id or accounting["events"] != state["events"]:
            raise ValueError("accounting and scheduler state differ")
        return {
            **accounting,
            "initial": _read(path / "initial.json"),
            "points": _read(path / "curve.json"),
            "artifacts": state["artifacts"],
        }
