"""Bounded, traceable adapter of the historical structure workflow (not generic embedding)."""

from hashlib import sha256
from pathlib import Path

import numpy as np
from ase import Atoms
from rdkit import Chem
from rdkit.Chem import AllChem
from rdkit.Geometry import Point3D

PROTOCOL_ID = "notebook-cell1-revised-confid-converged-v2"
MMFF_MAX_ITERS = 2000
SCIENTIFIC_WARNINGS = [
    "Modified-energy evaluation now uses the selected conformer, unlike the notebook default conformer 0; historical labels are not automatically comparable.",
    "Endpoint coordinate edits and 1.2 angstrom periodic gap require mentor approval before real calculation.",
    "All original atoms are retained. POSCAR does not encode the ASE x-only PBC flag.",
    "Only MMFF-converged conformers are selected before endpoint edits; the explicit 2000-iteration limit can change the selected geometry from the notebook.",
]
ELEMENT_ORDER = ("C", "N", "H", "O", "S", "F", "Cl", "Br", "I", "P", "Si")


class StructureError(ValueError):
    """Input or bounded structure preparation failed; no POSCAR is published."""

    def __init__(self, message, diagnostics=None):
        super().__init__(message)
        self.diagnostics = diagnostics or {}


def _endpoints(mol):
    nitrogen, carbon = [], []
    for atom in mol.GetAtoms():
        neighbors = list(atom.GetNeighbors())
        symbols = [neighbor.GetSymbol() for neighbor in neighbors]
        if atom.GetSymbol() == "N" and symbols.count("C") == 1 and not any(
            symbol in symbols for symbol in ("O", "S", "N")
        ):
            neighbor = next(n for n in neighbors if n.GetSymbol() == "C")
            if mol.GetBondBetweenAtoms(atom.GetIdx(), neighbor.GetIdx()).GetBondType() == Chem.BondType.SINGLE:
                nitrogen.append(atom.GetIdx())
        if atom.GetSymbol() == "C" and (symbols.count("O") == 1 or symbols.count("S") == 1) and symbols.count("C") == 1 and symbols.count("N") == 0 and symbols.count("H") == 0:
            if any(n.GetSymbol() == "O" and mol.GetBondBetweenAtoms(atom.GetIdx(), n.GetIdx()).GetBondTypeAsDouble() == 2.0 for n in neighbors):
                carbon.append(atom.GetIdx())
    if len(nitrogen) != 1 or len(carbon) != 1:
        raise StructureError(f"Expected unambiguous notebook end groups; N={nitrogen}, carbonyl C={carbon}")
    return nitrogen[0], carbon[0]


def _position(conf, index):
    return np.array(conf.GetAtomPosition(index))


def _flatten_bond(conf, center, neighbor, move_when):
    center_pos, neighbor_pos = _position(conf, center), _position(conf, neighbor)
    if not move_when(neighbor_pos[0], center_pos[0]):
        return
    length = np.linalg.norm(neighbor_pos - center_pos)
    neighbor_pos[0] = center_pos[0]
    transverse = neighbor_pos - center_pos
    norm = np.linalg.norm(transverse)
    if norm < 1e-12:
        raise StructureError("Undefined endpoint bond direction after x adjustment")
    conf.SetAtomPosition(neighbor, Point3D(*(center_pos + transverse / norm * length)))


def _prepare_attempt(base, endpoints, random_seed):
    mol = Chem.AddHs(base)
    n, c = endpoints
    hydrogens = [a.GetIdx() for a in mol.GetAtomWithIdx(n).GetNeighbors() if a.GetSymbol() == "H"]
    oxygens = [a.GetIdx() for a in mol.GetAtomWithIdx(c).GetNeighbors() if a.GetSymbol() in ("O", "S")]
    if not hydrogens or len(oxygens) != 1:
        raise StructureError("Missing N-H or ambiguous carbonyl neighbor")
    h, o = hydrogens[0], oxygens[0]
    properties = AllChem.MMFFGetMoleculeProperties(mol)
    if properties is None:
        raise StructureError("MMFF parameters unavailable for this structure")
    conf_ids = list(AllChem.EmbedMultipleConfs(mol, numConfs=30, randomSeed=random_seed, numThreads=1))
    min_energy, best_x, selected = float("inf"), 0.0, None
    optimization_status = {}
    for conf_id in conf_ids:
        optimization_status[conf_id] = AllChem.MMFFOptimizeMolecule(mol, confId=conf_id, maxIters=MMFF_MAX_ITERS)
        if optimization_status[conf_id] != 0:
            continue
        conf = mol.GetConformer(conf_id)
        pn, pc, ph, po = (_position(conf, i) for i in (n, c, h, o))
        x_diff = abs(pc[0] - pn[0])
        excluded = any((ph[axis] < pn[axis] and po[axis] <= pc[axis]) or (ph[axis] > pn[axis] and po[axis] >= pc[axis]) for axis in (1, 2))
        if x_diff > best_x and not excluded:
            ff = AllChem.MMFFGetMoleculeForceField(mol, properties, confId=conf_id)
            if ff is not None:
                energy = ff.CalcEnergy()
                if np.isfinite(energy) and energy < min_energy:
                    min_energy, best_x, selected = energy, x_diff, conf_id
    if selected is None:
        raise StructureError("No converged conformer passed the notebook coordinate/energy selection",
                             {"optimization_statuses": optimization_status, "mmff_max_iters": MMFF_MAX_ITERS})
    conf = mol.GetConformer(selected)
    vector = _position(conf, c) - _position(conf, n)
    norm = np.linalg.norm(vector)
    if norm < 1e-12:
        raise StructureError("Coincident end groups")
    vector /= norm
    rotation = np.eye(3)
    rotation[0] = vector
    new_axis = np.cross([1, 0, 0], vector)
    if np.linalg.norm(new_axis) > 1e-6:
        rotation[1] = new_axis / np.linalg.norm(new_axis)
        rotation[2] = np.cross(vector, rotation[1])
    elif not np.allclose(rotation @ rotation.T, np.eye(3), atol=1e-12) or np.linalg.det(rotation) < 0:
        raise StructureError("Degenerate notebook rotation; refusing a reflection or distorted geometry")
    for i in range(mol.GetNumAtoms()):
        conf.SetAtomPosition(i, Point3D(*(rotation @ _position(conf, i))))

    def selected_energy():
        # Always evaluate the conformer whose coordinates were changed.
        ff = AllChem.MMFFGetMoleculeForceField(mol, properties, confId=selected)
        if ff is None:
            raise StructureError("Modified conformer force field unavailable")
        value = ff.CalcEnergy()
        if not np.isfinite(value):
            raise StructureError("Nonfinite selected-conformer energy")
        return value

    rotated_energy = selected_energy()
    _flatten_bond(conf, c, o, lambda x, center: x > center)
    carbonyl_adjusted_energy = selected_energy()
    _flatten_bond(conf, n, h, lambda x, center: x < center)
    modified_energy = selected_energy()
    energy_diff = modified_energy - min_energy
    diagnostics = {"conformer_id": selected, "conformer_energy": min_energy,
                   "rotated_energy": rotated_energy, "carbonyl_adjusted_energy": carbonyl_adjusted_energy,
                   "modified_energy": modified_energy, "energy_diff": energy_diff,
                   "energy_difference_limit": 20}
    if not np.isfinite(energy_diff) or energy_diff > 20:
        raise StructureError(f"Modified energy difference {energy_diff} exceeds 20 or is nonfinite", diagnostics)
    atoms = Atoms(symbols=[a.GetSymbol() for a in mol.GetAtoms()], positions=[_position(conf, i) for i in range(mol.GetNumAtoms())])
    extent = np.ptp(atoms.positions, axis=0)
    atoms.set_cell(np.diag([np.linalg.norm(atoms.positions[c] - atoms.positions[n]) + 1.2, extent[1] + 20, extent[2] + 20]))
    atoms.set_pbc([True, False, False])
    atoms.center()
    return atoms, {**diagnostics, "conformers_generated": len(conf_ids), "converged_conformers": sum(s == 0 for s in optimization_status.values()), "mmff_max_iters": MMFF_MAX_ITERS, "mmff_optimization_status": optimization_status[selected], "endpoint_indices": {"N": n, "C": c, "H": h, "O_or_S": o}}


def _poscar(atoms):
    symbols = atoms.get_chemical_symbols()
    elements = sorted(set(symbols), key=lambda e: (ELEMENT_ORDER.index(e) if e in ELEMENT_ORDER else len(ELEMENT_ORDER) + 1, symbols.index(e)))
    lines = ["Generated by ASE with custom format", "1.0"]
    lines += [" ".join(f"{x:20.10f}" for x in row) for row in atoms.cell]
    lines += [" ".join(elements), " ".join(str(symbols.count(e)) for e in elements), "Cartesian"]
    lines += [" ".join(f"{x:18.10E}" for x in atoms.positions[i]) for e in elements for i, symbol in enumerate(symbols) if symbol == e]
    return "\n".join(lines)


def generate_structure(smiles, output_dir: Path, seed=42, max_attempts=3) -> dict:
    """Publish one accepted POSCAR; existing POSCAR is never overwritten.

    Retries bound stochastic attempts, not elapsed time. Callers requiring a wall
    clock deadline must execute this function in a managed subprocess.
    """
    output_dir = Path(output_dir)
    output = output_dir / "POSCAR"
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    if type(seed) is not int or type(max_attempts) is not int or max_attempts < 1 or seed < 0 or seed + max_attempts - 1 > 2147483647:
        raise ValueError("Need positive max_attempts and nonnegative 32-bit attempt seeds")
    if not isinstance(smiles, str) or not smiles.strip():
        raise StructureError("SMILES must be a nonempty string")
    mol = Chem.MolFromSmiles(smiles)
    if mol is None or len(Chem.GetMolFrags(mol)) != 1:
        raise StructureError("Invalid or disconnected SMILES")
    endpoints = _endpoints(mol)
    failures = []
    failed_attempts = []
    for attempt in range(max_attempts):
        try:
            atoms, metadata = _prepare_attempt(mol, endpoints, seed + attempt)
            content = _poscar(atoms)
        except StructureError as exc:
            failures.append(str(exc))
            failed_attempts.append({"attempt_seed": seed + attempt, "reason": str(exc), **exc.diagnostics})
            continue
        if not np.all(np.isfinite(atoms.positions)):
            raise StructureError("Nonfinite final coordinates")
        output_dir.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as handle:
            handle.write(content)
        return {"poscar_path": str(output.resolve()), "sha256": sha256(content.encode("utf-8")).hexdigest(), "protocol_id": PROTOCOL_ID, "scientific_warnings": list(SCIENTIFIC_WARNINGS), "seed": seed, "attempt_seed": seed + attempt, "attempts": attempt + 1, "retries": attempt, "previous_failures": failures, "failed_attempts": failed_attempts, "atom_count": len(atoms), "cell": atoms.cell.tolist(), **metadata}
    raise StructureError(f"No accepted structure after {max_attempts} attempts: {'; '.join(failures)}", {"failed_attempts": failed_attempts})
