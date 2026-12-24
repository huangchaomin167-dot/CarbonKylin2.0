"""CarbonKylin campaign orchestration, shared by RhinoAI and the offline CLI.

Role policies are deterministic. A role event here is NOT a model response.
No external service is reachable through a Mission or the HTTP request.
"""
from . import __version__, bo
from .hpc import MCPCompute
from .knowledge import Researcher, history
from .lab import Analyst, Characterizer, Manufacturer
from .ledger import Journal, Workspace, data_hash, publish
from .mission import Mission, ROLES, decide
from .quality import evaluate


class Designer:
    def __init__(self, seed_panel, candidates):
        self.observed = list(seed_panel)
        self.remaining = {candidate["id"]: candidate for candidate in candidates}
        self.reserved = {}
        self.rejected = []
        self.revision = 0

    def predict(self, limit, seed):
        return bo.recommend(self.observed, list(self.remaining.values()), limit, seed)

    def allocate(self, limit, seed):
        if self.reserved:
            raise RuntimeError("上批次尚未逐项对账")
        selected = self.predict(limit, seed)
        for item in selected:
            self.reserved[item["id"]] = self.remaining.pop(item["id"])
        if not selected:
            raise RuntimeError("未产生可计算候选")
        return selected

    def ingest(self, jobs):
        """Accept a complete batch atomically. Predictions never become labels."""
        ids = [job["id"] for job in jobs]
        if len(ids) != len(set(ids)) or set(ids) != set(self.reserved):
            raise ValueError("回收结果与本轮清单不一致")
        approved, rejected = [], []
        for job in jobs:
            if self.reserved[job["id"]]["smiles"] != job["smiles"]:
                raise ValueError("回收结构错配")
            if job["bo_eligible"] is not True:
                rejected.append(job["id"])
                continue
            if job["status"] != "accepted" or job["simulation"] is not True:
                raise ValueError("标签来源或验收状态不符")
            observation = {key: job[key] for key in (
                "id", "smiles", "job_id", "peak_force_nN", "strain",
                "right_censored", "bo_eligible", "round", "receipt_sha256")}
            observation.update(origin="simulated_curve", protocol_id="x-90-001")
            approved.append(observation)
        bo.hypervolume(approved)  # require finite, non-negative objectives
        self.observed.extend(approved)
        self.rejected.extend(rejected)
        self.reserved.clear()
        if approved:
            self.revision += 1
        return approved


class MonomerCompute:
    """One ID, one submission. Unknown states stop the run, never resubmit."""
    def __init__(self, journal, mission):
        self.service = MCPCompute(journal.directory)
        self.journal = journal
        self.mission = mission
        self.spent = 0

    def acquire(self, candidate, round_no):
        if self.spent >= self.mission.max_jobs:
            raise RuntimeError("作业预算不足")
        fault = self.mission.fault if self.spent == 0 else "none"
        self.spent += 1
        emit = self.journal.emit
        protocol = self.mission.protocol
        emit("MonomerCompute", round_no, "准备输入",
             f"{candidate['id']} · 生成三维示意坐标、POSCAR、DFTB 模板与受限脚本",
             smiles=candidate["smiles"], fault=fault, protocol=protocol)
        job_id = self.service.submit(candidate, protocol, fault)
        emit("MonomerCompute", round_no, "MCP 提交", f"本地模拟作业 {job_id}",
             job_id=job_id, tool="compute.submit", request=self.service.trace[-1]["id"])
        for _ in range(5):
            status = self.service.poll(job_id)
            emit("MonomerCompute", round_no, "查询状态", f"{candidate['id']} · {status}",
                 job_id=job_id, tool="compute.poll", request=self.service.trace[-1]["id"])
            if status in ("completed", "failed"):
                break
        else:
            raise RuntimeError("轮询上限，保留作业编号等待核对")
        result = self.service.collect(job_id)
        digest = data_hash(result)
        publish(self.journal.directory / f"{job_id}.json", result)
        emit("MonomerCompute", round_no, "回收证据",
             f"退出码 {result['exit_code']}，已回收 {len(result['points'])} 个应变点",
             job_id=job_id, tool="compute.collect", request=self.service.trace[-1]["id"],
             receipt_sha256=digest)
        review = evaluate(self.journal.directory, result, job_id, candidate,
                          protocol, self.mission.peak_policy)
        emit("Evaluator", round_no, "核对曲线", f"{candidate['id']} · {review['reason']}",
             job_id=job_id, receipt_sha256=digest, review=review)
        return {**candidate, "round": round_no, "job_id": job_id,
                "receipt_sha256": digest, "simulation": True, "fault": fault,
                "scheduler_status": status, "exit_code": result["exit_code"],
                "initial": result["initial"], "points": result["points"],
                "artifacts": result["artifacts"], **review}


def validate_sample(jobs, maker, instrument, analyst, journal, round_no):
    if len(maker.by_job) >= maker.limit:
        return None
    # Prefer a non-boundary sample when available. Then inspect prediction error.
    eligible = [job for job in jobs if job["bo_eligible"]]
    if not eligible:
        return None
    chosen = max(eligible, key=lambda j: (
        not j["right_censored"], abs(j["peak_force_nN"] - (j["predicted_force_nN"] or 0))))
    sample = maker.prepare(chosen)
    journal.emit("Manufacturer", round_no, "登记模拟样品", f"{sample.id} → {sample.sample_id}",
                 job_id=sample.job_id, sample_id=sample.sample_id)
    readings = instrument.measure(sample, chosen)
    journal.emit("Characterizer", round_no, "模拟表征", f"同一窗口做 {len(readings)} 次模拟读数",
                 sample_id=sample.sample_id)
    comparison = analyst.compare(chosen, sample, readings)
    journal.emit("Analyst", round_no, "分析偏差",
                 f"模拟测量均值与窗口拉力之差为 {comparison['delta_force_nN']:+.3f} nN",
                 sample_id=sample.sample_id, training_source=False)
    return comparison


def conduct(mission: Mission, journal: Journal):
    plan = mission.plan()
    emit = journal.emit
    emit("Scientist", 0, "制定计划", f"双目标最大化，最多 {plan['max_submissions']} 个模拟作业",
         plan_sha256=data_hash(plan))
    seeds = history()
    if mission.peak_policy == "review_boundary":
        seeds = [row for row in seeds if not row["right_censored"]]
    space = Researcher().assemble(plan, history())
    publish(journal.directory / "space.json", space)
    emit("Researcher", 0, "检索与约束", f"依据 {len(space['sources'])} 条演示规则，"
         f"保留 {len(space['candidates'])} 个未测结构", graph_sha256=data_hash(space))
    designer = Designer(seeds, space["candidates"])
    compute = MonomerCompute(journal, mission)
    maker = Manufacturer(journal.run_id, mission.max_samples)
    instrument, analyst = Characterizer(), Analyst()
    jobs, rounds, experiments = [], [], []
    stagnant = 0
    baseline = previous = bo.hypervolume(seeds)
    for n in range(1, mission.rounds + 1):
        batch = designer.allocate(min(mission.batch_size, mission.max_jobs - compute.spent),
                                  mission.seed + n)
        emit("Designer", n, "BO 推荐", "选中 " + "、".join(c["id"] for c in batch),
             model=bo.STRATEGY, revision=designer.revision, selected=batch,
             observed_count=len(designer.observed), seed=mission.seed + n)
        results = [compute.acquire(candidate, n) for candidate in batch]
        jobs.extend(results)
        observations = designer.ingest(results)
        emit("Designer", n, "观测入账", f"新增 {len(observations)} 条，隔离 "
             f"{len(results)-len(observations)} 条", ids=[row["id"] for row in observations],
             revision=designer.revision)
        comparison = validate_sample(results, maker, instrument, analyst, journal, n)
        if comparison is not None:
            experiments.append(comparison)
        metrics = analyst.batch(results)
        total = bo.hypervolume(designer.observed)
        gain = total - previous
        stagnant = stagnant + 1 if gain <= mission.min_gain else 0
        emit("Analyst", n, "评估本轮", f"累计超体积 {total:.4f}，本轮变化 {gain:+.4f}",
             distribution=metrics)
        verdict = decide(mission, n, compute.spent, designer.remaining, observations, stagnant)
        rounds.append({
            "round": n, "accepted": len(observations), "submitted": len(batch),
            "budget_used": compute.spent, "hypervolume": total, "gain": gain,
            "best_force_nN": max(row["peak_force_nN"] for row in designer.observed),
            "best_strain": max(row["strain"] for row in designer.observed),
            "frontier": [row["id"] for row in bo.pareto_front(designer.observed)],
            "batch_metrics": metrics, "decision": verdict.explanation, "code": verdict.code,
        })
        emit("Evaluator", n, "停止判定", verdict.explanation, decision=verdict.code)
        previous = total
        if verdict.terminal:
            break
    next_batch = []
    if verdict.code in {"round_limit", "budget"} and designer.remaining and observations:
        next_batch = designer.predict(mission.batch_size, mission.seed + n + 1)
        emit("Designer", n, "终末预测", "仅生成下一批建议，未提交新作业",
             submitted=False, selected=next_batch, revision=designer.revision)
    emit("Scientist", n, "归档", verdict.explanation, mode=plan["mode"])
    return journal.finish({
        "schema": "ck.snapshot/2", "version": __version__, "goal": mission.goal,
        "status": "needs_review" if verdict.code == "review" else "completed",
        "stop_reason": verdict.explanation, "stop_code": verdict.code,
        "simulation": True, "controller": plan["controller"], "protocol": plan["protocol"],
        "roles": [{"name": name, "description": desc} for name, desc in ROLES.items()],
        "rounds": rounds, "jobs": jobs, "sources": space["sources"], "experiments": experiments,
        "model": bo.STRATEGY, "history": designer.observed, "initial_hypervolume": baseline,
        "quarantined": designer.rejected, "terminal_predictions": next_batch,
        "terminal_submitted": False, "mcp_trace": compute.service.trace,
        "policy": mission.peak_policy, "plan": plan,
    })


def create_run(workspace: Workspace, mission: Mission, identity=None):
    try:
        journal = workspace.start(mission, identity)
    except FileExistsError:
        if not identity:
            raise
        previous = workspace.load(workspace.run_key(identity))
        if previous.get("plan") != mission.plan():
            raise ValueError("同一计划标识不能改变参数")
        return previous
    try:
        return conduct(mission, journal)
    except Exception as error:
        journal.fail(mission.goal, error)
        raise
