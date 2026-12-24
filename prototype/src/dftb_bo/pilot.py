"""One budgeted exploratory DFTB calculation kept out of the BO ledger."""

from dataclasses import asdict
import fcntl
import hashlib
import json
from pathlib import Path
import sqlite3

from .dataset import canonical_smiles
from .dftb_results import parse_force_curve
from .prepared_inputs import prepare_candidate
from .remote import RemoteConfig, RemoteDFTB, SOURCE_FILES, _helper, _poscar
from .report import _atomic_text
from .seed_data import load_seed_data
from .structure import PROTOCOL_ID


def run_pilot(data_path: Path, run_dir: Path, config_path: Path, candidate_id: str,
              *, execute: bool = False, transport=None) -> dict:
    """Submit or poll a single exploratory job with immutable local provenance.

    This writes only pilot_* artifacts. In particular, it never opens the BO
    state.sqlite or turns a scientific draft into a reviewed structure.
    """
    run_dir = Path(run_dir).resolve()
    config_path = Path(config_path)
    config = RemoteConfig.load(config_path)
    if (config.max_jobs != 1 or config.max_concurrent != 1 or not 0 < config.walltime_minutes <= 720
            or config.expected_steps != 90 or set(config.source_sha256) != set(SOURCE_FILES)):
        raise ValueError("Pilot requires exactly one job, one concurrent CPU job, at most 12 hours, and pinned 90-step templates")
    seed = load_seed_data(data_path, 500)
    candidates = {candidate.candidate_id: candidate for candidate in seed.candidates}
    if candidate_id not in candidates or candidate_id in seed.excluded:
        raise ValueError("Pilot candidate must be outside the initial 500-row baseline")
    candidate = candidates[candidate_id]
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / "pilot.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("This pilot is already in progress") from exc

        prepared = prepare_candidate(candidate, run_dir / "structures", seed=42, max_attempts=3,
                                     timeout_seconds=60)
        if prepared["status"] != "generated":
            return {"status": "structure_failed", "candidate_id": candidate_id,
                    "reason": prepared.get("error"), "remote_job_started": False}
        manifest_path = Path(prepared["manifest_path"])
        draft = json.loads(manifest_path.read_text())
        if (draft.get("status") != "generated" or draft.get("protocol_id") != PROTOCOL_ID
                or draft.get("request", {}).get("candidate_id") != candidate_id
                or canonical_smiles(draft["request"]["smiles"]) != candidate.smiles
                or len(draft.get("entries", [])) != 1):
            raise ValueError("Pilot generation provenance changed")
        entry = draft["entries"][0]
        if (entry.get("candidate_id") != candidate_id or entry.get("reviewed") is not False
                or entry.get("poscar_path") != "POSCAR"):
            raise ValueError("Pilot input must be the unreviewed generated draft")
        poscar = manifest_path.parent / "POSCAR"
        content = _poscar(poscar)
        digest = hashlib.sha256(content).hexdigest()
        if digest != entry.get("sha256"):
            raise ValueError("Pilot POSCAR changed")

        spec = {"schema_version": 1, "mode": "exploratory_unvalidated",
                "data_sha256": seed.source_sha256,
                "config_sha256": hashlib.sha256(config_path.read_bytes()).hexdigest(),
                "candidate_id": candidate_id, "smiles": candidate.smiles,
                "source_rows": candidate.source_rows, "protocol_id": PROTOCOL_ID,
                "generated_manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
                "poscar_sha256": digest, "walltime_minutes": config.walltime_minutes,
                "max_jobs": config.max_jobs, "cpu_cores": 1,
                "training_eligible": False}
        spec_path = run_dir / "pilot_spec.json"
        if spec_path.exists():
            if json.loads(spec_path.read_text()) != json.loads(json.dumps(spec)):
                raise ValueError("Pilot input, budget or provenance changed; use a new run")
        else:
            _atomic_text(spec_path, json.dumps(spec, ensure_ascii=False, indent=2, allow_nan=False))

        journal = run_dir / "pilot_remote.sqlite"
        if not execute and not journal.is_file():
            raise ValueError("No existing exploratory job to poll")
        batch_id = "pilot_" + hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:24]
        backend = RemoteDFTB(config, journal, {candidate_id: poscar},
                             allow_submit=execute, transport=transport)
        results = backend.evaluate([candidate], batch_id)
        with sqlite3.connect(journal.as_posix()) as db:
            rows = [json.loads(row[0]) for row in db.execute("SELECT data FROM jobs")]
        if len(rows) != 1 or rows[0]["candidate_id"] != candidate_id:
            raise ValueError("Unexpected exploratory job journal state")
        job = rows[0]
        evaluation = asdict(results[0]) if results else None
        curve_receipt = None
        if evaluation and job["status"] == "terminal" and job.get("job_id"):
            curve_path = run_dir / "pilot_curve.txt"
            receipt_path = run_dir / "pilot_curve_receipt.json"
            if curve_path.exists() or receipt_path.exists():
                if not curve_path.is_file() or not receipt_path.is_file():
                    raise ValueError("Incomplete exploratory curve receipt")
                curve_text = curve_path.read_text()
                curve_receipt = json.loads(receipt_path.read_text())
            else:
                collected = _helper(backend.transport, {
                    "action": "collect", "leaf": job["leaf"],
                    "work_root": config.work_root, "expected_steps": config.expected_steps,
                })
                curve_text = collected["curve_text"]
                curve_receipt = {
                    "schema_version": 1, "candidate_id": candidate_id,
                    "job_id": job["job_id"], "initial_converged": collected["initial_converged"],
                    "converged_steps": collected["converged_steps"],
                    "curve_sha256": hashlib.sha256(curve_text.encode()).hexdigest(),
                    "evaluation_status": evaluation["status"],
                    "training_eligible": False,
                }
            if (curve_receipt.get("candidate_id") != candidate_id or curve_receipt.get("job_id") != job["job_id"]
                    or curve_receipt.get("evaluation_status") != evaluation["status"]
                    or curve_receipt.get("training_eligible") is not False
                    or curve_receipt.get("curve_sha256") != hashlib.sha256(curve_text.encode()).hexdigest()):
                raise ValueError("Exploratory curve receipt identity mismatch")
            if evaluation["status"] == "succeeded":
                points = parse_force_curve(curve_text, config.expected_steps)
                peak_strain, peak_force = max(points, key=lambda point: point[1])
                observation = evaluation["observation"]
                if (curve_receipt.get("initial_converged") is not True
                        or curve_receipt.get("converged_steps") != list(range(1, config.expected_steps + 1))
                        or observation["peak_force"] != peak_force or observation["strain"] != peak_strain):
                    raise ValueError("Exploratory curve does not match validated evaluation")
            if not curve_path.exists():
                _atomic_text(curve_path, curve_text)
                _atomic_text(receipt_path, json.dumps(curve_receipt, ensure_ascii=False, indent=2, allow_nan=False))
        result = {"schema_version": 1, "mode": "exploratory_unvalidated",
                  "candidate_id": candidate_id, "status": job["status"],
                  "job_id": job.get("job_id"), "evaluation": evaluation,
                  "curve_sha256": curve_receipt["curve_sha256"] if curve_receipt else None,
                  "training_eligible": False,
                  "note": "This pilot repeats a historically labelled row outside the BO ledger; its performance needs scientific review and must not enter BO training."}
        _atomic_text(run_dir / "pilot_status.json", json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return result
