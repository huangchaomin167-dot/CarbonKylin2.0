"""Command line for the isolated local demonstration workspace."""
import argparse
import json
from pathlib import Path
import sys

from .audit import audited_summary
from .mission import Mission
from .preview import DEFAULT_PORT, local_workspace, serve
from .workflow import create_run


def parser():
    commands = argparse.ArgumentParser(
        prog="python3 -m carbonkylin",
        description="CarbonKylin2.0 本地模拟，不提交超算作业或实验任务。",
        allow_abbrev=False,
    )
    actions = commands.add_subparsers(dest="command", required=True)
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument("--root", type=Path, default=Path("runs"), help="本地运行根目录，默认 runs/")
    preview = actions.add_parser("serve", help="启动回环地址上的单用户预览", parents=[options])
    preview.add_argument("--port", type=int, default=DEFAULT_PORT, help="只绑定 127.0.0.1")
    audit = actions.add_parser("audit", help="只读复核模拟记录和原始制品", parents=[options])
    audit.add_argument("run_id", help="simulate 输出中的 ck- 开头标识")
    sim = actions.add_parser("simulate", help="生成新的本地模拟记录", parents=[options])
    defaults = Mission()
    sim.add_argument("--goal", default=defaults.goal, help="目标说明，不会解析成计算指令")
    sim.add_argument("--rounds", type=int, default=defaults.rounds)
    sim.add_argument("--batch-size", type=int, default=defaults.batch_size)
    sim.add_argument("--max-jobs", type=int, default=defaults.max_jobs)
    sim.add_argument("--max-samples", type=int, default=defaults.max_samples)
    sim.add_argument("--patience", type=int, default=defaults.patience)
    sim.add_argument("--seed", type=int, default=defaults.seed)
    sim.add_argument("--min-gain", type=float, default=defaults.min_gain)
    sim.add_argument("--target-force-nN", dest="target_force_nN", type=float, help="目标窗口拉力，单位 nN")
    sim.add_argument("--target-strain", type=float, help="与拉力同时指定，0.5 表示 50%%")
    sim.add_argument("--fault", choices=["none", "failed", "missing_step", "unconverged"],
                     default=defaults.fault, help="仅对首个模拟作业注入故障")
    sim.add_argument("--peak-policy", choices=["observed_window_max", "review_boundary"],
                     default=defaults.peak_policy, help="末端最大值使用策略")
    return commands


def main(argv=None):
    options = vars(parser().parse_args(argv))
    command = options.pop("command")
    directory = options.pop("root")
    try:
        workspace = local_workspace(directory)
        if command == "serve":
            serve(workspace, options["port"])
            return 0
        if command == "audit":
            result = audited_summary(workspace, options["run_id"])
        else:
            mission = Mission.parse(options)
            snapshot = create_run(workspace, mission)
            result = {
                "run_id": snapshot["run_id"], "simulation": True,
                "status": snapshot["status"], "stop_reason": snapshot["stop_reason"],
                "rounds": len(snapshot["rounds"]), "jobs": len(snapshot["jobs"]),
                "accepted": sum(job["bo_eligible"] for job in snapshot["jobs"]),
                "samples": len(snapshot["experiments"]),
                "terminal_submitted": snapshot["terminal_submitted"],
            }
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (ValueError, TypeError, OSError, RuntimeError, KeyError, IndexError) as error:
        print(f"本地操作未完成。{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
