"""Command-line entry points. Remote execution will require explicit config."""

import argparse
import hashlib
import json
from pathlib import Path

from .domain import RunConfig
from .store import StateStore


def _loop_arguments(replay, *, one_step=True):
    replay.add_argument("--data", type=Path, required=True)
    replay.add_argument("--run-dir", type=Path, required=True)
    replay.add_argument("--initial-size", type=int, default=10)
    replay.add_argument("--batch-sizes", type=int, nargs="+", default=[5])
    replay.add_argument("--max-rounds", type=int, default=5)
    replay.add_argument("--max-evaluations", type=int, default=35)
    replay.add_argument("--patience", type=int, default=3)
    replay.add_argument("--epsilon", type=float, default=1e-6)
    replay.add_argument("--seed", type=int, default=42)
    replay.add_argument("--reference", type=float, nargs=2, default=[8., .1])
    replay.add_argument("--strategy", choices=["mean_hvi", "rf_mc_hvi", "gp_ehvi", "random"], default="mean_hvi")
    if one_step:
        replay.add_argument("--one-step", action="store_true", help="Advance one batch only; repeat identical command to resume")


def _live_remote_arguments(command):
    _loop_arguments(command, one_step=False)
    command.add_argument("--new-candidates", type=Path, required=True,
                         help="One-column smiles CSV, disjoint from every historical workbook row")
    command.add_argument("--seed-completed-job", type=Path,
                         help="Prior verified real-job receipt to include as an observed label for the next live BO round")
    command.add_argument("--seed-source-run-dir", type=Path,
                         help="Untouched original Agent run and remote journal for validating the completed-job receipt")
    command.add_argument("--config", type=Path, required=True)
    command.add_argument("--peak-policy", choices=["confirmed_peak", "observed_window_max"],
                         default="confirmed_peak",
                         help="Operational observed-window max accepts a final-step maximum but labels it right-censored")
    command.add_argument("--terminal-recommendation", action="store_true",
                         help="After the last budgeted result, run BO once more to record a forecast without another DFTB submission")
    command.add_argument("--structure-manifest", type=Path)
    command.add_argument("--prepare-structures", action="store_true")
    command.add_argument("--structure-timeout", type=int, default=120)
    command.add_argument("--structure-attempts", type=int, default=3)
    command.add_argument("--candidate-ids", nargs="+")
    command.add_argument("--execute", action="store_true", help="Allow budgeted submission of reviewed new candidates")


def main():
    parser = argparse.ArgumentParser(description="DFTB + BO prototype (historical replay is not real DFTB)")
    sub = parser.add_subparsers(dest="command", required=True)
    inspect = sub.add_parser("inspect", help="Read and audit source data without modifying it")
    inspect.add_argument("--data", type=Path, required=True)
    replay = sub.add_parser("replay", help="Run a hidden-label historical replay")
    _loop_arguments(replay)
    replay.add_argument("--observed-rows", type=int, default=0,
                        help="Use this many leading records as the already-computed baseline; 0 keeps the initial-size demo")
    agent_replay = sub.add_parser("agent-replay", help="Run the LangChain two-tool loop with a scripted offline model, not an LLM")
    _loop_arguments(agent_replay, one_step=False)
    agent_replay.add_argument("--observed-rows", type=int, default=500,
                              help="Initial historical records; later labels stay hidden until selected")
    agent_replay.add_argument("--max-tool-calls", type=int, default=16)
    precheck = sub.add_parser("preflight", help="Read-only remote checks; never submit a job")
    precheck.add_argument("--config", type=Path, required=True)
    structure = sub.add_parser("structure", help="Generate a new POSCAR and SMILES manifest; never overwrite an existing directory")
    structure.add_argument("--smiles", required=True)
    structure.add_argument("--output-dir", type=Path, required=True)
    structure.add_argument("--seed", type=int, default=42)
    structure.add_argument("--max-attempts", type=int, default=3)
    recommend = sub.add_parser("recommend", help="Recommend from user-confirmed initial rows; ignore all later labels")
    recommend.add_argument("--data", type=Path, required=True)
    recommend.add_argument("--observed-rows", type=int, default=500, help="Data records only, excluding the header")
    recommend.add_argument("--batch-size", type=int, default=1)
    recommend.add_argument("--seed", type=int, default=42)
    recommend.add_argument("--reference", type=float, nargs=2, default=[8., .1])
    recommend.add_argument("--strategy", choices=["mean_hvi", "rf_mc_hvi", "gp_ehvi"], default="mean_hvi")
    recommend.add_argument("--output-dir", type=Path, required=True)
    remote = sub.add_parser("remote", help="One asynchronous remote tick with reviewed POSCAR inputs")
    _loop_arguments(remote)
    remote.add_argument("--observed-rows", type=int, default=500,
                        help="Completed historical prefix excluding header; default 500. Explicit 0 starts without history")
    remote.add_argument("--config", type=Path, required=True)
    remote.add_argument("--structure-manifest", type=Path,
                        help="Reviewed structures; in preparation mode may be created/appended after local generation")
    remote.add_argument("--prepare-structures", action="store_true",
                        help="Generate/cache each selected SMILES locally before review and remote submission")
    remote.add_argument("--structure-timeout", type=int, default=120)
    remote.add_argument("--structure-attempts", type=int, default=3)
    remote.add_argument("--candidate-ids", nargs="+", help="Explicitly limit the pool for a small remote acceptance test")
    remote.add_argument("--execute", action="store_true", help="Legacy flag: real submission now requires remote-live and a disjoint candidate CSV")
    live = sub.add_parser("remote-live", help="One real remote tick using all history and a separate uncomputed SMILES CSV")
    _live_remote_arguments(live)
    agent_live = sub.add_parser("agent-remote-live", help="LangChain Agent tick over the real remote tool; scripted model, not an LLM")
    _live_remote_arguments(agent_live)
    agent_live.add_argument("--max-tool-calls", type=int, default=16)
    status = sub.add_parser("status", help="Read saved progress without running tools")
    status.add_argument("--run-dir", type=Path, required=True)
    pilot = sub.add_parser("pilot", help="Submit/poll one exploratory DFTB calculation outside the BO training ledger")
    pilot.add_argument("--data", type=Path, required=True)
    pilot.add_argument("--run-dir", type=Path, required=True)
    pilot.add_argument("--config", type=Path, required=True)
    pilot.add_argument("--candidate-id", required=True)
    pilot.add_argument("--execute", action="store_true")
    close_window = sub.add_parser("close-windowed-round", help="Recheck one completed right-edge DFTB job and run BO again; never submit or rewrite the original ledger")
    close_window.add_argument("--run-dir", type=Path, required=True)
    close_window.add_argument("--config", type=Path, required=True)
    close_window.add_argument("--output-dir", type=Path, required=True)
    completed = sub.add_parser("agent-verified-job", help="Run BO -> one freshly verified completed real DFTB job -> BO without any new submission")
    completed.add_argument("--source-run-dir", type=Path, required=True)
    completed.add_argument("--config", type=Path, required=True)
    completed.add_argument("--run-dir", type=Path, required=True)
    completed.add_argument("--receipt", type=Path,
                           help="Use a previously verified receipt when remote authentication is unavailable; no live Slurm recheck")
    args = parser.parse_args()
    live_command = args.command in ("remote-live", "agent-remote-live")
    remote_command = args.command == "remote" or live_command
    if args.command == "remote" and args.execute:
        parser.error("Legacy remote cannot submit: use remote-live with a disjoint new-candidate CSV")
    if remote_command and not args.prepare_structures and args.structure_manifest is None:
        parser.error("Remote execution requires --structure-manifest or --prepare-structures")
    if remote_command and args.prepare_structures and args.structure_manifest is None:
        args.structure_manifest = args.run_dir / "structure_review.json"
    if args.command == "preflight":
        from .remote import RemoteConfig, RemoteTransportError, preflight
        try:
            result = preflight(RemoteConfig.load(args.config))
        except RemoteTransportError as exc:
            parser.exit(2, f"Remote preflight failed: {exc}\n")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.command == "pilot":
        from .pilot import run_pilot
        print(json.dumps(run_pilot(args.data, args.run_dir, args.config, args.candidate_id,
                                   execute=args.execute), ensure_ascii=False, indent=2))
        return
    if args.command == "close-windowed-round":
        from .window_closure import close_one_windowed_round
        result = close_one_windowed_round(args.run_dir, args.config, args.output_dir)
        print(json.dumps({k: result[k] for k in ("status", "job_id", "observation", "right_censored",
                                                   "hypervolume_before", "hypervolume_after",
                                                   "next_recommendations", "next_dftb_submitted")}, ensure_ascii=False, indent=2))
        return
    if args.command == "agent-verified-job":
        from .completed_job import run_verified_job_agent, validate_local_completed_evidence
        from .window_closure import close_one_windowed_round
        if args.run_dir.exists():
            parser.error("Destination exists; choose a new run directory for an immutable verified-job Agent cycle")
        source_state = json.loads((args.source_run_dir / "state.json").read_text(encoding="utf-8"))
        if args.receipt is None:
            receipt = close_one_windowed_round(args.source_run_dir, args.config, args.run_dir / "evidence")
            evidence_mode = "live_remote_rechecked"
        else:
            from .report import _atomic_text
            receipt = json.loads(args.receipt.read_text(encoding="utf-8"))
            validate_local_completed_evidence(args.source_run_dir, source_state, receipt)
            (args.run_dir / "evidence").mkdir(parents=True, exist_ok=False)
            _atomic_text(args.run_dir / "evidence" / "receipt.json",
                         json.dumps(receipt, ensure_ascii=False, indent=2, allow_nan=False))
            evidence_mode = "prior_verified_receipt_local_checked"
        proof = run_verified_job_agent(source_state, receipt, args.run_dir, evidence_mode)
        print(json.dumps(proof, ensure_ascii=False, indent=2))
        return
    if args.command == "structure":
        from .preparation import prepare_smiles
        result = prepare_smiles(args.smiles, args.output_dir, args.seed, args.max_attempts)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result["status"] != "generated":
            raise SystemExit(2)
        return
    if args.command == "recommend":
        from dataclasses import asdict
        from .bo import make_bo
        from .seed_data import load_seed_data
        from .report import _atomic_text

        if args.output_dir.exists():
            parser.error("Recommendation destination exists; choose a new directory")
        seed_data = load_seed_data(args.data, args.observed_rows)
        if not seed_data.observations:
            parser.error("No valid initial observations; inspect the confirmed prefix")
        bo_tool = make_bo(args.strategy)
        recommendations = bo_tool.recommend(seed_data.candidates, seed_data.observations,
                                              seed_data.excluded, args.batch_size, args.seed, tuple(args.reference))
        lookup = {c.candidate_id: c for c in seed_data.candidates}
        record = {"source": "user_confirmed_historical", "source_sha256": seed_data.source_sha256,
                  "observed_rows": args.observed_rows, "batch_size_requested": args.batch_size,
                  "seed": args.seed, "reference": args.reference,
                  "strategy": args.strategy, "bo_protocol": getattr(bo_tool, "metadata", {}),
                  "quality": seed_data.quality,
                  "warning": "Predictions are not DFTB results. All labels after the confirmed prefix are ignored.",
                  "recommendations": [{**asdict(r), "smiles": lookup[r.candidate_id].smiles,
                                        "source_rows": lookup[r.candidate_id].source_rows} for r in recommendations]}
        record["recommendation_status"] = ("no_remaining_candidates" if not recommendations else
                                            "no_positive_acquisition" if max(r.score for r in recommendations) <= 0 else
                                            "ranked")
        if record["recommendation_status"] == "no_positive_acquisition":
            record["warning"] += " All acquisition scores are zero; seeded tie-breaking is not evidence of improvement or convergence."
        args.output_dir.mkdir(parents=True, exist_ok=False)
        _atomic_text(args.output_dir / "initial_observations.json", json.dumps([asdict(o) for o in seed_data.observations], indent=2, allow_nan=False))
        _atomic_text(args.output_dir / "recommendations.json", json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False))
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return
    if args.command == "status":
        path = args.run_dir / "state.sqlite"
        if not path.is_file():
            parser.error("No existing run at this location")
        store = StateStore(path)
        try:
            state = store.load()
        finally:
            store.close()
        print(json.dumps({k: state[k] for k in ("run_id", "status", "stop_reason", "pending", "history")}, ensure_ascii=False, indent=2))
        return

    from .dataset import load_dataset
    if live_command:
        if (args.seed_completed_job is None) != (args.seed_source_run_dir is None):
            parser.error("--seed-completed-job and --seed-source-run-dir must be supplied together")
        expected_next_candidate = None
        if args.seed_completed_job is not None:
            if args.strategy != "rf_mc_hvi" or args.reference != [8., .1]:
                parser.error("This completed-job continuation requires the original rf_mc_hvi strategy and reference [8, 0.1]")
            from .completed_job import seed_live_from_completed_job
            dataset, args.seed, expected_next_candidate = seed_live_from_completed_job(
                args.data, args.new_candidates, args.seed_source_run_dir, args.seed_completed_job)
            if not (args.run_dir / "state.sqlite").exists():
                from .bo import make_bo
                planned = make_bo(args.strategy).recommend(dataset.candidates, dataset.observations,
                                                            dataset.excluded, 1, (args.seed + 1) % (2**32),
                                                            tuple(args.reference))
                if len(planned) != 1 or planned[0].candidate_id != expected_next_candidate:
                    parser.error("Next BO candidate no longer matches the verified completed-job receipt")
        else:
            from .live_data import load_live_data
            dataset = load_live_data(args.data, args.new_candidates)
        initial_observations, initial_excluded = dataset.observations, dataset.excluded
    elif args.command == "remote" and args.observed_rows != 0:
        from .seed_data import load_seed_data
        dataset = load_seed_data(args.data, args.observed_rows)
        initial_observations, initial_excluded = dataset.observations, dataset.excluded
    else:
        dataset = load_dataset(args.data)
        initial_observations, initial_excluded = [], set()
        if args.command in ("replay", "agent-replay") and args.observed_rows:
            from .seed_data import load_seed_data
            seeded = load_seed_data(args.data, args.observed_rows)
            if seeded.source_sha256 != dataset.source_sha256 or seeded.candidates != dataset.candidates:
                parser.error("Historical baseline and replay labels must come from the same unchanged workbook")
            initial_observations, initial_excluded = seeded.observations, seeded.excluded
    if args.command == "inspect":
        print(json.dumps(dict(dataset.quality, source_sha256=dataset.source_sha256), ensure_ascii=False, indent=2))
        return
    from .bo import make_bo
    from .replay import ReplayDFTB
    from .report import _atomic_text, publish_report
    from .runner import Controller
    config = RunConfig(initial_size=args.initial_size, batch_sizes=tuple(args.batch_sizes), max_rounds=args.max_rounds,
                       max_evaluations=args.max_evaluations, patience=args.patience, epsilon=args.epsilon,
                       seed=args.seed, reference=tuple(args.reference), strategy=args.strategy)
    candidates = dataset.candidates
    source_hash = dataset.source_sha256
    if remote_command:
        from .inputs import load_structure_manifest
        from .remote import RemoteConfig, RemoteDFTB
        if args.candidate_ids:
            if len(set(args.candidate_ids)) != len(args.candidate_ids):
                parser.error("Repeated candidate IDs")
            selected = set(args.candidate_ids)
            if not selected <= {c.candidate_id for c in candidates}:
                parser.error("Unknown candidate ID")
            if selected & initial_excluded:
                parser.error("Requested candidate was already calculated in the historical workbook")
            if live_command and expected_next_candidate is not None and expected_next_candidate not in selected:
                parser.error("Explicit candidate filter excludes the completed-job receipt's next BO recommendation")
            # Keep historical candidates available for model features, but require
            # POSCARs only for the explicitly selected NEW candidate pool.
            candidates = [c for c in candidates if c.candidate_id in selected | initial_excluded]
        mapping = {} if args.prepare_structures else load_structure_manifest(args.structure_manifest,
                                          [c for c in candidates if c.candidate_id not in initial_excluded])
        remote_config = RemoteConfig.load(args.config)
        if args.execute and config.max_evaluations > remote_config.max_jobs:
            parser.error("Controller evaluation budget exceeds the approved remote max_jobs")
        # Bind the run to scientific inputs as well as the source spreadsheet.
        # Prepared mode validates each generated file and its review before use;
        # allow review entries to be appended without replacing controller state.
        manifest_hash = "prepared-on-demand" if args.prepare_structures else hashlib.sha256(args.structure_manifest.read_bytes()).hexdigest()
        source_hash = hashlib.sha256((source_hash + hashlib.sha256(args.config.read_bytes()).hexdigest() + manifest_hash).encode()).hexdigest()
        backend = RemoteDFTB(remote_config, args.run_dir / "remote.sqlite", mapping, allow_submit=args.execute,
                             peak_policy=getattr(args, "peak_policy", "confirmed_peak"))
        if args.prepare_structures:
            from .prepared_remote import PreparedRemoteDFTB
            backend = PreparedRemoteDFTB(backend, args.run_dir / "structures", args.structure_manifest,
                                         seed=args.seed, max_attempts=args.structure_attempts,
                                         timeout_seconds=args.structure_timeout)
    else:
        backend = ReplayDFTB(dataset.replay_results)
    args.run_dir.mkdir(parents=True, exist_ok=True)
    store = StateStore(args.run_dir / "state.sqlite")
    from .prepared_remote import StructureReviewRequired
    try:
        controller = Controller(candidates, config, store, make_bo(config.strategy), backend, source_hash,
                                initial_observations=initial_observations, initial_excluded=initial_excluded,
                                terminal_recommendation=getattr(args, "terminal_recommendation", False))
        if args.command == "agent-remote-live":
            from .agent import AgentSession
            from .offline_model import ScriptedReplayModel
            model = ScriptedReplayModel()
            result = AgentSession(controller, model, max_tool_calls=args.max_tool_calls).invoke()
            state = publish_report(store, args.run_dir)
            trace_path = args.run_dir / "agent_trace.json"
            previous = json.loads(trace_path.read_text()) if trace_path.exists() else {
                "run_id": state["run_id"], "model": model._llm_type, "invocations": []}
            if previous["run_id"] != state["run_id"] or previous["model"] != model._llm_type:
                raise ValueError("Agent trace belongs to another run or model")
            previous["invocations"].append({"agent_status": result["agent_status"],
                                            "error": result["error"], "tool_trace": result["tool_trace"]})
            _atomic_text(trace_path, json.dumps(previous, ensure_ascii=False, indent=2, allow_nan=False))
            _atomic_text(args.run_dir / "data_quality.json", json.dumps(dataset.quality, ensure_ascii=False, indent=2))
            structure_review_needed = any(
                call["result"].get("error_type") == "StructureReviewRequired"
                for call in result["tool_trace"]
            )
            print(json.dumps({"agent_status": result["agent_status"], "stop_reason": state["stop_reason"],
                              "tool_calls": [call["tool"] for call in result["tool_trace"]],
                              "pending": state["pending"] is not None,
                              "requires_structure_review": structure_review_needed,
                              "review_manifest": str(args.structure_manifest) if structure_review_needed else None,
                              "historical_replay_only": False}, ensure_ascii=False))
            if structure_review_needed:
                raise SystemExit(3)
            if result["agent_status"] not in {"stopped", "waiting_for_remote"}:
                raise SystemExit(2)
            return
        if args.command == "agent-replay":
            from .agent import AgentSession
            from .offline_model import ScriptedReplayModel
            model = ScriptedReplayModel()
            result = AgentSession(controller, model, max_tool_calls=args.max_tool_calls).invoke()
            state = publish_report(store, args.run_dir)
            trace_path = args.run_dir / "agent_trace.json"
            previous = json.loads(trace_path.read_text()) if trace_path.exists() else {
                "run_id": state["run_id"], "model": model._llm_type, "invocations": []}
            if previous["run_id"] != state["run_id"] or previous["model"] != model._llm_type:
                raise ValueError("Agent trace belongs to another run or model")
            previous["invocations"].append({"agent_status": result["agent_status"],
                                            "error": result["error"], "tool_trace": result["tool_trace"]})
            _atomic_text(trace_path, json.dumps(previous, ensure_ascii=False, indent=2, allow_nan=False))
            _atomic_text(args.run_dir / "data_quality.json", json.dumps(dataset.quality, ensure_ascii=False, indent=2))
            print(json.dumps({"agent_status": result["agent_status"], "stop_reason": state["stop_reason"],
                              "tool_calls": [call["tool"] for call in result["tool_trace"]],
                              "historical_replay_only": True}, ensure_ascii=False))
            if result["agent_status"] != "stopped":
                raise SystemExit(2)
            return
        while True:
            state = controller.advance()
            state = publish_report(store, args.run_dir)
            print(json.dumps({"status": state["status"], "stop_reason": state["stop_reason"], "last_batch": state["history"][-1] if state["history"] else None}, ensure_ascii=False))
            if remote_command or args.one_step or state["status"] == "stopped" or state["pending"]:
                break
        (args.run_dir / "data_quality.json").write_text(json.dumps(dataset.quality, ensure_ascii=False, indent=2), encoding="utf-8")
    except StructureReviewRequired as exc:
        state = publish_report(store, args.run_dir)
        print(json.dumps({"status": "requires_structure_review", "message": str(exc),
                          "pending": state["pending"], "review_manifest": str(args.structure_manifest)}, ensure_ascii=False))
        raise SystemExit(3)
    finally:
        store.close()


if __name__ == "__main__":
    main()
