"""Solver-facing tensile loop. Independent from the LocalCompute curve generator.

The fixture below only exercises this protocol. No DFTB executable or remote
submission adapter is bundled. Distances are in angstroms and strain is a ratio.
"""

import hashlib
import json
import math
import os
import tempfile
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Optional, Protocol, Tuple

from .structures import AXES, Atom, Geometry, Vector


class EvidenceError(ValueError):
    """A frame or saved checkpoint cannot be trusted for the next step."""


def _finite(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


@dataclass(frozen=True)
class TensileProtocol:
    steps: int = 90
    increment: float = 0.01
    axis: str = "x"
    anchors: Optional[Tuple[int, int]] = None
    length_tolerance_A: float = 1e-5
    force_imbalance_nN: float = 1e-3

    def resolve(self, geometry: Geometry) -> "TensileProtocol":
        if self.axis not in AXES or self.axis != geometry.axis:
            raise ValueError("protocol and geometry axes must agree")
        if type(self.steps) is not int or not 1 <= self.steps <= 10000:
            raise ValueError("invalid step budget")
        for value in (self.increment, self.length_tolerance_A, self.force_imbalance_nN):
            if not _finite(value) or value <= 0:
                raise ValueError("strain increment and tolerances must be finite and positive")
        anchors = self.anchors if self.anchors is not None else (0, len(geometry.smiles) - 1)
        if (len(anchors) != 2 or anchors[0] == anchors[1]
                or any(type(i) is not int or i < 0 or i >= len(geometry.atoms) for i in anchors)):
            raise ValueError("select two distinct zero-based atom indices")
        return replace(self, anchors=tuple(anchors))


@dataclass(frozen=True)
class Constraint:
    """The two axial coordinates are pinned. Other coordinates may relax."""
    axis: str
    left: int
    right: int
    left_A: float
    right_A: float


@dataclass(frozen=True)
class Request:
    step: int
    seed: Geometry
    constraint: Optional[Constraint]
    strain: float


@dataclass(frozen=True)
class Relaxation:
    """External forces *on the molecule*, ordered as left and right anchors."""
    geometry: Geometry
    scc_converged: bool
    geometry_converged: bool
    exit_code: int
    reactions: Optional[Tuple[Vector, Vector]] = None
    force_unit: Optional[str] = None


class Solver(Protocol):
    # Identity must bind engine version, parameters and convergence settings.
    identity: str
    simulation: bool

    def relax(self, request: Request) -> Relaxation:
        """Initial unconstrained optimisation or a constrained warm start."""
        ...


def axial_force_nN(result: Relaxation, protocol: TensileProtocol) -> float:
    """Mean signed tension from independently reported left/right reactions."""
    # 1 eV = 1.602176634e-19 J, 1 Å = 1e-10 m, 1 N = 1e9 nN.
    factors = {"nN": 1.0, "N": 1e9, "eV/angstrom": 1.602176634}
    if result.force_unit not in factors:
        raise EvidenceError("force unit missing or unsupported")
    if result.reactions is None or len(result.reactions) != 2:
        raise EvidenceError("two endpoint reactions are required")
    for vector in result.reactions:
        if len(vector) != 3 or not all(_finite(x) for x in vector):
            raise EvidenceError("invalid reaction vector")
    axis = AXES.index(protocol.axis)
    left, right = [v[axis] * factors[result.force_unit] for v in result.reactions]
    if not all(map(math.isfinite, (left, right))):
        raise EvidenceError("overflow converting forces")
    if abs(left + right) > protocol.force_imbalance_nN:
        raise EvidenceError("unbalanced axial reactions")
    # A compressive reaction must stay negative, not become a tensile peak.
    return 0.5 * right - 0.5 * left


def _verify_geometry(reference: Geometry, current: Geometry) -> None:
    if reference.axis != current.axis or reference.smiles != current.smiles:
        raise EvidenceError("geometry identity mismatch")
    if len(reference.atoms) != len(current.atoms):
        raise EvidenceError("atom count changed")
    for expected, actual in zip(reference.atoms, current.atoms):
        if (expected.element, expected.site) != (actual.element, actual.site):
            raise EvidenceError("atom mapping changed")
        if len(actual.xyz) != 3 or not all(_finite(v) for v in actual.xyz):
            raise EvidenceError("non-finite or malformed geometry")


def _span(frame: Geometry, protocol: TensileProtocol) -> float:
    left, right = protocol.anchors
    axis = AXES.index(protocol.axis)
    span = frame.atoms[right].xyz[axis] - frame.atoms[left].xyz[axis]
    if not math.isfinite(span) or span <= protocol.length_tolerance_A:
        raise EvidenceError("anchor projection must be positive and resolved")
    return span


def _next_request(previous: Geometry, initial: Geometry, step: int,
                  protocol: TensileProtocol) -> Request:
    """Displace anchors in the last relaxed frame, never compound the strain."""
    left, right = protocol.anchors
    axis = AXES.index(protocol.axis)
    strain = step * protocol.increment
    origin = initial.atoms[left].xyz[axis]
    target = origin + _span(initial, protocol) * (1 + strain)
    if not math.isfinite(target):
        raise EvidenceError("target extension overflow")
    atoms = list(previous.atoms)
    for index, value in ((left, origin), (right, target)):
        xyz = list(atoms[index].xyz)
        xyz[axis] = value
        atoms[index] = replace(atoms[index], xyz=tuple(xyz))
    constraint = Constraint(protocol.axis, left, right, origin, target)
    return Request(step, replace(previous, atoms=tuple(atoms)), constraint, strain)


def _check(request: Request, result: Relaxation, protocol: TensileProtocol) -> dict:
    if type(result.exit_code) is not int or result.exit_code != 0:
        raise EvidenceError("solver exit code is not zero")
    if result.scc_converged is not True or result.geometry_converged is not True:
        raise EvidenceError("missing SCC or geometry convergence")
    _verify_geometry(request.seed, result.geometry)
    span = _span(result.geometry, protocol)
    point = {"step": request.step, "strain": request.strain, "span_A": span,
             "scc": True, "geometry": True}
    c = request.constraint
    if c is None:
        return point
    axis = AXES.index(c.axis)
    for index, target in [(c.left, c.left_A), (c.right, c.right_A)]:
        if abs(result.geometry.atoms[index].xyz[axis] - target) > protocol.length_tolerance_A:
            raise EvidenceError("anchor drift beyond tolerance")
    if abs(span - (c.right_A - c.left_A)) > protocol.length_tolerance_A:
        raise EvidenceError("extension mismatch")
    point["force_nN"] = axial_force_nN(result, protocol)
    return point


def _serialized(data) -> bytes:
    return json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def _hash(data) -> str:
    return hashlib.sha256(_serialized(data)).hexdigest()


def _store(path: Path, payload: dict) -> str:
    """Write a complete record and publish it atomically in the same directory."""
    digest = _hash(payload)
    envelope = _serialized({"sha256": digest, "payload": payload})
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(envelope)
        f.flush()
        os.fsync(f.fileno())
    temp = Path(f.name)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return digest


def _open(path: Path):
    if path.is_symlink():
        raise EvidenceError("symbolic links are not checkpoints")
    try:
        record = json.loads(path.read_bytes())
        digest = _hash(record["payload"])
        if digest != record["sha256"]:
            raise EvidenceError("checksum mismatch")
        return record["payload"], digest
    except (KeyError, TypeError, ValueError) as exc:
        raise EvidenceError(f"invalid checkpoint {path.name}: {exc}") from exc


def _restore(data: dict) -> Relaxation:
    geometry = data["geometry"]
    atoms = tuple(Atom(a["element"], tuple(a["xyz"]), a["site"]) for a in geometry["atoms"])
    raw = data["reactions"]
    reactions = None if raw is None else tuple(tuple(v) for v in raw)
    return Relaxation(**{
        **data,
        "geometry": Geometry(geometry["smiles"], geometry["axis"], atoms),
        "reactions": reactions,
    })


class TensileExecutor:
    """One writer per directory. Revalidate every saved step before resuming."""

    def __init__(self, directory: Path, solver: Solver, protocol: TensileProtocol):
        self.directory = Path(directory)
        self.solver = solver
        self.protocol = protocol

    def run(self, geometry: Geometry) -> dict:
        protocol = self.protocol.resolve(geometry)
        _verify_geometry(geometry, geometry)
        if not self.solver.identity or type(self.solver.simulation) is not bool:
            raise ValueError("solver identity and provenance required")
        manifest = {
            "schema": "tensile-v1", "solver": self.solver.identity,
            "simulation": self.solver.simulation, "protocol": asdict(protocol),
            "input": asdict(geometry),
        }
        self.directory.mkdir(parents=True, exist_ok=True)
        header = self.directory / "manifest.json"
        saved = sorted(self.directory.glob("frame-*.json"))
        expected = [self.directory / f"frame-{i:05d}.json" for i in range(len(saved))]
        if saved != expected or len(saved) > protocol.steps + 1:
            raise EvidenceError("checkpoint sequence contains a gap or extra frame")
        if header.exists():
            _, parent = _open(header)
            if parent != _hash(manifest):
                raise EvidenceError("input, protocol or solver changed")
        elif saved:
            raise EvidenceError("orphan frames without manifest")
        else:
            parent = _store(header, manifest)

        points = []
        for step in range(protocol.steps + 1):
            if step == 0:
                request = Request(0, geometry, None, 0.0)
            else:
                request = _next_request(previous, initial, step, protocol)
            path = self.directory / f"frame-{step:05d}.json"
            binding = {"parent": parent, "step": step, "request_sha256": _hash(asdict(request))}
            if step < len(saved):
                record, digest = _open(path)
                if any(record.get(k) != value for k, value in binding.items()):
                    raise EvidenceError("frame belongs to a different history")
                result = _restore(record["result"])
                point = _check(request, result, protocol)
                if _hash(point) != _hash(record["point"]):
                    raise EvidenceError("saved force or extension differs from raw evidence")
                parent = digest
            else:
                result = self.solver.relax(request)
                point = _check(request, result, protocol)
                parent = _store(path, {**binding, "result": asdict(result), "point": point})
            previous = result.geometry
            if step == 0:
                initial, reference = previous, point
            else:
                points.append(point)
        return {
            "solver": self.solver.identity, "simulation": self.solver.simulation,
            "initial": reference, "points": points, "last_sha256": parent,
            "reused_frames": len(saved), "units": {"force": "nN", "strain": "fraction",
                                                     "length": "angstrom"},
        }


class FixtureSolver:
    """In-memory protocol fixture. Artificial reactions, no quantum calculation."""
    identity = "test-only-linear-reaction-v1"
    simulation = True

    def __init__(self):
        self.requests = []

    def relax(self, request: Request) -> Relaxation:
        self.requests.append(request)
        if request.constraint is None:
            return Relaxation(request.seed, True, True, 0)
        axis = AXES.index(request.constraint.axis)
        force = [0.0, 0.0, 0.0]
        force[axis] = 4.0 * request.strain
        reactions = (tuple(-x for x in force), tuple(force))
        return Relaxation(request.seed, True, True, 0, reactions, "nN")
