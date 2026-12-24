"""Finish BO -> authentic completed DFTB -> BO without another submission.

The completed job is freshly verified by window_closure before this module is
called. The backend has no SSH or sbatch method: it can return only that one
specific measured result. This is a provenance-preserving *integration* run,
not a claim that a new job was submitted by the new Agent invocation.
"""

import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3

from .agent import AgentSession
from .bo import hypervolume, make_bo
from .domain import Candidate, Evaluation, Observation, RunConfig
from .live_data import load_live_data
from .offline_model import ScriptedReplayModel
from .report import _atomic_text, publish_report
from .runner import Controller
from .store import StateStore


class VerifiedCompletedJobDFTB:
    mode = "verified_completed_remote_dftb_no_submit"

    def __init__(self, receipt: dict):
        if (receipt.get("status") != "BO_DFTB_BO_observed_window_closed"
                or receipt.get("metric_protocol") != "observed_window_max_v1"
                or receipt.get("slurm", {}).get("state") != "COMPLETED"
                or receipt.get("slurm", {}).get("exit_code") != "0:0"
                or receipt.get("converged_steps") != 90
                or receipt.get("initial_converged") is not True
                or receipt.get("right_censored") is not True):
            raise ValueError("Completed-job evidence is not a verified 90-step right-edge result")
        self.receipt = receipt
        self.observation = Observation(**receipt["observation"])
        if self.observation.candidate_id != receipt["candidate_id"]:
            raise ValueError("Receipt candidate mismatch")
        self.identity_key = "completed-job:" + hashlib.sha256(json.dumps({
            "source_run": receipt["original_run_id"], "job_id": receipt["job_id"],
            "candidate_id": receipt["candidate_id"], "curve_sha256": receipt["curve_sha256"],
            "metric_protocol": receipt["metric_protocol"],
        }, sort_keys=True).encode()).hexdigest()
        self.calls = 0

    def evaluate(self, candidates: list[Candidate], batch_id: str) -> list[Evaluation]:
        if len(candidates) != 1 or candidates[0].candidate_id != self.observation.candidate_id:
            raise ValueError("Verified job does not belong to this planned candidate")
        self.calls += 1
        return [Evaluation(self.observation.candidate_id, "succeeded", self.observation,
                           job_id=self.receipt["job_id"])]


def validate_local_completed_evidence(source_run_dir: Path, source_state: dict, receipt: dict) -> None:
    """Check a previously verified receipt against the untouched local run.

    This cannot replace a fresh Slurm query; callers must disclose when SSH
    was unavailable. It prevents a receipt for another job, edited curve, or
    incomplete run from being used in the integration demonstration.
    """
    if (source_state.get("status") != "stopped" or source_state.get("pending") is not None
            or source_state.get("identity", {}).get("mode") != "remote_dftb"
            or len(source_state.get("evaluations", [])) != 1):
        raise ValueError("Source run is not the expected terminal one-job run")
    trace_path = source_run_dir / "agent_trace.json"
    if not trace_path.is_file():
        raise ValueError("Source Agent trace is missing")
    trace = json.loads(trace_path.read_text(encoding="utf-8"))
    calls = [call.get("tool") for invocation in trace.get("invocations", [])
             for call in invocation.get("tool_trace", [])]
    if trace.get("run_id") != source_state["run_id"] or calls[:2] != ["bo", "dftb"]:
        raise ValueError("Source Agent did not record BO followed by DFTB")
    old = source_state["evaluations"][0]
    if (old.get("job_id") != receipt.get("job_id")
            or old.get("candidate_id") != receipt.get("candidate_id")
            or old.get("status") != "failed" or old.get("observation") is not None
            or not old.get("error", "").startswith("needs_review: peak reaches the final deformation step")):
        raise ValueError("Receipt does not match the original right-edge review result")
    journal = source_run_dir / "remote.sqlite"
    if not journal.is_file():
        raise ValueError("Source remote journal is missing")
    with sqlite3.connect(journal.resolve().as_uri() + "?mode=ro", uri=True) as db:
        rows = db.execute("SELECT data FROM jobs").fetchall()
    if len(rows) != 1:
        raise ValueError("Expected exactly one historical remote job")
    item = json.loads(rows[0][0])
    if (item.get("job_id") != receipt["job_id"] or item.get("candidate_id") != receipt["candidate_id"]
            or item.get("status") != "terminal" or item.get("attempted") is not True
            or item.get("result", {}).get("error") != old["error"]):
        raise ValueError("Remote journal and receipt disagree")
    points = receipt.get("curve_points")
    if not isinstance(points, list) or len(points) != 90:
        raise ValueError("Previously verified receipt lacks a complete 90-point curve")
    for index, point in enumerate(points, 1):
        if (not isinstance(point, list) or len(point) != 2
                or not all(type(value) in {int, float} and math.isfinite(value) for value in point)
                or not math.isclose(point[0], index * .01, rel_tol=0, abs_tol=1e-6)):
            raise ValueError("Receipt contains malformed or unordered curve points")
    strain, force = max(points, key=lambda point: point[1])
    observed = receipt.get("observation", {})
    if (strain != points[-1][0] or observed.get("peak_force") != force
            or observed.get("strain") != strain
            or observed.get("source") != "remote_dftb_observed_window_max_right_censored"
            or not re.fullmatch(r"[0-9a-f]{64}", receipt.get("curve_sha256", ""))):
        raise ValueError("Receipt metric or curve digest is inconsistent")
    history = [Observation(**row) for row in source_state["initial_observations"]]
    reference = tuple(source_state["identity"]["config"]["reference"])
    baseline = hypervolume([(row.peak_force, row.strain) for row in history], reference)
    updated = hypervolume([*((row.peak_force, row.strain) for row in history),
                           (force, strain)], reference)
    if (receipt.get("historical_observations") != len(history)
            or receipt.get("hypervolume_before") != baseline
            or receipt.get("hypervolume_after") != updated):
        raise ValueError("Receipt's BO baseline does not match the source run")


def seed_live_from_completed_job(history_path: Path, candidates_path: Path,
                                 source_run_dir: Path, receipt_path: Path):
    """Add one authenticated completed-job label to a disjoint live candidate pool.

    Return the seeded dataset, the controller seed that reproduces the next
    BO round, and the receipt's next recommendation. No remote call occurs.
    """
    source_state = json.loads((source_run_dir / "state.json").read_text(encoding="utf-8"))
    receipt_bytes = receipt_path.read_bytes()
    receipt = json.loads(receipt_bytes)
    validate_local_completed_evidence(source_run_dir, source_state, receipt)
    dataset = load_live_data(history_path, candidates_path)
    lookup = {c.candidate_id: c for c in dataset.candidates}
    cid = receipt["candidate_id"]
    source_lookup = {c["candidate_id"]: c for c in source_state["identity"]["candidates"]}
    if (cid not in lookup or cid in dataset.excluded or cid not in source_lookup
            or lookup[cid].smiles != source_lookup[cid]["smiles"]):
        raise ValueError("Completed-job candidate is not the same fresh SMILES in the live pool")
    if (source_state["identity"]["config"]["strategy"] != "rf_mc_hvi"
            or source_state["identity"]["config"]["reference"] != [8., .1]):
        raise ValueError("Completed-job BO protocol does not match this continuation")
    expected_seed = (source_state["identity"]["config"]["seed"]
                     + source_state["evaluations"][0]["round"] + 1) % (2**32)
    if receipt.get("next_bo_seed") != expected_seed:
        raise ValueError("Receipt's next BO seed is inconsistent with the original run")
    recommendations = receipt.get("next_recommendations", [])
    if not recommendations or recommendations[0]["candidate_id"] not in lookup:
        raise ValueError("Receipt lacks a valid next candidate in the live pool")
    observation = Observation(**receipt["observation"])
    dataset.observations = [*dataset.observations, observation]
    dataset.excluded = set(dataset.excluded) | {cid}
    dataset.quality = {**dataset.quality,
                       "seeded_completed_job": {"job_id": receipt["job_id"],
                                                "candidate_id": cid,
                                                "metric_protocol": receipt["metric_protocol"],
                                                "right_censored": receipt["right_censored"],
                                                "receipt_sha256": hashlib.sha256(receipt_bytes).hexdigest(),
                                                "source_run_id": source_state["run_id"]}}
    dataset.source_sha256 = hashlib.sha256(json.dumps({
        "live_source": dataset.source_sha256,
        "receipt_sha256": hashlib.sha256(receipt_bytes).hexdigest(),
        "source_identity_hash": source_state["identity_hash"],
    }, sort_keys=True).encode()).hexdigest()
    # A fresh seeded controller starts at round 1. Shift its base seed so its
    # first recommendation uses the old controller's intended next-round seed.
    return dataset, (expected_seed - 1) % (2**32), recommendations[0]["candidate_id"]


def run_verified_job_agent(source_state: dict, receipt: dict, run_dir: Path,
                           evidence_mode: str = "live_remote_rechecked") -> dict:
    """Run the real two-tool Agent against one verified, already completed job."""
    if evidence_mode not in {"live_remote_rechecked", "prior_verified_receipt_local_checked"}:
        raise ValueError("Unknown evidence mode")
    if not (run_dir / "evidence" / "receipt.json").is_file():
        raise ValueError("Verified evidence receipt must be present inside the new run")
    if json.loads((run_dir / "evidence" / "receipt.json").read_text(encoding="utf-8")) != receipt:
        raise ValueError("Evidence receipt changed")
    if source_state["run_id"] != receipt["original_run_id"]:
        raise ValueError("Source run ID does not match the evidence")
    old = source_state["evaluations"]
    if len(old) != 1 or old[0]["job_id"] != receipt["job_id"] or old[0]["candidate_id"] != receipt["candidate_id"]:
        raise ValueError("Completed job is not the source Agent's evaluated candidate")
    candidates = [Candidate(c["candidate_id"], c["smiles"], tuple(c["source_rows"]))
                  for c in source_state["identity"]["candidates"]]
    historical = [Observation(**o) for o in source_state["initial_observations"]]
    excluded = set(source_state["initial_excluded"])
    config = RunConfig(**source_state["identity"]["config"])
    if config.max_evaluations != 1 or config.strategy != "rf_mc_hvi":
        raise ValueError("This one-job demonstration requires its original RF/one-job budget")
    bo = make_bo(config.strategy)
    if bo.identity_key != source_state["identity"]["bo_identity"]:
        raise ValueError("BO implementation changed since the source run")
    # Assert the same pre-job BO decision before replaying any measured result.
    selected = bo.recommend(candidates, historical, excluded, 1,
                            (config.seed + 1) % (2**32), config.reference)
    if len(selected) != 1 or selected[0].candidate_id != receipt["candidate_id"]:
        raise ValueError("Fresh BO does not reproduce the source Agent's submitted candidate")
    backend = VerifiedCompletedJobDFTB(receipt)
    source_digest = hashlib.sha256(json.dumps({
        "source_identity_hash": source_state["identity_hash"],
        "evidence_sha256": hashlib.sha256((run_dir / "evidence" / "receipt.json").read_bytes()).hexdigest(),
    }, sort_keys=True).encode()).hexdigest()
    store = StateStore(run_dir / "state.sqlite")
    try:
        controller = Controller(candidates, config, store, bo, backend, source_digest,
                                initial_observations=historical, initial_excluded=excluded,
                                terminal_recommendation=True)
        model = ScriptedReplayModel()
        result = AgentSession(controller, model).invoke()
        state = publish_report(store, run_dir)
        tool_calls = [entry["tool"] for entry in result["tool_trace"]]
        if (result["agent_status"] != "stopped" or tool_calls != ["bo", "dftb", "bo"]
                or state["stop_reason"] != "max_evaluations" or state["pending"] is not None
                or state["history"][-1]["new_successful"] != 1 or backend.calls != 1
                or len(state["terminal_recommendations"]) != 1
                or state["evaluations"][0]["job_id"] != receipt["job_id"]):
            raise RuntimeError("Verified Agent run did not complete the expected three-tool cycle")
        trace = {"model": model._llm_type, "tool_calls": tool_calls,
                 "tool_trace": result["tool_trace"], "no_new_job_submitted": True,
                 "job_reused_after_fresh_verification": receipt["job_id"]}
        _atomic_text(run_dir / "agent_trace.json", json.dumps(trace, ensure_ascii=False, indent=2, allow_nan=False))
        proof = {"status": "single_real_job_agent_cycle_complete",
                 "tool_calls": tool_calls, "real_job_id": receipt["job_id"],
                 "source_agent_run_id": source_state["run_id"],
                 "evidence_receipt_sha256": hashlib.sha256((run_dir / "evidence" / "receipt.json").read_bytes()).hexdigest(),
                 "new_successful": 1, "next_candidate": state["terminal_recommendations"][0]["candidate_id"],
                 "next_dftb_submitted": False, "stop_reason": state["stop_reason"],
                 "metric_protocol": receipt["metric_protocol"],
                 "evidence_mode": evidence_mode,
                 "right_censored": receipt["right_censored"],
                 "hypervolume_before": state["history"][0]["hypervolume"],
                 "hypervolume_after": state["history"][-1]["hypervolume"],
                 "original_agent_run_unchanged": True,
                 "warning": ("This reuses one live-rechecked real job" if evidence_mode == "live_remote_rechecked"
                             else "This reuses a previously verified real job with local consistency checks only")
                            + "; the model is scripted, the next candidate is only predicted, and one flat HV step is not convergence."}
        _atomic_text(run_dir / "agent_proof.json", json.dumps(proof, ensure_ascii=False, indent=2, allow_nan=False))
        return proof
    finally:
        store.close()
