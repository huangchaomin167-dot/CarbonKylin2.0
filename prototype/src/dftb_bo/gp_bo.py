"""Prototype independent-GP Monte Carlo EHVI (not joint batch qEHVI).

The fixed, high-dimensional kernel is a heuristic, not a calibrated physical
uncertainty model. Only completed observations are used to fit preprocessing.
"""

import hashlib
import json
import math
from pathlib import Path
import random

import numpy as np
import rdkit
import sklearn
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import RBF
from sklearn.preprocessing import StandardScaler

from .bo import _points, molecular_features
from .domain import Candidate, Observation, Recommendation


def sample_hvi(samples, points, reference=(8.0, 0.1)) -> np.ndarray:
    """Vectorized individual 2-D maximization HVI, with arbitrary leading axes.

    Integrate each sample's rectangle above the observed staircase. Dominated
    points, duplicate x coordinates, and points below the reference are removed
    before integration; no baseline subtraction/cancellation is needed.
    """
    rx, ry = _points([reference])[0]
    values = _points(points)
    samples = np.asarray(samples, dtype=float)
    if samples.ndim < 1 or samples.shape[-1] != 2 or not np.isfinite(samples).all():
        raise ValueError("Expected finite samples with final dimension two")
    front = []
    highest_y = ry
    for x, y in sorted(set(values), reverse=True):
        if x > rx and y > highest_y:
            front.append((x, y))
            highest_y = y
    x, y = samples[..., 0], samples[..., 1]
    score = np.zeros(samples.shape[:-1], dtype=float)
    left = rx
    for right, height in reversed(front):
        width = np.maximum(0.0, np.minimum(x, right) - left)
        score += width * np.maximum(0.0, y - height)
        left = right
    score += np.maximum(0.0, x - left) * np.maximum(0.0, y - ry)
    if not np.isfinite(score).all():
        raise ValueError("Non-finite hypervolume improvement")
    return score


def expected_hvi(means, standard_deviations, points, reference, normal_draws):
    """Average sample HVI using shared independent standard-normal draws."""
    means = np.asarray(means, dtype=float)
    deviations = np.asarray(standard_deviations, dtype=float)
    draws = np.asarray(normal_draws, dtype=float)
    if (means.ndim != 2 or means.shape[1] != 2 or deviations.shape != means.shape
            or not np.isfinite(means).all() or not np.isfinite(deviations).all()
            or (deviations < 0).any()):
        raise ValueError("Expected finite N-by-2 means and nonnegative deviations")
    if draws.ndim != 2 or draws.shape[1] != 2 or len(draws) == 0 or not np.isfinite(draws).all():
        raise ValueError("Expected nonempty finite S-by-2 normal draws")
    samples = means[:, None, :] + deviations[:, None, :] * draws[None, :, :]
    return sample_hvi(samples, points, reference).mean(axis=1)


class GPEHVITool:
    """Optional surrogate; ranks top-k individual EHVI against one fixed front."""

    def __init__(self, sample_count: int = 256):
        if type(sample_count) is not int or sample_count <= 0:
            raise ValueError("sample_count must be a positive integer")
        self.sample_count = sample_count

    @property
    def metadata(self) -> dict:
        return {
            "protocol": "independent-gp-mc-ehvi-v1",
            "surrogate": "two independent sklearn GaussianProcessRegressor models",
            "feature_scaling": "StandardScaler fit on observed candidates only",
            "features": "1037 molecular features from existing molecular_features",
            "target_scaling": "normalize_y=True independently per objective",
            "kernel": "unit-amplitude RBF; fixed scalar length_scale=sqrt(n_features)",
            "kernel_optimizer": None,
            "alpha": 1e-6,
            "sample_count": self.sample_count,
            "sampling": "seeded common independent standard-normal draws across candidates",
            "acquisition": "Monte Carlo mean individual hypervolume improvement",
            "batch": "top-k individual scores; not qEHVI",
            "tie_breaking": "seeded shuffle of candidate-ID-sorted pool",
            "no_observations": "seeded random recommendations with zero scores",
            "objectives": "maximize peak_force and strain",
            "uncertainty_warning": "prototype high-dimensional GP; calibration unvalidated",
            "sklearn_version": sklearn.__version__,
            "numpy_version": np.__version__,
            "rdkit_version": rdkit.__version__,
            "implementation_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "feature_implementation_sha256": hashlib.sha256(
                Path(__file__).with_name("bo.py").read_bytes()).hexdigest(),
        }

    @property
    def identity_key(self) -> str:
        encoded = json.dumps(self.metadata, sort_keys=True, separators=(",", ":")).encode()
        return "gp-ehvi:" + hashlib.sha256(encoded).hexdigest()

    def recommend(
        self, candidates: list[Candidate], observations: list[Observation],
        excluded: set[str], batch_size: int, seed: int = 42,
        reference: tuple[float, float] = (8.0, 0.1),
    ) -> list[Recommendation]:
        if type(batch_size) is not int or batch_size <= 0:
            raise ValueError("batch_size must be a positive integer")
        if type(seed) is not int or not 0 <= seed < 2**32:
            raise ValueError("seed must be an integer in [0, 2**32)")
        _points([reference])
        lookup = {c.candidate_id: c for c in candidates}
        if len(lookup) != len(candidates) or any(not key for key in lookup):
            raise ValueError("Candidate IDs must be unique and nonempty")
        observed_ids = {o.candidate_id for o in observations}
        if len(observed_ids) != len(observations):
            raise ValueError("Observation IDs must be unique")
        if (observed_ids | excluded) - lookup.keys():
            raise ValueError("Observation/excluded IDs must belong to the candidate pool")
        points = _points((o.peak_force, o.strain) for o in observations)
        remaining = sorted((c for c in candidates if c.candidate_id not in observed_ids | excluded),
                           key=lambda c: c.candidate_id)
        if not remaining:
            return []
        features = np.stack([molecular_features(c.smiles) for c in remaining])
        order = list(range(len(remaining)))
        random.Random(seed).shuffle(order)
        if not observations:
            return [Recommendation(remaining[i].candidate_id, 0.0) for i in order[:batch_size]]
        training = np.stack([molecular_features(lookup[o.candidate_id].smiles) for o in observations])
        scaler = StandardScaler().fit(training)
        training = scaler.transform(training)
        features = scaler.transform(features)
        targets = np.asarray(points)
        means, deviations = [], []
        for column in range(2):
            model = GaussianProcessRegressor(
                kernel=RBF(length_scale=math.sqrt(training.shape[1]), length_scale_bounds="fixed"),
                optimizer=None, alpha=1e-6, normalize_y=True, random_state=seed,
            )
            model.fit(training, targets[:, column])
            mean, deviation = model.predict(features, return_std=True)
            means.append(mean)
            deviations.append(deviation)
        means = np.asarray(means).T
        deviations = np.asarray(deviations).T
        draws = np.random.default_rng(seed).standard_normal((self.sample_count, 2))
        scores = expected_hvi(means, deviations, points, reference, draws)
        order.sort(key=lambda i: scores[i], reverse=True)
        return [Recommendation(remaining[i].candidate_id, float(scores[i]),
                               float(means[i, 0]), float(means[i, 1]))
                for i in order[:batch_size]]
