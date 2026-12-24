"""Read-only single-job adapter for the previously verified DFTB window protocol.

A replay consumes a result. It never submits, polls or rechecks a remote job.
The optional private dftb_bo runtime is imported only for a full replay.
"""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _digest(data: bytes):
    return hashlib.sha256(data).hexdigest()


def inspect_receipt(receipt: dict, curve_text: str | None = None) -> dict:
    """Recompute the window statistic. This alone never grants BO eligibility.

    The old export reports overall convergence counts, not the original SCC
    records. If the original curve is missing, its digest cannot be verified.
    """
    _require(receipt.get("metric_protocol") == "observed_window_max_v1", "unknown protocol")
    accounting = receipt.get("slurm")
    _require(isinstance(accounting, dict) and accounting.get("state") == "COMPLETED"
             and accounting.get("exit_code") == "0:0", "job completion not proven")
    _require(receipt.get("job_id") and receipt["job_id"] == accounting.get("job_id"),
             "accounting belongs to another job")
    _require(receipt.get("initial_converged") is True
             and receipt.get("converged_steps") == 90, "incomplete convergence receipt")
    sha = receipt.get("curve_sha256")
    _require(isinstance(sha, str) and re.fullmatch("[0-9a-f]{64}", sha), "invalid curve digest")
    points = receipt.get("curve_points")
    _require(isinstance(points, list) and len(points) == 90, "expected 90 tensile steps")
    for step, row in enumerate(points, 1):
        _require(isinstance(row, list) and len(row) == 2 and all(map(_number, row)),
                 "invalid curve point")
        _require(math.isclose(row[0], step / 100, abs_tol=1e-6, rel_tol=0),
                 "wrong strain grid")
    if curve_text is not None:
        _require(_digest(curve_text.encode("utf-8")) == sha, "raw curve digest mismatch")
        parsed = [list(map(float, line.split())) for line in curve_text.strip().splitlines()]
        _require(points == parsed, "raw curve and receipt disagree")

    # An endpoint tied with an earlier maximum still touches the window edge.
    strain, force = max(points, key=lambda row: row[1])
    censored = points[-1][1] == force
    measured = receipt.get("observation")
    _require(isinstance(measured, dict) and receipt.get("candidate_id")
             and measured.get("candidate_id") == receipt["candidate_id"], "wrong candidate")
    _require(force > 0 and _number(measured.get("peak_force"))
             and measured["peak_force"] == force and measured.get("strain") == strain,
             "label does not match earliest window maximum")
    _require(receipt.get("right_censored") is censored
             and receipt.get("rupture_peak_confirmed") is False, "unsupported rupture claim")
    return {
        "candidate_id": receipt["candidate_id"],
        "metric_protocol": receipt["metric_protocol"],
        "peak_force_nN": force,
        "strain": strain,
        "right_censored": censored,
        "rupture_peak_confirmed": False,
        "points_checked": len(points),
        "raw_curve_hash_checked": curve_text is not None,
        "convergence_evidence": "prior_receipt_counts_only",
        "live_scheduler_checked": False,
        "bo_eligible": False,
    }


def _check_identity(state: dict, receipt: dict):
    identity = state["identity"]
    expected = _digest(json.dumps(identity, sort_keys=True, allow_nan=False).encode())
    _require(state["identity_hash"] == expected, "source identity digest mismatch")
    _require(state["run_id"] == receipt["original_run_id"], "wrong source run")
    _require(state["initial_observations"] == identity["initial_observations"]
             and state["initial_excluded"] == identity["initial_excluded"],
             "historical pool changed")
    cfg = identity["config"]
    _require(cfg["strategy"] == "rf_mc_hvi" and cfg["max_evaluations"] == 1
             and cfg["batch_sizes"] == [1], "only single-job RF receipts are supported")
    _require(receipt["reference"] == cfg["reference"]
             and receipt["next_bo_seed"] == (cfg["seed"] + 2) % (2**32),
             "inconsistent acquisition settings")
    _require(receipt.get("next_dftb_submitted") is False, "not a prediction-only receipt")
    _require(len(state["evaluations"]) == 1 and state["evaluations"][0]["round"] == 1,
             "expected the first BO round")


def _require_success(result: dict):
    _require(result.get("ok") is True and not result["waiting_for_remote"]
             and not result["requires_attention"], "prototype tool did not complete")
    return result


def _replay(controller, backend, receipt: dict) -> dict:
    from dftb_bo.agent import ToolBridge

    tools = ToolBridge(controller, max_tool_calls=3)
    first = _require_success(tools.bo(expected_round=1, batch_size=1))
    pending = controller.snapshot()["pending"]
    _require(pending and pending["candidate_ids"] == [receipt["candidate_id"]],
             "original recommendation was not reproduced")
    batch_id = first["pending_batch"]["batch_id"]
    _require_success(tools.dftb(expected_round=1, batch_id=batch_id))
    _require_success(tools.bo(expected_round=2))
    after = controller.snapshot()
    _require(after["status"] == "stopped" and after["stop_reason"] == "max_evaluations"
             and after["pending"] is None and backend.calls == 1
             and after["history"][-1]["new_successful"] == 1,
             "incomplete single-job cycle")
    _require(len(after["evaluations"]) == 1
             and after["evaluations"][0]["observation"] == receipt["observation"],
             "wrong imported observation")

    forecasts = after["terminal_recommendations"]
    recorded = receipt["next_recommendations"]
    _require(len(forecasts) == len(recorded) == 1
             and forecasts[0]["candidate_id"] == recorded[0]["candidate_id"]
             and forecasts[0]["candidate_id"] != receipt["candidate_id"],
             "terminal candidate mismatch")
    for name in ("score", "predicted_force", "predicted_strain"):
        computed, saved = forecasts[0][name], recorded[0][name]
        _require(_number(computed) and _number(saved)
                 and math.isclose(computed, saved, abs_tol=1e-10, rel_tol=1e-8),
                 "terminal prediction mismatch")
    return {
        "tool_trace": [step["tool"] for step in tools.trace],
        "new_successful_in_replay": 1,
        "hypervolume_before": after["history"][0]["hypervolume"],
        "hypervolume_after": after["history"][-1]["hypervolume"],
        "next_prediction": forecasts[0],
        "next_dftb_submitted": False,
        "new_remote_jobs": 0,
        "llm_used": False,
    }


def replay_completed(source_dir: Path, receipt_path: Path, curve_path: Path | None = None) -> dict:
    """Reproduce a historical decision using the prototype's own RF and DFTB tools.

    The caller must supply a trusted, local, sealed source run and its matching
    receipt. No endpoint, credentials, command line or remote backend are accepted.
    """
    source = Path(source_dir)
    state = json.loads((source / "state.json").read_bytes())
    receipt_bytes = Path(receipt_path).read_bytes()
    receipt = json.loads(receipt_bytes)
    raw = None if curve_path is None else Path(curve_path).read_bytes().decode("utf-8")
    checked = inspect_receipt(receipt, raw)
    _check_identity(state, receipt)
    _require(checked["right_censored"] and checked["strain"] == receipt["curve_points"][-1][0],
             "legacy backend requires a unique right-edge maximum")

    from dftb_bo.bo import make_bo
    from dftb_bo.completed_job import VerifiedCompletedJobDFTB, validate_local_completed_evidence
    from dftb_bo.domain import Candidate, Observation, RunConfig
    from dftb_bo.runner import Controller
    from dftb_bo.store import StateStore

    validate_local_completed_evidence(source, state, receipt)
    identity = state["identity"]
    config = RunConfig(**identity["config"])
    bo = make_bo(config.strategy)
    _require(bo.identity_key == identity["bo_identity"], "RF implementation changed")
    backend = VerifiedCompletedJobDFTB(receipt)
    candidates = [Candidate(c["candidate_id"], c["smiles"], tuple(c["source_rows"]))
                  for c in identity["candidates"]]
    observations = [Observation(**row) for row in state["initial_observations"]]
    with TemporaryDirectory(prefix="ck-replay-") as scratch:
        with closing(StateStore(Path(scratch) / "replay.sqlite")) as store:
            controller = Controller(
                candidates, config, store, bo, backend, _digest(receipt_bytes),
                initial_observations=observations, initial_excluded=state["initial_excluded"],
                terminal_recommendation=True,
            )
            result = _replay(controller, backend, receipt)
    return {
        "mode": "prior_receipt_local_replay",
        "receipt_sha256": _digest(receipt_bytes),
        "observation": checked,
        "accepted_in_isolated_replay_only": True,
        **result,
    }
