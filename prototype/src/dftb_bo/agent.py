"""Optional LangChain adapter; the model never owns budgets or shell access.

API reference: https://reference.langchain.com/python/langchain/agents/factory/create_agent
The caller injects a configured model. No model/provider/credential is selected
automatically and no complete candidate pool or replay oracle is sent to it.
"""

import json
import subprocess
import threading

from .runner import Controller


SYSTEM_PROMPT = """You coordinate a bounded materials calculation workflow.
Use only the bo and dftb tools. If historical observations are initialized,
begin with bo; otherwise begin with initial dftb. Then alternate bo/dftb.
Follow the provided next_tool and exact arguments; the controller is authoritative.
Never invent performance values, job completion, scientific settings, or permissions.
If waiting_for_remote or requires_attention is true, stop and explain the state.
If stopped, report the recorded reason; never claim global optimality.
Historical replay is not a fresh DFTB calculation. Do not ask for passwords.
Do not repeatedly poll a pending job in the same invocation.
"""


class ToolCallLimitExceeded(RuntimeError):
    pass


def state_summary(state: dict, controller: Controller) -> dict:
    """A narrow, observed-only view; no oracle, source paths or candidate SMILES."""
    pending = state["pending"]
    if state["status"] == "stopped":
        name, arguments = None, None
    elif pending:
        name = "dftb"
        arguments = {"expected_round": pending["round"], "batch_id": pending["batch_id"]}
    elif state["next_round"] == 0:
        name, arguments = "dftb", {"expected_round": 0}
    else:
        name, arguments = "bo", {"expected_round": state["next_round"]}
    return {
        "status": state["status"], "stop_reason": state["stop_reason"],
        "mode": state["identity"]["mode"], "round": state["next_round"],
        "completed_evaluations": len(state["evaluations"]),
        "historical_observations": len(state.get("initial_observations", [])),
        "historical_excluded": len(state.get("initial_excluded", [])),
        "last_batch": state["history"][-1] if state["history"] else None,
        "terminal_recommendations": state.get("terminal_recommendations", []),
        "pending_batch": None if not pending else {
            "batch_id": pending["batch_id"], "round": pending["round"],
            "size": len(pending["candidate_ids"]),
        },
        "batch_size_ceiling": controller.config.size_for_round(state["next_round"]),
        "next_tool": name, "next_arguments": arguments,
    }


class ToolBridge:
    """Serializes model tool calls and prevents repeated polling within a turn."""

    def __init__(self, controller: Controller, max_tool_calls: int = 16):
        if type(max_tool_calls) is not int or not 1 <= max_tool_calls <= 64:
            raise ValueError("max_tool_calls must be an integer from 1 to 64")
        self.controller, self.max_tool_calls = controller, max_tool_calls
        self._lock = threading.Lock()
        self.reset()

    def reset(self):
        self.calls = 0
        self.waiting = False
        self.attention = False
        self.trace = []

    def _call(self, name: str, arguments: dict) -> dict:
        with self._lock:
            if self.calls >= self.max_tool_calls:
                self.attention = True
                raise ToolCallLimitExceeded("Model tool-call budget exhausted")
            self.calls += 1
            if self.waiting or self.attention:
                result = {"ok": False, "error": "invocation_halted"}
            else:
                try:
                    if name == "bo":
                        self.controller.plan_bo(**arguments)
                    elif name == "dftb":
                        state = self.controller.run_dftb(**arguments)
                        self.waiting = state["pending"] is not None and state["pending"]["round"] == arguments["expected_round"]
                    else:
                        raise ValueError("Unknown tool")
                    result = {"ok": True}
                except ValueError:
                    result = {"ok": False, "error": "invalid_request_or_input"}
                except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    # Do not expose command lines, paths or payloads to the LLM.
                    self.attention = True
                    result = {"ok": False, "error": "execution_requires_attention", "error_type": type(exc).__name__}
            result.update(state_summary(self.controller.snapshot(), self.controller))
            result.update(waiting_for_remote=self.waiting, requires_attention=self.attention)
            self.trace.append({"tool": name, "arguments": arguments, "result": result})
            return result

    def bo(self, expected_round: int, batch_size: int | None = None) -> dict:
        return self._call("bo", {"expected_round": expected_round, "batch_size": batch_size})

    def dftb(self, expected_round: int, batch_id: str | None = None) -> dict:
        return self._call("dftb", {"expected_round": expected_round, "batch_id": batch_id})

    def langchain_tools(self):
        try:
            from langchain_core.tools import tool
        except ImportError as exc:
            raise RuntimeError("Install the optional agent extra: uv sync --extra agent") from exc

        @tool
        def bo(expected_round: int, batch_size: int | None = None) -> dict:
            """Recommend the next batch from observed results only; never run DFTB.

            expected_round must match next_arguments. Optional batch_size may
            reduce, never exceed, the configured per-round ceiling.
            """
            return self.bo(expected_round, batch_size)

        @tool
        def dftb(expected_round: int, batch_id: str | None = None) -> dict:
            """Submit/poll/collect the exact planned batch once, or seed round zero.

            Use the batch_id returned by bo. A pending response requires ending
            this invocation, not busy-polling. This cannot change compute budgets.
            """
            return self.dftb(expected_round, batch_id)

        return [bo, dftb]


class AgentSession:
    """A model-injected Agent with hard controller and invocation boundaries."""

    def __init__(self, controller: Controller, model, max_tool_calls: int = 16):
        if isinstance(model, str):
            raise ValueError("Inject an explicitly configured model object, not an inferred provider name")
        try:
            from langchain.agents import create_agent
        except ImportError as exc:
            raise RuntimeError("Install the optional agent extra: uv sync --extra agent") from exc
        self.controller = controller
        self.bridge = ToolBridge(controller, max_tool_calls)
        self.graph = create_agent(model=model, tools=self.bridge.langchain_tools(), system_prompt=SYSTEM_PROMPT)
        self._invoke_lock = threading.Lock()

    def invoke(self, request: str = "Continue within the configured limits.") -> dict:
        from langgraph.errors import GraphRecursionError
        from langsmith import tracing_context

        if not self._invoke_lock.acquire(blocking=False):
            raise RuntimeError("This Agent session already has an invocation in progress")
        try:
            self.bridge.reset()
            start = state_summary(self.controller.snapshot(), self.controller)
            graph_result, error = {}, None
            try:
                # Opt out of ambient tracing: telemetry is not authorized by
                # configuring a model and must not export scientific data.
                with tracing_context(enabled=False):
                    graph_result = self.graph.invoke(
                        {"messages": [{"role": "user", "content": request + "\nController state:\n" + json.dumps(start)}]},
                        {"recursion_limit": 2 * self.bridge.max_tool_calls + 4},
                    )
            except (ToolCallLimitExceeded, GraphRecursionError) as exc:
                error = type(exc).__name__
                self.bridge.attention = True
            state = self.controller.snapshot()
            status = ("stopped" if state["status"] == "stopped" else "requires_attention" if self.bridge.attention
                      else "waiting_for_remote" if self.bridge.waiting else "incomplete")
            return {"agent_status": status, "error": error, "messages": graph_result.get("messages", []),
                    "tool_trace": self.bridge.trace, "controller": state_summary(state, self.controller)}
        finally:
            self._invoke_lock.release()
