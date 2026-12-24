"""Host-mediated bridge from an approved cluster bundle to a Designer row.

No driver is provided. The driver contract names the contents of /input and
/output. A non-simulated observation additionally requires an independent,
site-specific verifier of the raw solver log. The default is fail closed.
"""
import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from ..quality import InvalidEvidence, number, require, summarize_curve
from .protocol import CLUSTER, VERSION, ToolSession
from .registry import trusted_file
from .slurm import SlurmGateway, UncertainSubmission


DRIVER_OUTPUTS = ("result.json", "steps.jsonl", "final.gen", "solver.log")
INPUTS = ("POSCAR", "dftb_in.hsd", "atom_map.json")


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _nonduplicate(items):
    obj = dict(items)
    require(len(obj) == len(items), "duplicate JSON field")
    return obj


def _parse(data):
    return json.loads(data, object_pairs_hook=_nonduplicate)


@dataclass(frozen=True)
class ReviewedInputs:
    """A host-approved binding. Never construct this from model tool arguments."""
    candidate_id: str
    smiles: str
    software: str
    image_sha256: str
    review_id: str
    poscar_sha256: str
    hsd_sha256: str
    mapping_sha256: str
    anchors_gen: tuple
    simulation: bool
    steps: int = 90
    increment: float = 0.01
    axis: str = "x"
    policy: str = "review_boundary"

    def request(self):
        require(all(isinstance(x, str) and x.strip() for x in (
            self.candidate_id, self.smiles, self.software, self.review_id)), "missing review fields")
        require(type(self.simulation) is bool, "missing data provenance")
        require(type(self.steps) is int and 1 <= self.steps <= 10000 and number(self.increment)
                and 0 < self.increment <= 1 and self.axis in ("x", "y", "z"), "invalid protocol")
        require(self.policy in ("review_boundary", "observed_window_max"), "invalid window policy")
        require(len(self.anchors_gen) == 2 and all(type(i) is int and i > 0 for i in self.anchors_gen)
                and len(set(self.anchors_gen)) == 2, "two one-based GEN indices required")
        digests = dict(zip(INPUTS, (self.poscar_sha256, self.hsd_sha256, self.mapping_sha256)))
        require(all(re.fullmatch(r"[a-f0-9]{64}", x) for x in [self.image_sha256, *digests.values()]),
                "invalid approved digest")
        return {"schema": "ck.driver-input/1", "id": self.candidate_id, "smiles": self.smiles,
                "software": self.software, "image_sha256": self.image_sha256,
                "review_id": self.review_id, "simulation": self.simulation,
                "inputs": digests, "anchors_gen": list(self.anchors_gen), "policy": self.policy,
                "protocol": {"steps": self.steps, "increment": self.increment, "axis": self.axis}}

    def stage(self, gateway: SlurmGateway, reviewed_directory: Path):
        """Copy reviewed bytes only. Do not carry over scripts or prior results."""
        request = self.request()
        require(request["simulation"] is gateway.simulation, "wrong scheduler domain")
        software, _ = gateway.registry.resolve(self.software)
        require(software.sha256 == self.image_sha256 and set(software.outputs) == set(DRIVER_OUTPUTS),
                "registered driver differs from approved version or output contract")
        files = {name: trusted_file(Path(reviewed_directory), name).read_bytes() for name in INPUTS}
        require(all(body.strip() and _sha(body) == request["inputs"][name]
                    for name, body in files.items()), "input hash or content mismatch")
        mapping = _parse(files["atom_map.json"])
        require(isinstance(mapping, list) and len(mapping) >= 2, "missing atom mapping")
        for field in ("gen_index", "poscar_index"):
            indices = [a[field] for a in mapping]
            require(all(type(i) is int for i in indices) and
                    sorted(indices) == list(range(1, len(mapping) + 1)), "atom permutation mismatch")
        require(max(self.anchors_gen) <= len(mapping), "anchor outside atom mapping")
        if not self.simulation:
            require(b"DEMO" not in files["POSCAR"] and b"DEMO" not in files["dftb_in.hsd"],
                    "demo inputs cannot be used on the production path")
        files["request.json"] = _encode(request)
        bundle = "mol-" + _sha(files["request.json"])[:32]
        directory = gateway.root / "reviewed" / bundle
        require(directory.resolve() == directory, "redirected staging directory")
        directory.mkdir(parents=True, exist_ok=True)
        manifest = {}
        for name, data in files.items():
            path = directory / name
            if not path.exists():
                with path.open("xb") as stream:
                    stream.write(data)
            manifest[name] = _sha(data)
        gateway.approve_bundle(bundle, directory, manifest)
        return bundle


def _verify_driver(request: dict, outputs: dict):
    """Validate the driver summary against its independent per-step export."""
    result = _parse(outputs["result.json"])
    require(result["schema"] == "ck.driver-result/1", "unsupported driver schema")
    require(result["request_sha256"] == _sha(_encode(request)), "driver consumed another request")
    require(result["simulation"] is request["simulation"], "mixed evidence domains")
    require(result["units"] == {"force": "nN", "strain": "fraction", "length": "angstrom"},
            "driver units mismatch")
    require(result["review_required"] is False, "driver requested review")
    require(type(result["exit_code"]) is int and result["exit_code"] == 0, "driver failed")
    require(result["solver_log_sha256"] == _sha(outputs["solver.log"]), "solver log mismatch")
    initial = result["initial"]
    require(initial["scc"] is True and initial["geometry"] is True, "initial relaxation failed")
    span = initial["reference_angstrom"]
    require(number(span) and span > 0, "invalid reference length")
    labels = summarize_curve(result["points"], request["protocol"])
    rows = [_parse(line) for line in outputs["steps.jsonl"].splitlines()]
    require(len(rows) == len(result["points"]), "missing solver frame")
    for row, point in zip(rows, result["points"]):
        require(_encode(row["point"]) == _encode(point), "curve differs from frame record")
        require(type(row["exit_code"]) is int and row["exit_code"] == 0, "failed solver frame")
        target = span * (1 + point["strain"])
        require(number(row["span_angstrom"]) and math.isclose(
            row["span_angstrom"], target, abs_tol=1e-5, rel_tol=0), "incorrect extension")
        require(re.fullmatch(r"[a-f0-9]{64}", row["geometry_sha256"]), "missing geometry digest")
    require(rows[-1]["geometry_sha256"] == _sha(outputs["final.gen"]), "wrong final geometry")
    return labels


class ClusterObservations:
    """One approved molecule per instance. Polling never creates a second job."""

    def __init__(self, gateway: SlurmGateway, reviewed: ReviewedInputs,
                 *, verify_raw: Optional[Callable[[dict, dict, dict], bool]] = None):
        self.reviewed, self.verify_raw = reviewed, verify_raw
        self.request = reviewed.request()
        self.root = gateway.root
        self.bundle = "mol-" + _sha(_encode(self.request))[:32]
        self.session = ToolSession(self.root, allowed=CLUSTER, gateway=gateway)
        self.trace = []
        self.key = self.job_id = self.plan = None
        self._rpc("initialize", {"protocolVersion": VERSION, "capabilities": {},
                                 "clientInfo": {"name": "monomer-cluster", "version": "2.0"}})
        self.session.dispatch({"jsonrpc": "2.0", "method": "notifications/initialized"})
        advertised = self._rpc("tools/list", {})["tools"]
        require(CLUSTER <= {t["name"] for t in advertised}, "incomplete cluster capabilities")

    def _rpc(self, method, params):
        seq = len(self.trace) + 1
        self.trace.append({"seq": seq, "method": method, "tool": params.get("name")})
        reply = self.session.dispatch({"id": seq, "method": method, "jsonrpc": "2.0", "params": params})
        if reply.get("id") != seq or "error" in reply:
            raise RuntimeError("cluster MCP error")
        result = reply["result"]
        if result.get("isError"):
            raise RuntimeError(result["content"][0]["text"])
        return result

    def _call(self, name, **args):
        return self._rpc("tools/call", {"name": name, "arguments": args})["structuredContent"]

    def submit(self, cpus: int, minutes: int):
        if self.key is not None:
            raise UncertainSubmission("existing intent, inspect or reconcile it instead")
        args = {"software": self.reviewed.software, "bundle": self.bundle,
                "cpus": cpus, "minutes": minutes}
        plan = self._call("slurm.plan", **args)
        binding = plan["request"]
        expected = {**self.request["inputs"], "request.json": _sha(_encode(self.request))}
        require(binding["files"] == expected and binding["simulation"] is self.reviewed.simulation
                and binding["software"]["sha256"] == self.reviewed.image_sha256
                and binding["software"]["key"] == self.reviewed.software
                and set(binding["software"]["outputs"]) == set(DRIVER_OUTPUTS)
                and binding["bundle"] == self.bundle and binding["cpus"] == cpus
                and binding["minutes"] == minutes and plan["key"] == _sha(_encode(binding)),
                "plan differs from approved inputs")
        self.plan, self.key = binding, plan["key"]
        try:
            reply = self._call("slurm.submit", **args)
            self._bind(reply)
        except (ValueError, RuntimeError, KeyError) as exc:
            raise UncertainSubmission(f"verify scheduler intent {self.key} before proceeding") from exc
        return reply

    def _bind(self, reply):
        require(reply["key"] == self.key and re.fullmatch(r"[1-9][0-9]*", reply["job_id"]),
                "invalid scheduler binding")
        self.job_id = reply["job_id"]

    def reconcile(self):
        if not self.key:
            raise ValueError("no prior intent")
        reply = self._call("slurm.reconcile", key=self.key)
        self._bind(reply)
        return reply

    def _inspect(self, receipt):
        require(_encode(self.reviewed.request()) == _encode(self.request)
                and _sha(_encode(self.plan)) == self.key, "approved binding changed")
        require(receipt["job_id"] == self.job_id and receipt["key"] == self.key
                and receipt["bundle"] == self.bundle and receipt["software"] == self.plan["software"]
                and receipt["simulation"] is self.reviewed.simulation, "wrong receipt binding")
        require(receipt["status"] == "completed" and receipt["scheduler_state"] == "COMPLETED"
                and receipt["exit_code"] == receipt["signal"] == 0
                and receipt["ready_for_validation"] is True and not receipt["missing"],
                "scheduler failure or missing output")
        for name, digest in self.plan["files"].items():
            body = trusted_file(self.root, f"{self.key}/input/{name}").read_bytes()
            require(_sha(body) == digest, "staged input changed")
        outputs = {}
        for name in DRIVER_OUTPUTS:
            relative = f"{self.key}/output/{name}"
            data = trusted_file(self.root, relative).read_bytes()
            require(data.strip() and _sha(data) == receipt["artifacts"][relative], "output mismatch")
            outputs[name] = data
        labels = _verify_driver(self.request, outputs)
        if not self.reviewed.simulation:
            if self.verify_raw is None:
                raise InvalidEvidence("site-specific raw solver verification required")
            try:
                verified = self.verify_raw(_parse(_encode(self.request)), outputs.copy(),
                                           _parse(_encode(receipt)))
            except Exception as exc:
                raise InvalidEvidence("raw solver verification unavailable") from exc
            require(verified is True, "raw solver evidence rejected")
        return labels

    def advance(self):
        if not self.job_id:
            raise UncertainSubmission("a confirmed job is required")
        base = {"key": self.key, "job_id": self.job_id, "simulation": self.reviewed.simulation,
                "bo_eligible": False, "observation": None, "demo_observation": None}
        state = self._call("slurm.status", key=self.key)
        require(state["job_id"] == self.job_id and state["key"] == self.key, "unexpected allocation")
        if state["status"] not in ("completed", "failed"):
            return {**base, "status": state["status"]}
        try:
            receipt = self._call("slurm.collect", key=self.key)
            base["receipt"] = receipt
            if state["status"] == "failed":
                return {**base, "status": "failed", "reason": "scheduler failure"}
            labels = self._inspect(receipt)
        except (ValueError, TypeError, OverflowError, KeyError, OSError, RuntimeError, AttributeError) as exc:
            return {**base, "status": "needs_review",
                    "reason": str(exc) if isinstance(exc, InvalidEvidence) else "unverified evidence"}
        if labels["right_censored"] and self.reviewed.policy == "review_boundary":
            return {**base, "status": "needs_review", "right_censored": True,
                    "rupture_confirmed": False, "reason": "maximum includes final step"}
        row = {"id": self.reviewed.candidate_id, "smiles": self.reviewed.smiles,
               "simulation": self.reviewed.simulation, "job_id": self.job_id,
               "bo_eligible": not self.reviewed.simulation,
               "key": self.key, "request_sha256": _sha(_encode(self.request)),
               "protocol": dict(self.request["protocol"]), "policy": self.reviewed.policy, **labels}
        if self.reviewed.simulation:
            return {**base, "status": "demo_accepted", "demo_observation": row}
        return {**base, "status": "accepted", "bo_eligible": True, "observation": row}
