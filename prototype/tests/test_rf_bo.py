import unittest

import numpy as np

from dftb_bo.bo import BOTool, make_bo
from dftb_bo.domain import RunConfig
from dftb_bo.rf_bo import RFMonteCarloHVITool


class _Tree:
    def __init__(self, values):
        self.values = np.asarray(values, dtype=float)

    def predict(self, features):
        return self.values


class _Forest:
    def __init__(self, trees):
        self.estimators_ = [_Tree(values) for values in trees]


class _IdentityScaler:
    def inverse_transform(self, values):
        return values


class RFMonteCarloHVITests(unittest.TestCase):
    def test_tree_samples_can_improve_when_mean_is_dominated(self):
        points = [(12.0, .2)]
        means = [(12.0, .18), (10.0, .15)]
        features = np.zeros((2, 1))
        forests = [_Forest([[10.0, 10.0], [14.0, 10.0]]),
                   _Forest([[.18, .15], [.18, .15]])]
        scales = [_IdentityScaler(), _IdentityScaler()]
        old = BOTool()._candidate_scores(points, means, forests, scales, features, (8.0, .1))
        new = RFMonteCarloHVITool()._candidate_scores(
            points, means, forests, scales, features, (8.0, .1))
        self.assertEqual(old, [0.0, 0.0])
        self.assertAlmostEqual(new[0], .08)
        self.assertEqual(new[1], 0.0)

    def test_strategy_is_explicit_and_versioned(self):
        tool = make_bo("rf_mc_hvi")
        self.assertIsInstance(tool, RFMonteCarloHVITool)
        self.assertEqual(RunConfig(strategy="rf_mc_hvi").strategy, "rf_mc_hvi")
        self.assertEqual(tool.identity_key, RFMonteCarloHVITool().identity_key)
        self.assertEqual(tool.metadata["batch"], "top-k individual scores; not joint qEHVI")


if __name__ == "__main__":
    unittest.main()
