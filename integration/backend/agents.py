"""Native LangChain tools, scoped by RhinoAI's plan and runtime identity."""
import asyncio
import json
from typing import Annotated

from deepagents import FilesystemPermission
from langchain.tools import ToolRuntime
from langchain_core.messages import ToolMessage
from langchain_core.tools import InjectedToolArg, tool
from langgraph.types import Command

from carbonkylin.audit import audited_summary
from carbonkylin.ledger import data_hash
from carbonkylin.mission import Mission
from carbonkylin.workflow import create_run
from rhino.middleware.agent_telemetry import AgentTelemetryMiddleware
from rhino.middleware.node_error_handler import NodeErrorHandlerMiddleware
from rhino.middleware.node_tool_protocol import NodeToolProtocolMiddleware
from rhino.middleware.state_injector import StateInjectorMiddleware
from rhino.middleware.subagent_recorder import SubagentRecorderMiddleware
from rhino.middleware.tool_filter import ToolFilterMiddleware
from .access import for_runtime
from .binding import NODES


def _request(runtime, index):
    node, agent, _, _ = NODES[index]
    state = runtime.state
    request = state.get("ck_request") or {}
    if (state.get("current_plan_node") != node or state.get("current_plan_agent") != agent
            or not request.get("plan_id") or not request.get("requested")):
        raise PermissionError("missing authorized CK2 plan")
    return request


def _result(runtime, field, payload):
    return Command(update={field: payload, "messages": [ToolMessage(
        content=json.dumps(payload, ensure_ascii=False, allow_nan=False),
        artifact=payload, tool_call_id=runtime.tool_call_id, status="success")]})


@tool
async def ck_screen_monomers(runtime: Annotated[ToolRuntime, InjectedToolArg]) -> Command:
    """Run one bounded local CK2 simulation or inspect a thread-bound existing run."""
    request = _request(runtime, 0)
    workspace = await for_runtime(runtime)
    run_id = request["requested"]
    if run_id == "NEW":
        # Stable host plan key prevents the same delegation consuming two demo runs.
        snapshot = await asyncio.to_thread(create_run, workspace,
            Mission.parse({"goal": request["goal"]} if request["goal"] else {}),
            request["plan_id"])
        run_id = snapshot["run_id"]
    verified = await asyncio.to_thread(audited_summary, workspace, run_id)
    return _result(runtime, "ck_screen", {**verified, "plan_id": request["plan_id"]})


@tool
async def ck_analyze_screen(runtime: Annotated[ToolRuntime, InjectedToolArg]) -> Command:
    """Audit the exact same simulation again before feedback to Scientist."""
    request = _request(runtime, 1)
    workspace = await for_runtime(runtime)
    result = runtime.state.get("ck_screen") or {}
    if result.get("plan_id") != request["plan_id"] or not result.get("run_id"):
        raise ValueError("missing result for current plan")
    verified = await asyncio.to_thread(audited_summary, workspace, result["run_id"])
    if {**verified, "plan_id": request["plan_id"]} != result:
        raise ValueError("review differs from original calculation")
    return _result(runtime, "ck_analysis", {
        "plan_id": request["plan_id"], "run_id": result["run_id"],
        "evidence_sha256": data_hash(result), "verified": True,
        "accepted": verified["accepted"], "stop_code": verified["stop_code"],
        "stop_reason": verified["stop_reason"], "terminal_submitted": False,
        "boundary_count": verified["boundary_count"], "simulation": True,
        "rounds": verified["rounds"], "next_predictions": verified["terminal_predictions"],
        "interpretation": "窗口结果不可外推为断裂，终末建议仅供预测。"
    })


def build_monomer():
    name = "monomer"
    return {
        "name": name, "description": "Bounded CarbonKylin2.0 monomer screening and evidence review.",
        "system_prompt": (
            "Only for ck_screen. Call ck_screen_monomers once with no arguments. "
            "Report rejected results, the window limit, and simulation status. "
            "Never turn a predicted value into an observation or claim rupture."
        ),
        "tools": [ck_screen_monomers],
        "permissions": [FilesystemPermission(operations=["read", "write"], paths=["/**"], mode="deny")],
        "middleware": [
            NodeErrorHandlerMiddleware(), ToolFilterMiddleware.strict(),
            NodeToolProtocolMiddleware(), AgentTelemetryMiddleware(name),
            StateInjectorMiddleware(name, ["ck_request"]), SubagentRecorderMiddleware(name),
        ],
    }
