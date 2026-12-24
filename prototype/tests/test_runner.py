from dataclasses import asdict
from pathlib import Path
import tempfile
import unittest

from dftb_bo.domain import Candidate, Evaluation, Observation, Recommendation, RunConfig
from dftb_bo.replay import ReplayDFTB
from dftb_bo.runner import Controller
from dftb_bo.store import StateStore


class RecordingBO:
    def __init__(self):
        self.calls = []

    def recommend(self, candidates, observations, excluded, batch_size, seed, reference):
        self.calls.append([asdict(o) for o in observations])
        return [Recommendation(c.candidate_id, 1.) for c in candidates if c.candidate_id not in excluded][:batch_size]


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.candidates = [Candidate(str(i), "C" * (i+1)) for i in range(12)]
        self.labels = {c.candidate_id: Evaluation(c.candidate_id, "succeeded", Observation(c.candidate_id, 10., .2, "historical_replay_unverified")) for c in self.candidates}

    def create(self, config, backend=None, name="run"):
        store = StateStore(Path(self.temp.name)/name/"state.sqlite")
        self.addCleanup(store.close)
        bo = RecordingBO()
        controller = Controller(self.candidates, config, store, bo, backend or ReplayDFTB(self.labels), "hash")
        return controller, store, bo

    def finish(self, controller):
        for _ in range(30):
            state = controller.advance()
            if state["status"] == "stopped":
                return state
        self.fail("Loop did not stop")

    def test_variable_batches_budget_and_no_hidden_labels(self):
        controller, store, bo = self.create(RunConfig(initial_size=2,batch_sizes=(3,2),max_evaluations=7))
        state = self.finish(controller)
        self.assertEqual([h["batch_size"] for h in state["history"]], [2,3,2])
        self.assertEqual(state["stop_reason"], "max_evaluations")
        self.assertEqual([len(c) for c in bo.calls], [2,5])
        ids = [e["candidate_id"] for e in state["evaluations"]]
        self.assertEqual(len(set(ids)), 7)

    def test_patience_and_max_rounds(self):
        ctrl,_,_ = self.create(RunConfig(initial_size=1,batch_sizes=(1,),patience=3,max_evaluations=12,max_rounds=8))
        state = self.finish(ctrl)
        self.assertEqual(state["stop_reason"], "patience")
        self.assertEqual(len(state["history"]), 4)
        other,_,_ = self.create(RunConfig(initial_size=1,batch_sizes=(1,),max_rounds=1),name="other")
        self.assertEqual(self.finish(other)["stop_reason"], "max_rounds")

    def test_resume_equals_uninterrupted(self):
        config = RunConfig(initial_size=2,batch_sizes=(2,),max_evaluations=8)
        ctrl,store,_ = self.create(config)
        ctrl.advance()
        resumed = Controller(self.candidates, config, store, RecordingBO(), ReplayDFTB(self.labels), "hash")
        actual = self.finish(resumed)
        full,_,_ = self.create(config,name="full")
        expected = self.finish(full)
        self.assertEqual(actual["history"], expected["history"])
        self.assertEqual([e["candidate_id"] for e in actual["evaluations"]], [e["candidate_id"] for e in expected["evaluations"]])

    def test_failure_is_not_zero_or_false_convergence(self):
        failed = {c.candidate_id: Evaluation(c.candidate_id,"failed",error="cancelled") for c in self.candidates}
        ctrl,_,bo = self.create(RunConfig(initial_size=1,batch_sizes=(1,),max_evaluations=5,patience=1),ReplayDFTB(failed))
        state = self.finish(ctrl)
        self.assertEqual(state["stop_reason"], "max_evaluations")
        self.assertEqual(state["stale_rounds"], 0)
        self.assertTrue(all(e["observation"] is None for e in state["evaluations"]))
        self.assertEqual(bo.calls, [])

    def test_pending_and_crash_preserve_intent(self):
        class CrashThenReturn(ReplayDFTB):
            def __init__(self, labels):
                super().__init__(labels)
                self.batch_ids = []
            def evaluate(self, candidates, batch_id):
                self.batch_ids.append(batch_id)
                if len(self.batch_ids) == 1:
                    raise ConnectionError("submit response lost")
                if len(self.batch_ids) == 2:
                    return []
                return super().evaluate(candidates,batch_id)
        backend = CrashThenReturn(self.labels)
        ctrl,store,_ = self.create(RunConfig(initial_size=2),backend)
        with self.assertRaises(ConnectionError):
            ctrl.advance()
        self.assertIsNotNone(store.load()["pending"])
        ctrl.advance()
        state = ctrl.advance()
        self.assertEqual(len(set(backend.batch_ids)), 1)
        self.assertEqual(len(state["evaluations"]), 2)

    def test_changed_config_rejected(self):
        ctrl,store,_ = self.create(RunConfig())
        ctrl.advance()
        other = Controller(self.candidates,RunConfig(seed=2),store,RecordingBO(),ReplayDFTB(self.labels),"hash")
        with self.assertRaises(ValueError):
            other.advance()

    def test_round_seed_wrap_and_backend_identity(self):
        class SeedBO(RecordingBO):
            def recommend(self, candidates, observations, excluded, batch_size, seed, reference):
                assert 0 <= seed < 2**32
                return super().recommend(candidates, observations, excluded, batch_size, seed, reference)
        config = RunConfig(seed=2**32-1,initial_size=1,batch_sizes=(1,),max_rounds=1)
        ctrl,store,_ = self.create(config)
        ctrl.bo = SeedBO()
        self.finish(ctrl)
        different = ReplayDFTB(self.labels)
        different.identity_key = "different_protocol"
        other = Controller(self.candidates,config,store,SeedBO(),different,"hash")
        with self.assertRaises(ValueError):
            other.advance()

    def test_missing_or_empty_backend_identity_rejected(self):
        ctrl, store, _ = self.create(RunConfig())
        class BadBackend:
            mode = "remote_dftb"
        for backend in [BadBackend(), ReplayDFTB(self.labels)]:
            if isinstance(backend, ReplayDFTB):
                backend.identity_key = " "
            with self.assertRaises(ValueError):
                Controller(self.candidates,RunConfig(),store,RecordingBO(),backend,"hash")


if __name__ == "__main__":
    unittest.main()
