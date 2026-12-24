"""Offline component contracts, independent of a web session or platform run."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from carbonkylin.workflow import MonomerCompute, Designer, create_run
from carbonkylin.audit import audited_summary
from carbonkylin.ledger import Workspace, data_hash, publish
from carbonkylin.knowledge import history
from carbonkylin.mission import Mission
from carbonkylin.bo import hypervolume


class Boundaries(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ws = Workspace(Path(temp.name), "mock-owner", "mock-thread")
        self.mission = Mission(rounds=1, batch_size=1)
        self.journal = self.ws.start(self.mission, "same-plan")

    def test_predictions_cannot_be_observations(self):
        d = Designer(history(), [{"id": "c1", "smiles": "NCCO"}])
        batch = d.allocate(1, 5)
        with self.assertRaises(ValueError):
            d.ingest([])
        with self.assertRaises(ValueError):
            d.ingest([dict(batch[0], smiles="OO")])
        with self.assertRaises(KeyError):
            d.ingest(batch)
        self.assertEqual(d.revision, 0)

    def test_submission_budget_and_identity(self):
        client = MonomerCompute(self.journal, Mission(max_jobs=1))
        job = client.acquire({"id": "c1", "smiles": "NCCO"}, 1)
        self.assertTrue(job["bo_eligible"])
        with self.assertRaises(RuntimeError):
            client.acquire({"id": "c2", "smiles": "OCCCCO"}, 1)
        tools = [e["tool"] for e in client.service.trace if e["tool"]]
        self.assertEqual(tools, ["compute.submit"] + ["compute.poll"] * 3 + ["compute.collect"])

    def test_duplicate_plan_reuses_existing_result(self):
        self.journal.emit("Scientist", 0, "已有记录", "fixture")
        self.journal.finish({"status": "completed", "goal": "fixture", "stop_reason": "limit",
                             "plan": self.mission.plan()})
        with patch("carbonkylin.workflow.conduct") as start:
            existing = create_run(self.ws, self.mission, "same-plan")
            self.assertEqual(existing["run_id"], self.journal.run_id)
            with self.assertRaises(ValueError):
                create_run(self.ws, Mission(), "same-plan")
            start.assert_not_called()

    def test_recheck_scientific_evidence_not_only_snapshot_hash(self):
        # Only a fixture for the auditor. No complete campaign is started.
        plan = self.mission.plan()
        self.journal.emit("Scientist", 0, "计划", "demo", plan_sha256=data_hash(plan))
        job = MonomerCompute(self.journal, self.mission).acquire({"id": "f", "smiles": "NCCCCN"}, 1)
        row = {**job, "origin": "simulated_curve"}
        snap = self.journal.finish({
            "status": "completed", "simulation": True, "goal": "test", "plan": plan,
            "protocol": self.mission.protocol, "policy": self.mission.peak_policy,
            "stop_reason": "limit", "stop_code": "round_limit", "history": [row],
            "jobs": [job], "rounds": [{"round": 1, "hypervolume": hypervolume([row]),
                                     "accepted": 1, "gain": hypervolume([row])}],
            "experiments": [], "terminal_predictions": [], "terminal_submitted": False,
        })
        audit = audited_summary(self.ws, self.journal.run_id)
        self.assertEqual(audit["boundary_count"], 1)
        self.assertFalse(audit["rupture_confirmed"])
        snap["jobs"][0]["peak_force_nN"] = 999
        publish(self.journal.directory / "snapshot.json", snap)
        publish(self.journal.directory / "status.json", {"snapshot_sha256": data_hash(snap)})
        with self.assertRaises(ValueError):
            audited_summary(self.ws, self.journal.run_id)
