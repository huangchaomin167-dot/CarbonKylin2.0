"""Import a user-confirmed, positional historical prefix without future labels."""

from dataclasses import dataclass
import hashlib
from pathlib import Path

from openpyxl import load_workbook

from .dataset import prepare_rows
from .domain import Candidate, Observation


@dataclass
class SeedData:
    candidates: list[Candidate]
    observations: list[Observation]
    excluded: set[str]
    quality: dict
    source_sha256: str


def prepare_seed_rows(
    rows: list[dict], observed_rows: int = 500, source_sha256: str = "test"
) -> SeedData:
    """Slice input order before canonical grouping; ignore every later label.

    ``source_row`` retains the original Excel row (including the header offset).
    All valid historical identities are excluded from new recommendations,
    including historical measurements quarantined by the existing label policy.
    """
    if type(observed_rows) is not int or observed_rows <= 0:
        raise ValueError("observed_rows must be a positive integer")
    if observed_rows > len(rows):
        raise ValueError("observed_rows exceeds the number of source records")

    # Constant placeholders allow reuse of candidate canonicalization without
    # consulting any label, including malformed or conflicting future values.
    candidate_rows = [
        {"source_row": row["source_row"], "smiles": row.get("smiles"),
         "peak_force": 1.0, "strain": 0.0}
        for row in rows
    ]
    all_candidates = prepare_rows(candidate_rows, source_sha256)
    historical = prepare_rows(rows[:observed_rows], source_sha256)
    observations = [
        Observation(result.candidate_id, result.observation.peak_force,
                    result.observation.strain, "user_confirmed_historical")
        for result in historical.replay_results.values()
        if result.status == "succeeded"
    ]
    excluded = {candidate.candidate_id for candidate in historical.candidates}
    # Placeholder-label diagnostics are intentionally never exposed as results.
    quality = {
        "source_rows": len(rows),
        "observed_rows": observed_rows,
        "ignored_future_label_rows": len(rows) - observed_rows,
        "valid_unique_candidates": len(all_candidates.candidates),
        "invalid_smiles_rows": all_candidates.quality["invalid_smiles_rows"],
        "historical_unique_candidates": len(excluded),
        "usable_observations": len(observations),
        "quarantined_historical_candidates": len(excluded) - len(observations),
        "unobserved_unique_candidates": len(all_candidates.candidates) - len(excluded),
        "duplicate_groups": all_candidates.quality["duplicate_groups"],
        "historical_duplicate_groups": historical.quality["duplicate_groups"],
        "issues": all_candidates.quality["issues"] + [
            issue for issue in historical.quality["issues"] if "candidate_id" in issue
        ],
        "policy": (
            "Only the first observed_rows source records are user-confirmed historical data, "
            "not independently revalidated calculations. Later labels are ignored. "
            "Invalid historical labels are quarantined, never zero-filled; their valid "
            "SMILES remain candidates but are excluded from new recommendations."
        ),
    }
    return SeedData(all_candidates.candidates, observations, excluded, quality, source_sha256)


def load_seed_data(path: str | Path, observed_rows: int = 500) -> SeedData:
    """Read the first worksheet without changing the workbook or sorting rows."""
    path = Path(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        values = iter(workbook.worksheets[0].values)
        headers = next(values, ())
        required = {"smiles", "peak_force", "strain"}
        if not required <= set(headers):
            raise ValueError(f"Missing source columns: {sorted(required - set(headers))}")
        if len(headers) != len(set(headers)):
            raise ValueError("Duplicate source column names")
        rows = []
        for record_index, values_row in enumerate(values):
            row = dict(zip(headers, values_row), source_row=record_index + 2)
            if type(observed_rows) is int and record_index >= observed_rows:
                row.pop("peak_force", None)
                row.pop("strain", None)
            rows.append(row)
    finally:
        workbook.close()
    return prepare_seed_rows(rows, observed_rows, digest)
