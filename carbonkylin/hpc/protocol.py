"""Minimal JSON-RPC MCP tools profile with a host-owned capability set."""
import json
import math
from pathlib import Path

from ..compute import FAULTS, LocalCompute


VERSION = "2025-06-18"
TEXT = {"type": "string", "minLength": 1}
NUMBER = {"type": "number"}
INTEGER = {"type": "integer"}


def _object(**fields):
    return {"type": "object", "properties": fields, "required": list(fields),
            "additionalProperties": False}


def _validate(value, schema):
    expected = schema["type"]
    if expected == "object":
        if type(value) is not dict or set(value) != set(schema["properties"]):
            raise ValueError("wrong tool fields")
        for name, field in schema["properties"].items():
            _validate(value[name], field)
    elif expected == "string" and (type(value) is not str or not value.strip()):
        raise ValueError("nonempty string required")
    elif expected == "integer" and type(value) is not int:
        raise ValueError("integer required")
    elif expected == "number" and (type(value) not in (float, int) or not math.isfinite(value)):
        raise ValueError("finite number required")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError("unsupported choice")


LOCAL = frozenset({"compute.submit", "compute.poll", "compute.collect"})
CLUSTER = frozenset({"software.list", "slurm.plan", "slurm.submit", "slurm.status",
                     "slurm.reconcile", "slurm.collect"})


class ToolSession:
    """One trusted workspace per process. Tool arguments never set permissions."""

    def __init__(self, root: Path, *, allowed=LOCAL, gateway=None):
        local = LocalCompute(root)
        submit = _object(candidate=_object(id=TEXT, smiles=TEXT),
                         protocol=_object(steps=INTEGER, increment=NUMBER,
                                          axis={**TEXT, "enum": ["x", "y", "z"]}),
                         fault={**TEXT, "enum": sorted(FAULTS)})
        job = _object(job_id=TEXT)
        handlers = {
            "compute.submit": ("Submit an offline chain fixture", submit,
                               lambda **kw: {"job_id": local.submit(**kw)}),
            "compute.poll": ("Advance the local queue", job,
                             lambda job_id: {"status": local.poll(job_id)}),
            "compute.collect": ("Collect unvalidated simulation evidence", job, local.collect),
        }
        if gateway is not None:
            spec = _object(software=TEXT, bundle=TEXT, cpus=INTEGER, minutes=INTEGER)
            lookup = _object(key=TEXT)
            handlers.update({
                "software.list": ("List approved versions", _object(),
                                  lambda: {"software": gateway.registry.list()}),
                "slurm.plan": ("Render a job without dispatch", spec, gateway.plan),
                "slurm.submit": ("Reserve and dispatch a registered job", spec, gateway.submit),
                "slurm.status": ("Read scheduler accounting", lookup, gateway.status),
                "slurm.reconcile": ("Resolve a lost submission response", lookup, gateway.reconcile),
                "slurm.collect": ("Collect allowed file hashes and exit state", lookup, gateway.collect),
            })
        self.handlers = {k: v for k, v in handlers.items() if k in allowed}
        self.stage = "new"

    def dispatch(self, message):
        """Return one JSON-RPC response or None for a notification."""
        def error(code, text):
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": text}}

        request_id = None
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return error(-32600, "invalid request")
        method = message.get("method")
        if not isinstance(method, str):
            return error(-32600, "missing method")
        if "id" not in message:
            if method == "notifications/initialized" and self.stage == "negotiated":
                self.stage = "ready"
            return None
        if type(message["id"]) not in (str, int):
            return error(-32600, "invalid id")
        request_id = message["id"]
        params = message.get("params", {})
        if not isinstance(params, dict):
            return error(-32602, "params must be an object")
        if method == "ping":
            result = {}
        elif method == "initialize":
            if self.stage != "new" or not isinstance(params.get("protocolVersion"), str):
                return error(-32602, "invalid initialization")
            self.stage = "negotiated"
            result = {"protocolVersion": VERSION, "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": "carbonkylin-compute", "version": "2.0.0"}}
        elif self.stage != "ready":
            return error(-32002, "handshake incomplete")
        elif method == "tools/list":
            result = {"tools": [{"name": name, "description": desc, "inputSchema": schema}
                                for name, (desc, schema, _) in self.handlers.items()]}
        elif method == "tools/call":
            name, args = params.get("name"), params.get("arguments", {})
            if not isinstance(name, str) or name not in self.handlers:
                return error(-32602, "tool unavailable")
            _, schema, handler = self.handlers[name]
            try:
                _validate(args, schema)
                data = handler(**args)
                result = {"isError": False, "structuredContent": data,
                          "content": [{"type": "text", "text": json.dumps(data, allow_nan=False)}]}
            except (ValueError, RuntimeError, PermissionError, FileNotFoundError) as exc:
                text = "job or artifact unavailable" if isinstance(exc, OSError) else str(exc)
                result = {"isError": True, "content": [{"type": "text", "text": text}]}
            except Exception:
                return error(-32603, "compute adapter failed")
        else:
            return error(-32601, "method not supported")
        return {"jsonrpc": "2.0", "id": request_id, "result": result}


def serve_stdio(session: ToolSession, source, sink):
    """Newline-delimited UTF-8 JSON. Never send logs to the protocol stream."""
    for line in source:
        try:
            response = session.dispatch(json.loads(line))
        except (ValueError, RecursionError):
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700,
                                                                 "message": "invalid JSON"}}
        if response is not None:
            sink.write(json.dumps(response, ensure_ascii=False, allow_nan=False) + "\n")
            sink.flush()


class MCPCompute:
    """Local client. Cross a JSON boundary even when the transport is in-process."""

    def __init__(self, root: Path):
        self.session = ToolSession(root)
        self.sequence = 0
        self.trace = []
        hello = self._request("initialize", {"protocolVersion": VERSION, "capabilities": {},
                                             "clientInfo": {"name": "monomer", "version": "2.0"}})
        if hello["protocolVersion"] != VERSION:
            raise RuntimeError("incompatible MCP tools protocol")
        self.session.dispatch({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.tools = self._request("tools/list", {})["tools"]
        if {tool["name"] for tool in self.tools} != LOCAL:
            raise RuntimeError("unexpected local capabilities")

    def _request(self, method, params):
        self.sequence += 1
        message = {"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params}
        response = self.session.dispatch(json.loads(json.dumps(message, allow_nan=False)))
        if response["id"] != self.sequence or "error" in response:
            raise RuntimeError("MCP request rejected")
        result = json.loads(json.dumps(response["result"], allow_nan=False))
        self.trace.append({"id": self.sequence, "method": method, "tool": params.get("name"),
                           "error": result.get("isError", False)})
        if result.get("isError"):
            raise RuntimeError(result["content"][0]["text"])
        return result

    def _call(self, name, **args):
        return self._request("tools/call", {"name": name, "arguments": args})["structuredContent"]

    def submit(self, candidate: dict, protocol: dict, fault: str = "none") -> str:
        identity = {"id": candidate["id"], "smiles": candidate["smiles"]}
        return self._call("compute.submit", candidate=identity, protocol=protocol, fault=fault)["job_id"]

    def poll(self, job_id: str) -> str:
        return self._call("compute.poll", job_id=job_id)["status"]

    def collect(self, job_id: str) -> dict:
        return self._call("compute.collect", job_id=job_id)
