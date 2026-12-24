import unittest
from unittest.mock import patch

import numpy as np
from rdkit import Chem
from rdkit.Chem import rdMolDescriptors

from dftb_bo.bo import BOTool, hypervolume, molecular_features, pareto_indices
from dftb_bo.domain import Candidate, Observation


class HypervolumeTests(unittest.TestCase):
    def test_hand_calculated_union(self):
        self.assertEqual(hypervolume([(2, 4), (3, 2)], (0, 0)), 10)
        self.assertEqual(hypervolume([(3, 5), (4, 3)], (1, 1)), 10)

    def test_dominated_duplicate_and_outside(self):
        self.assertEqual(hypervolume([(2, 4), (3, 2), (2, 4), (1, 1), (-2, 10), (9, -1)], (0, 0)), 10)
        self.assertEqual(hypervolume([], (8, .1)), 0)
        self.assertEqual(hypervolume([(8, .3), (10, .1)], (8, .1)), 0)
        self.assertEqual(pareto_indices([(2, 4), (3, 2), (1, 1), (2, 4)]), [0, 1])

    def test_nonfinite_rejected(self):
        for value in (float('nan'), float('inf'), -float('inf')):
            with self.assertRaises(ValueError):
                hypervolume([(value, 2)], (0, 0))
            with self.assertRaises(ValueError):
                hypervolume([], (value, 0))
            with self.assertRaises(ValueError):
                pareto_indices([(1, value)])


class BOTests(unittest.TestCase):
    def setUp(self):
        self.candidates = [Candidate(str(i), s) for i, s in enumerate(['C', 'CC', 'CCC', 'CO', 'CCO', 'CN'])]
        self.observations = [Observation('0', 9., .12, 'test'), Observation('1', 12., .14, 'test')]
        self.bo = BOTool()

    def test_notebook_feature_dimension_and_bits(self):
        feature = molecular_features('CCO')
        self.assertEqual(feature.shape, (1037,))
        self.assertTrue(np.isfinite(feature).all())
        expected = np.array(rdMolDescriptors.GetMorganFingerprintAsBitVect(Chem.MolFromSmiles('CCO'), 2, nBits=1024))
        np.testing.assert_array_equal(feature[:1024], expected)
        feature[:] = 0
        self.assertTrue(molecular_features('CCO').any())

    def test_invalid_molecules_not_zero_filled(self):
        for smiles in ('', 'not a molecule'):
            with self.subTest(smiles=smiles), self.assertRaises(ValueError):
                molecular_features(smiles)

    def test_nonfinite_features_rejected(self):
        def invalid_charges(mol):
            for atom in mol.GetAtoms():
                atom.SetDoubleProp('_GasteigerCharge', float('nan'))
        with patch('dftb_bo.bo.ComputeGasteigerCharges', side_effect=invalid_charges):
            with self.assertRaises(ValueError):
                molecular_features('CCCCN')

    def test_seed_without_labels_never_fits(self):
        with patch('dftb_bo.bo.RandomForestRegressor', side_effect=AssertionError('No fitting without labels')):
            result = self.bo.recommend(self.candidates, [], {'0'}, 3, seed=7)
        self.assertEqual(len(result), 3)
        self.assertNotIn('0', [r.candidate_id for r in result])
        self.assertTrue(all(r.predicted_force is None and r.predicted_strain is None for r in result))
        self.assertEqual(result, self.bo.recommend(list(reversed(self.candidates)), [], {'0'}, 3, seed=7))

    def test_prediction_exclusion_variable_batch_and_reproducibility(self):
        first = self.bo.recommend(self.candidates, self.observations, {'2'}, 2)
        self.assertEqual(first, self.bo.recommend(self.candidates, self.observations, {'2'}, 2))
        self.assertEqual(len(first), 2)
        self.assertTrue(all(r.candidate_id not in {'0', '1', '2'} for r in first))
        self.assertTrue(all(r.score >= 0 and r.predicted_force is not None for r in first))
        self.assertEqual(len(self.bo.recommend(self.candidates, self.observations, {'2'}, 99)), 3)
        self.assertEqual(self.bo.recommend(self.candidates, self.observations, {'2', '3', '4', '5'}, 1), [])

    def test_constant_targets_ties_are_seeded(self):
        observations = [Observation('0', 9., .12, 'test')]
        first = self.bo.recommend(self.candidates, observations, set(), 5, seed=1)
        second = self.bo.recommend(self.candidates, observations, set(), 5, seed=2)
        self.assertTrue(all(r.score == 0 for r in first))
        self.assertNotEqual([r.candidate_id for r in first], [r.candidate_id for r in second])

    def test_input_validation(self):
        for size in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                self.bo.recommend(self.candidates, [], set(), size)
        for candidates, observations, excluded in (
            (self.candidates + [self.candidates[0]], [], set()),
            (self.candidates, self.observations * 2, set()),
            (self.candidates, [Observation('missing', 1, 1, 'test')], set()),
            (self.candidates, [], {'missing'}),
            ([Candidate('bad', 'invalid')], [], set()),
        ):
            with self.assertRaises(ValueError):
                self.bo.recommend(candidates, observations, excluded, 1)


if __name__ == '__main__':
    unittest.main()
