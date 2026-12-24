"""Tests use only temporary, synthetic chains and an offline queue."""

import hashlib
import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from carbonkylin.compute import LocalCompute
from carbonkylin.structures import build_geometry


class GeometryTests(unittest.TestCase):
    def test_neutral_chain_valence_and_coordinate_permutation(self):
        for smiles, formula in [
            ("NCCN", {"N": 2, "C": 2, "H": 8}),
            ("OCCCO", {"O": 2, "C": 3, "H": 8}),
            ("OCCN", {"O": 1, "C": 2, "N": 1, "H": 7}),
        ]:
            with self.subTest(smiles=smiles):
                geometry = build_geometry(smiles)
                self.assertEqual(Counter(a.element for a in geometry.atoms), formula)
                gen = geometry.gen().splitlines()[2:]
                poscar = geometry.poscar().splitlines()[8:]
                for record in geometry.atom_map():
                    xyz = gen[record["gen_index"] - 1].split()[2:]
                    self.assertEqual(poscar[record["poscar_index"] - 1].split(), xyz)

    def test_strain_uses_initial_projection_and_preserves_attached_hydrogens(self):
        for axis in "xyz":
            geometry = build_geometry("CCON", axis)
            extended = geometry.stretched(0.37)
            self.assertAlmostEqual(extended.span, 1.37 * geometry.span)
            for i, atom in enumerate(geometry.atoms):
                for j in range(3):
                    before = atom.xyz[j] - geometry.atoms[atom.site].xyz[j]
                    after = extended.atoms[i].xyz[j] - extended.atoms[atom.site].xyz[j]
                    self.assertAlmostEqual(before, after)

    def test_unsupported_smiles_are_never_silently_simplified(self):
        for smiles in ("C", "C=C", "CC.O", "c1ccccc1", "N(C)O", "C" * 33, ""):
            with self.subTest(smiles=smiles), self.assertRaises(ValueError):
                build_geometry(smiles)


class ComputeTests(unittest.TestCase):
    def setUp(self):
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.root = Path(storage.name)
        self.queue = LocalCompute(self.root)
        self.candidate = {"id": "fixture", "smiles": "OCCN"}
        self.protocol = {"steps": 90, "increment": 0.01, "axis": "x"}

    def finish(self, fault="none", **changes):
        candidate = {**self.candidate, **changes}
        job = self.queue.submit(candidate, self.protocol, fault)
        for _ in range(5):
            if self.queue.poll(job) in ("completed", "failed"):
                return self.queue.collect(job)
        self.fail("queue did not terminate within the polling budget")

    def test_idempotent_restart_and_terminal_collection(self):
        job = self.queue.submit(self.candidate, self.protocol)
        self.assertEqual(self.queue.poll(job), "queued")
        with self.assertRaises(RuntimeError):
            self.queue.collect(job)
        reopened = LocalCompute(self.root)
        self.assertEqual(reopened.submit(self.candidate, self.protocol), job)
        self.assertEqual(reopened.poll(job), "running")
        self.assertEqual(reopened.poll(job), "completed")
        result = reopened.collect(job)
        self.assertTrue(result["simulation"])
        self.assertEqual(result["events"], ["submitted", "queued", "running", "completed"])
        self.assertEqual(len(result["points"]), 90)
        self.assertEqual(result["points"][-1]["strain"], 0.9)
        self.assertEqual(self.finish(predicted_force_nN=9999), result)
        self.assertNotEqual(self.queue.submit(self.candidate, {**self.protocol, "axis": "z"}), job)

    def test_artifacts_bound_to_original_contents(self):
        result = self.finish()
        for relative, digest in result["artifacts"].items():
            self.assertEqual(hashlib.sha256((self.root / relative).read_bytes()).hexdigest(), digest)
        folder = self.root / "jobs" / result["job_id"]
        self.assertEqual(json.loads((folder / "curve.json").read_text()), result["points"])
        self.assertEqual(json.loads((folder / "initial.json").read_text()), result["initial"])
        accounting = json.loads((folder / "accounting.json").read_text())
        self.assertEqual(accounting, {k: result[k] for k in accounting})
        self.assertFalse((folder / "job.sh").stat().st_mode & 0o111)
        self.assertIn("exit 64", (folder / "job.sh").read_text())
        (folder / "POSCAR").write_text("damaged file")
        self.assertEqual(self.finish()["artifacts"], result["artifacts"])

    def test_internal_and_terminal_peaks_and_prefix_consistency(self):
        internal = self.finish()["points"]
        terminal = self.finish(smiles="NCCN")["points"]
        peak = lambda rows: max(rows, key=lambda row: row["force_nN"])
        self.assertLess(peak(internal)["step"], 90)
        self.assertEqual(peak(terminal)["step"], 90)
        self.protocol["steps"] = 32
        self.assertEqual(self.finish()["points"], internal[:32])
        self.assertEqual(self.finish(smiles="NCCO")["points"], internal[:32])

    def test_distinguish_export_error_nonconvergence_and_scheduler_failure(self):
        missing = self.finish("missing_step")
        self.assertEqual(len(missing["points"]), 89)
        trace = self.root / "jobs" / missing["job_id"] / "steps.jsonl"
        self.assertEqual(len(trace.read_text().splitlines()), 90)
        unconverged = self.finish("unconverged")
        self.assertEqual(unconverged["exit_code"], 0)
        self.assertEqual(sum(not row["scc"] for row in unconverged["points"]), 1)
        failed = self.finish("failed")
        self.assertEqual(failed["status"], "failed")
        self.assertNotEqual(failed["exit_code"], 0)
        self.assertLess(len(failed["points"]), 90)
        for result in (missing, unconverged, failed):
            self.assertNotIn("peak_force_nN", result)

    def test_invalid_submission_and_job_path_do_not_write(self):
        for changes in ({"axis": "w"}, {"steps": True}, {"steps": 0},
                        {"increment": float("nan")}, {"increment": -0.1}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.queue.submit(self.candidate, {**self.protocol, **changes})
        with self.assertRaises(ValueError):
            self.queue.poll("../other-job")
        with self.assertRaises(ValueError):
            self.queue.submit(self.candidate, self.protocol, "unexpected")
        self.assertEqual(list((self.root / "jobs").iterdir()), [])

    def test_mismatched_submitted_identity_is_not_recovered_as_a_success(self):
        job = self.queue.submit(self.candidate, self.protocol)
        request = self.root / "jobs" / job / "request.json"
        request.write_text(json.dumps({**json.loads(request.read_text()), "id": "wrong"}))
        with self.assertRaisesRegex(ValueError, "identity"):
            self.queue.poll(job)
