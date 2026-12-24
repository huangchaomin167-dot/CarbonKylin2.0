"""Designer 的小规模、双目标贝叶斯优化内核。

只对由 C、N、O 组成的单键直链演示序列定义方向等价性。序列计数核不能
代表一般分子图，环、手性、支链和带电结构需要交给化学工具包另行处理。
这里采用两个独立 GP 和单点 Monte Carlo EHVI，再以批内相似度降权。
没有把一批预测当成真实标签，也没有假定两个目标的误差相关性已经校准。

目标定义固定为给定拉伸窗口中的最大拉力（nN）及其对应应变（小数）。
历史输入应先由质量检查程序验收，不在这里把窗口最大值外推成断裂强度。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from math import exp, fsum, isfinite, sqrt
from random import Random
from statistics import fmean, pstdev
from typing import Iterable, Sequence


STRATEGY = "chain-gp-mc-ehvi-v1"
SAMPLES = 128
NOISE_VARIANCE = 0.0025
Point = tuple[float, float]
Features = dict[str, float]


def _point(row: dict) -> Point:
    coordinates = []
    for field in ("peak_force_nN", "strain"):
        value = row.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"缺少数值型 {field}")
        if not isfinite(value) or value < 0:
            raise ValueError(f"{field} 必须为非负有限值")
        coordinates.append(float(value))
    return coordinates[0], coordinates[1]


def pareto_front(history: list[dict]) -> list[dict]:
    """返回不可同时改善的记录，按拉力递减排列，同值的不同分子都保留。"""
    ordered = sorted(history, key=_point, reverse=True)
    result = []
    best_strain = -1.0
    previous = None
    for row in ordered:
        point = _point(row)
        if point[1] > best_strain or point == previous:
            result.append(dict(row))
            best_strain = point[1]
            previous = point
    return result


def _area(points: Iterable[Point]) -> float:
    # 从最高拉力向左扫描。新增的应变区间只计入一次，避免重叠矩形重复计分。
    upper = 0.0
    rectangles = []
    for force, strain in sorted(points, reverse=True):
        if strain > upper:
            rectangles.append(force * (strain - upper))
            upper = strain
    return fsum(rectangles)


def hypervolume(history: list[dict]) -> float:
    """所有观测矩形相对于固定原点 (0 nN, 0) 的并集面积，不跨协议比较。"""
    return _area(map(_point, history))


def chain_key(smiles: str) -> str:
    """仅对双端没有附加方向标记的演示直链成立。"""
    if not isinstance(smiles, str) or not smiles or set(smiles) - set("CNO"):
        raise ValueError("演示模型只接受 C、N、O 单键直链")
    return min(smiles, smiles[::-1])


def _describe(key: str) -> Features:
    """一到三原子片段、两端组成与链长。没有依赖候选池估计归一化参数。"""
    features = {"length": len(key) / 5.0}
    for size in (1, 2, 3):
        windows = len(key) - size + 1
        counts = Counter()
        for start in range(windows):
            segment = key[start:start + size]
            counts[min(segment, segment[::-1])] += 1
        for name, count in counts.items():
            features[name] = count / windows
    for end in (key[0], key[-1]):
        label = "end_" + end
        features[label] = features.get(label, 0.0) + 0.5
    return features


def _similarity(a: Features, b: Features) -> float:
    distance2 = fsum(
        (a.get(k, 0.0) - b.get(k, 0.0)) ** 2 for k in sorted(a.keys() | b.keys())
    )
    return exp(-0.5 * distance2)


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return fsum(x * y for x, y in zip(a, b))


def _factor(vectors: list[Features]) -> list[list[float]]:
    """分解 K + σ²I = LLᵀ，两个目标复用一个三角矩阵。适合小型演示。"""
    lower = []
    for i, vector in enumerate(vectors):
        row = []
        for j in range(i):
            cross = _similarity(vector, vectors[j])
            row.append((cross - _dot(row, lower[j])) / lower[j][j])
        diagonal = 1.0 + NOISE_VARIANCE - _dot(row, row)
        if diagonal <= 0:
            raise ArithmeticError("协方差矩阵非正定，请核对样本")
        row.append(sqrt(diagonal))
        lower.append(row)
    return lower


def _forward(lower: list[list[float]], values: Iterable[float]) -> list[float]:
    """求解 Lx = values。避免显式矩阵求逆。"""
    x = []
    for row, value in zip(lower, values):
        x.append((value - _dot(row, x)) / row[-1])
    return x


@dataclass(frozen=True)
class _Target:
    mean: float
    scale: float
    whitened: list[float]

    @classmethod
    def fit(cls, lower: list[list[float]], observations: list[float], floor: float):
        mean = fmean(observations)
        # 单样本或常数历史仍需保留探索空间。下限是演示先验，不是测量精度。
        scale = max(pstdev(observations), mean * 0.1, floor)
        y = ((value - mean) / scale for value in observations)
        return cls(mean, scale, _forward(lower, y))

    def posterior(self, projected: list[float]) -> Point:
        mean = self.mean + self.scale * _dot(projected, self.whitened)
        sd = self.scale * sqrt(max(0.0, 1.0 - _dot(projected, projected)))
        return mean, sd


def _draws(seed: int) -> list[Point]:
    # 同一轮共享随机数，让候选排序不依赖输入行序。对偶采样降低积分噪声。
    rng = Random(seed)
    draws = []
    for _ in range(SAMPLES // 2):
        u, v = rng.gauss(0, 1), rng.gauss(0, 1)
        draws.extend(((u, v), (-u, -v)))
    return draws


def _expected_gain(
    front: list[Point], force: Point, strain: Point, draws: list[Point]
) -> float:
    base = _area(front)
    gains = []
    for u, v in draws:
        proposal = (
            max(0.0, force[0] + u * force[1]),
            max(0.0, strain[0] + v * strain[1]),
        )
        gains.append(max(0.0, _area([*front, proposal]) - base))
    return fmean(gains)


def _identify(row: dict, identities: dict[str, str]) -> str:
    identity = row.get("id")
    if not isinstance(identity, str) or not identity.strip():
        raise ValueError("候选必须有非空字符串 id")
    key = chain_key(row.get("smiles"))
    if identities.setdefault(identity, key) != key:
        raise ValueError(f"同一个 id 指向不同结构 {identity}")
    return key


def _prepare(history: list[dict], candidates: list[dict]):
    identities = {}
    observed = {}
    for row in history:
        key = _identify(row, identities)
        if not row.get("bo_eligible", True):
            raise ValueError("历史中包含未获准入模的观测")
        observation = _point(row)
        if observed.setdefault(key, observation) != observation:
            raise ValueError("同一结构含冲突观测，请先核对计算协议或汇总重复测量")
    pool = {}
    for row in candidates:
        key = _identify(row, identities)
        if key in observed:
            continue
        if key not in pool or row["id"] < pool[key]["id"]:
            # 历史回放时即使候选携带答案，也不能将其作为模型特征或预测标签。
            pool[key] = {
                name: value for name, value in row.items()
                if name not in {"peak_force_nN", "strain", "bo_eligible"}
            }
    return observed, pool


def recommend(
    history: list[dict], candidates: list[dict], batch_size: int, seed: int = 42
) -> list[dict]:
    """从未测结构中选择一批，返回可审计预测和排名依据，不更新观测。

    acquisition 是本次选择使用的实际分数。每选出一个结构，其近邻
    在本批后续选择中会被降权。空历史按结构差异冷启动，不伪造先验均值。
    """
    if type(batch_size) is not int or batch_size < 0:
        raise ValueError("批量必须为非负整数")
    observed, pool = _prepare(history, candidates)
    if not pool or not batch_size:
        return []

    features = {key: _describe(key) for key in pool}
    if observed:
        keys = sorted(observed)
        training = [_describe(key) for key in keys]
        lower = _factor(training)
        force_gp = _Target.fit(lower, [observed[k][0] for k in keys], 0.1)
        strain_gp = _Target.fit(lower, [observed[k][1] for k in keys], 0.01)
        front = [_point(row) for row in pareto_front(history)]
        draws = _draws(seed)

    for key, candidate in pool.items():
        if observed:
            projection = _forward(
                lower, (_similarity(features[key], x) for x in training)
            )
            force = force_gp.posterior(projection)
            strain = strain_gp.posterior(projection)
            expected = _expected_gain(front, force, strain, draws)
        else:
            force = strain = (None, None)
            expected = None
        candidate.update(
            predicted_force_nN=force[0], predicted_strain=strain[0],
            std_force_nN=force[1], std_strain=strain[1],
            expected_hvi=expected, strategy=STRATEGY if observed else "chain-maximin",
        )

    selected = []
    chosen = []
    while pool and len(selected) < batch_size:
        for key, candidate in pool.items():
            overlap = max(
                (_similarity(features[key], features[previous]) for previous in chosen),
                default=0.0,
            )
            factor = 1.0 - 0.75 * overlap
            value = candidate["expected_hvi"] if observed else 1.0
            candidate.update(acquisition=value * factor, diversity_factor=factor)
        winner = min(
            pool, key=lambda k: (
                -pool[k]["acquisition"], -pool[k]["diversity_factor"], pool[k]["id"]
            )
        )
        chosen.append(winner)
        selected.append(pool.pop(winner))
    return selected
