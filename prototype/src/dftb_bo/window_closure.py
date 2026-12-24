"""Audited BO follow-up for a completed, right-censored DFTB pilot.

This is a separate scientific interpretation of the *observed-window maximum*.
It never changes the original fail-closed run ledger or submits another job.
"""

from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sqlite3

from .bo import hypervolume, make_bo
from .dftb_results import parse_force_curve, parse_slurm_accounting, validate_result
from .domain import Candidate, Observation
from .remote import PappTransport, RemoteConfig, _helper
from .report import _atomic_text


def observed_window_max(curve: list[tuple[float, float]]) -> tuple[float, float, bool]:
    """Return force, argmax strain, and whether the maximum is at the right edge."""
    if not curve:
        raise ValueError("An empty curve has no maximum")
    strain, force = max(curve, key=lambda point: point[1])
    return force, strain, strain == curve[-1][0]


def _curve_svg(curve: list[tuple[float, float]], force: float, strain: float) -> str:
    left, top, right, bottom = 75, 65, 720, 360
    lo = min(0.0, *(value for _, value in curve))
    hi = max(0.0, *(value for _, value in curve))
    span = max(hi - lo, 1e-9)
    x = lambda value: left + value / curve[-1][0] * (right - left)
    y = lambda value: bottom - (value - lo) / span * (bottom - top)
    points = " ".join(f"{x(s):.2f},{y(f):.2f}" for s, f in curve)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="780" height="430" viewBox="0 0 780 430">\n'
            '<rect width="100%" height="100%" fill="white"/>\n'
            '<g font-family="Arial,sans-serif" fill="#202830">\n'
            f'<text x="75" y="28" font-size="20">DFTB force vs strain ({len(curve)} converged steps)</text>\n'
            f'<text x="75" y="48" font-size="12">Observed-window maximum: {force:.5f} nN at strain {strain:.2f}; right-censored, not a rupture peak</text>\n'
            f'<path d="M {left} {top} V {bottom} H {right}" fill="none" stroke="#202830"/>\n'
            f'<polyline points="{points}" fill="none" stroke="#2366b5" stroke-width="2.5"/>\n'
            f'<circle cx="{x(strain):.2f}" cy="{y(force):.2f}" r="5" fill="#d14639"/>\n'
            f'<text x="{left}" y="380">0</text><text x="{right}" y="380" text-anchor="end">{curve[-1][0]:.2f}</text>\n'
            f'<text x="{left-10}" y="{top+4}" text-anchor="end">{hi:.3f}</text>'
            f'<text x="{left-10}" y="{bottom+4}" text-anchor="end">{lo:.3f}</text>\n'
            '<text x="390" y="410" text-anchor="middle">Strain (dimensionless)</text>\n'
            '<text transform="translate(20 215) rotate(-90)" text-anchor="middle">Force (nN)</text>\n'
            '</g></svg>\n')


def _bo_svg(before: float, after: float) -> str:
    low = min(before, after) - max(abs(before), abs(after), 1.) * .05
    high = max(before, after) + max(abs(before), abs(after), 1.) * .05
    y = lambda value: 310 - (value - low) / (high - low) * 230
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="700" height="390" viewBox="0 0 700 390">\n'
            '<rect width="100%" height="100%" fill="white"/>\n'
            '<g font-family="Arial,sans-serif" fill="#202830">\n'
            '<text x="65" y="28" font-size="19">Observed BO hypervolume</text>\n'
            '<text x="65" y="48" font-size="12">One real DFTB result; a flat segment is not convergence</text>\n'
            '<path d="M 80 70 V 310 H 640" fill="none" stroke="#202830"/>\n'
            f'<path d="M 180 {y(before):.2f} L 540 {y(after):.2f}" fill="none" stroke="#2366b5" stroke-width="2.5"/>\n'
            f'<circle cx="180" cy="{y(before):.2f}" r="5" fill="#2366b5"/>\n'
            f'<circle cx="540" cy="{y(after):.2f}" r="5" fill="#d14639"/>\n'
            f'<text x="180" y="{y(before)-12:.2f}" text-anchor="middle">{before:.6f}</text>\n'
            f'<text x="540" y="{y(after)-12:.2f}" text-anchor="middle">{after:.6f}</text>\n'
            '<text x="180" y="335" text-anchor="middle">0</text><text x="540" y="335" text-anchor="middle">1</text>\n'
            '<text x="350" y="370" text-anchor="middle">Cumulative new valid DFTB evaluations</text>\n'
            '<text transform="translate(20 195) rotate(-90)" text-anchor="middle">Hypervolume (fixed reference)</text>\n'
            '</g></svg>\n')


def close_one_windowed_round(run_dir: Path, config_path: Path, output_dir: Path, transport=None) -> dict:
    """Revalidate one old completed job, then run BO once without resubmission.

    The returned receipt is *not* a mutation of the authoritative controller state.
    It explicitly names the operational target and censoring, allowing an honest
    BO -> real DFTB -> BO demonstration under the historical extraction rule.
    """
    if output_dir.exists():
        raise ValueError("Output directory already exists; never overwrite a scientific receipt")
    state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    evaluations = state["evaluations"]
    if len(evaluations) != 1 or state["pending"] is not None or state["status"] != "stopped":
        raise ValueError("Expected one terminal evaluation and no pending batch")
    old = evaluations[0]
    if old["observation"] is not None or old["status"] != "failed" or not old["error"].startswith("needs_review: peak reaches the final deformation step"):
        raise ValueError("Only a right-edge review result can use this interpretation")
    config = RemoteConfig.load(config_path)
    with sqlite3.connect(run_dir / "remote.sqlite") as db:
        meta = db.execute("SELECT value FROM meta WHERE key='config'").fetchone()
        rows = db.execute("SELECT data FROM jobs").fetchall()
    if meta is None or json.loads(meta[0]) != asdict(config) or len(rows) != 1:
        raise ValueError("Remote journal/config mismatch or ambiguous job count")
    item = json.loads(rows[0][0])
    if (item["status"] != "terminal" or item["job_id"] != old["job_id"]
            or item["candidate_id"] != old["candidate_id"] or item["result"] != {k: old[k] for k in ("candidate_id", "status", "observation", "error", "job_id")}):
        raise ValueError("Run ledger and remote journal disagree")
    if state["identity"]["config"]["strategy"] != "rf_mc_hvi":
        raise ValueError("This receipt is pinned to the demonstrated RF BO strategy")
    bo = make_bo("rf_mc_hvi")
    if state["identity"].get("bo_identity") != bo.identity_key:
        raise ValueError("Current BO implementation differs from the original run")
    transport = transport or PappTransport(config.account)
    job_id = item["job_id"]
    text = transport.run(f"sacct -n -X -j {job_id} --format=JobIDRaw,State%40,ExitCode --parsable2")
    accounting = parse_slurm_accounting(text, job_id)
    payload = _helper(transport, {"action": "collect", "leaf": item["leaf"],
                                  "work_root": config.work_root, "expected_steps": config.expected_steps})
    original = validate_result(item["candidate_id"], accounting, payload["curve_text"],
                               payload["converged_steps"], config.expected_steps,
                               initial_converged=payload["initial_converged"])
    if original.status != "failed" or original.error != old["error"]:
        raise ValueError("Fresh remote evidence does not reproduce the review verdict")
    curve = parse_force_curve(payload["curve_text"], config.expected_steps)
    force, strain, censored = observed_window_max(curve)
    if not censored or force <= 0:
        raise ValueError("Expected a positive right-edge observed maximum")
    candidates = [Candidate(**{**c, "source_rows": tuple(c["source_rows"])}) for c in state["identity"]["candidates"]]
    candidate_ids = {c.candidate_id for c in candidates}
    history = [Observation(**o) for o in state["initial_observations"]]
    historical_excluded = set(state["initial_excluded"])
    if item["candidate_id"] not in candidate_ids - historical_excluded:
        raise ValueError("Evaluated candidate is not a fresh candidate in this run")
    reference = tuple(state["identity"]["config"]["reference"])
    observation = Observation(item["candidate_id"], force, strain, "remote_dftb_observed_window_max_right_censored")
    seed = (state["identity"]["config"]["seed"] + old["round"] + 1) % 2**32
    remaining = len(candidate_ids - historical_excluded - {item["candidate_id"]})
    if remaining < 1:
        raise ValueError("No uncomputed candidates remain for the follow-up BO step")
    recommendations = bo.recommend(candidates, [*history, observation],
                                   historical_excluded | {item["candidate_id"]},
                                   min(remaining, state["identity"]["config"]["batch_sizes"][0]),
                                   seed, reference)
    before = hypervolume([(o.peak_force, o.strain) for o in history], reference)
    after = hypervolume([(o.peak_force, o.strain) for o in [*history, observation]], reference)
    receipt = {
        "status": "BO_DFTB_BO_observed_window_closed", "authoritative_run_unchanged": True,
        "original_run_id": state["run_id"], "original_run_status": state["status"],
        "original_run_new_successful": state["history"][-1]["new_successful"],
        "job_id": job_id, "candidate_id": item["candidate_id"], "slurm": accounting,
        "initial_converged": payload["initial_converged"],
        "converged_steps": len(payload["converged_steps"]),
        "curve_sha256": hashlib.sha256(payload["curve_text"].encode()).hexdigest(),
        "curve_points": curve, "metric_protocol": "observed_window_max_v1",
        "metric_definition": f"max force over all {len(curve)} completed steps up to strain {curve[-1][0]:.2f}; earliest argmax strain",
        "right_censored": censored, "rupture_peak_confirmed": False,
        "observation": asdict(observation), "historical_observations": len(history),
        "reference": reference, "hypervolume_before": before, "hypervolume_after": after,
        "hypervolume_delta": after - before, "next_bo_seed": seed,
        "next_recommendations": [asdict(r) for r in recommendations],
        "next_dftb_submitted": False,
        "warning": "This is a separately versioned operational metric, not a confirmed rupture peak or a mutation of the original agent ledger. A flat hypervolume after one observation is not convergence.",
    }
    output_dir.mkdir(parents=True, exist_ok=False)
    _atomic_text(output_dir / "receipt.json", json.dumps(receipt, ensure_ascii=False, indent=2, allow_nan=False))
    _atomic_text(output_dir / "force_strain.svg", _curve_svg(curve, force, strain))
    _atomic_text(output_dir / "bo_convergence.svg", _bo_svg(before, after))
    summary = ["# 单轮真实计算闭环复核", "",
               f"- Slurm 作业 `{job_id}`：`{accounting['state']}`，退出码 `{accounting['exit_code']}`；初始与 {len(payload['converged_steps'])} 个拉伸步均收敛。",
               f"- 已计算分子 `{item['candidate_id']}`：规定区间最大拉力 `{force:.5f} nN`，对应应变 `{strain:.2f}`。峰值恰在末步，故为右端截断；不能称为已确认断裂峰。",
               f"- 以历史脚本的“已有曲线取最大值”口径做一次独立 BO 再推荐；历史基线 {len(history)} 条，超体积 `{before:.6f} → {after:.6f}`。一次持平不等于收敛。",
               f"- 下一候选 `{recommendations[0].candidate_id}` 是 BO 预测推荐，**尚未提交下一次 DFTB**。",
               "- 原 Agent 账本未改动，仍记为 `needs_review` / `new_successful=0`。这是单独版本化的区间最大值复核收据，不是原账本验收成功。",
               "", "![实际拉力—应变曲线](force_strain.svg)", "",
               "![BO 超体积变化](bo_convergence.svg)", "",
               "原始曲线的 90 个点及 SHA256、下一候选预测值见 `receipt.json`。预测不是实测。"]
    _atomic_text(output_dir / "report.md", "\n".join(summary) + "\n")
    return receipt
