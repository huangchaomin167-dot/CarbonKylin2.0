"""Export clearly labelled replay/remote progress without revealing oracle data."""

import json
import os
from pathlib import Path
import tempfile
from html import escape


def _atomic_text(path: Path, content: str):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".report-", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def publish_report(store, directory: str | Path) -> dict:
    """Never publish a pre-lock snapshot: another process may have advanced."""
    with store.locked():
        state = store.load()
        if state is None:
            raise ValueError("No run state to publish")
        write_report(state, directory)
        return state


def write_report(state: dict, directory: str | Path):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    history = state["history"]
    _atomic_text(directory / "convergence.json", json.dumps(history, indent=2, allow_nan=False))
    mode = state["identity"]["mode"]
    replay_mode = mode == "historical_replay_unverified"
    seeded = "initial_observations" in state
    initial = state.get("initial_observations", [])
    prior_remote = sum(str(observation.get("source", "")).startswith("remote_dftb")
                       for observation in initial)
    title = "Historical replay (unverified labels)" if replay_mode else "Remote DFTB observations"
    if seeded:
        title = ("Prior measured baseline + new remote DFTB observations" if prior_remote and not replay_mode
                 else "Historical baseline + " + ("replay observations" if replay_mode else "remote DFTB observations"))
    xvalue = lambda h: h["successful"] - len(initial) if seeded else h["successful"]
    width, height = 800, 430
    left, top, right, bottom = 90, 65, 765, 350
    xmax = max((xvalue(h) for h in history), default=0) or 1
    ymax = max((h["hypervolume"] for h in history), default=0) * 1.1 or 1
    px = lambda x: left + x / xmax * (right - left)
    py = lambda y: bottom - y / ymax * (bottom - top)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
             '<rect width="100%" height="100%" fill="white"/>',
             '<g font-family="Arial, sans-serif" font-size="13" fill="#202830">',
             f'<text x="90" y="28" font-size="19">{title}</text>',
             f'<text x="90" y="48">Strategy: {escape(state["identity"]["config"]["strategy"])}; not evidence of global optimality</text>']
    for i in range(6):
        y = ymax * i / 5
        parts.extend([
            f'<path d="M {left} {py(y):.2f} H {right}" stroke="#e2e5e8"/>',
            f'<text x="80" y="{py(y)+4:.2f}" text-anchor="end">{y:.3g}</text>',
        ])
    for x in sorted({round(xmax * i / 5) for i in range(6)}):
        parts.append(f'<text x="{px(x):.2f}" y="372" text-anchor="middle">{x}</text>')
    parts.append(f'<path d="M {left} {top} V {bottom} H {right}" fill="none" stroke="#202830"/>')
    if history:
        points = " ".join(f'{px(xvalue(h)):.2f},{py(h["hypervolume"]):.2f}' for h in history)
        parts.append(f'<polyline points="{points}" fill="none" stroke="#2366b5" stroke-width="2.5"/>')
        for h in history:
            parts.append(f'<circle cx="{px(xvalue(h)):.2f}" cy="{py(h["hypervolume"]):.2f}" r="4" fill="#2366b5"/>')
    if seeded and not state["evaluations"]:
        message = ("No later historical labels revealed" if replay_mode else
                   "Prior measured baseline only; no new results recovered" if prior_remote else
                   "Historical baseline only; no new results recovered")
        parts.append(f'<text x="110" y="85">{message}</text>')
    xlabel = ("Revealed historical evaluations (baseline at 0)" if replay_mode and seeded else
              "New successful evaluations (prior measured baseline at 0)" if seeded and prior_remote else
              "New successful evaluations (historical baseline at 0)" if seeded else
              "Cumulative successful evaluations (not batch count)")
    parts.extend([f'<text x="425" y="406" text-anchor="middle">{xlabel}</text>',
                  '<text transform="translate(22 210) rotate(-90)" text-anchor="middle">Hypervolume (fixed reference)</text>', '</g></svg>'])
    _atomic_text(directory / "convergence.svg", "\n".join(parts))

    from .bo import pareto_indices
    new_observations = [e["observation"] for e in state["evaluations"] if e["observation"]]
    observations = initial + new_observations
    indices = pareto_indices([(o["peak_force"], o["strain"]) for o in observations])
    candidates = {c["candidate_id"]: c for c in state["identity"]["candidates"]}
    pareto = [dict(observations[i], smiles=candidates[observations[i]["candidate_id"]]["smiles"]) for i in indices]
    _atomic_text(directory / "pareto.json", json.dumps(pareto, ensure_ascii=False, indent=2, allow_nan=False))
    last = history[-1] if history else {}
    counts = [f'- 已回收：{len(state["evaluations"])}；有效：{len(observations)}；失败：{len(state["evaluations"])-len(observations)}',
              f'- 已结束批次：{len(history)}（第 0 批是初始样本）；超体积：{last.get("hypervolume", 0):.8g}']
    if seeded:
        revealed = (f'- 回放揭示：{len(state["evaluations"])}；有效：{len(new_observations)}；隔离：{len(state["evaluations"])-len(new_observations)}'
                    if replay_mode else
                    f'- 本次新回收：{len(state["evaluations"])}；新增有效：{len(new_observations)}；新增失败：{len(state["evaluations"])-len(new_observations)}')
        batch_label = "已揭示批次" if replay_mode else "已结束新批次"
        initial_count = (f'- 初始有效观测：{len(initial)}（历史 {len(initial) - prior_remote}；先前远程实测 {prior_remote}）；'
                         f'此前已计算并排除的候选：{len(state["initial_excluded"])}（含隔离数据，不重复计算）'
                         if prior_remote and not replay_mode else
                         f'- 初始历史有效观测：{len(initial)}；历史已计算并排除的候选：{len(state["initial_excluded"])}（含隔离数据，不重复计算）')
        counts = [initial_count,
                  revealed,
                  f'- 合计有效观测：{len(observations)}；{batch_label}：{sum(h.get("batch_size", 0) > 0 for h in history)}'
                  f'（第 0 点为{"既有观测" if prior_remote and not replay_mode else "历史"}基线）',
                  f'- {"既有观测" if prior_remote and not replay_mode else "历史"}基线超体积：'
                  f'{history[0]["hypervolume"] if history else 0:.8g}；当前超体积：{last.get("hypervolume", 0):.8g}']
    summary = ["# 本轮运行报告", "", f"- 数据来源：`{mode}`", f'- 状态：`{state["status"]}`；停止原因：`{state["stop_reason"]}`',
               f'- 实际策略：`{state["identity"]["config"]["strategy"]}`；固定参考点：`{state["identity"]["config"]["reference"]}`',
               *counts,
               "", "![收敛曲线](convergence.svg)", "", "Pareto 候选保存在 `pareto.json`。预测值不作为真实观测。"]
    if seeded:
        if replay_mode:
            summary += ["", "前缀与后续值都来自原表历史数据；后续标签仅在候选被推荐后揭示。曲线横轴为已揭示的后续有效标签数，纵轴和 Pareto 集包含初始历史观测。"]
        elif prior_remote:
            summary += ["", "先前远程实测已计入起点，不是本次新回收。曲线横轴只计算此运行中新回收的有效 DFTB 标签；历史标签仍只按用户确认使用，未独立核验其逐条物理协议。"]
        else:
            summary += ["", "初始历史数据由用户确认已计算，未在本次重新计算或独立核验；合并统计历史观测与新增远程 DFTB 结果。曲线横轴只计算新增有效观测，纵轴和 Pareto 集包含历史观测。"]
        if not state["evaluations"]:
            if replay_mode:
                summary += ["", "目前只有初始历史基线，尚未揭示后续标签；这不是新 DFTB 计算的收敛证据。"]
            elif prior_remote:
                summary += ["", "目前只有既有观测基线（包含先前远程实测），本次尚未回收新结果；这不是本次新 DFTB 计算的收敛证据。"]
            else:
                summary += ["", "目前只有历史基线，尚未回收任何新结果；这不是新 DFTB 计算的收敛证据，也不代表不存在排队或运行中的作业。"]
    if replay_mode:
        summary += ["", "这是历史数据回放，没有提交新的 DFTB 作业。历史标签未独立核验；曲线只验证软件流程，不证明物理结果有效或 BO 优于随机搜索。"]
    if state.get("terminal_recommendations"):
        summary += ["", "## 预算结束后的 BO 推荐（未提交计算）", "",
                    "以下仅为已观测数据训练得到的下一候选预测；停止原因是预算或轮次，不是物理或统计收敛。"]
        summary += [f'- `{row["candidate_id"]}`；采集分数 `{row["score"]:.8g}`；预测拉力 `{row["predicted_force"]}`；预测应变 `{row["predicted_strain"]}`'
                    for row in state["terminal_recommendations"]]
    _atomic_text(directory / "report.md", "\n".join(summary) + "\n")
    # Publish the readable checkpoint last, after all derived outputs are ready.
    _atomic_text(directory / "state.json", json.dumps(state, indent=2, ensure_ascii=False, allow_nan=False))
