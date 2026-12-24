"""Bind a fully observed historical workbook to a disjoint, label-free live pool."""

import csv
import hashlib
import json
from pathlib import Path

from .dataset import candidate_id, canonical_smiles, load_dataset
from .domain import Candidate, Observation
from .seed_data import SeedData


def load_live_data(history_path: str | Path, new_candidates_path: str | Path) -> SeedData:
    """Treat every historical identity as already computed, even if its label is bad.

    New candidates must be provided in a separate one-column CSV. No result
    column is accepted, and no historical identity can be submitted again.
    """
    history = load_dataset(history_path)
    path = Path(new_candidates_path)
    content = path.read_bytes()
    with path.open(newline="", encoding="utf-8-sig") as source:
        reader = csv.reader(source)
        if next(reader, None) != ["smiles"]:
            raise ValueError("New-candidate CSV must have exactly one header: smiles")
        historical_ids = {candidate.candidate_id for candidate in history.candidates}
        new_ids: set[str] = set()
        fresh: list[Candidate] = []
        for source_row, record in enumerate(reader, 2):
            if len(record) != 1:
                raise ValueError(f"New-candidate CSV row {source_row} must contain one SMILES")
            try:
                smiles = canonical_smiles(record[0])
            except ValueError as exc:
                raise ValueError(f"New-candidate CSV row {source_row}: {exc}") from exc
            cid = candidate_id(smiles)
            if cid in historical_ids:
                raise ValueError(f"New-candidate CSV row {source_row} is already in the historical workbook")
            if cid in new_ids:
                raise ValueError(f"New-candidate CSV row {source_row} duplicates another new candidate")
            new_ids.add(cid)
            fresh.append(Candidate(cid, smiles, (source_row,)))
    if not fresh:
        raise ValueError("New-candidate CSV contains no candidates")

    observations = [
        Observation(cid, result.observation.peak_force, result.observation.strain,
                    "user_confirmed_historical_unverified")
        for cid, result in history.replay_results.items() if result.status == "succeeded"
    ]
    candidate_digest = hashlib.sha256(content).hexdigest()
    source_digest = hashlib.sha256(json.dumps({
        "history": history.source_sha256, "new_candidates": candidate_digest,
        "policy": "fully_observed_disjoint_live_pool_v1",
    }, sort_keys=True).encode()).hexdigest()
    quality = {
        "history": history.quality,
        "new_candidate_source_sha256": candidate_digest,
        "new_candidates": len(fresh),
        "historical_excluded": len(historical_ids),
        "historical_usable_observations": len(observations),
        "policy": "All historical SMILES are excluded; only disjoint, label-free CSV candidates may be submitted. Historical results remain unverified.",
    }
    return SeedData(sorted([*history.candidates, *fresh], key=lambda c: c.candidate_id),
                    observations, historical_ids, quality, source_digest)
