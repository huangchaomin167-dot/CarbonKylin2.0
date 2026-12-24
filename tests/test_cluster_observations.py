"""Contract fixtures. No scheduler, container or solver processes are started."""
import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from carbonkylin.hpc import Registry, Software, SlurmGateway, UncertainSubmission, fingerprint
from carbonkylin.hpc.observations import DRIVER_OUTPUTS, ClusterObservations, ReviewedInputs
from carbonkylin.structures import build_geometry, hsd_template


def sha(body):
    return hashlib.sha256(body).hexdigest()


class FakeSite:
    def __init__(self):
        self.submits = 0
        self.timeout = False
        self.state = "RUNNING|0:0"

    def __call__(self, argv, cwd):
        name = "ck-" + cwd.name[:24]
        if argv[0] == "sbatch":
            self.submits += 1
            if self.timeout:
                raise TimeoutError
            return "777"
        if argv[0] != "sacct":
            raise AssertionError(argv)
        if "-j" not in argv:
            return f"777|{name}"
        return f"777|{name}|{self.state}"


class ClusterContracts(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.fake = FakeSite()
        image = self.root / "fake.sif"
        image.write_text("synthetic, not runnable")
        registry = Registry(self.root)
        self.software = Software("dftb", "demo", "fake.sif", fingerprint(image),
                                 "/bin/fake-driver", DRIVER_OUTPUTS)
        registry.register(self.software)
        self.gateway = SlurmGateway(self.root / "site", registry, "mock",
                                    runner=self.fake, enabled=True, simulation=True)
        g = build_geometry("NCCO")
        (self.root / "POSCAR").write_text(g.poscar())
        (self.root / "atom_map.json").write_text(json.dumps(g.atom_map()))
        (self.root / "dftb_in.hsd").write_text(hsd_template(g))
        self.review = ReviewedInputs("candidate", g.smiles, self.software.key,
                                     self.software.sha256, "fictional-review",
                                     fingerprint(self.root / "POSCAR"),
                                     fingerprint(self.root / "dftb_in.hsd"),
                                     fingerprint(self.root / "atom_map.json"),
                                     (1, 4), True, steps=3)

    def start(self, review=None):
        review = review or self.review
        review.stage(self.gateway, self.root)
        client = ClusterObservations(self.gateway, review)
        client.submit(2, 30)
        return client

    def driver_fixture(self, client, forces=(1.0, 3.0, 2.0), mutate=None):
        work = self.gateway.root / client.key
        out = work / "output"
        log, final = b"fixture log", b"fixture coordinates"
        summary = {
            "schema": "ck.driver-result/1", "simulation": True, "review_required": False,
            "request_sha256": fingerprint(work / "input" / "request.json"),
            "solver_log_sha256": sha(log), "exit_code": 0,
            "units": {"force": "nN", "strain": "fraction", "length": "angstrom"},
            "initial": {"scc": True, "geometry": True, "reference_angstrom": 10.0},
            "points": [{"step": i, "strain": i * 0.01, "force_nN": force,
                        "scc": True, "geometry": True} for i, force in enumerate(forces, 1)],
        }
        rows = [{"point": point.copy(), "exit_code": 0, "span_angstrom": 10 * (1 + point["strain"]),
                 "geometry_sha256": sha(final)} for point in summary["points"]]
        if mutate:
            mutate(summary, rows)
        (out / "solver.log").write_bytes(log)
        (out / "final.gen").write_bytes(final)
        (out / "result.json").write_text(json.dumps(summary))
        (out / "steps.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.fake.state = "COMPLETED|0:0"

    def test_provenance_and_controlled_mcp_sequence(self):
        client = self.start()
        self.assertEqual(client.advance()["status"], "running")
        self.driver_fixture(client)
        outcome = client.advance()
        self.assertEqual(outcome["status"], "demo_accepted")
        self.assertIsNone(outcome["observation"])
        self.assertFalse(outcome["bo_eligible"])
        row = outcome["demo_observation"]
        self.assertTrue(row["simulation"])
        self.assertEqual((row["peak_force_nN"], row["strain"]), (3.0, 0.02))
        self.assertFalse(row["rupture_confirmed"])
        self.assertEqual([x["tool"] for x in client.trace[2:]], [
            "slurm.plan", "slurm.submit", "slurm.status", "slurm.status", "slurm.collect"])
        self.assertEqual(self.start().advance(), outcome)
        self.assertEqual(self.fake.submits, 1)

    def test_pending_unknown_and_failed_never_release_labels(self):
        client = self.start()
        for raw, expected in (("PENDING|0:0", "queued"), ("UNRECOGNIZED|0:0", "unknown"),
                              ("COMPLETED|2:0", "failed")):
            self.fake.state = raw
            outcome = client.advance()
            self.assertEqual(outcome["status"], expected)
            self.assertIsNone(outcome["observation"])
            self.assertIsNone(outcome["demo_observation"])
            self.assertFalse(outcome["bo_eligible"])

    def test_boundary_tie_needs_review_or_explicit_window_policy(self):
        client = self.start()
        self.driver_fixture(client, (2, 4, 4))
        outcome = client.advance()
        self.assertEqual(outcome["status"], "needs_review")
        self.assertTrue(outcome["right_censored"])
        self.assertIsNone(outcome["demo_observation"])
        explicit = self.start(replace(self.review, policy="observed_window_max"))
        self.driver_fixture(explicit, (2, 4, 4))
        row = explicit.advance()["demo_observation"]
        self.assertTrue(row["right_censored"])
        self.assertEqual(row["peak_step"], 2)
        self.assertFalse(row["rupture_confirmed"])

    def test_mismatched_scientific_evidence_is_quarantined(self):
        defects = [
            lambda s, r: s.update(request_sha256="0" * 64),
            lambda s, r: s.update(simulation=False),
            lambda s, r: s.update(review_required=True),
            lambda s, r: s["initial"].update(scc=False),
            lambda s, r: s["units"].update(force="eV/angstrom"),
            lambda s, r: s["points"][1].update(geometry=False),
            lambda s, r: s["points"][1].update(force_nN=999),
            lambda s, r: s["points"][1].update(force_nN=float("nan")),
            lambda s, r: r[1].update(exit_code=1),
            lambda s, r: r[1].update(span_angstrom=20),
            lambda s, r: r[-1].update(geometry_sha256="1" * 64),
            lambda s, r: r.pop(),
        ]
        for i, defect in enumerate(defects):
            with self.subTest(i=i):
                client = self.start(replace(self.review, review_id=f"synthetic-{i}"))
                self.driver_fixture(client, mutate=defect)
                outcome = client.advance()
                self.assertEqual(outcome["status"], "needs_review")
                self.assertFalse(outcome["bo_eligible"])
                self.assertIsNone(outcome["demo_observation"])

    def test_changed_staged_input_or_missing_output(self):
        client = self.start()
        self.driver_fixture(client)
        (self.gateway.root / client.key / "input" / "POSCAR").write_bytes(b"tamper")
        self.assertEqual(client.advance()["status"], "needs_review")
        client = self.start(replace(self.review, review_id="missing"))
        self.driver_fixture(client)
        (self.gateway.root / client.key / "output" / "solver.log").unlink()
        self.assertEqual(client.advance()["status"], "needs_review")

    def test_unreviewed_inputs_block_dispatch(self):
        for kwargs in ({"simulation": False}, {"anchors_gen": (1, 1000)},
                       {"image_sha256": "a" * 64}, {"poscar_sha256": "b" * 64}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.start(replace(self.review, **kwargs))
        self.assertEqual(self.fake.submits, 0)

    def test_lost_response_requires_reconciliation(self):
        self.review.stage(self.gateway, self.root)
        client = ClusterObservations(self.gateway, self.review)
        self.fake.timeout = True
        with self.assertRaises(UncertainSubmission):
            client.submit(2, 30)
        with self.assertRaises(UncertainSubmission):
            client.submit(2, 30)
        client.reconcile()
        self.assertEqual(client.advance()["status"], "running")
        self.assertEqual(self.fake.submits, 1)
