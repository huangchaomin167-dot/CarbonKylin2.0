"""Local gateway contract tests with synthetic model proposals and local handlers."""
import json
import unittest

from carbonkylin.bridge import Assignment, ReplayGateway, Scope, capability_catalog


PLANNER = Assignment("Scientist", "plan")
RESEARCH = Assignment("Researcher", "research")


def propose(call_id, tool, refs, **kwargs):
    return {"call_id": call_id, "tool": tool, "arguments": kwargs, "refs": refs}


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def plan(args, evidence):
            self.calls.append("plan")
            return {"target": evidence["goal"]["target"]}

        self.handlers = {
            "draft_plan": plan,
            "find_sources": lambda args, evidence: {
                "target": evidence["plan"]["target"], "source": args["source"]
            },
        }
        self.scope = Scope("demo", 1, "batch-A")
        self.gate = ReplayGateway(self.scope, self.handlers)
        self.goal = self.gate.attest("goal", {"target": "maximize"})
        self.request = propose("call1", "draft_plan", {"goal": self.goal})

    def test_catalog_discovery_is_not_authorization(self):
        rows = json.loads(json.dumps(capability_catalog()))
        self.assertEqual(len({r["role"] for r in rows}), 8)
        self.assertTrue(all(r["production_enabled"] is False for r in rows))
        self.assertEqual([r["name"] for r in self.gate.visible(RESEARCH)], ["find_sources"])
        self.assertEqual(self.gate.visible(Assignment("Scientist", "compute")), [])
        rejected = self.gate.invoke(RESEARCH, propose("a", "screen_chains", {}))
        self.assertEqual(rejected["reason"], "unbound")

    def test_provenance_and_defensive_copy(self):
        result = self.gate.invoke(PLANNER, self.request)
        result["payload"]["target"] = "modified"
        refs = {"plan": result["ref"]}
        value = self.gate.invoke(RESEARCH, propose("call2", "find_sources", refs, source="both"))
        self.assertEqual(value["payload"], {"target": "maximize", "source": "both"})
        events = self.gate.trace()
        self.assertEqual(events[3]["ref"], events[5]["refs"]["plan"])
        self.assertEqual([e["sequence"] for e in events], list(range(1, 8)))
        events.clear()
        self.assertEqual(len(self.gate.trace()), 7)

    def test_double_dispatch_and_id_collision(self):
        first = self.gate.invoke(PLANNER, self.request)
        self.assertEqual(self.gate.invoke(PLANNER, self.request), first)
        self.assertEqual(self.gate.invoke(RESEARCH, self.request)["reason"], "call_id_conflict")
        self.assertEqual(self.calls, ["plan"])

    def test_rejects_injected_scope_and_wrong_node(self):
        bad = dict(self.request, role="Scientist")
        self.assertEqual(self.gate.invoke(PLANNER, bad)["reason"], "invalid_envelope")
        wrong = self.gate.invoke(Assignment("Scientist", "report"),
                                 dict(self.request, call_id="wrong"))
        self.assertEqual(wrong["reason"], "not_assigned")
        self.assertFalse(self.calls)

    def test_foreign_evidence_and_type_confusion(self):
        other = ReplayGateway(Scope("demo", 2, "batch-A"), self.handlers)
        self.assertEqual(other.invoke(PLANNER, self.request)["reason"], "unverified_ref")
        fake = propose("fake", "find_sources", {"plan": self.goal}, source="both")
        self.assertEqual(self.gate.invoke(RESEARCH, fake)["reason"], "unverified_ref")
        with self.assertRaises(ValueError):
            self.gate.attest("plan", {"result": "invented"})

    def test_numeric_and_enum_constraints(self):
        gate = ReplayGateway(self.scope, {"select_batch": lambda a, i: {"ok": True}})
        for idx, size in enumerate((True, 0, 17, "2", 1.5)):
            request = propose(str(idx), "select_batch", {}, batch_size=size)
            result = gate.invoke(Assignment("Designer", "design"), request)
            self.assertEqual(result["reason"], "invalid_arguments")
        bad = propose("bad", "find_sources", {}, source="external_url")
        self.assertEqual(self.gate.invoke(RESEARCH, bad)["reason"], "invalid_arguments")

    def test_bound_and_failed_outcomes(self):
        def crash(args, evidence):
            self.calls.append("failed")
            raise RuntimeError("sensitive detail")

        gate = ReplayGateway(self.scope, {"draft_plan": crash}, limit=1)
        gate.attest("goal", {"target": "maximize"})
        self.assertEqual(gate.invoke(PLANNER, self.request)["status"], "failed")
        self.assertEqual(gate.invoke(PLANNER, self.request)["status"], "failed")
        self.assertEqual(self.calls, ["failed"])
        blocked = gate.invoke(PLANNER, dict(self.request, call_id="next"))
        self.assertEqual(blocked["reason"], "proposal_limit")
        self.assertNotIn("sensitive detail", json.dumps(gate.trace()))


if __name__ == "__main__":
    unittest.main()
