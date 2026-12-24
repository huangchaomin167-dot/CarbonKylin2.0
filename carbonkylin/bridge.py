"""Optional, local-only integration boundary for proposed model tool calls.

A host owns the plan node, assigned role and trusted evidence. A model may only
propose a named operation, its constrained parameters and references to receipts.
No model client, MCP transport, scheduler, lab driver or external URL is loaded.
"""
from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Capability:
    role: str
    node: str
    name: str
    description: str
    requires: tuple[str, ...]
    produces: str
    fields: tuple[str, ...] = ()

    def describe(self) -> dict:
        return {
            "role": self.role, "node": self.node, "name": self.name,
            "description": self.description,
            "requires": list(self.requires), "produces": self.produces,
            "parameters": {
                "type": "object", "additionalProperties": False,
                "properties": {k: deepcopy(_FIELDS[k]) for k in self.fields},
                "required": list(self.fields),
            },
            "mode": "local_replay",
            "production_enabled": False,
        }


_FIELDS = {
    "batch_size": {"type": "integer", "minimum": 1, "maximum": 16},
    "source": {"type": "string", "enum": ["literature", "graph", "both"]},
    "view": {"type": "string", "enum": ["curve", "convergence", "manifest"]},
    "focus": {"type": "string", "enum": ["force", "strain", "both"]},
}


_SPECS = (
    Capability("Scientist", "plan", "draft_plan", "根据目标和预算拟订任务图",
               ("goal",), "plan"),
    Capability("Researcher", "research", "find_sources", "按授权范围检索文献及图谱",
               ("plan",), "sources", ("source",)),
    Capability("Researcher", "research", "screen_chains", "关联候选与结构约束的依据",
               ("sources",), "candidate_pool"),
    Capability("Designer", "design", "select_batch", "基于已验收历史推荐待算结构",
               ("candidate_pool", "history"), "batch", ("batch_size",)),
    Capability("MonomerCompute", "compute", "prepare_inputs", "生成结构和输入文件清单",
               ("batch", "protocol"), "manifest"),
    Capability("MonomerCompute", "compute", "replay_job", "读取本地计算回放记录",
               ("manifest",), "job_record"),
    Capability("MonomerCompute", "compute", "inspect_job", "查看曲线、收敛或输入摘要",
               ("job_record",), "inspection", ("view",)),
    Capability("MonomerCompute", "compute", "request_review", "将计算记录交给独立校验器",
               ("job_record", "protocol"), "review"),
    Capability("Designer", "update", "append_labels", "将获准的性能观测加入历史",
               ("history", "approved_labels"), "updated_history"),
    Capability("Manufacturer", "manufacture", "replay_sample", "回放已授权的样品制备记录",
               ("lab_approval", "approved_labels"), "sample"),
    Capability("Characterizer", "measure", "read_measurement", "按样品读取测量及单位",
               ("sample",), "measurement"),
    Capability("Analyst", "analysis", "compare_results", "核对计算和实验的指标与偏差",
               ("measurement", "approved_labels"), "comparison", ("focus",)),
    Capability("Analyst", "analysis", "summarize_round", "分析本轮有效观测与性能变化",
               ("updated_history",), "round_summary"),
    Capability("Evaluator", "evaluate", "request_verdict", "读取独立验收和预算结论",
               ("review", "budget"), "verdict"),
    Capability("Scientist", "report", "compile_report", "按验收结论装配演示报告",
               ("verdict",), "report"),
)
_REGISTRY = {c.name: c for c in _SPECS}
if len(_REGISTRY) != len(_SPECS):
    raise RuntimeError("重复的工具标识")


def capability_catalog() -> list[dict]:
    """Discovery metadata only. A listing is not authorization or a live binding."""
    return [spec.describe() for spec in _SPECS]


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      allow_nan=False, separators=(",", ":")).encode("utf-8")


def _digest(value) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _token(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", value))


@dataclass(frozen=True)
class Scope:
    """One gateway belongs to one host-controlled work item in one iteration."""

    run_id: str
    iteration: int
    subject: str

    def __post_init__(self):
        if not _token(self.run_id) or not _token(self.subject):
            raise ValueError("不支持的运行或样品标识")
        if type(self.iteration) is not int or self.iteration < 0:
            raise ValueError("轮次必须为非负整数")


@dataclass(frozen=True)
class Assignment:
    """The host supplies this separately. Never deserialize it from model output."""

    role: str
    node: str


def _valid_arguments(spec: Capability, args: dict) -> bool:
    if not isinstance(args, dict) or set(args) != set(spec.fields):
        return False
    for field, value in args.items():
        rule = _FIELDS[field]
        if rule["type"] == "integer":
            if type(value) is not int or not rule["minimum"] <= value <= rule["maximum"]:
                return False
        elif value not in rule["enum"]:
            return False
    return True


# A handler takes (arguments, evidence by kind) and returns one JSON object.
# Only trusted local functions are eligible. This is not a Python sandbox.
Handler = Callable[[dict, dict], dict]


class ReplayGateway:
    """Single-threaded local proposal gate with append-only in-memory receipts.

    The application supplies trusted handlers. No tool can grant lab approval,
    declare labels scientifically valid or alter this scope via a proposal.
    """

    def __init__(self, scope: Scope, handlers: dict[str, Handler], limit: int = 32):
        if type(limit) is not int or limit < 1:
            raise ValueError("请求上限必须为正整数")
        for name, handler in handlers.items():
            if name not in _REGISTRY or not callable(handler):
                raise ValueError("不能注册未知工具或不可调用对象")
        self._scope = scope
        self._handlers = dict(handlers)
        self._limit = limit
        self._calls = {}
        self._evidence = {}
        self._events = []

    def visible(self, assignment: Assignment) -> list[dict]:
        """Only assigned and bound tools are visible, including blocked prerequisites."""
        return [
            spec.describe() for spec in _SPECS
            if assignment == Assignment(spec.role, spec.node) and spec.name in self._handlers
        ]

    def _record(self, kind: str, **values):
        entry = dict(sequence=len(self._events) + 1, event=kind,
                     scope=vars(self._scope).copy(), **values)
        self._events.append(deepcopy(entry))

    def trace(self) -> list[dict]:
        return deepcopy(self._events)

    def _store(self, kind: str, payload: dict, producer: str) -> str:
        if not isinstance(payload, dict) or not payload:
            raise ValueError("证据必须是非空 JSON 对象")
        data = json.loads(_canonical(payload))
        identifier = _digest([vars(self._scope), kind, producer, data])
        self._evidence[identifier] = (kind, data)
        return identifier

    def attest(self, kind: str, payload: dict) -> str:
        """Trusted host only. Payloads must already have passed external domain checks."""
        if kind not in {"goal", "protocol", "history", "approved_labels", "lab_approval", "budget"}:
            raise ValueError("不允许直接导入该类型")
        ref = self._store(kind, payload, "host")
        self._record("attested", evidence_kind=kind, ref=ref)
        return ref

    def _check(self, assignment: Assignment, proposal: dict):
        if set(proposal) != {"call_id", "tool", "arguments", "refs"}:
            return "invalid_envelope"
        tool = proposal["tool"]
        if not _token(tool) or tool not in _REGISTRY:
            return "unknown_tool"
        spec = _REGISTRY[tool]
        if assignment != Assignment(spec.role, spec.node):
            return "not_assigned"
        if tool not in self._handlers:
            return "unbound"
        if not _valid_arguments(spec, proposal["arguments"]):
            return "invalid_arguments"
        refs = proposal["refs"]
        if not isinstance(refs, dict) or set(refs) != set(spec.requires):
            return "missing_or_extra_refs"
        for kind, ref in refs.items():
            if not _token(ref) or ref not in self._evidence or self._evidence[ref][0] != kind:
                return "unverified_ref"
        return None

    def invoke(self, assignment: Assignment, proposal: dict) -> dict:
        """Evaluate one JSON proposal. Replays never invoke the function twice."""
        call_id = proposal.get("call_id") if isinstance(proposal, dict) else None
        if not _token(call_id):
            self._record("rejected", reason="invalid_call_id")
            return {"status": "rejected", "reason": "invalid_call_id"}
        try:
            fingerprint = _digest([vars(assignment), proposal])
        except (ValueError, TypeError, OverflowError):
            self._record("rejected", call_id=call_id, reason="invalid_json")
            return {"status": "rejected", "reason": "invalid_json", "call_id": call_id}
        if call_id in self._calls:
            original, result = self._calls[call_id]
            if original == fingerprint:
                self._record("replayed", call_id=call_id)
                return deepcopy(result)
            self._record("rejected", call_id=call_id, reason="call_id_conflict")
            return {"status": "rejected", "reason": "call_id_conflict", "call_id": call_id}
        if len(self._calls) >= self._limit:
            self._record("rejected", call_id=call_id, reason="proposal_limit")
            return {"status": "rejected", "reason": "proposal_limit", "call_id": call_id}

        failure = self._check(assignment, proposal)
        self._record("proposed", role=assignment.role, node=assignment.node,
                     call_id=call_id, proposal_sha256=fingerprint)
        if failure:
            result = {"status": "rejected", "reason": failure, "call_id": call_id}
            self._record("rejected", call_id=call_id, reason=failure)
        else:
            result = self._execute(proposal)
        self._calls[call_id] = (fingerprint, deepcopy(result))
        return result

    def _execute(self, proposal: dict) -> dict:
        name, call_id = proposal["tool"], proposal["call_id"]
        inputs = {k: deepcopy(self._evidence[ref][1]) for k, ref in proposal["refs"].items()}
        arguments = deepcopy(proposal["arguments"])
        self._record("dispatched", tool=name, call_id=call_id,
                     arguments=arguments, refs=proposal["refs"])
        kind = _REGISTRY[name].produces
        try:
            payload = self._handlers[name](arguments, inputs)
            ref = self._store(kind, payload, call_id)
        except Exception as exc:
            # The local callback may have partially performed its work. Never retry
            # here or expose exception text containing a local path or credential.
            self._record("failed", call_id=call_id, error_type=type(exc).__name__)
            return {"status": "failed", "reason": "handler_error", "call_id": call_id}
        self._record("returned", call_id=call_id, evidence_kind=kind, ref=ref)
        return {"status": "returned", "call_id": call_id, "kind": kind,
                "ref": ref, "payload": deepcopy(self._evidence[ref][1])}
