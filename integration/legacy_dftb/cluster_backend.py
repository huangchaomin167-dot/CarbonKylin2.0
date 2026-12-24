"""Bounded bridge for one reviewed cluster job, with no implicit authorization."""
from __future__ import annotations

import hashlib
import json
import math

from carbonkylin.hpc.observations import ClusterObservations
from carbonkylin.hpc.slurm import UncertainSubmission


def _hash(data):
    body = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(body.encode()).hexdigest()


class ReviewedClusterBackend:
    """One candidate per run. The host creates and stages reviewed clients first."""

    mode = "reviewed_cluster_single"

    def __init__(self, clients: dict[str, ClusterObservations], *, cpus: int,
                 minutes: int, max_jobs: int, enabled: bool = False):
        if (type(max_jobs) is not int or max_jobs != 1 or type(cpus) is not int
                or cpus < 1 or type(minutes) is not int or minutes < 1 or not clients):
            raise ValueError("one explicit job and positive resources required")
        self.clients = dict(clients)
        self.resources = (cpus, minutes)
        self.enabled = enabled is True
        self.requests = {}
        for cid, client in self.clients.items():
            req = client.reviewed.request()
            if (req["id"] != cid or req["simulation"] is not False
                    or not callable(client.verify_raw)):
                raise ValueError("requires reviewed production inputs and a raw verifier")
            self.requests[cid] = _hash(req)
        self.identity_key = "ck-reviewed:" + _hash([self.requests, self.resources, max_jobs])
        self.claim = None
        self.last = None

    def evaluate(self, candidates, batch_id):
        from dftb_bo.domain import Evaluation, Observation

        if len(candidates) != 1 or not batch_id:
            raise ValueError("exactly one planned candidate required")
        candidate = candidates[0]
        cid = candidate.candidate_id
        if cid not in self.clients:
            raise ValueError("no approved input for the recommended structure")
        client = self.clients[cid]
        req = client.reviewed.request()
        if (req["smiles"] != candidate.smiles or self.requests[cid] != _hash(req)
                or not callable(client.verify_raw)):
            raise ValueError("approved binding changed")
        if self.claim not in (None, (batch_id, cid)):
            raise ValueError("single-job budget already reserved")
        if self.claim is None and client.key is None:
            if not self.enabled:
                raise PermissionError("host has not authorized this submission")
            self.claim = (batch_id, cid)
            client.submit(*self.resources)
            return []  # The controller preserves the exact batch for a later invocation.
        self.claim = (batch_id, cid)
        if not client.job_id:
            raise UncertainSubmission("reconcile prior intent before polling")
        result = client.advance()
        self.last = result
        status = result["status"]
        if status in ("running", "queued"):
            return []
        if status in ("failed", "needs_review"):
            return [Evaluation(cid, "failed", error=status, job_id=client.job_id)]
        if status != "accepted":
            raise UncertainSubmission("unknown outcome, no new submission")
        row = result["observation"]
        if (result["simulation"] is not False or result["bo_eligible"] is not True
                or row["simulation"] is not False or row["bo_eligible"] is not True
                or row["id"] != cid or row["smiles"] != candidate.smiles
                or row["key"] != client.key or row["job_id"] != client.job_id
                or row["request_sha256"] != self.requests[cid]
                or row["protocol"] != req["protocol"] or row["policy"] != req["policy"]
                or row["rupture_confirmed"] is not False
                or type(row["right_censored"]) is not bool
                or (row["right_censored"] and req["policy"] != "observed_window_max")):
            raise ValueError("unapproved observation")
        force, strain = row["peak_force_nN"], row["strain"]
        if not all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in (force, strain)):
            raise ValueError("invalid performance label")
        source = "ck_window_right_censored" if row["right_censored"] else "ck_window"
        return [Evaluation(cid, "succeeded", Observation(cid, force, strain, source),
                           job_id=client.job_id)]


def one_action(controller):
    """One host invocation performs at most one tool call. Never loops or retries."""
    from dftb_bo.agent import ToolBridge
    from dftb_bo.rf_bo import RFMonteCarloHVITool

    if (not isinstance(controller.dftb, ReviewedClusterBackend)
            or not isinstance(controller.bo, RFMonteCarloHVITool)
            or controller.config.strategy != "rf_mc_hvi"
            or controller.config.max_evaluations != 1 or not controller.initial_observations
            or not controller.terminal_recommendation):
        raise ValueError("requires seeded, bounded RF controller with terminal forecast")
    state = controller.snapshot()
    if state["status"] == "stopped":
        return {"status": "stopped", "terminal_recommendations": state["terminal_recommendations"]
                if "terminal_recommendations" in state else []}
    bridge = ToolBridge(controller, max_tool_calls=1)
    pending = state["pending"]
    if pending:
        return bridge.dftb(pending["round"], pending["batch_id"])
    return bridge.bo(state["next_round"], batch_size=1)
