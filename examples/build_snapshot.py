"""Build the workbench's synthetic tutorial without executing the platform.

Run from the project root with `python3 examples/build_snapshot.py`.
The scripted scenarios below are intentionally assigned by selection order.
The values have no physical relationship to molecular structure. The example
calls the actual mathematical helpers but no controller, scheduler or device.
"""
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from carbonkylin.bo import hypervolume, recommend
from carbonkylin.knowledge import Researcher, history
from carbonkylin.lab import Analyst, Characterizer, Manufacturer
from carbonkylin.mission import Mission, ROLES, decide
from carbonkylin.quality import InvalidEvidence, summarize_curve


# Rows specify force scale, intended maximum step, and optional omitted step.
# The first case is monotonic and a missing row is deliberately introduced
# only after the designer has selected the second batch.
SCENARIOS = (
    (5.02, 90, None),
    (6.14, 43, None),
    (6.34, 62, None),
    (8.82, 75, 41),
    (5.65, 90, None),
    (6.13, 49, None),
)
RUN = "DEMO-3R"


def synthetic_curve(protocol, amplitude, peak_at, omit):
    """Example shapes only. Internal peaks are followed by a gradual decline."""
    points = []
    for step in range(1, protocol["steps"] + 1):
        if step == omit:
            continue
        t = step / peak_at
        if peak_at == protocol["steps"]:
            fraction = 0.63 * t + 0.37 * t * t
        elif t <= 1:
            fraction = math.sin(t * math.pi / 2)
        else:
            fraction = 0.24 + 0.76 * math.exp(-4.2 * (t - 1) ** 2)
        points.append({
            "step": step,
            "strain": round(step * protocol["increment"], 8),
            "force_nN": round(amplitude * fraction, 6),
            "scc": True,
            "geometry": True,
        })
    return points


def example_job(choice, index, round_no, protocol):
    points = synthetic_curve(protocol, *SCENARIOS[index])
    job = {
        **choice,
        "round": round_no,
        "job_id": f"TEACHING-{index+1:02d}",
        "simulation": True,
        "fixture": True,
        "exit_code": 0,
        "initial": {"scc": True, "geometry": True},
        "points": points,
        "artifacts": {},
        "validation_scope": "synthetic_curve_only",
    }
    try:
        labels = summarize_curve(points, protocol)
    except InvalidEvidence as exc:
        if SCENARIOS[index][2] is None:
            raise
        return {
            **job, "status": "rejected", "bo_eligible": False,
            "peak_force_nN": None, "strain": None, "peak_step": None,
            "right_censored": False, "rupture_confirmed": False,
            "reason": f"{exc}。教学故障在第 41 步，暂不生成性能标签。",
        }
    return {
        **job, **labels, "status": "accepted", "bo_eligible": True,
        "reason": ("末步达到最大值，仅允许作为窗口目标，保留右端截断标记。"
                   if labels["right_censored"] else "教学曲线完整，取窗口内最大值与对应应变。"),
    }


def build():
    mission = Mission(rounds=3, batch_size=2, seed=42)
    observed = history()
    research = Researcher().assemble(mission.plan(), observed)
    pool = research["candidates"]
    events, jobs, rounds, experiments = [], [], [], []
    maker = Manufacturer(RUN, limit=mission.max_samples)
    previous_hv = hypervolume(observed)
    stagnant = 0

    def add(role, round_no, action, detail):
        events.append({
            "seq": len(events) + 1, "round": round_no, "role": role,
            "action": action, "detail": detail, "origin": "teaching_script",
        })

    add("Scientist", 0, "设定教学计划", "配置 3 轮，每轮 2 个模拟作业。比较窗口最大拉力和对应应变。")
    add("Researcher", 0, "按知识规则筛选结构",
        f"排除已在历史中的结构后，留下 {len(pool)} 个候选。起始观测有 {len(observed)} 条。")

    for r in range(1, mission.rounds + 1):
        batch = recommend(observed, pool, mission.batch_size, seed=mission.seed + r)
        ids = {row["id"] for row in batch}
        pool = [row for row in pool if row["id"] not in ids]
        add("Designer", r, "推荐待计算单体",
            f"用 {len(observed)} 条观测重新拟合，选择 " + "、".join(c["smiles"] for c in batch) + "。")
        valid = []
        for row in batch:
            job = example_job(row, len(jobs), r, mission.protocol)
            jobs.append(job)
            add("MonomerCompute", r, "构造教学曲线",
                f"{row['smiles']} · {job['job_id']} 有 {len(job['points'])} 个模拟拉伸点。")
            add("Evaluator", r, "检查曲线", f"{row['smiles']} · {job['reason']}")
            if job["bo_eligible"]:
                valid.append(job)

        observed.extend(valid)
        add("Designer", r, "更新观测", f"加入 {len(valid)} 条合格记录，当前共 {len(observed)} 条。")
        chosen = max(valid, key=lambda item: item["peak_force_nN"])
        sample = maker.prepare(chosen)
        add("Manufacturer", r, "分配模拟样品", f"本轮窗口最大拉力最高的 {sample.smiles} 编为 {sample.sample_id}。")
        repeats = Characterizer().measure(sample, chosen)
        add("Characterizer", r, "生成重复测量", f"{sample.sample_id} 有 {len(repeats)} 条模拟读数。")
        report = Analyst().compare(chosen, sample, repeats)
        experiments.append(report)
        add("Analyst", r, "比较计算与模拟测量",
            f"平均拉力差 {report['delta_force_nN']:+.3f} nN。重复测量不计入优化历史。")

        hv = hypervolume(observed)
        gain = hv - previous_hv
        stagnant = stagnant + 1 if gain <= mission.min_gain else 0
        verdict = decide(mission, r, len(jobs), pool, valid, stagnant)
        rounds.append({
            "round": r, "accepted": len(valid), "hypervolume": hv,
            "best_force_nN": max(j["peak_force_nN"] for j in observed),
            "best_strain": max(j["strain"] for j in observed),
            "decision": verdict.explanation, "gain": gain,
        })
        add("Evaluator", r, "核对进度与预算", f"超体积变化 {gain:+.4f}。{verdict.explanation}。")
        previous_hv = hv
        if verdict.terminal:
            break

    if len(jobs) != 6 or sum(j["bo_eligible"] for j in jobs) != 5:
        raise RuntimeError("The tutorial requires six scenarios and exactly one rejection")
    if not jobs[0]["right_censored"] or jobs[1]["right_censored"]:
        raise RuntimeError("The first two plots must contrast boundary and interior maxima")
    return {
        "run_id": RUN, "goal": mission.goal, "simulation": True,
        "origin": "synthetic_teaching_script",
        "disclosure": "静态教学示例。脚本合成曲线与事件，仅检查曲线内容，未执行 DFTB、超算调度或实验。",
        "protocol": mission.protocol, "seed": mission.seed,
        "roles": [{"name": role, "description": desc} for role, desc in ROLES.items()],
        "sources": research["sources"], "rounds": rounds, "jobs": jobs,
        "events": events, "experiments": experiments,
        "stop_reason": rounds[-1]["decision"],
    }


if __name__ == "__main__":
    snapshot = build()
    # One object per line for individual points. Keep the fixture easy to inspect.
    encoded = json.dumps(snapshot, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    content = encoded.replace("},{", "},\n{")
    destination = ROOT / "web" / "snapshot.js"
    destination.write_text(
        "// Synthetic teaching fixture. Generated by examples/build_snapshot.py.\n"
        "window.CK_DATA = " + content + ";\n", encoding="utf-8"
    )
    print(f"{len(snapshot['jobs'])} synthetic examples written to web/snapshot.js")
