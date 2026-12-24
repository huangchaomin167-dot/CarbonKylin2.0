"""Deterministic LangChain model for an offline tool-wiring demonstration.

This is deliberately not an LLM or a BO policy. It follows only the next
tool and arguments supplied by the durable controller. Never use it to claim
that an actual language model has been validated.
"""

import json

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult


class ScriptedReplayModel(BaseChatModel):
    @property
    def _llm_type(self):
        return "scripted_controller_follower_not_llm"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        latest = messages[-1]
        state = (json.loads(latest.content) if isinstance(latest, ToolMessage) else
                 json.loads(latest.content.split("Controller state:\n", 1)[1]))
        if state.get("status") == "stopped" or state.get("waiting_for_remote") or state.get("requires_attention"):
            message = AIMessage(content="Returning the controller's recorded state.")
        else:
            message = AIMessage(content="", tool_calls=[{
                "id": f"call_{len(messages)}",
                "name": state["next_tool"],
                "args": state["next_arguments"],
            }])
        return ChatResult(generations=[ChatGeneration(message=message)])
