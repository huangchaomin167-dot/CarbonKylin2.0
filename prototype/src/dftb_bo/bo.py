"""Label-isolated notebook baseline: two RF models and predicted-mean HVI.

This is not EHVI or UCB: tree uncertainty does not enter the acquisition.
Each batch ranks single-candidate improvements against the same observed front;
it is not a joint batch acquisition. Equal scores use a seeded shuffle.
"""

from functools import lru_cache
import math
import random
from typing import Iterable

import numpy as np
from rdkit import Chem
from rdkit.Chem import rdDepictor, rdFingerprintGenerator
from rdkit.Chem.rdPartialCharges import ComputeGasteigerCharges
from rdkit.ML.Descriptors import MoleculeDescriptors
from sklearn.ensemble import RandomForestRegressor
from sklearn.preprocessing import MinMaxScaler, StandardScaler

from .domain import Candidate, Observation, Recommendation


MECHANICAL_DESCRIPTORS = (
    "Kappa1", "Kappa2", "TPSA", "NumHAcceptors", "MolWt",
    "FractionCSP3", "BalabanJ", "HallKierAlpha", "MolLogP",
)


def _points(points: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    result = []
    for point in points:
        if len(point) != 2 or not all(math.isfinite(x) for x in point):
            raise ValueError("Expected finite two-dimensional objective points")
        result.append((float(point[0]), float(point[1])))
    return result


def pareto_indices(points: Iterable[tuple[float, float]]) -> list[int]:
    """Indices of maximization-nondominated points; retain first exact duplicate."""
    values = _points(points)
    result = []
    seen = set()
    for i, (x, y) in enumerate(values):
        if (x, y) in seen:
            continue
        seen.add((x, y))
        if not any(a >= x and b >= y and (a > x or b > y) for a, b in values):
            result.append(i)
    return result


def hypervolume(points: Iterable[tuple[float, float]], reference: tuple[float, float]) -> float:
    """Area dominated above a fixed lower reference, for two maximized targets."""
    rx, ry = _points([reference])[0]
    values = _points(points)
    area = 0.0
    highest_y = ry
    for x, y in sorted(set(values), reverse=True):
        if x > rx and y > highest_y:
            area += (x - rx) * (y - highest_y)
            highest_y = y
    return area


@lru_cache(maxsize=8192)
def _feature_tuple(smiles: str) -> tuple[float, ...]:
    """Cache molecule-only information, never labels or trained models."""
    mol = Chem.MolFromSmiles(smiles)
    if mol is None or mol.GetNumAtoms() == 0:
        raise ValueError(f"Invalid or empty SMILES: {smiles!r}")
    fingerprint = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=1024).GetFingerprint(mol)
    mol = Chem.AddHs(mol)
    rdDepictor.Compute2DCoords(mol)
    ComputeGasteigerCharges(mol)
    descriptors = MoleculeDescriptors.MolecularDescriptorCalculator(MECHANICAL_DESCRIPTORS).CalcDescriptors(mol)
    charges = [atom.GetDoubleProp("_GasteigerCharge") for atom in mol.GetAtoms()]
    values = tuple(float(x) for x in fingerprint) + tuple(descriptors) + (
        max(charges), min(charges), max(map(abs, charges)), min(map(abs, charges)),
    )
    if len(values) != 1037 or not all(math.isfinite(x) for x in values):
        raise ValueError(f"Non-finite molecular features for SMILES: {smiles!r}")
    return values


def molecular_features(smiles: str) -> np.ndarray:
    """1024 Morgan bits + nine explicit-H descriptors + four Gasteiger summaries."""
    try:
        return np.array(_feature_tuple(smiles), dtype=float)
    except (RuntimeError, OverflowError) as exc:
        raise ValueError(f"Cannot calculate features for SMILES: {smiles!r}") from exc


def make_bo(strategy: str):
    """Keep legacy RF behavior explicit; uncertainty-aware GP is opt-in."""
    if strategy == "gp_ehvi":
        from .gp_bo import GPEHVITool
        return GPEHVITool()
    if strategy == "rf_mc_hvi":
        from .rf_bo import RFMonteCarloHVITool
        return RFMonteCarloHVITool()
    if strategy in {"mean_hvi", "random"}:
        return BOTool()
    raise ValueError("Unknown BO strategy")


class BOTool:
    """Receives only the candidate structures and already-observed outcomes."""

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
        lookup = {candidate.candidate_id: candidate for candidate in candidates}
        if len(lookup) != len(candidates) or any(not key for key in lookup):
            raise ValueError("Candidate IDs must be unique and nonempty")
        observed_ids = {item.candidate_id for item in observations}
        if len(observed_ids) != len(observations):
            raise ValueError("Observation IDs must be unique")
        if (observed_ids | excluded) - lookup.keys():
            raise ValueError("Observation/excluded IDs must belong to the candidate pool")
        points = _points((item.peak_force, item.strain) for item in observations)
        remaining = sorted(
            (c for c in candidates if c.candidate_id not in observed_ids | excluded),
            key=lambda c: c.candidate_id,
        )
        if not remaining:
            return []
        # Fail explicitly rather than representing an invalid molecule as zero bits.
        features = np.stack([molecular_features(c.smiles) for c in remaining])
        ordering = list(range(len(remaining)))
        random.Random(seed).shuffle(ordering)
        if not observations:
            return [Recommendation(remaining[i].candidate_id, 0.0) for i in ordering[:batch_size]]

        training = np.stack([molecular_features(lookup[o.candidate_id].smiles) for o in observations])
        feature_scaler = StandardScaler().fit(training)
        training = feature_scaler.transform(training)
        prediction_features = feature_scaler.transform(features)
        targets = np.asarray(points)
        predictions, models, target_scalers = [], [], []
        for column in range(2):
            target_scaler = MinMaxScaler().fit(targets[:, column:column + 1])
            normalized = target_scaler.transform(targets[:, column:column + 1]).ravel()
            model = RandomForestRegressor(n_estimators=100, random_state=seed)
            model.fit(training, normalized)
            prediction = target_scaler.inverse_transform(model.predict(prediction_features).reshape(-1, 1)).ravel()
            predictions.append(prediction)
            models.append(model)
            target_scalers.append(target_scaler)
        means = list(zip(*predictions))
        scores = self._candidate_scores(points, means, models, target_scalers,
                                        prediction_features, reference)
        if len(scores) != len(remaining) or not all(math.isfinite(score) and score >= 0 for score in scores):
            raise ValueError("BO produced invalid candidate scores")
        # Python's stable sort preserves the seeded order for exact score ties.
        ordering.sort(key=lambda i: scores[i], reverse=True)
        return [
            Recommendation(remaining[i].candidate_id, scores[i], float(means[i][0]), float(means[i][1]))
            for i in ordering[:batch_size]
        ]

    def _candidate_scores(self, points, means, models, target_scalers,
                          prediction_features, reference):
        """Legacy acquisition: improvement at the two RF mean predictions."""
        baseline = hypervolume(points, reference)
        return [max(0.0, hypervolume([*points, mean], reference) - baseline) for mean in means]
