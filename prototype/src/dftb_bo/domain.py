"""Small, serializable contracts shared by tools and the controller."""

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class Candidate:
    candidate_id: str
    smiles: str
    source_rows: tuple[int, ...] = ()


@dataclass(frozen=True)
class Observation:
    candidate_id: str
    peak_force: float
    strain: float
    source: str

    def __post_init__(self):
        if not all(math.isfinite(v) for v in (self.peak_force, self.strain)):
            raise ValueError("Observation metrics must be finite")


@dataclass(frozen=True)
class Recommendation:
    candidate_id: str
    score: float
    predicted_force: float | None = None
    predicted_strain: float | None = None


@dataclass(frozen=True)
class Evaluation:
    candidate_id: str
    status: str
    observation: Observation | None = None
    error: str | None = None
    job_id: str | None = None

    def __post_init__(self):
        if self.status not in {"succeeded", "failed"}:
            raise ValueError("An evaluation must be terminal")
        if (self.status == "succeeded") != (self.observation is not None):
            raise ValueError("Only successful evaluations contain observations")
        if self.observation and self.observation.candidate_id != self.candidate_id:
            raise ValueError("Observation candidate mismatch")


@dataclass(frozen=True)
class RunConfig:
    initial_size: int = 10
    batch_sizes: tuple[int, ...] = (5,)
    max_rounds: int = 5
    max_evaluations: int = 35
    patience: int = 3
    epsilon: float = 1e-6
    seed: int = 42
    reference: tuple[float, float] = (8.0, 0.10)
    strategy: str = "mean_hvi"

    def __post_init__(self):
        if type(self.seed) is not int or not 0 <= self.seed < 2**32:
            raise ValueError("seed must be an integer in [0, 2**32)")
        for value in (self.initial_size, self.max_rounds, self.max_evaluations, self.patience, *self.batch_sizes):
            if type(value) is not int or value <= 0:
                raise ValueError("Sizes, rounds and patience must be positive integers")
        if not self.batch_sizes:
            raise ValueError("At least one BO batch size is required")
        if len(self.reference) != 2 or not all(math.isfinite(x) for x in self.reference):
            raise ValueError("A finite two-dimensional reference is required")
        if not math.isfinite(self.epsilon) or self.epsilon < 0:
            raise ValueError("epsilon must be finite and nonnegative")
        if self.strategy not in {"mean_hvi", "rf_mc_hvi", "gp_ehvi", "random"}:
            raise ValueError("Unknown BO strategy")

    def size_for_round(self, round_index: int) -> int:
        """Round zero is the seed batch; max_rounds counts BO rounds after it."""
        if round_index == 0:
            return self.initial_size
        return self.batch_sizes[min(round_index - 1, len(self.batch_sizes) - 1)]
