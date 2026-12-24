"""Read-only reconciliation before a report can return to Scientist."""
import json
import re
from math import isclose

from .bo import hypervolume
from .ledger import data_hash
from .quality import evaluate, require


def audited_summary(workspace, run_id):
    snapshot = workspace.load(run_id)
    base = workspace.path(run_id)
    plan = json.loads((base / "plan.json").read_text(encoding="utf-8"))
    require(snapshot["plan"] == plan and snapshot["protocol"] == plan["protocol"]
            and snapshot["policy"] == plan["config"]["peak_policy"], "计划与报告不匹配")
    require(snapshot["events"][0]["evidence"]["plan_sha256"] == data_hash(plan),
            "计划版本与任务轨迹不符")
    require(snapshot["simulation"] is True and snapshot["terminal_submitted"] is False,
            "结果来源有误")
    require(0 < len(snapshot["jobs"]) <= plan["max_submissions"], "计划预算与结果不符")
    reviewed = []
    calls = [e for e in snapshot["events"] if e["action"] == "核对曲线"]
    require(len(calls) == len(snapshot["jobs"]), "验收记录数量不符")
    by_job = {}
    for j, event in zip(snapshot["jobs"], calls):
        key = j["job_id"]
        require(event["evidence"]["job_id"] == key and key not in by_job
                and event["round"] == j["round"], "作业重复或轮次错误")
        # Only allow the same simple IDs as the local queue.
        require(re.fullmatch(r"sim-[0-9a-f]{24}", key), "作业标识有误")
        receipt = json.loads((base / (key + ".json")).read_text(encoding="utf-8"))
        require(data_hash(receipt) == j["receipt_sha256"] == event["evidence"]["receipt_sha256"],
                "作业回执已变更")
        review = evaluate(base, receipt, key, j, plan["protocol"], snapshot["policy"])
        require(review == event["evidence"]["review"]
                and all(j.get(k) == v for k, v in review.items())
                and receipt["points"] == j["points"], "最终报告与复核结果不符")
        if review["bo_eligible"]:
            by_job[key] = j
        else:
            by_job[key] = None
        reviewed.append({**review, "id": j["id"], "job_id": key,
                         "smiles": j["smiles"], "round": j["round"]})
    observations = [row for row in snapshot["history"] if row["origin"] == "simulated_curve"]
    accepted = [j for j in reviewed if j["bo_eligible"]]
    require(len(observations) == len(accepted), "入模数量不符")
    for row, original in zip(observations, accepted):
        require(all(row[k] == original[k] for k in (
            "id", "job_id", "smiles", "peak_force_nN", "strain", "right_censored", "round")),
            "报告与入模标签不符")
    for r in snapshot["rounds"]:
        eligible = [row for row in snapshot["history"] if row.get("round", 0) <= r["round"]]
        require(isclose(hypervolume(eligible), r["hypervolume"], abs_tol=1e-10),
                "超体积无法复算")
    return {
        "run_id": run_id, "simulation": True, "verified": True,
        "source_sha256": data_hash(snapshot), "status": snapshot["status"],
        "scope": "window_max_only", "rupture_confirmed": False,
        "accepted": len(accepted), "rejected": len(reviewed) - len(accepted),
        "boundary_count": sum(j["right_censored"] for j in reviewed),
        "observations": reviewed, "stop_code": snapshot["stop_code"],
        "stop_reason": snapshot["stop_reason"],
        "rounds": [{"round": r["round"], "accepted": r["accepted"], "gain": r["gain"],
                    "hypervolume": r["hypervolume"]} for r in snapshot["rounds"]],
        "terminal_predictions": [
            {key: row[key] for key in ("id", "smiles", "predicted_force_nN", "predicted_strain")}
            for row in snapshot["terminal_predictions"]
        ], "terminal_submitted": False,
        "sample_count": len(snapshot["experiments"]),
    }
