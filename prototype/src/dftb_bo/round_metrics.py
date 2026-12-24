"""Read-only round-level reporting from completed historical-replay checkpoints."""

import csv
import json
import math
from pathlib import Path
import re
import sqlite3

import numpy as np


OBJECTIVES = ("peak_force", "strain")
COLORS = {"mean_hvi": "#767676", "random": "#B64342", "gp_ehvi": "#42949E",
          "rf_mc_hvi": "#0F4D92"}
LABELS = {"mean_hvi": "Original RF (mean HVI)", "random": "Random selection",
          "gp_ehvi": "GP-EHVI", "rf_mc_hvi": "RF tree-MC-HVI"}


def _valid(observation):
    return (isinstance(observation, dict)
            and all(isinstance(observation.get(k), (int, float))
                    and math.isfinite(observation[k]) for k in OBJECTIVES)
            and observation["peak_force"] > 0 and observation["strain"] >= 0)


def _stats(values):
    if not values:
        return dict(n=0, mean=None, min=None, q25=None, median=None, q75=None, max=None)
    low, q25, median, q75, high = np.quantile(values, [0, .25, .5, .75, 1])
    return dict(n=len(values), mean=float(np.mean(values)), min=float(low),
                q25=float(q25), median=float(median), q75=float(q75), max=float(high))


def summarize_state(state):
    """Use only revealed labels; preserve empty/failed batches as explicit rounds."""
    if state.get("status") != "stopped" or state.get("pending") is not None:
        raise ValueError("Only completed (stopped, no pending batch) runs can be plotted")
    baseline = state.get("initial_observations", [])
    if any(not _valid(o) for o in baseline):
        raise ValueError("Invalid initial observation")
    baseline_ids = {o["candidate_id"] for o in baseline}
    if len(baseline_ids) != len(baseline):
        raise ValueError("Duplicate initial observations")
    by_round = {int(h["round"]): [] for h in state.get("history", [])}
    by_round.setdefault(0, [])
    for evaluation in state.get("evaluations", []):
        round_index = int(evaluation["round"])
        if round_index not in by_round:
            raise ValueError("Evaluation has no completed history round")
        by_round[round_index].append(evaluation)
    seen = set(baseline_ids)
    cumulative = list(baseline)
    rows = []
    for round_index, evaluations in sorted(by_round.items()):
        valid = []
        failed = invalid = 0
        for evaluation in evaluations:
            cid = evaluation["candidate_id"]
            if cid in seen:
                raise ValueError("Repeated candidate across initial data or batches")
            seen.add(cid)
            if evaluation["status"] != "succeeded":
                failed += 1
            elif not _valid(evaluation.get("observation")):
                invalid += 1
            else:
                observation = evaluation["observation"]
                if observation["candidate_id"] != cid:
                    raise ValueError("Observation candidate mismatch")
                valid.append(observation)
        cumulative.extend(valid)
        batch = [*baseline, *valid] if round_index == 0 else valid
        # initial_excluded includes valid baseline and quarantined historical IDs.
        excluded_baseline = (len(set(state.get("initial_excluded", [])) - baseline_ids)
                             if round_index == 0 else 0)
        rows.append({"round": round_index, "attempted": len(evaluations),
                     "valid": len(batch), "failed": failed, "invalid": invalid,
                     "initial_excluded": excluded_baseline, "observations": batch,
                     "metrics": {k: _stats([o[k] for o in batch]) for k in OBJECTIVES},
                     "cumulative_valid": len(cumulative),
                     "cumulative_best": {k: max((o[k] for o in cumulative), default=None)
                                         for k in OBJECTIVES}})
    return rows


def load_runs(benchmark_dir):
    """SQLite URI read mode avoids StateStore's schema and lock writes."""
    runs = []
    shared_identity = None
    for path in sorted(Path(benchmark_dir).glob("*_seed*/state.sqlite")):
        match = re.fullmatch(r"(.+)_seed(\d+)", path.parent.name)
        if not match:
            continue
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            row = connection.execute("SELECT payload FROM state WHERE id=1").fetchone()
        finally:
            connection.close()
        if row is None:
            raise ValueError(f"Missing state: {path}")
        state = json.loads(row[0])
        identity = state.get("identity")
        if not isinstance(identity, dict) or identity.get("mode") != "historical_replay_unverified":
            raise ValueError(f"Expected a historical replay checkpoint: {path}")
        config = identity.get("config")
        if not isinstance(config, dict) or config.get("strategy") != match[1] or config.get("seed") != int(match[2]):
            raise ValueError(f"Checkpoint strategy/seed does not match its directory: {path}")
        if not identity.get("source_sha256") or not identity.get("candidates"):
            raise ValueError(f"Checkpoint lacks source or candidate identity: {path}")
        comparable = (identity["source_sha256"], identity["candidates"],
                      identity.get("initial_excluded"),
                      {key: value for key, value in config.items() if key not in {"strategy", "seed"}})
        if shared_identity is None:
            shared_identity = comparable
        elif comparable != shared_identity:
            raise ValueError(f"Benchmark checkpoints have different data pools or budgets: {path}")
        runs.append({"strategy": match[1], "seed": int(match[2]),
                     "rounds": summarize_state(state)})
    if not runs:
        raise ValueError("No completed strategy_seedN/state.sqlite runs found")
    seed_sets = {strategy: {run["seed"] for run in runs if run["strategy"] == strategy}
                 for strategy in {run["strategy"] for run in runs}}
    if len({frozenset(seeds) for seeds in seed_sets.values()}) > 1:
        raise ValueError("Compared strategies must have the same seed coverage")
    return runs


def cumulative_summary(runs):
    result = []
    for strategy in sorted({r["strategy"] for r in runs}):
        selected = [r for r in runs if r["strategy"] == strategy]
        round_ids = sorted({row["round"] for run in selected for row in run["rounds"]})
        for round_index in round_ids:
            rows = [row for run in selected for row in run["rounds"] if row["round"] == round_index]
            result.append({"strategy": strategy, "round": round_index, "seeds": len(rows),
                           "metrics": {k: _stats([row["cumulative_best"][k] for row in rows
                                                    if row["cumulative_best"][k] is not None])
                                       for k in OBJECTIVES}})
    return result


def _shared_baseline(runs):
    baselines = [next(row for row in run["rounds"] if row["round"] == 0) for run in runs]
    def signature(row):
        return sorted((o["candidate_id"], o["peak_force"], o["strain"]) for o in row["observations"])
    if any(signature(row) != signature(baselines[0]) for row in baselines[1:]):
        raise ValueError("Benchmarked runs must share the same round-zero baseline")
    return baselines[0]


def _draw(runs, cumulative, output):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D

    baseline = _shared_baseline(runs)
    strategies = sorted({r["strategy"] for r in runs})
    colors = {s: COLORS.get(s, "#0F4D92") for s in strategies}
    style = {"font.family": "DejaVu Sans", "font.size": 10, "axes.spines.top": False,
             "axes.spines.right": False, "axes.linewidth": 1.1, "svg.fonttype": "none",
             "pdf.fonttype": 42, "legend.frameon": False}
    with plt.rc_context(style):
        fig, axes = plt.subplots(2, len(strategies) + 1,
                                 figsize=(3.2 + 4.2 * len(strategies), 8),
                                 squeeze=False, sharey="row",
                                 gridspec_kw={"width_ratios": [.65] + [1] * len(strategies)})
        for objective_index, objective in enumerate(OBJECTIVES):
            axes[objective_index, 0].set_ylabel(f"{objective} (original label units)\nHigher is better")
            for column, strategy in enumerate([None, *strategies]):
                ax = axes[objective_index, column]
                color = "#767676" if strategy is None else colors[strategy]
                selected = ([baseline] if strategy is None else
                            [row for run in runs if run["strategy"] == strategy
                             for row in run["rounds"] if row["round"] > 0])
                rounds = sorted({row["round"] for row in selected})
                means, labels = [], []
                rng = np.random.default_rng(0)
                for round_index in rounds:
                    rows = [row for row in selected if row["round"] == round_index]
                    values = [o[objective] for row in rows for o in row["observations"]]
                    excluded = sum(row["failed"] + row["invalid"] + row["initial_excluded"] for row in rows)
                    labels.append(f"{round_index}\nn={len(values)}\nx={excluded}")
                    means.append(float(np.mean(values)) if values else np.nan)
                    if not values:
                        continue
                    boxes = ax.boxplot([values], positions=[round_index], widths=.5,
                                       patch_artist=True, showfliers=False, manage_ticks=False,
                                       medianprops={"color": "#272727", "linewidth": 1.4})
                    boxes["boxes"][0].set(facecolor=color, alpha=.17, edgecolor=color)
                    ax.scatter(round_index + rng.uniform(-.17, .17, len(values)), values,
                               s=7, color=color, alpha=.20, linewidths=0)
                ax.plot(rounds, means, "D-", color=color, markersize=5, linewidth=2)
                ax.set_xticks(rounds, labels)
                ax.set_xlabel("Round (pooled selections across seeds)" if strategy else "Initial known data")
                ax.grid(axis="y", color="#E5E5E5", linewidth=.6)
                ax.set_axisbelow(True)
                if objective_index == 0:
                    ax.set_title("Shared baseline (shown once)" if strategy is None
                                 else LABELS.get(strategy, strategy))
        fig.suptitle("Historical replay: outcomes of each selected batch", fontsize=16)
        fig.legend(handles=[Line2D([], [], marker="D", color="#272727", label="Batch mean"),
                            Line2D([], [], marker="o", linestyle="", color="#767676", label="Revealed outcomes")],
                   loc="upper center", bbox_to_anchor=(.5, .945), ncol=2)
        fig.text(.5, .015, "Boxes: median and 25–75% range; whiskers: 1.5 IQR. Repeated selections across seeds are counted.\n"
                 "n = valid outcomes; x = failed / invalid / excluded. Batch means may fall during exploration.", ha="center", fontsize=9)
        fig.tight_layout(rect=(0, .07, 1, .89))
        for suffix in ("svg", "png"):
            fig.savefig(output / f"round_distributions.{suffix}", dpi=300, facecolor="white")
        plt.close(fig)

        fig, axes = plt.subplots(1, 2, figsize=(12, 5.3))
        for ax, objective in zip(axes, OBJECTIVES):
            for strategy in strategies:
                rows = [r for r in cumulative if r["strategy"] == strategy]
                x = [r["round"] for r in rows]
                values = [r["metrics"][objective] for r in rows]
                ax.plot(x, [v["mean"] for v in values], "o-", color=colors[strategy],
                        label=LABELS.get(strategy, strategy), linewidth=2, markersize=4)
                ax.fill_between(x, [v["q25"] if v["q25"] is not None else np.nan for v in values],
                                [v["q75"] if v["q75"] is not None else np.nan for v in values],
                                color=colors[strategy], alpha=.16)
            ax.set(xlabel="Completed round (0 = shared initial data)",
                   ylabel=f"Best {objective} so far (original label units)")
            ax.set_xticks(sorted({r["round"] for r in cumulative}))
            ax.grid(axis="y", color="#E5E5E5", linewidth=.6)
        axes[0].legend(fontsize=9)
        fig.suptitle("Historical replay: cumulative best — mean and IQR across seeds", fontsize=14)
        fig.text(.5, .02, "Each objective is maximized separately; the two best values may belong to different molecules.\n"
                 "A rising best-so-far curve alone does not establish convergence or improvement over random.", ha="center", fontsize=9)
        fig.tight_layout(rect=(0, .10, 1, .93))
        for suffix in ("svg", "png"):
            fig.savefig(output / f"cumulative_best.{suffix}", dpi=300, facecolor="white")
        plt.close(fig)


def export_round_metrics(benchmark_dir, output_dir=None):
    runs = load_runs(benchmark_dir)
    _shared_baseline(runs)
    cumulative = cumulative_summary(runs)
    output = Path(output_dir) if output_dir else Path(benchmark_dir) / "round_outcomes"
    output.mkdir(parents=True, exist_ok=True)
    report = {"scope": "historical replay; revealed observations only",
              "units": "original label units; physical units not independently verified",
              "distribution": "pooled batch selections across seeds; repeated molecules can recur across seeds",
              "runs": runs, "cumulative_summary": cumulative}
    (output / "round_metrics.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    flat = []
    for run in runs:
        for row in run["rounds"]:
            record = {"strategy": run["strategy"], "seed": run["seed"],
                      **{k: row[k] for k in ("round", "attempted", "valid", "failed", "invalid", "initial_excluded", "cumulative_valid")}}
            for objective in OBJECTIVES:
                record.update({f"{objective}_{k}": v for k, v in row["metrics"][objective].items()})
                record[f"{objective}_cumulative_best"] = row["cumulative_best"][objective]
            flat.append(record)
    with (output / "round_stats.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(flat[0]))
        writer.writeheader()
        writer.writerows(flat)
    _draw(runs, cumulative, output)
    return output
