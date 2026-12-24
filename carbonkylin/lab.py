"""Offline sample custody, repeatability and cross-domain comparisons.

These examples represent a hypothetical measurement in the SAME coordinate
and units as the simulation window. Do not directly compare single-molecule
force in nN to fibre tenacity, stress or macroscopic strain at rupture.
"""

from dataclasses import asdict, dataclass
from hashlib import sha256
from math import isfinite
from statistics import fmean, stdev


@dataclass(frozen=True)
class Sample:
    sample_id: str
    id: str
    smiles: str
    job_id: str
    run_id: str
    batch: int
    method: str = "demo-window-x-90"
    state: str = "prepared_simulation"


@dataclass(frozen=True)
class Measurement:
    sample_id: str
    replicate: int
    force_nN: float
    strain: float
    method: str = "demo-window-x-90"
    simulation: bool = True


class Manufacturer:
    """A sample is scoped to a run. Duplicate requests reuse its identifier."""
    def __init__(self, run_id, limit):
        self.run_id = run_id
        self.limit = limit
        self.by_job = {}

    def prepare(self, job):
        if not (job.get("bo_eligible") is True and job.get("simulation") is True):
            raise ValueError("缺少通过审核的模拟计算单")
        key = job["job_id"]
        if key in self.by_job:
            sample = self.by_job[key]
            if (sample.id, sample.smiles) != (job["id"], job["smiles"]):
                raise ValueError("已登记的作业与样品冲突")
            return sample
        if len(self.by_job) >= self.limit:
            raise ValueError("样品预算已用完")
        sample = Sample(f"{self.run_id}-S{len(self.by_job)+1:02d}",
                        job["id"], job["smiles"], key, self.run_id, job["round"])
        self.by_job[key] = sample
        return sample


class Characterizer:
    """An explicitly synthetic instrument with three replicates per sample."""
    def measure(self, sample, job):
        if (sample.job_id, sample.id, sample.smiles) != (
                job["job_id"], job["id"], job["smiles"]):
            raise ValueError("样品与计算身份不一致")
        if sample.state != "prepared_simulation" or job.get("simulation") is not True:
            raise ValueError("仅支持制备完成的演示样品")
        # Model small systematic and replicate effects only to populate the UI.
        # Never feed these values into BO as independent observations.
        code = sha256(sample.smiles.encode("ascii")).digest()
        bias = (code[0] / 255 - 0.5) * 0.14
        shift = (code[1] / 255 - 0.5) * 0.04
        return [
            Measurement(sample.sample_id, n,
                        round(job["peak_force_nN"] * (1 + bias + delta), 6),
                        round(min(0.9, max(0, job["strain"] + shift + delta)), 6))
            for n, delta in enumerate((-0.005, 0.0, 0.005), 1)
        ]


def distribution(values):
    values = sorted(values)
    if not values:
        return {"n": 0, "mean": None, "sd": None, "min": None, "max": None, "values": []}
    return {"n": len(values), "mean": fmean(values), "min": values[0],
            "max": values[-1], "values": values,
            "sd": stdev(values) if len(values) > 1 else None}


class Analyst:
    def compare(self, job, sample, measurements):
        if not job["bo_eligible"] or job["simulation"] is not True:
            raise ValueError("计算观测没有通过审核")
        if (job["id"], job["job_id"], job["smiles"]) != (
                sample.id, sample.job_id, sample.smiles):
            raise ValueError("样品链条不完整")
        if sample.method != "demo-window-x-90" or sorted(
                m.replicate for m in measurements) != [1, 2, 3]:
            raise ValueError("方法不一致或重复测量编号缺失")
        for m in measurements:
            if m.sample_id != sample.sample_id or m.method != sample.method or m.simulation is not True:
                raise ValueError("表征记录来自其他样品或协议")
            if not (isfinite(m.force_nN) and isfinite(m.strain)
                    and m.force_nN >= 0 and 0 <= m.strain <= 0.9):
                raise ValueError("表征读数超出范围")
        force = distribution(m.force_nN for m in measurements)
        strain = distribution(m.strain for m in measurements)
        return {
            **asdict(sample), "simulation": True,
            "replicates": [asdict(m) for m in measurements],
            "measured_force_nN": force["mean"], "measured_strain": strain["mean"],
            "sd_force_nN": force["sd"], "sd_strain": strain["sd"],
            "delta_force_nN": force["mean"] - job["peak_force_nN"],
            "delta_strain": strain["mean"] - job["strain"],
            "right_censored": job["right_censored"],
            "comparison": "simulated_window_only", "training_source": False,
        }

    @staticmethod
    def batch(jobs):
        verified = [job for job in jobs if job["bo_eligible"]]
        return {
            "force": distribution(j["peak_force_nN"] for j in verified),
            "strain": distribution(j["strain"] for j in verified),
            "right_censored_count": sum(j["right_censored"] for j in verified),
            "excluded": [j["id"] for j in jobs if not j["bo_eligible"]],
            "force_error": distribution(j["peak_force_nN"] - j["predicted_force_nN"]
                                        for j in verified if j["predicted_force_nN"] is not None),
        }
