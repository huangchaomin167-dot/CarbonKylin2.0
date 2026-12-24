"""Scientist compiles an explicit, bounded research question into a role plan.

Free text is a title. Only typed fields change the scientific contract.
The tiny rule engine does not impersonate an LLM or parse arbitrary units.
"""

from dataclasses import asdict, dataclass, fields
from math import isfinite
from typing import Optional


DEFAULT_GOAL = "筛选兼顾窗口最大拉力和对应应变的双端基单体"
ROLES = {
    "Scientist": "明确性能目标、预算和停止条件，签发每轮计划",
    "Researcher": "关联知识条目与结构规则，给出有来源的候选池",
    "Designer": "拟合双目标代理模型，推荐下一批结构并登记有效观测",
    "MonomerCompute": "生成计算输入，提交、跟踪并回收单体拉伸记录",
    "Manufacturer": "为待验证结构分配样品编号，记录制备批次",
    "Characterizer": "核对样品和量纲，记录重复测量及其离散度",
    "Analyst": "对齐计算与模拟测量，分析误差和每轮的性能分布",
    "Evaluator": "核对原始证据及入模范围，按进展和预算判断是否继续",
}


@dataclass(frozen=True)
class Mission:
    goal: str = DEFAULT_GOAL
    rounds: int = 3
    batch_size: int = 2
    max_jobs: int = 20
    max_samples: int = 3
    patience: int = 3
    min_gain: float = 0.0001
    seed: int = 42
    fault: str = "none"
    target_force_nN: Optional[float] = None
    target_strain: Optional[float] = None
    # The history in knowledge.py is tied to the exact window below.
    # Supporting another protocol requires a separate history partition.
    peak_policy: str = "observed_window_max"

    def __post_init__(self):
        if not isinstance(self.goal, str) or not 1 <= len(self.goal.strip()) <= 180:
            raise ValueError("目标说明需要 1 至 180 个字符")
        bounds = {
            "rounds": (1, 5), "batch_size": (1, 4), "max_jobs": (1, 20),
            "max_samples": (0, 5), "patience": (1, 5), "seed": (0, 2147483647)
        }
        for key, (lo, hi) in bounds.items():
            value = getattr(self, key)
            if type(value) is not int or not lo <= value <= hi:
                raise ValueError(f"{key} 需要 {lo} 至 {hi} 之间的整数")
        if self.fault not in ("none", "failed", "missing_step", "unconverged"):
            raise ValueError("未知的演示故障")
        if self.peak_policy not in ("observed_window_max", "review_boundary"):
            raise ValueError("未知的窗口策略")
        if (self.target_force_nN is None) != (self.target_strain is None):
            raise ValueError("双目标阈值需要成对给出")
        for key in ("min_gain", "target_force_nN", "target_strain"):
            value = getattr(self, key)
            if value is None and key.startswith("target_"):
                continue
            if type(value) not in (float, int) or not isfinite(value) or value < 0:
                raise ValueError(f"{key} 需要非负有限数值")
        if self.target_strain is not None and self.target_strain > 0.9:
            raise ValueError("目标应变超出计算窗口，请使用小数")

    @classmethod
    def parse(cls, payload):
        if not isinstance(payload, dict):
            raise ValueError("请求必须是 JSON 对象")
        extras = set(payload) - {field.name for field in fields(cls)}
        if extras:
            raise ValueError("请求包含未注册的参数")
        return cls(**payload)

    @property
    def protocol(self):
        return {"steps": 90, "increment": 0.01, "axis": "x"}

    def plan(self):
        return {
            "schema": "ck.mission/2",
            "mode": "offline_simulation",
            "controller": "rule_based",
            "config": asdict(self),
            "objectives": [
                {"field": "peak_force_nN", "direction": "max", "unit": "nN"},
                {"field": "strain", "direction": "max", "unit": "fraction"},
            ],
            "protocol": self.protocol,
            "max_submissions": min(self.max_jobs, self.batch_size * self.rounds),
            "fault_scope": "first_job_only",
            "candidate_family": "hydroxy_amino_chains",
            "reference_point": [0, 0],
        }


@dataclass(frozen=True)
class Verdict:
    code: str
    explanation: str

    @property
    def terminal(self):
        return self.code != "continue"


def decide(mission, round_no, spent, available, observations, stagnant):
    """A target must be achieved by the same observation in the current batch."""
    if not observations:
        return Verdict("review", "本轮无可入模结果，暂停并检查证据")
    if mission.target_force_nN is not None:
        for row in observations:
            if (row["peak_force_nN"] >= mission.target_force_nN
                    and row["strain"] >= mission.target_strain):
                return Verdict("target", f"{row['id']} 在规定窗口内同时满足两项目标")
    if spent >= mission.max_jobs:
        return Verdict("budget", "已到作业预算，失败作业也计入额度")
    if not available:
        return Verdict("exhausted", "候选池已用完")
    if stagnant >= mission.patience:
        return Verdict("plateau", f"连续 {stagnant} 轮超体积增量未超过阈值")
    if round_no >= mission.rounds:
        return Verdict("round_limit", "已到计划轮次上限")
    return Verdict("continue", "用本轮通过审核的数据更新模型，继续推荐")
