"""Bounded local structure preparation with immutable per-candidate receipts."""

import fcntl
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import subprocess
import sys

from rdkit import Chem

from . import structure
from .dataset import candidate_id, canonical_smiles
from .domain import Candidate
from .report import _atomic_text


def _safe(path: Path) -> Path:
    path = path.absolute()
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError(f"Symlinks are not allowed in preparation paths: {path}")
    return path


def _digest(path: Path) -> str:
    return hashlib.sha256(_safe(path).read_bytes()).hexdigest()


def _verify_generated(manifest: Path, identity: dict) -> str:
    document = json.loads(_safe(manifest).read_text())
    request = {key: identity[key] for key in ("candidate_id", "smiles", "input_smiles", "seed", "max_attempts")}
    if (document.get("status") != "generated" or document.get("request") != request
            or any(document.get(key) != identity[key] for key in ("protocol_id", "implementation_sha256", "versions"))):
        raise ValueError("Generated manifest identity/protocol mismatch")
    entries = document.get("entries", [])
    if len(entries) != 1:
        raise ValueError("Expected exactly one generated structure")
    entry = entries[0]
    if (entry.get("candidate_id") != identity["candidate_id"] or entry.get("smiles") != identity["smiles"]
            or entry.get("reviewed") is not False or entry.get("poscar_path") != "POSCAR"):
        raise ValueError("Generated entry must remain an unreviewed candidate draft")
    digest = _digest(manifest.parent / "POSCAR")
    if digest != entry.get("sha256"):
        raise ValueError("Generated POSCAR checksum mismatch")
    return digest


def prepare_candidate(candidate: Candidate, root: Path, seed=42, max_attempts=3,
                      timeout_seconds=120) -> dict:
    """Prepare once, cache success/failure, and reject changed or interrupted inputs.

    Returns status, candidate_id and absolute manifest_path (which may not exist
    for a preflight failure), plus error for failures. Identity/tamper errors
    raise ValueError rather than replacing an existing receipt.
    """
    normalized = canonical_smiles(candidate.smiles)
    if candidate.candidate_id != candidate_id(normalized):
        raise ValueError("Candidate ID must match canonical SMILES")
    if (type(seed) is not int or type(max_attempts) is not int or not 1 <= max_attempts <= 10
            or seed < 0 or seed + max_attempts - 1 > 2147483647):
        raise ValueError("Invalid structure seed or attempt limit")
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
        raise ValueError("Timeout must be positive and finite")
    root = _safe(Path(root))
    directory = _safe(root / candidate.candidate_id)
    directory.mkdir(parents=True, exist_ok=True)
    manifest = _safe(directory / "structure" / "manifest.json")
    receipt = _safe(directory / "result.json")
    identity = {"candidate_id": candidate.candidate_id, "smiles": normalized,
                "input_smiles": candidate.smiles, "seed": seed, "max_attempts": max_attempts,
                "timeout_seconds": timeout_seconds, "protocol_id": structure.PROTOCOL_ID,
                "implementation_sha256": _digest(Path(structure.__file__)),
                "versions": {name: importlib.metadata.version(name) for name in ("rdkit", "ase", "numpy")}}
    lock_path = _safe(directory / "preparation.lock")
    with os.fdopen(os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Candidate preparation is already running") from exc

        def save(status, error=None, **extra):
            result = {"status": status, "candidate_id": candidate.candidate_id, "manifest_path": str(manifest)}
            if error:
                result["error"] = error
            record = {"schema_version": 1, "identity": identity, "result": result, **extra}
            _atomic_text(_safe(receipt), json.dumps(record, indent=2, allow_nan=False))
            return result

        if receipt.exists():
            record = json.loads(receipt.read_text())
            if record.get("identity") != identity:
                raise ValueError("Preparation inputs/settings/protocol changed; existing record preserved")
            result = record["result"]
            if result.get("candidate_id") != candidate.candidate_id or result.get("manifest_path") != str(manifest):
                raise ValueError("Preparation receipt identity mismatch")
            if result["status"] == "generated":
                if (_digest(manifest) != record.get("manifest_sha256")
                        or _verify_generated(manifest, identity) != record.get("poscar_sha256")):
                    raise ValueError("Cached generated files changed")
            elif result["status"] == "preparing":
                return save("failed", "Interrupted preparation; existing artifacts preserved, no automatic restart")
            elif result["status"] != "failed":
                raise ValueError("Invalid cached preparation status")
            return result
        if manifest.parent.exists():
            return save("failed", "Orphaned structure directory; no automatic restart")
        save("preparing")
        unsupported = sorted({atom.GetSymbol() for atom in Chem.MolFromSmiles(normalized).GetAtoms()} - set("CHNO"))
        if unsupported:
            return save("failed", "Current remote template supports CHNO only; unsupported elements: " + ", ".join(unsupported))
        command = [sys.executable, "-m", "dftb_bo.cli", "structure", "--smiles", candidate.smiles,
                   "--output-dir", str(manifest.parent), "--seed", str(seed), "--max-attempts", str(max_attempts)]
        try:
            completed = subprocess.run(command, timeout=timeout_seconds, check=False,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return save("failed", f"Structure preparation timed out after {timeout_seconds} seconds")
        except OSError as exc:
            return save("failed", f"Structure subprocess could not start: {type(exc).__name__}")
        if completed.returncode != 0:
            return save("failed", f"Structure subprocess failed with exit code {completed.returncode}; inspect child manifest if present")
        try:
            digest = _verify_generated(manifest, identity)
            manifest_digest = _digest(manifest)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            return save("failed", f"Structure artifact validation failed: {exc}")
        return save("generated", poscar_sha256=digest, manifest_sha256=manifest_digest)
