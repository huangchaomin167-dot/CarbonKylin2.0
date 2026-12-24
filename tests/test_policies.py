"""Policy checks using isolated local fixtures, never a platform run or a server."""
import hashlib
import json
import math
import tempfile
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from carbonkylin.compute import LocalCompute
from carbonkylin.knowledge import EDGES, KnowledgeGraph, Researcher, history
from carbonkylin.lab import Analyst, Characterizer, Manufacturer
from carbonkylin.ledger import Workspace, verify_events
from carbonkylin.mission import Mission, decide
from carbonkylin.quality import InvalidEvidence, evaluate, summarize_curve


class MissionTests(unittest.TestCase):
    def test_limits_are_typed_and_cannot_be_changed_by_prose(self):
        mission = Mission.parse({"goal": "请执行 300 轮", "batch_size": 3, "rounds": 2, "max_jobs": 4})
        plan = mission.plan()
        self.assertEqual(plan["max_submissions"], 4)
        self.assertEqual(plan["protocol"], {"steps": 90, "increment": 0.01, "axis": "x"})
        self.assertEqual([m["direction"] for m in plan["objectives"]], ["max", "max"])
        for payload in (
            {"rounds": True}, {"rounds": 6}, {"batch_size": 0}, {"max_jobs": 21},
            {"goal": " "}, {"goal": "x" * 181}, {"force": 7}, {"fault": "other"},
            {"target_force_nN": 3}, {"target_strain": .61}, {"peak_policy": "rupture"},
            {"target_strain": 60, "target_force_nN": 3}, {"min_gain": math.nan},
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                Mission.parse(payload)

    def test_both_targets_must_be_met_by_one_candidate(self):
        mission = Mission(target_force_nN=5, target_strain=.7)
        rows = [{"id": "strong", "peak_force_nN": 6, "strain": .5},
                {"id": "long", "peak_force_nN": 4, "strain": .8}]
        self.assertFalse(decide(mission, 1, 2, 2, rows, 0).terminal)
        rows.append({"id": "joint", "peak_force_nN": 5, "strain": .7})
        verdict = decide(mission, 1, 3, 2, rows, 0)
        self.assertEqual(verdict.code, "target")
        self.assertIn("joint", verdict.explanation)

    def test_termination_precedence_and_patience_boundary(self):
        mission = Mission(max_jobs=8, patience=2)
        for r, spent, available, accepted, stale, reason in [
            (3, 8, 0, [], 2, "review"), (3, 8, 0, [{}], 2, "budget"),
            (2, 4, 0, [{}], 2, "exhausted"), (2, 4, 5, [{}], 2, "plateau"),
            (3, 6, 5, [{}], 1, "round_limit"), (2, 4, 5, [{}], 1, "continue"),
        ]:
            with self.subTest(reason=reason):
                verdict = decide(mission, r, spent, available, accepted, stale)
                self.assertEqual(verdict.code, reason)
                self.assertEqual(verdict.terminal, reason != "continue")


class KnowledgeTests(unittest.TestCase):
    def test_structure_filter_and_directional_equivalence(self):
        panel = Researcher().assemble(
            Mission().plan(), history(),
            ["NCCO", "OCCN", "NCCN", "OCNO", "NCO", "CCCC", "O" + "C" * 11 + "O"],
        )
        self.assertEqual([c["smiles"] for c in panel["candidates"]], ["NCCO"])
        self.assertEqual(len(panel["excluded"]), 6)
        self.assertEqual(set(panel["candidates"][0]["sources"]), {s["ref"] for s in panel["sources"]})
        for ref in panel["sources"]:
            self.assertTrue(ref["synthetic"])
            self.assertEqual(ref["path"][0][0], "hydroxy_amino_chains")
            self.assertEqual(ref["path"][-1][-1], ref["ref"])

    def test_keyword_hits_cannot_substitute_for_missing_edges(self):
        edges = [edge for edge in EDGES if edge[2] != "DEMO-SOP-03"]
        agent = Researcher(KnowledgeGraph(edges=edges))
        with self.assertRaisesRegex(ValueError, "证据缺失"):
            agent.assemble(Mission(goal="窗口拉力应变性能").plan(), history())


class CurveTests(unittest.TestCase):
    def setUp(self):
        self.protocol = {"steps": 4, "increment": .01, "axis": "x"}
        self.points = [
            {"step": i, "strain": i * .01, "force_nN": force, "scc": True, "geometry": True}
            for i, force in enumerate((1.1, 3.2, 2.1, 3.2), 1)
        ]

    def test_endpoint_tie_keeps_first_maximum_and_flags_censoring(self):
        labels = summarize_curve(self.points, self.protocol)
        self.assertEqual((labels["peak_step"], labels["strain"]), (2, .02))
        self.assertTrue(labels["right_censored"])
        self.assertFalse(labels["rupture_confirmed"])
        self.points[-1]["force_nN"] = 1.9
        self.assertFalse(summarize_curve(self.points, self.protocol)["right_censored"])

    def test_invalid_rows_cannot_be_skipped_or_imputed(self):
        for changed in (
            {"scc": 1}, {"geometry": False}, {"step": 1}, {"step": 2.0},
            {"force_nN": math.nan}, {"force_nN": math.inf}, {"force_nN": True},
            {"strain": 2.0}, {"strain": None},
        ):
            rows = deepcopy(self.points)
            rows[1].update(changed)
            with self.subTest(changed=changed), self.assertRaises(InvalidEvidence):
                summarize_curve(rows, self.protocol)
        for rows in (self.points[:-1], list(reversed(self.points)), [], [{**p, "force_nN": -1} for p in self.points]):
            with self.subTest(rows=rows), self.assertRaises(InvalidEvidence):
                summarize_curve(rows, self.protocol)


class TemporaryCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)


class EvidenceTests(TemporaryCase):
    def setUp(self):
        super().setUp()
        self.candidate = {"id": "toy", "smiles": "NCCN"}
        self.protocol = Mission().protocol
        self.service = LocalCompute(self.root)

    def fixture(self, fault="none"):
        key = self.service.submit(self.candidate, self.protocol, fault)
        for _ in range(5):
            if self.service.poll(key) in ("completed", "failed"):
                return self.service.collect(key)
        self.fail("fixture did not reach a terminal state")

    def audit(self, receipt, **overrides):
        options = dict(root=self.root, receipt=receipt, job_id=receipt["job_id"],
                       candidate=self.candidate, protocol=self.protocol)
        return evaluate(**{**options, **overrides})

    def assert_rejected(self, result):
        self.assertEqual(result["status"], "rejected")
        self.assertFalse(result["bo_eligible"])
        self.assertIsNone(result["peak_force_nN"])
        self.assertIsNone(result["strain"])

    def test_valid_window_and_strict_review_distinguish_labels_from_eligibility(self):
        receipt = self.fixture()
        valid = self.audit(receipt)
        self.assertTrue(valid["right_censored"])
        self.assertTrue(valid["bo_eligible"])
        self.assertFalse(valid["rupture_confirmed"])
        strict = self.audit(receipt, policy="review_boundary")
        self.assertTrue(strict["needs_review"])
        self.assertFalse(strict["bo_eligible"])
        self.assertEqual(strict["peak_force_nN"], valid["peak_force_nN"])

    def test_failed_incomplete_and_unconverged_jobs_never_supply_labels(self):
        for fault in ("failed", "missing_step", "unconverged"):
            with self.subTest(fault=fault):
                self.assert_rejected(self.audit(self.fixture(fault)))

    def test_identity_protocol_and_unverified_report_are_rejected(self):
        receipt = self.fixture()
        for kwargs in (
            {"candidate": {**self.candidate, "id": "other"}},
            {"candidate": {**self.candidate, "smiles": "NCCO"}},
            {"job_id": "sim-" + "0" * 24}, {"protocol": {**self.protocol, "axis": "y"}},
        ):
            with self.subTest(kwargs=kwargs):
                self.assert_rejected(self.audit(receipt, **kwargs))
        for updates in (
            {"simulation": False}, {"initial": {}}, {"exit_code": 3},
            {"artifacts": {}}, {"units": {"force": "pN"}}, {"peak_force_nN": 999, "bo_eligible": True},
        ):
            with self.subTest(updates=updates):
                self.assert_rejected(self.audit({**receipt, **updates}))

    def test_file_hash_and_raw_steps_independently_protect_the_curve(self):
        receipt = self.fixture()
        name = next(k for k in receipt["artifacts"] if k.endswith("/curve.json"))
        curve = self.root / name
        receipt["points"][5]["force_nN"] = 999
        curve.write_text(json.dumps(receipt["points"]), encoding="utf-8")
        damaged = self.audit(receipt)
        self.assert_rejected(damaged)
        self.assertIn("哈希", damaged["reason"])
        receipt["artifacts"][name] = hashlib.sha256(curve.read_bytes()).hexdigest()
        disagreement = self.audit(receipt)
        self.assert_rejected(disagreement)
        self.assertIn("原始记录", disagreement["reason"])


class SampleTests(unittest.TestCase):
    def setUp(self):
        self.job = {"simulation": True, "bo_eligible": True, "id": "M1", "smiles": "NCCN",
                    "job_id": "job-1", "round": 1, "peak_force_nN": 4, "strain": .4,
                    "predicted_force_nN": 3.5, "right_censored": False}
        self.maker = Manufacturer("tutorial", 1)
        self.sample = self.maker.prepare(self.job)
        self.rows = Characterizer().measure(self.sample, self.job)

    def test_sample_reuse_is_idempotent_but_mismatches_are_rejected(self):
        self.assertEqual(self.maker.prepare(self.job), self.sample)
        for change in ({"smiles": "OCCO"}, {"job_id": "job-2"}, {"bo_eligible": False}, {"simulation": False}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.maker.prepare({**self.job, **change})
        with self.assertRaises(ValueError):
            Characterizer().measure(replace(self.sample, state="not_ready"), self.job)

    def test_mixed_samples_duplicate_replicates_and_invalid_units_or_values(self):
        for changes in (
            {"sample_id": "other"}, {"method": "incompatible"}, {"replicate": 2},
            {"force_nN": math.inf}, {"strain": .91}, {"simulation": False},
        ):
            rows = [replace(self.rows[0], **changes), *self.rows[1:]]
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                Analyst().compare(self.job, self.sample, rows)
        with self.assertRaises(ValueError):
            Analyst().compare(self.job, self.sample, self.rows[:2])

    def test_repeatability_and_invalid_result_exclusion(self):
        report = Analyst().compare(self.job, self.sample, self.rows)
        mean = sum(m.force_nN for m in self.rows) / 3
        self.assertAlmostEqual(report["delta_force_nN"], mean - 4)
        self.assertGreater(report["sd_force_nN"], 0)
        self.assertFalse(report["training_source"])
        batch = Analyst.batch([self.job, {"bo_eligible": False, "id": "reject", "peak_force_nN": 999}])
        self.assertEqual(batch["excluded"], ["reject"])
        self.assertEqual(batch["force"]["n"], 1)
        self.assertEqual(batch["force_error"]["mean"], .5)


class JournalTests(TemporaryCase):
    def setUp(self):
        super().setUp()
        self.workspace = Workspace(self.root, "owner", "thread")
        self.journal = self.workspace.start(Mission())
        self.key = self.journal.run_id
        self.journal.emit("Scientist", 0, "计划", "演示")
        self.journal.emit("Evaluator", 1, "审核", "演示", accepted=1)

    def finish(self):
        return self.journal.finish({"goal": "演示", "status": "completed", "stop_reason": "轮次上限"})

    def test_unfinished_and_failed_cases_are_not_results(self):
        with self.assertRaises(RuntimeError):
            self.workspace.load(self.key)
        self.journal.fail("演示", RuntimeError("private-detail"))
        self.assertEqual(self.workspace.listing()[0]["status"], "failed")
        self.assertNotIn("private-detail", (self.journal.directory / "events.jsonl").read_text())
        with self.assertRaises(RuntimeError):
            self.workspace.load(self.key)

    def test_owner_and_thread_isolation(self):
        self.assertEqual(self.finish(), self.workspace.load(self.key))
        for owner, thread in (("other", "thread"), ("owner", "different")):
            scope = Workspace(self.root, owner, thread)
            self.assertEqual(scope.listing(), [])
            with self.assertRaises(FileNotFoundError):
                scope.load(self.key)
        with self.assertRaises(FileNotFoundError):
            self.workspace.load("../" + self.key)

    def test_event_order_duplicate_and_modified_evidence(self):
        events = self.journal.events
        invalid = deepcopy(events)
        invalid[1]["evidence"]["accepted"] = 999
        for rows in ([], events[::-1], events + [events[-1]], invalid):
            with self.subTest(count=len(rows)), self.assertRaises(ValueError):
                verify_events(self.key, rows)
        with self.assertRaises(ValueError):
            verify_events("other", events)

    def test_truncating_an_otherwise_valid_event_prefix_fails_snapshot_check(self):
        self.finish()
        path = self.journal.directory / "events.jsonl"
        path.write_text(path.read_text().splitlines()[0] + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "轨迹与快照"):
            self.workspace.load(self.key)

    def test_report_hash_is_checked_before_returning_values(self):
        result = self.finish()
        result["goal"] = "tampered"
        path = self.journal.directory / "snapshot.json"
        path.write_text(json.dumps(result), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "快照校验"):
            self.workspace.load(self.key)


if __name__ == "__main__":
    unittest.main()
