"""Evaluator: independent validation of the local evidence bundle.

This module intentionally does not import the curve generator. A scheduler
success is necessary, but cannot substitute for per-step convergence.
"""

import hashlib
import json
import math
import re
from pathlib import Path


class InvalidEvidence(ValueError):
    pass


def require(test, message):
    if not test:
        raise InvalidEvidence(message)


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


def summarize_curve(points, protocol):
    """Compute window labels. Return the FIRST maximizer, flag any end tie."""
    steps = protocol["steps"]
    increment = protocol["increment"]
    require(type(steps) is int and steps > 0 and number(increment) and increment > 0,
            "计算窗口无效")
    require(isinstance(points, list) and len(points) == steps,
            f"曲线点数不符，期望 {steps} 步")
    for i, p in enumerate(points, 1):
        require(isinstance(p, dict), f"第 {i} 步记录缺失")
        require(type(p.get("step")) is int and p["step"] == i, f"第 {i} 步缺失、重复或乱序")
        require(number(p.get("strain")) and math.isclose(
            p["strain"], i * increment, abs_tol=1e-8, rel_tol=0),
            f"第 {i} 步应变与计算窗口不一致")
        require(number(p.get("force_nN")), f"第 {i} 步拉力无效")
        require(p.get("scc") is True, f"第 {i} 步电子自洽未收敛")
        require(p.get("geometry") is True, f"第 {i} 步几何优化未收敛")
    peak = max(points, key=lambda p: p["force_nN"])
    require(peak["force_nN"] >= 0, "拉力全为负，请核实符号约定")
    return {
        "peak_force_nN": peak["force_nN"],
        "strain": peak["strain"],
        "peak_step": peak["step"],
        "right_censored": points[-1]["force_nN"] == peak["force_nN"],
        "rupture_confirmed": False,
    }


def read_artifacts(root, job_id, manifest):
    """Resolve only files belonging to this run and this job."""
    require(isinstance(job_id, str) and re.fullmatch(r"sim-[0-9a-f]{24}", job_id),
            "作业编号不符合本地格式")
    require(isinstance(manifest, dict), "缺少制品清单")
    root = Path(root).resolve()
    base = root / "jobs" / job_id
    require(base.resolve() == base, "作业目录不能重定向")
    files = {}
    for relative, expected in manifest.items():
        path = root / relative
        require(path.parent == base and path.resolve() == path and path.is_file(),
                "制品路径不属于当前作业")
        data = path.read_bytes()
        require(hashlib.sha256(data).hexdigest() == expected, f"{path.name} 哈希不匹配")
        files[path.name] = data
    required = {"request.json", "POSCAR", "geometry.gen", "dftb_in.hsd", "job.sh",
                "atom_map.json", "accounting.json", "initial.json", "steps.jsonl", "curve.json"}
    require(required.issubset(files), "制品不完整")
    return files


def _verify_files(root, receipt, job_id):
    files = read_artifacts(root, job_id, receipt["artifacts"])
    request = json.loads(files["request.json"])
    account = json.loads(files["accounting.json"])
    require(all(account.get(key) == value for key, value in request.items()), "请求与回执冲突")
    require("sim-" + hashlib.sha256(files["request.json"]).hexdigest()[:24] == job_id,
            "请求与作业编号不符")
    require({key: value for key, value in receipt.items()
             if key not in ("artifacts", "initial", "points")} == account,
            "返回值与调度回执不符")
    require(json.loads(files["initial.json"]) == receipt["initial"], "初始结构证据不一致")
    require(json.loads(files["curve.json"]) == receipt["points"], "曲线与原始记录不一致")
    require(account["status"] == "completed" and type(account["exit_code"]) is int
            and account["exit_code"] == 0, "作业未正常退出，保留已有记录")
    require(account["events"] == ["submitted", "queued", "running", "completed"],
            "作业状态链不完整")
    require(account["units"] == {"force": "nN", "strain": "fraction", "length": "angstrom"},
            "返回量纲与约定不同")
    initial = receipt["initial"]
    require(initial.get("scc") is True and initial.get("geometry") is True,
            "初始结构未收敛")
    length = initial.get("reference_angstrom")
    require(number(length) and length > 0, "初始端距无效")
    labels = summarize_curve(receipt["points"], receipt["protocol"])
    steps = [json.loads(line) for line in files["steps.jsonl"].splitlines()]
    require(len(steps) == len(receipt["points"]), "原始步骤记录不完整")
    for point, trace in zip(receipt["points"], steps):
        require(all(trace.get(key) == value for key, value in point.items()),
                f"第 {point['step']} 步原始记录与曲线不符")
        require(math.isclose(trace["span_angstrom"], length * (1 + point["strain"]),
                             abs_tol=1e-7, rel_tol=0), "端距与应变不一致")
    require("last.gen" in files and
            hashlib.sha256(files["last.gen"]).hexdigest() == steps[-1]["geometry_sha256"],
            "末态坐标与步骤记录不一致")
    return labels


def evaluate(root, receipt, job_id, candidate, protocol, policy="observed_window_max"):
    """Invalid evidence never yields a numerical training label."""
    try:
        require(receipt["simulation"] is True, "演示与生产数据必须隔离")
        require(receipt["job_id"] == job_id and receipt["id"] == candidate["id"]
                and receipt["smiles"] == candidate["smiles"], "候选、结构或作业身份不符")
        require(receipt["protocol"] == protocol, "计算协议不匹配")
        require(policy in ("observed_window_max", "review_boundary"), "未知的峰值策略")
        labels = _verify_files(root, receipt, job_id)
    except (ValueError, OSError, KeyError, TypeError, OverflowError, AttributeError) as exc:
        reason = str(exc) if isinstance(exc, InvalidEvidence) else "缺失或无法解析的原始证据"
        return {"status": "rejected", "bo_eligible": False, "reason": reason,
                "peak_force_nN": None, "strain": None, "peak_step": None,
                "right_censored": False, "needs_review": True, "rupture_confirmed": False}
    boundary = labels["right_censored"]
    allowed = not (boundary and policy == "review_boundary")
    if boundary:
        reason = "末步达到最大值，有右端截断。" + (
            "仅用于窗口目标" if allowed else "按策略隔离，等待复核")
    else:
        reason = "初始结构和全部拉伸步通过校验，记录窗口内最大值"
    return {**labels, "status": "accepted" if allowed else "rejected", "reason": reason,
            "needs_review": boundary, "bo_eligible": allowed}
