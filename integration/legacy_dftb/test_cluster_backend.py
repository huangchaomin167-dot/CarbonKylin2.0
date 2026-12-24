"""No gateway or scheduler. These stub responses are never persisted."""
from importlib.util import find_spec
from types import SimpleNamespace
import unittest

from integration.legacy_dftb.cluster_backend import ReviewedClusterBackend, UncertainSubmission, _hash


class Stub:
    def __init__(self):
        self.req = dict(id="A", smiles="CC", simulation=False,
                        protocol={"steps": 90}, policy="review_boundary")
        self.reviewed = SimpleNamespace(request=lambda: self.req.copy())
        self.key = self.job_id = None
        self.verify_raw = lambda *_: False
        self.calls = 0
        self.reply = {"status": "queued"}

    def submit(self, cpus, minutes):
        self.calls += 1
        self.key, self.job_id = "intent", "stub-only"

    def advance(self):
        return self.reply


class Boundaries(unittest.TestCase):
    def setUp(self):
        self.client = Stub()
        self.args = dict(cpus=1, minutes=1, max_jobs=1)
        self.candidates = [SimpleNamespace(candidate_id="A", smiles="CC")]

    def backend(self, enabled=False):
        return ReviewedClusterBackend({"A": self.client}, enabled=enabled, **self.args)

    def test_rejects_demo_or_missing_verifier(self):
        self.client.req["simulation"] = True
        with self.assertRaises(ValueError):
            self.backend()
        self.client.req["simulation"] = False
        self.client.verify_raw = None
        with self.assertRaises(ValueError):
            self.backend()

    @unittest.skipUnless(find_spec("dftb_bo"), "optional prototype")
    def test_idempotence_uncertainty_and_budget(self):
        with self.assertRaises(PermissionError):
            self.backend().evaluate(self.candidates, "a")
        backend = self.backend(True)
        self.assertEqual(backend.evaluate(self.candidates, "a"), [])
        self.assertEqual(backend.evaluate(self.candidates, "a"), [])
        self.client.reply = {"status": "unknown"}
        with self.assertRaises(UncertainSubmission):
            backend.evaluate(self.candidates, "a")
        with self.assertRaises(ValueError):
            backend.evaluate(self.candidates, "b")
        self.assertEqual(self.client.calls, 1)

    @unittest.skipUnless(find_spec("dftb_bo"), "optional prototype")
    def test_quarantine_and_approved_conversion(self):
        backend = self.backend(True)
        backend.evaluate(self.candidates, "a")
        self.client.reply = {"status": "needs_review"}
        self.assertIsNone(backend.evaluate(self.candidates, "a")[0].observation)
        row = dict(self.client.req, key=self.client.key, job_id=self.client.job_id,
                   request_sha256=_hash(self.client.req), bo_eligible=True, rupture_confirmed=False,
                   right_censored=False, peak_force_nN=1.2, strain=0.2)
        self.client.reply = dict(status="accepted", simulation=False, observation=row, bo_eligible=True)
        row["simulation"] = True
        with self.assertRaises(ValueError):
            backend.evaluate(self.candidates, "a")
        row["simulation"] = False
        self.assertEqual(backend.evaluate(self.candidates, "a")[0].observation.peak_force, 1.2)
