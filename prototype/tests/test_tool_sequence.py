from pathlib import Path
import tempfile
import unittest

from dftb_bo.domain import Candidate, Evaluation, Observation, RunConfig
from dftb_bo.replay import ReplayDFTB
from dftb_bo.runner import Controller
from dftb_bo.store import StateStore
from test_runner import RecordingBO


class ToolSequenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.candidates = [Candidate(str(i), "C"*(i+1)) for i in range(8)]
        self.backend = ReplayDFTB({c.candidate_id: Evaluation(c.candidate_id,"succeeded",Observation(c.candidate_id,10,.2,"historical_replay_unverified")) for c in self.candidates})
        self.store = StateStore(Path(self.temp.name)/"state.sqlite")
        self.addCleanup(self.store.close)
        self.config = RunConfig(initial_size=2,batch_sizes=(2,1),max_rounds=2,max_evaluations=5)
        self.bo = RecordingBO()
        self.ctrl = Controller(self.candidates,self.config,self.store,self.bo,self.backend,"hash")

    def test_separate_tools_never_cross_execute(self):
        with self.assertRaises(ValueError):
            self.ctrl.plan_bo(0)
        state = self.ctrl.run_dftb(0)
        self.assertEqual(len(self.backend.queried),2)
        self.assertEqual(self.bo.calls,[])
        state = self.ctrl.plan_bo(1)
        self.assertEqual(len(self.backend.queried),2)
        self.assertEqual(len(self.bo.calls),1)
        self.assertIsNotNone(state["pending"])
        batch = state["pending"]["batch_id"]
        state = self.ctrl.run_dftb(1,batch)
        self.assertEqual(len(self.backend.queried),4)
        self.assertEqual(len(self.bo.calls),1)

    def test_repeat_finished_dftb_is_idempotent(self):
        self.ctrl.run_dftb(0)
        self.ctrl.run_dftb(0)
        self.assertEqual(len(self.backend.queried),2)
        batch = self.ctrl.plan_bo(1)["pending"]["batch_id"]
        self.ctrl.run_dftb(1,batch)
        self.ctrl.run_dftb(1,batch)
        self.assertEqual(len(self.backend.queried),4)

    def test_wrong_epoch_or_batch_and_size_rejected(self):
        with self.assertRaises(ValueError):
            self.ctrl.run_dftb(1)
        self.ctrl.run_dftb(0)
        for size in (0,-1,True,3):
            with self.assertRaises(ValueError):
                self.ctrl.plan_bo(1,size)
        with self.assertRaises(ValueError):
            self.ctrl.plan_bo(2)
        pending = self.ctrl.plan_bo(1,1)["pending"]
        with self.assertRaises(ValueError):
            self.ctrl.run_dftb(1,"wrong")
        with self.assertRaises(ValueError):
            self.ctrl.run_dftb(1)
        self.assertEqual(len(self.backend.queried),2)
        self.assertEqual(self.ctrl.plan_bo(1,1)["pending"],pending)
        self.assertEqual(len(self.bo.calls),1)

    def test_split_loop_matches_advance(self):
        state = self.ctrl.run_dftb(0)
        while state["status"] != "stopped":
            state = self.ctrl.plan_bo(state["next_round"])
            if state["pending"]:
                state = self.ctrl.run_dftb(state["pending"]["round"],state["pending"]["batch_id"])
        store = StateStore(Path(self.temp.name)/"other.sqlite")
        self.addCleanup(store.close)
        other = Controller(self.candidates,self.config,store,RecordingBO(),self.backend,"hash")
        for _ in range(10):
            direct = other.advance()
            if direct["status"] == "stopped":
                break
        self.assertEqual(state["history"],direct["history"])
        self.assertEqual([e["candidate_id"] for e in state["evaluations"]],[e["candidate_id"] for e in direct["evaluations"]])

    def test_replayed_plan_keeps_clamped_batch(self):
        config = RunConfig(initial_size=2,batch_sizes=(5,),max_evaluations=3)
        ctrl = Controller(self.candidates,config,self.store,self.bo,self.backend,"hash")
        ctrl.run_dftb(0)
        pending = ctrl.plan_bo(1,5)["pending"]
        self.assertEqual(len(pending["candidate_ids"]),1)
        self.assertEqual(ctrl.plan_bo(1,5)["pending"],pending)


if __name__ == "__main__":
    unittest.main()
