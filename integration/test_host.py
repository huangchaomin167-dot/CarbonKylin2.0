"""Run with the target backend on PYTHONPATH. No app, DB, model or cluster."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock
from uuid import uuid4

from langchain_core.messages import HumanMessage
from fastapi import FastAPI
from rhino.carbonkylin import agents, routes, binding
from rhino.carbonkylin.access import authorized_workspace
from rhino.orchestration.plan_ledger import (
    apply_task_result, can_dispatch, compile_plan, mark_running, plan_allows_run_success)
from rhino.orchestration.node_protocols import resolve_protocol
from rhino.orchestration.evaluator import evaluate_node
from rhino.tools.plan import commit_plan
from rhino.runtime.execution.event_mapper import project_values
from carbonkylin.ledger import data_hash


RID = "ck-0123456789abcdef"


def plan():
    return compile_plan(binding.WORKFLOW, binding.PROFILE)


def state_for(p):
    request = {"plan_id": p["plan_id"], "requested": RID, "goal": ""}
    summary = {"verified": True, "simulation": True, "source_sha256": "a" * 64,
               "plan_id": p["plan_id"], "run_id": RID, "status": "needs_review",
               "terminal_submitted": False, "rupture_confirmed": False,
               "accepted": 0, "rejected": 1, "stop_code": "review",
               "observations": [{"bo_eligible": False, "status": "rejected"}]}
    analysis = {"verified": True, "plan_id": p["plan_id"], "run_id": RID,
                "evidence_sha256": data_hash(summary), "terminal_submitted": False,
                "accepted": 0, "stop_code": "review"}
    return {"workflow_plan": p, "ck_request": request, "ck_screen": summary,
            "ck_analysis": analysis}


class HostContracts(unittest.TestCase):
    def test_unrelated_workflows_still_compile(self):
        for workflow, profile, cursor in [
                ("molecular-dft", "qa", "dft"), ("knowledge-qa", "qa", "retrieve"),
                ("formulation-optimization", "auto_full", "probe_lab")]:
            self.assertEqual(compile_plan(workflow, profile)["cursor"], cursor)
        with self.assertRaises(ValueError):
            compile_plan("monomer-screening", "qa")

    def test_explicit_user_intent(self):
        marker = HumanMessage(content="[CK2:NEW]\nlocal sample")
        runtime = SimpleNamespace(state={"messages": [marker]}, tool_call_id="plan-request")
        command = commit_plan.func(binding.WORKFLOW, binding.PROFILE, runtime=runtime)
        self.assertEqual(command.update["workflow_plan"]["cursor"], "ck_screen")
        self.assertEqual(command.update["ck_request"]["requested"], "NEW")
        runtime.state["messages"].append(HumanMessage(content="ordinary QA"))
        self.assertNotIn("workflow_plan",
                         commit_plan.func(binding.WORKFLOW, binding.PROFILE, runtime=runtime).update)
        runtime.state = {"space_id": "busy", "messages": [marker]}
        self.assertNotIn("workflow_plan",
                         commit_plan.func(binding.WORKFLOW, binding.PROFILE, runtime=runtime).update)

    def test_permissions_and_tool_schema(self):
        self.assertEqual(agents.build_monomer()["name"], "monomer")
        for node, agent, tool in [("ck_screen", "monomer", agents.ck_screen_monomers),
                                 ("ck_analysis", "analyst", agents.ck_analyze_screen)]:
            protocol = resolve_protocol(node)
            self.assertEqual(protocol.agent, agent)
            self.assertEqual(protocol.allow, {tool.name})
            self.assertEqual(tool.tool_call_schema.model_json_schema()["properties"], {})
        self.assertFalse(can_dispatch(plan(), "ck_analysis", "analyst")[0])
        self.assertFalse(can_dispatch(plan(), "ck_screen", "researcher")[0])

    def test_ledger_accepts_a_verified_rejection_only_after_analysis(self):
        p = plan()
        state = state_for(p)
        for i, node in enumerate(("ck_screen", "ck_analysis")):
            self.assertEqual(p["cursor"], node)
            self.assertFalse(plan_allows_run_success(p))
            p = mark_running(p, node, f"call-{i}")
            state["workflow_plan"] = p
            p = apply_task_result(p, node, task_call_id=f"call-{i}", succeeded=True,
                                  cancelled=False, state=state)
        self.assertTrue(plan_allows_run_success(p))
        self.assertEqual(p["status"], "completed")
        self.assertEqual(project_values(state)["ck_analysis"]["run_id"], RID)

    def test_stale_rejected_even_if_prose_claims_success(self):
        p = plan()
        state = state_for(p)
        state["ck_screen"]["plan_id"] = "different"
        state["messages"] = ["999 nN, done"]
        self.assertEqual(evaluate_node(p["nodes"][0], state).verdict, "rejected")
        state = state_for(p)
        state["ck_analysis"]["accepted"] = 1
        self.assertEqual(evaluate_node(p["nodes"][1], state).verdict, "rejected")

    def test_openapi_contract(self):
        container = FastAPI()
        container.include_router(routes.router)
        paths = container.openapi()["paths"]
        prefix = "/api/carbonkylin/threads/{thread_id}/runs"
        self.assertEqual(set(paths[prefix]), {"get", "post"})
        self.assertIn(prefix + "/{run_id}/audit", paths)
        self.assertIn("authorization", str(paths[prefix]).lower())


class AccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_foreign_thread_fails_before_data_access(self):
        tid = uuid4()
        with patch("rhino.carbonkylin.access.ThreadStore.get", new_callable=AsyncMock) as check:
            check.side_effect = PermissionError()
            with self.assertRaises(PermissionError):
                await authorized_workspace("demo", tid)
            check.assert_awaited_once_with(owner_id="demo", thread_id=tid)

    async def test_review_has_no_submission_path(self):
        state = state_for(plan())
        state.update(current_plan_agent="monomer", current_plan_node="ck_screen")
        runtime = SimpleNamespace(state=state, tool_call_id="demo-review")
        with patch.object(agents, "for_runtime", new_callable=AsyncMock), \
                patch.object(agents, "audited_summary", return_value=state["ck_screen"]), \
                patch.object(agents, "create_run") as create:
            update = await agents.ck_screen_monomers.coroutine(runtime=runtime)
            create.assert_not_called()
            self.assertEqual(update.update["ck_screen"]["run_id"], RID)

    async def test_agent_cannot_select_other_node(self):
        runtime = SimpleNamespace(state=state_for(plan()))
        with self.assertRaises(PermissionError):
            await agents.ck_screen_monomers.coroutine(runtime=runtime)
