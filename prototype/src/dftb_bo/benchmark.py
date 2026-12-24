"""Paired, fixed-budget historical BO versus random-selection benchmark."""

import json
from pathlib import Path
from statistics import mean, median

from .bo import hypervolume, make_bo
from .dataset import load_dataset
from .domain import RunConfig
from .replay import ReplayDFTB
from .report import _atomic_text
from .runner import Controller
from .seed_data import load_seed_data
from .store import StateStore


def _auc(history: list[dict]) -> float:
    """Budget-normalized area under HV versus attempted post-baseline queries."""
    budget = history[-1]["submitted"]
    if budget <= 0:
        raise ValueError("Benchmark made no post-baseline queries")
    return sum((right["submitted"] - left["submitted"]) *
               (left["hypervolume"] + right["hypervolume"]) / 2
               for left, right in zip(history, history[1:])) / budget


def _plot(results: list[dict], oracle: float, output: Path, bo_strategy: str) -> None:
    width, height = 850, 500
    left, right, top, bottom = 86, 810, 60, 411
    xs = sorted({point["submitted"] for run in results for point in run["history"]})
    ymax = max(oracle, *(point["hypervolume"] for run in results for point in run["history"])) * 1.06
    ymin = min(point["hypervolume"] for run in results for point in run["history"]) * .96
    if ymax <= ymin:
        ymax = ymin + 1
    px = lambda x: left + (right - left) * x / xs[-1]
    py = lambda y: bottom - (bottom - top) * (y - ymin) / (ymax - ymin)
    label = {"gp_ehvi": "GP-EHVI", "mean_hvi": "Random Forest mean-HVI",
             "rf_mc_hvi": "Random Forest tree-MC-HVI"}[bo_strategy]
    colors = {bo_strategy: "#1b5ea8", "random": "#d07b1c"}
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
             '<rect width="100%" height="100%" fill="white"/>',
             '<g font-family="Arial, sans-serif" fill="#1f2937">',
             f'<text x="86" y="28" font-size="20">Historical BO benchmark: {label} vs random</text>',
             '<text x="86" y="48" font-size="12">Same first 500 records, candidate pool, query batches and budget; historical labels only</text>']
    for i in range(6):
        value = ymin + (ymax - ymin) * i / 5
        y = py(value)
        parts += [f'<path d="M {left} {y:.2f} H {right}" stroke="#e6e9ef"/>',
                  f'<text x="77" y="{y+4:.2f}" text-anchor="end" font-size="12">{value:.2f}</text>']
    for x in xs:
        parts.append(f'<text x="{px(x):.2f}" y="433" text-anchor="middle" font-size="12">{x}</text>')
    parts.append(f'<path d="M {left} {top} V {bottom} H {right}" fill="none" stroke="#455163"/>')
    oracle_y = py(oracle)
    parts += [f'<path d="M {left} {oracle_y:.2f} H {right}" stroke="#697586" stroke-dasharray="5 4"/>',
              f'<text x="{left+8}" y="{oracle_y-5:.2f}" font-size="11">Full-table HV (retrospective ceiling)</text>']
    for strategy in colors:
        runs = [run for run in results if run["strategy"] == strategy]
        for run in runs:
            points = " ".join(f'{px(point["submitted"]):.2f},{py(point["hypervolume"]):.2f}'
                              for point in run["history"])
            parts.append(f'<polyline points="{points}" fill="none" stroke="{colors[strategy]}" stroke-opacity=".16" stroke-width="1.2"/>')
        averages = [mean(run["history"][i]["hypervolume"] for run in runs)
                    for i in range(len(xs))]
        points = " ".join(f'{px(x):.2f},{py(value):.2f}' for x, value in zip(xs, averages))
        parts.append(f'<polyline points="{points}" fill="none" stroke="{colors[strategy]}" stroke-width="3"/>')
        for x, value in zip(xs, averages):
            parts.append(f'<circle cx="{px(x):.2f}" cy="{py(value):.2f}" r="3.5" fill="{colors[strategy]}"/>')
    parts += ['<path d="M 91 462 H 123" stroke="#1b5ea8" stroke-width="3"/>',
              f'<text x="130" y="466" font-size="12">{label} mean; faint lines = seeds</text>',
              '<path d="M 388 462 H 420" stroke="#d07b1c" stroke-width="3"/>',
              '<text x="427" y="466" font-size="12">Random mean; faint lines = seeds</text>',
              '<text x="448" y="489" text-anchor="middle" font-size="13">Attempted candidates after the 500-record baseline</text>',
              '<text transform="translate(20 235) rotate(-90)" text-anchor="middle" font-size="13">Two-objective hypervolume</text>',
              '</g></svg>']
    _atomic_text(output, "\n".join(parts))


def run_benchmark(data_path: Path, output_dir: Path, *, observed_rows: int = 500,
                  seeds=range(10), batch_sizes=(5, 10, 15, 20, 25),
                  reference=(8.0, .1), bo_strategy: str = "gp_ehvi") -> dict:
    """Reveal labels only through ReplayDFTB after each chosen batch."""
    seeds = tuple(seeds)
    if not seeds or len(seeds) != len(set(seeds)) or any(type(seed) is not int for seed in seeds):
        raise ValueError("Benchmark seeds must be nonempty, unique integers")
    if bo_strategy not in {"gp_ehvi", "mean_hvi", "rf_mc_hvi"}:
        raise ValueError("Benchmark BO strategy must be gp_ehvi, mean_hvi or rf_mc_hvi")
    if output_dir.exists():
        raise ValueError("Benchmark output directory already exists")
    full = load_dataset(data_path)
    baseline = load_seed_data(data_path, observed_rows)
    if baseline.source_sha256 != full.source_sha256 or baseline.candidates != full.candidates:
        raise ValueError("Baseline and hidden labels must come from the same unchanged workbook")
    if not baseline.observations or not set(baseline.excluded) < {c.candidate_id for c in full.candidates}:
        raise ValueError("Benchmark requires a nonempty baseline and a later candidate pool")
    budget = sum(batch_sizes)
    oracle = hypervolume([(result.observation.peak_force, result.observation.strain)
                          for result in full.replay_results.values() if result.status == "succeeded"], reference)
    output_dir.mkdir(parents=True, exist_ok=False)
    results = []
    for strategy in (bo_strategy, "random"):
        for seed in seeds:
            config = RunConfig(batch_sizes=tuple(batch_sizes), max_rounds=len(batch_sizes),
                               max_evaluations=budget, patience=len(batch_sizes) + 1,
                               seed=seed, reference=tuple(reference), strategy=strategy)
            run_dir = output_dir / f"{strategy}_seed{seed}"
            run_dir.mkdir()
            store = StateStore(run_dir / "state.sqlite")
            try:
                controller = Controller(full.candidates, config, store, make_bo(strategy),
                                        ReplayDFTB(full.replay_results), full.source_sha256,
                                        initial_observations=baseline.observations,
                                        initial_excluded=baseline.excluded)
                while True:
                    state = controller.advance()
                    if state["status"] == "stopped":
                        break
                    if state["pending"] is not None:
                        raise RuntimeError("Historical replay unexpectedly remained pending")
                history = state["history"]
                if len(history) != len(batch_sizes) + 1 or len(state["evaluations"]) != budget:
                    raise RuntimeError("Benchmark did not complete the fixed query budget")
                results.append({"strategy": strategy, "seed": seed, "history": history,
                                "final_hv": history[-1]["hypervolume"], "auc_hv": _auc(history),
                                "valid_new": sum(item["observation"] is not None for item in state["evaluations"]),
                                "stop_reason": state["stop_reason"]})
            finally:
                store.close()
    bo = {run["seed"]: run for run in results if run["strategy"] == bo_strategy}
    random = {run["seed"]: run for run in results if run["strategy"] == "random"}
    summary = {"source_sha256": full.source_sha256, "observed_rows": observed_rows,
               "bo_strategy": bo_strategy,
               "historical_valid_baseline": len(baseline.observations),
               "later_unique_candidates": len(full.candidates) - len(baseline.excluded),
               "budget": budget, "batch_sizes": list(batch_sizes), "seeds": list(seeds),
               "reference": list(reference), "full_table_hv": oracle,
               "bo_final_mean": mean(run["final_hv"] for run in bo.values()),
               "random_final_mean": mean(run["final_hv"] for run in random.values()),
               "bo_final_median": median(run["final_hv"] for run in bo.values()),
               "random_final_median": median(run["final_hv"] for run in random.values()),
               "bo_auc_mean": mean(run["auc_hv"] for run in bo.values()),
               "random_auc_mean": mean(run["auc_hv"] for run in random.values()),
               "bo_wins": sum(bo[seed]["final_hv"] > random[seed]["final_hv"] for seed in seeds),
               "random_wins": sum(random[seed]["final_hv"] > bo[seed]["final_hv"] for seed in seeds),
               "ties": sum(random[seed]["final_hv"] == bo[seed]["final_hv"] for seed in seeds),
               "runs": results,
               "warning": "The later pool was preselected by an earlier BO process; this retrospective test is not an unbiased prospective performance estimate."}
    _atomic_text(output_dir / "summary.json", json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False))
    _plot(results, oracle, output_dir / "comparison.svg", bo_strategy)
    rows = [f"| {seed} | {bo[seed]['final_hv']:.6f} | {random[seed]['final_hv']:.6f} |"
            for seed in seeds]
    label = {"gp_ehvi": "GP-EHVI", "mean_hvi": "Random Forest mean-HVI",
             "rf_mc_hvi": "Random Forest tree-MC-HVI"}[bo_strategy]
    report = ["# 本地 BO 历史回放对照", "",
              f"前 {observed_rows} 条作已知起点（{len(baseline.observations)} 条当前规则下可用）；后续 {summary['later_unique_candidates']} 个不同 SMILES 作候选池。",
              f"两种策略使用相同批量 {list(batch_sizes)}、每次最多 {budget} 个候选、相同种子集合 {list(seeds)}。后续性能仅在对应候选被选中后揭示。",
              "", "![BO 与随机对照](comparison.svg)", "",
              f"- {label}：最终 HV 均值 {summary['bo_final_mean']:.6f}，中位数 {summary['bo_final_median']:.6f}；平均曲线面积 {summary['bo_auc_mean']:.6f}。",
              f"- 随机：最终 HV 均值 {summary['random_final_mean']:.6f}，中位数 {summary['random_final_median']:.6f}；平均曲线面积 {summary['random_auc_mean']:.6f}。",
              f"- 配对种子：{label} 胜 {summary['bo_wins']} 次，随机胜 {summary['random_wins']} 次，持平 {summary['ties']} 次。",
              f"- 全表结果的 HV 为 {oracle:.6f}，只表示本表候选池内的事后上限。",
              "", f"| 种子 | {label} 最终 HV | 随机最终 HV |", "| ---: | ---: | ---: |", *rows,
              "", "这是历史标签上的反事实回放，没有运行新的 DFTB。若后续候选池已由历史 BO 流程筛选，则可能存在选择偏差；本对照不证明策略对未知分子更优。",
              "双目标 HV 使用固定参考点，不能表示存在唯一最优 SMILES。线条变平只能表示当前预算下该指标未提高，不能证明全局收敛。"]
    _atomic_text(output_dir / "report.md", "\n".join(report) + "\n")
    return summary
