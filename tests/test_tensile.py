"""Protocol and recovery tests with artificial coordinates and forces only."""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from carbonkylin.structures import build_geometry
from carbonkylin.tensile import (
    EvidenceError, FixtureSolver, Relaxation, TensileExecutor, TensileProtocol,
    axial_force_nN,
)


def move(geometry, index, axis, delta):
    atoms = list(geometry.atoms)
    xyz = list(atoms[index].xyz)
    xyz[axis] += delta
    atoms[index] = replace(atoms[index], xyz=tuple(xyz))
    return replace(geometry, atoms=tuple(atoms))


class ProbeSolver(FixtureSolver):
    identity = "probe-v1"

    def __init__(self, perturb):
        super().__init__()
        self.perturb = perturb

    def relax(self, request):
        return self.perturb(request.step, super().relax(request))


class TensileTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.geometry = build_geometry("OCCN")
        self.protocol = TensileProtocol(steps=4, increment=0.1)

    def execute(self, solver):
        return TensileExecutor(self.root, solver, self.protocol).run(self.geometry)

    def test_reference_is_relaxed_and_interior_warm_starts(self):
        def perturb(step, r):
            if step == 0:
                return replace(r, geometry=move(r.geometry, 3, 0, 0.15))
            return replace(r, geometry=move(r.geometry, 1, 1, 0.25))

        solver = ProbeSolver(perturb)
        run = self.execute(solver)
        self.assertTrue(run["simulation"])
        self.assertIsNone(solver.requests[0].constraint)
        reference = self.geometry.span + 0.15
        self.assertAlmostEqual(run["initial"]["span_A"], reference)
        for step, request in enumerate(solver.requests[1:], 1):
            self.assertAlmostEqual(request.seed.span, reference * (1 + step * 0.1))
            self.assertAlmostEqual(request.seed.atoms[1].xyz[1],
                                   self.geometry.atoms[1].xyz[1] + 0.25 * (step - 1))
        self.assertEqual(len(run["points"]), 4)
        self.assertNotIn("force_nN", run["initial"])
        self.assertNotIn("peak_force_nN", run)

    def test_selected_anchors_and_axes(self):
        for axis in "xyz":
            with self.subTest(axis=axis):
                protocol = replace(self.protocol, axis=axis, anchors=(1, 2))
                solver = FixtureSolver()
                result = TensileExecutor(self.root / axis, solver, protocol).run(
                    build_geometry("NCCCCN", axis))
                self.assertAlmostEqual(result["points"][-1]["force_nN"], 1.6)
                self.assertEqual(solver.requests[-1].constraint.left, 1)
                self.assertEqual(solver.requests[-1].constraint.right, 2)

    def test_signed_axial_force_and_explicit_units(self):
        reactions = ((-1, 3, 0), (1, -3, 0))
        raw = Relaxation(self.geometry, True, True, 0, reactions, "eV/angstrom")
        self.assertAlmostEqual(axial_force_nN(raw, self.protocol), 1.602176634)
        self.assertAlmostEqual(axial_force_nN(replace(raw, force_unit="N"), self.protocol), 1e9)
        self.assertLess(axial_force_nN(raw, replace(self.protocol, axis="y")), 0)
        for invalid in [
            replace(raw, force_unit="unknown"),
            replace(raw, reactions=((1, 0, 0), (1, 0, 0))),
            replace(raw, reactions=((1, float("nan"), 0), (-1, 0, 0))),
            replace(raw, reactions=None),
        ]:
            with self.assertRaises(EvidenceError):
                axial_force_nN(invalid, self.protocol)

    def test_invalid_initial_is_not_committed(self):
        broken = ProbeSolver(lambda step, r: replace(r, scc_converged=False))
        with self.assertRaises(EvidenceError):
            self.execute(broken)
        self.assertEqual(len(broken.requests), 1)
        self.assertFalse(list(self.root.glob("frame-*.json")))

    def test_rejects_invalid_frames_before_next_request(self):
        defects = [
            lambda r: replace(r, geometry_converged=False),
            lambda r: replace(r, scc_converged=False),
            lambda r: replace(r, exit_code=1),
            lambda r: replace(r, geometry=move(r.geometry, 0, 0, 0.02)),
            lambda r: replace(r, geometry=move(r.geometry, 1, 2, float("nan"))),
            lambda r: replace(r, geometry=replace(r.geometry, atoms=r.geometry.atoms[::-1])),
            lambda r: replace(r, geometry=move(move(r.geometry, 0, 0, -9e-6), 3, 0, 9e-6)),
        ]
        for index, defect in enumerate(defects):
            with self.subTest(index=index):
                directory = self.root / str(index)
                solver = ProbeSolver(lambda step, r: defect(r) if step == 2 else r)
                with self.assertRaises(EvidenceError):
                    TensileExecutor(directory, solver, self.protocol).run(self.geometry)
                self.assertEqual([r.step for r in solver.requests], [0, 1, 2])
                self.assertEqual(len(list(directory.glob("frame-*.json"))), 2)

    def test_interrupt_resume_and_repeat_no_work(self):
        def interrupt(step, result):
            if step == 3:
                raise TimeoutError("fixture interruption")
            return result

        with self.assertRaises(TimeoutError):
            self.execute(ProbeSolver(interrupt))
        next_solver = ProbeSolver(lambda step, r: r)
        result = self.execute(next_solver)
        self.assertEqual(result["reused_frames"], 3)
        self.assertEqual([r.step for r in next_solver.requests], [3, 4])
        read_only = ProbeSolver(lambda step, r: self.fail("unexpected re-run"))
        replay = self.execute(read_only)
        self.assertEqual(replay["last_sha256"], result["last_sha256"])
        self.assertEqual(replay["points"], result["points"])
        self.assertEqual(replay["reused_frames"], 5)

    def test_changed_input_or_tampering_blocks_resume(self):
        self.execute(FixtureSolver())
        for geometry, protocol in [
            (build_geometry("NCCN"), self.protocol),
            (self.geometry, replace(self.protocol, increment=0.02)),
        ]:
            with self.assertRaises(EvidenceError):
                TensileExecutor(self.root, FixtureSolver(), protocol).run(geometry)
        with self.assertRaises(EvidenceError):
            self.execute(ProbeSolver(lambda step, r: r))
        path = self.root / "frame-00001.json"
        obj = json.loads(path.read_bytes())
        obj["payload"]["point"]["force_nN"] = 999
        path.write_text(json.dumps(obj))
        solver = FixtureSolver()
        with self.assertRaisesRegex(EvidenceError, "checksum"):
            self.execute(solver)
        path.unlink()
        with self.assertRaisesRegex(EvidenceError, "gap"):
            self.execute(solver)
        self.assertEqual(solver.requests, [])

    def test_wrong_axis_and_anchor_indices_rejected(self):
        for options in ({"axis": "z"}, {"anchors": (1, 1)}, {"anchors": (0, 100)},
                        {"steps": 0}, {"increment": float("nan")}):
            solver = FixtureSolver()
            with self.assertRaises(ValueError):
                TensileExecutor(self.root, solver, replace(self.protocol, **options)).run(self.geometry)
            self.assertFalse(solver.requests)
