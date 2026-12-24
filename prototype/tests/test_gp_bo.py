import json
import unittest
from unittest.mock import patch

import numpy as np

from dftb_bo.bo import hypervolume
from dftb_bo.domain import Candidate, Observation
from dftb_bo.gp_bo import GPEHVITool, expected_hvi, sample_hvi


class HypervolumeSamplesTests(unittest.TestCase):
    def test_strips_match_brute_force(self):
        rng = np.random.default_rng(123)
        reference = (1.0, -1.0)
        samples = rng.normal(size=(7, 20, 2)) * 4
        for points in ([], [(3, 4)], [(3, 4), (3, 7), (5, 2), (2, 1), (0, 99), (99, -2)],
                       [tuple(p) for p in rng.normal(size=(50, 2)) * 4]):
            baseline = hypervolume(points, reference)
            expected = np.array([max(0, hypervolume([*points, tuple(p)], reference) - baseline)
                                 for p in samples.reshape(-1, 2)]).reshape(7, 20)
            np.testing.assert_allclose(sample_hvi(samples, points, reference), expected, atol=1e-12)

    def test_zero_sigma_equals_mean_hvi(self):
        means = np.array([[2, 2], [5, 5], [-1, 8], [4, 3]])
        points = [(3, 3), (5, 1)]
        draws = np.random.default_rng(5).standard_normal((256, 2))
        scores = expected_hvi(means, np.zeros_like(means), points, (0, 0), draws)
        baseline = hypervolume(points, (0, 0))
        expected = [hypervolume([*points, tuple(p)], (0, 0)) - baseline for p in means]
        np.testing.assert_allclose(scores, expected)

    def test_uncertainty_can_improve_dominated_mean(self):
        draws = np.random.default_rng(42).standard_normal((256, 2))
        mean = [[0.9, 0.9]]
        front = [(1.0, 1.0)]
        self.assertEqual(float(sample_hvi(mean, front, (0, 0))[0]), 0)
        self.assertGreater(expected_hvi(mean, [[0.5, 0.5]], front, (0, 0), draws)[0], 0)

    def test_invalid_arrays(self):
        for samples in ([1], [[float("nan"), 1]], 1):
            with self.assertRaises(ValueError):
                sample_hvi(samples, [], (0, 0))
        for sigma in ([[-1, 1]], [[float("inf"), 1]], [[1]]):
            with self.assertRaises(ValueError):
                expected_hvi([[1, 1]], sigma, [], (0, 0), [[0, 0]])
        with self.assertRaises(ValueError):
            expected_hvi([[1, 1]], [[1, 1]], [], (0, 0), [])


class GPToolTests(unittest.TestCase):
    def setUp(self):
        self.candidates = [Candidate(str(i), s) for i, s in enumerate(
            ["CC", "CCC", "CCCC", "CCO", "CCN", "CCCO"])]
        self.observations = [Observation("0", 10, 0.3, "test"), Observation("1", 13, 0.2, "test")]

    def test_smoke_determinism_exclusion_and_identity(self):
        tool = GPEHVITool()
        metadata, identity = tool.metadata, tool.identity_key
        json.dumps(metadata)
        first = tool.recommend(self.candidates, self.observations, {"2"}, 3)
        second = tool.recommend(list(reversed(self.candidates)), self.observations, {"2"}, 3)
        self.assertEqual(first, second)
        self.assertEqual({r.candidate_id for r in first}, {"3", "4", "5"})
        self.assertEqual([r.score for r in first], sorted([r.score for r in first], reverse=True))
        self.assertTrue(all(np.isfinite([r.score, r.predicted_force, r.predicted_strain]).all() for r in first))
        self.assertEqual(tool.metadata, metadata)
        self.assertEqual(tool.identity_key, identity)
        self.assertNotEqual(identity, GPEHVITool(32).identity_key)

    def test_scaler_fits_only_observed_features(self):
        from sklearn.preprocessing import StandardScaler
        fits = []
        original_fit = StandardScaler.fit

        def capture(instance, x, *args, **kwargs):
            fits.append(x.copy())
            return original_fit(instance, x, *args, **kwargs)

        def features(smiles):
            return np.array([len(smiles), 1000 if smiles == "CCCO" else 0], dtype=float)

        with patch("dftb_bo.gp_bo.molecular_features", side_effect=features), patch.object(StandardScaler, "fit", capture):
            GPEHVITool().recommend(self.candidates, self.observations, set(), 2)
        self.assertEqual(len(fits), 1)
        np.testing.assert_array_equal(fits[0], [[2, 0], [3, 0]])

    def test_unobserved_seeded_random_and_empty_pool(self):
        tool = GPEHVITool()
        first = tool.recommend(self.candidates, [], {"0"}, 20)
        self.assertEqual(first, tool.recommend(self.candidates, [], {"0"}, 20))
        self.assertEqual(len(first), 5)
        self.assertTrue(all(r.score == 0 and r.predicted_force is None for r in first))
        self.assertEqual(tool.recommend(self.candidates, self.observations, {"2", "3", "4", "5"}, 1), [])

    def test_single_observation_and_constant_targets_remain_finite(self):
        tool = GPEHVITool()
        for observed in ([self.observations[0]],
                         [Observation("0", 10, 0.3, "test"), Observation("1", 10, 0.3, "test")]):
            results = tool.recommend(self.candidates, observed, set(), 2)
            self.assertEqual(len(results), 2)
            self.assertTrue(all(np.isfinite([r.score, r.predicted_force, r.predicted_strain]).all()
                                and r.score >= 0 for r in results))

    def test_strict_contracts(self):
        tool = GPEHVITool()
        for count in (True, 0, -1, 1.5):
            with self.assertRaises(ValueError):
                GPEHVITool(count)
            with self.assertRaises(ValueError):
                tool.recommend(self.candidates, [], set(), count)
        for seed in (True, -1, 2**32, 1.5):
            with self.assertRaises(ValueError):
                tool.recommend(self.candidates, [], set(), 1, seed=seed)
        invalid_calls = [([*self.candidates, self.candidates[0]], [], set()),
                         (self.candidates, self.observations * 2, set()),
                         (self.candidates, [], {"unknown"}),
                         (self.candidates, [Observation("unknown", 1, 1, "test")], set())]
        for candidates, observations, excluded in invalid_calls:
            with self.assertRaises(ValueError):
                tool.recommend(candidates, observations, excluded, 1)
        with self.assertRaises(ValueError):
            tool.recommend(self.candidates, [], set(), 1, reference=(float("inf"), 0))


if __name__ == "__main__":
    unittest.main()
