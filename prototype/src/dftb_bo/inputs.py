"""Verify the explicit SMILES-to-reviewed-POSCAR mapping before remote use."""

import hashlib
import json
from pathlib import Path

from .dataset import canonical_smiles
from .domain import Candidate


def load_structure_manifest(path: str | Path, candidates: list[Candidate]) -> dict[str, Path]:
    path = Path(path).resolve()
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document.get("protocol_id"), str) or not document["protocol_id"].strip():
        raise ValueError("Structure manifest needs a named scientific protocol")
    pool = {c.candidate_id: c for c in candidates}
    mapping = {}
    seen = set()
    for entry in document["entries"]:
        cid = entry["candidate_id"]
        if cid in seen:
            raise ValueError("Duplicate structure manifest candidate")
        seen.add(cid)
        if cid not in pool:
            continue
        if entry.get("reviewed") is not True:
            raise ValueError(f"POSCAR is not marked scientifically reviewed: {cid}")
        if canonical_smiles(entry["smiles"]) != pool[cid].smiles:
            raise ValueError(f"SMILES/POSCAR mapping mismatch: {cid}")
        raw_path = Path(entry["poscar_path"])
        local = (path.parent / raw_path).resolve() if not raw_path.is_absolute() else raw_path.resolve()
        if not local.is_file():
            raise ValueError(f"Missing reviewed POSCAR: {cid}")
        if hashlib.sha256(local.read_bytes()).hexdigest() != entry["sha256"]:
            raise ValueError(f"Reviewed POSCAR changed: {cid}")
        mapping[cid] = local
    if missing := pool.keys() - mapping.keys():
        raise ValueError(f"Missing reviewed structure mappings for {len(missing)} candidates")
    return mapping
