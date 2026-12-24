"""Generate new structures with durable SMILES provenance, never old labels."""

import hashlib
import importlib.metadata
import json
from pathlib import Path

from .dataset import candidate_id, canonical_smiles
from .report import _atomic_text
from .structure import MMFF_MAX_ITERS, PROTOCOL_ID, StructureError, generate_structure


def prepare_smiles(smiles: str, output_dir: Path, seed=42, max_attempts=3) -> dict:
    """Create a new, self-contained generation record, including failed attempts.

    A generated entry is NOT automatically a scientifically reviewed entry.
    The original atom ordering is retained during generation; normalization is
    used for candidate identity only, not to silently alter the input ordering.
    """
    if type(seed) is not int or type(max_attempts) is not int or not 1 <= max_attempts <= 10 or seed < 0 or seed + max_attempts - 1 > 2147483647:
        raise ValueError("Need seed >= 0 and 1..10 attempts within signed 32-bit seeds")
    normalized = canonical_smiles(smiles)
    cid = candidate_id(normalized)
    output_dir = Path(output_dir)
    # New destination only. Never overwrite an interrupted/failed/successful run.
    output_dir.mkdir(parents=True, exist_ok=False)
    manifest = output_dir / "manifest.json"
    document = {
        "schema_version": 1, "protocol_id": PROTOCOL_ID,
        "source": "new_smiles_generation", "status": "preparing",
        "request": {"candidate_id": cid, "smiles": normalized, "input_smiles": smiles,
                    "seed": seed, "max_attempts": max_attempts},
        "implementation_sha256": hashlib.sha256(Path(__file__).with_name("structure.py").read_bytes()).hexdigest(),
        "versions": {name: importlib.metadata.version(name) for name in ("rdkit", "ase", "numpy")},
        "parameters": {"conformers_per_attempt": 30, "energy_difference_limit": 20,
                       "periodic_gap_angstrom": 1.2, "transverse_vacuum_angstrom": 20,
                       "mmff_max_iters": MMFF_MAX_ITERS, "require_mmff_convergence": True},
        "entries": [], "failures": [],
    }

    def save():
        _atomic_text(manifest, json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False))

    save()  # Persist the request before any conformer work.
    try:
        metadata = generate_structure(smiles, output_dir, seed, max_attempts)
    except StructureError as exc:
        document.update(status="failed", failures=[{"candidate_id": cid, "reason": str(exc), "diagnostics": exc.diagnostics}])
        save()
        return document
    except Exception as exc:
        document.update(status="error", failures=[{"candidate_id": cid, "error_type": type(exc).__name__}])
        save()
        raise
    validation = ("mmff_not_converged" if metadata.get("mmff_optimization_status") not in (None, 0)
                  else "needs_scientific_validation")
    entry = dict(metadata, candidate_id=cid, smiles=normalized, input_smiles=smiles,
                 poscar_path="POSCAR", reviewed=False, validation_status=validation)
    document.update(status="generated", entries=[entry])
    save()
    return document
