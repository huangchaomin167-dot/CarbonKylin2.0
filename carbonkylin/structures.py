"""Geometry and input decks for the *offline* monomer demonstration.

Only neutral, saturated, unbranched C/N/O chains are supported. A drawing is
constructed with idealised tetrahedral directions. It is neither an optimised
conformer nor a substitute for a reviewed chemistry toolkit and force field.
"""

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Tuple


Vector = Tuple[float, float, float]
VALENCE = {"C": 4, "N": 3, "O": 2}
RADII = {"C": 0.76, "N": 0.71, "O": 0.66, "H": 0.31}
AXES = ("x", "y", "z")


@dataclass(frozen=True)
class Atom:
    element: str
    xyz: Vector
    # Index in the original heavy-atom chain. For H, this is its parent.
    site: int


@dataclass(frozen=True)
class Geometry:
    smiles: str
    axis: str
    atoms: Tuple[Atom, ...]

    @property
    def species(self) -> Tuple[str, ...]:
        return tuple(dict.fromkeys(atom.element for atom in self.atoms))

    @property
    def span(self) -> float:
        """Projection between the first and last heavy sites in angstroms."""
        axial = AXES.index(self.axis)
        ends = (self.atoms[0], self.atoms[len(self.smiles) - 1])
        return ends[1].xyz[axial] - ends[0].xyz[axial]

    def stretched(self, strain: float) -> "Geometry":
        """Move each site and its H together. This is kinematic, without relaxation."""
        axial = AXES.index(self.axis)
        origin = self.atoms[0].xyz[axial]
        moved = []
        for atom in self.atoms:
            anchor = self.atoms[atom.site].xyz[axial]
            xyz = list(atom.xyz)
            xyz[axial] += strain * (anchor - origin)
            moved.append(Atom(atom.element, tuple(xyz), atom.site))
        return Geometry(self.smiles, self.axis, tuple(moved))

    def poscar(self) -> str:
        """Group coordinates by element, as required by POSCAR."""
        counts = Counter(atom.element for atom in self.atoms)
        cell = max(max(atom.xyz) for atom in self.atoms) + 6.0
        rows = [
            f"DEMO {self.smiles} idealised, unrelaxed, angstrom",
            "1.0",
            f"{cell:.8f} 0 0",
            f"0 {cell:.8f} 0",
            f"0 0 {cell:.8f}",
            " ".join(self.species),
            " ".join(str(counts[s]) for s in self.species),
            "Cartesian",
        ]
        for element in self.species:
            rows.extend(_xyz(a.xyz) for a in self.atoms if a.element == element)
        return "\n".join(rows) + "\n"

    def gen(self) -> str:
        """GEN cluster geometry preserves chain order, with H at the end."""
        rows = [f"{len(self.atoms)} C", " ".join(self.species)]
        indices = {s: i for i, s in enumerate(self.species, start=1)}
        for i, atom in enumerate(self.atoms, start=1):
            rows.append(f"{i} {indices[atom.element]} {_xyz(atom.xyz)}")
        return "\n".join(rows) + "\n"

    def atom_map(self) -> list:
        """Expose the GEN ↔ POSCAR index permutation for inspection."""
        order = sorted(range(len(self.atoms)), key=lambda i: self.species.index(self.atoms[i].element))
        positions = {index: rank for rank, index in enumerate(order, start=1)}
        return [
            {
                "element": atom.element,
                "chain_site": atom.site + 1,
                "gen_index": i + 1,
                "poscar_index": positions[i],
            }
            for i, atom in enumerate(self.atoms)
        ]


def _xyz(xyz: Vector) -> str:
    return " ".join(f"{x:.8f}" for x in xyz)


def _bonded_position(xyz: Vector, direction: Vector, a: str, b: str) -> Vector:
    length = RADII[a] + RADII[b]
    return tuple(c + d * length for c, d in zip(xyz, direction))


def build_geometry(smiles: str, axis: str = "x") -> Geometry:
    """Fail explicitly on branches, rings, aromaticity, charges and multiple bonds."""
    if not isinstance(smiles, str) or not re.fullmatch(r"[CNO]{2,32}", smiles):
        raise ValueError("demo accepts only 2–32 unbranched C/N/O atoms")
    if axis not in AXES:
        raise ValueError("axis must be x, y or z")
    u, v = math.sqrt(2 / 3), math.sqrt(1 / 3)
    heavy, hydrogens = [], []
    center = (5.0, 5.0, 5.0)
    for i, element in enumerate(smiles):
        # Of four tetrahedral directions, neighbours use the left and right
        # ones. Fill remaining bonds according to the atom's normal valence.
        h = v if i % 2 == 0 else -v
        right, left = (u, h, 0), (-u, h, 0)
        free = [(0, -h, u), (0, -h, -u)]
        if i == 0:
            free.insert(0, left)
        if i == len(smiles) - 1:
            free.insert(0, right)
        heavy.append(Atom(element, center, i))
        n_h = VALENCE[element] - (4 - len(free))
        for direction in free[:n_h]:
            xyz = _bonded_position(center, direction, element, "H")
            hydrogens.append(Atom("H", xyz, i))
        if i + 1 < len(smiles):
            center = _bonded_position(center, right, element, smiles[i + 1])

    def orient(atom: Atom) -> Atom:
        offset = AXES.index(axis)
        rotated = atom.xyz[-offset:] + atom.xyz[:-offset]
        return Atom(atom.element, rotated, atom.site)

    return Geometry(smiles, axis, tuple(map(orient, heavy + hydrogens)))


def hsd_template(geometry: Geometry) -> str:
    """Illustrate the initial optimisation deck, intentionally without SK files."""
    angular = "\n".join(
        f'    {symbol} = "{"s" if symbol == "H" else "p"}"'
        for symbol in geometry.species
    )
    return f"""# DEMO ONLY. No parameter set is supplied. Never use as validated input.
# End sites in GEN numbering: 1, {len(geometry.smiles)}. Pull axis: {geometry.axis}.
Geometry = GenFormat {{
  <<< "geometry.gen"
}}
Driver = GeometryOptimization {{
  MaxSteps = 200
}}
Hamiltonian = DFTB {{
  SCC = Yes
  SCCTolerance = 1.0e-6
  MaxSCCIterations = 150
  SlaterKosterFiles = Type2FileNames {{
    Prefix = "UNCONFIGURED_DEMO_ONLY/"
    Separator = "-"
    Suffix = ".skf"
  }}
  MaxAngularMomentum = {{
{angular}
  }}
}}
Analysis {{
  CalculateForces = Yes
}}
"""


def guarded_job_script(steps: int, increment: float, axis: str) -> str:
    """A non-executable template with a second guard against shell invocation."""
    return f"""#!/bin/sh
# Demonstration only. No scheduler, executable or machine credentials attached.
echo 'Disabled: simulated CarbonKylin2.0 job' >&2
exit 64

# Intended adapter sequence after independent scientific review:
# 1. Optimise geometry.gen with the approved parameter set.
# 2. Use the relaxed projection L0 along {axis} as the fixed reference.
# 3. For i=1..{steps}, prescribe L(i) = L0 * (1 + i * {increment}).
# 4. Constrain end sites, relax internal degrees of freedom, record SCC,
#    geometry convergence and the axial reaction in nN at each step.
# 5. Transfer evidence to the independent validator before extracting labels.
"""
