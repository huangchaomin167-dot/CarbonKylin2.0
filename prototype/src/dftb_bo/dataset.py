"""Read-only source import. Candidate objects never contain hidden labels."""

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import math
from pathlib import Path

from openpyxl import load_workbook
from rdkit import Chem

from .domain import Candidate, Evaluation, Observation


@dataclass
class Dataset:
    candidates: list[Candidate]
    replay_results: dict[str, Evaluation]
    quality: dict
    source_sha256: str


def canonical_smiles(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Missing SMILES")
    mol = Chem.MolFromSmiles(value.strip())
    if mol is None or mol.GetNumAtoms() == 0:
        raise ValueError("Invalid SMILES")
    return Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True)


def candidate_id(smiles: str) -> str:
    return "mol_" + hashlib.sha256(smiles.encode()).hexdigest()[:24]


def prepare_rows(rows: list[dict], source_sha256: str = "test") -> Dataset:
    """Quarantine ambiguous labels, not their otherwise valid candidates.

    Quarantine affects the replay oracle only. BO never learns which unqueried
    candidate has a valid label. Canonicalization preserves stereochemistry;
    it deliberately does not remove salts, neutralize, or merge tautomers.
    """
    groups = defaultdict(list)
    issues = []
    for row in rows:
        try:
            smiles = canonical_smiles(row.get("smiles"))
        except ValueError as exc:
            issues.append({"source_row": row["source_row"], "reason": str(exc)})
            continue
        groups[smiles].append(row)

    candidates, results = [], {}
    duplicate_groups = []
    for smiles, group in sorted(groups.items()):
        cid = candidate_id(smiles)
        source_rows = tuple(row["source_row"] for row in group)
        candidates.append(Candidate(cid, smiles, source_rows))
        labels = []
        error = None
        for row in group:
            try:
                force, strain = float(row["peak_force"]), float(row["strain"])
                if not all(math.isfinite(x) for x in (force, strain)):
                    raise ValueError("nonfinite")
            except (KeyError, TypeError, ValueError):
                error = "missing_or_nonfinite_label"
                continue
            labels.append((force, strain))
            if force <= 0 or strain < 0:
                error = "nonpositive_force_or_negative_strain_needs_review"
        if len(set(labels)) > 1:
            error = "conflicting_duplicate_labels"
        if len(group) > 1:
            duplicate_groups.append({"candidate_id": cid, "source_rows": source_rows, "conflicting": len(set(labels)) > 1})
        if error:
            results[cid] = Evaluation(cid, "failed", error=error)
            issues.append({"candidate_id": cid, "source_rows": source_rows, "reason": error})
        else:
            force, strain = labels[0]
            results[cid] = Evaluation(cid, "succeeded", Observation(cid, force, strain, "historical_replay_unverified"))
    quality = {
        "source_rows": len(rows), "valid_unique_candidates": len(candidates),
        "invalid_smiles_rows": sum("source_row" in x for x in issues),
        "replay_usable_labels": sum(x.status == "succeeded" for x in results.values()),
        "quarantined_candidate_labels": sum(x.status == "failed" for x in results.values()),
        "duplicate_groups": duplicate_groups, "issues": issues,
        "policy": "Historical labels are not independently validated. Nonpositive force, negative strain, missing and conflicting labels are withheld, not replaced with zero. No force<4 filtering.",
    }
    return Dataset(candidates, results, quality, source_sha256)


def load_dataset(path: str | Path) -> Dataset:
    path = Path(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        values = iter(workbook.worksheets[0].values)
        headers = next(values)
        required = {"smiles", "peak_force", "strain"}
        if not required <= set(headers):
            raise ValueError(f"Missing source columns: {sorted(required - set(headers))}")
        if len(headers) != len(set(headers)):
            raise ValueError("Duplicate source column names")
        rows = [dict(zip(headers, row), source_row=i) for i, row in enumerate(values, 2)]
    finally:
        workbook.close()
    return prepare_rows(rows, digest)
