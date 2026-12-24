"""Small, synthetic examples. No reference calculations or physical claims."""

import copy
import math
import unittest

from carbonkylin.bo import (
    STRATEGY, _expected_gain, chain_key, hypervolume, pareto_front, recommend,
)


def obs(name, smiles, force, strain):
    return dict(id=name, smiles=smiles, peak_force_nN=force, strain=strain)


class ObjectiveTests(unittest.TestCase):
    def test_non_dominated_ids_and_origin_area(self):
        points = [
            obs("a", "CC", 2, 0.4), obs("b", "CO", 4, 0.1),
            obs("c", "CN", 1, 0.1), obs("d", "CCN", 3, 0.2),
            obs("e", "COC", 3, 0.2), obs("f", "NCCN", 2, 0.1),
        ]
        self.assertEqual([p["id"] for p in pareto_front(points)], ["b", "d", "e", "a"])
        self.assertAlmostEqual(hypervolume(points), 2 * 0.4 + 0.2 + 0.1)
        self.assertAlmostEqual(hypervolume(pareto_front(points)), hypervolume(points))
        self.assertEqual(hypervolume([]), 0)

    def test_sampling_explores_even_if_mean_would_not_improve(self):
        gain = _expected_gain([(2, 0.3)], (2, 1), (0.2, 0), [(-1, 0), (1, 0)])
        self.assertAlmostEqual(gain, 0.1)

    def test_invalid_targets_cannot_raise_hypervolume(self):
        for x in (-0.1, float("nan"), float("inf"), True, "4"):
            with self.subTest(x=x), self.assertRaises(ValueError):
                hypervolume([obs("a", "CO", x, 0.1)])


class DesignerTests(unittest.TestCase):
    def setUp(self):
        self.history = [obs("h1", "OCCO", 5, 0.2), obs("h2", "NCCO", 7, 0.1)]
        self.pool = [
            dict(id="m1", smiles="NCCN"), dict(id="m2", smiles="NCCCN"),
            dict(id="m3", smiles="OCCCO"), dict(id="m4", smiles="OCCCCN"),
        ]

    def test_exclusion_reversal_and_metadata(self):
        extra = [
            dict(id="m5", smiles="OCCN"), dict(id="m6", smiles="NCCCCO"),
            dict(id="m7", smiles="OCN", source="synthetic"),
        ]
        result = recommend(self.history, self.pool + extra, 99)
        self.assertEqual({r["id"] for r in result}, {"m1", "m2", "m3", "m4", "m7"})
        self.assertEqual(next(r for r in result if r["id"] == "m7")["source"], "synthetic")
        self.assertEqual(recommend(self.history, result, 0), [])
        self.assertEqual(recommend(self.history, self.history, 3), [])

    def test_reproducibility_without_mutation_or_answer_leakage(self):
        original = copy.deepcopy(self.history), copy.deepcopy(self.pool)
        first = recommend(self.history, self.pool, 3, seed=1)
        self.assertEqual((self.history, self.pool), original)
        hidden = [dict(r, peak_force_nN=999, strain=100) for r in self.pool]
        self.assertEqual(first, recommend(self.history[::-1], hidden[::-1], 3, seed=1))
        self.assertNotEqual(first, recommend(self.history, self.pool, 3, seed=2))

    def test_evidence_for_each_decision(self):
        first, second = recommend(self.history, self.pool, 2)
        self.assertEqual(first["strategy"], STRATEGY)
        self.assertGreater(first["std_force_nN"], 0)
        self.assertGreater(first["std_strain"], 0)
        self.assertAlmostEqual(first["acquisition"], first["expected_hvi"])
        self.assertLess(second["diversity_factor"], 1)
        self.assertAlmostEqual(second["acquisition"],
                               second["expected_hvi"] * second["diversity_factor"])
        self.assertGreaterEqual(first["acquisition"], second["acquisition"])

    def test_cold_start_and_single_point(self):
        first, second = recommend([], self.pool, 2)
        self.assertIsNone(first["predicted_strain"])
        self.assertIsNone(second["expected_hvi"])
        measured = obs(first["id"], first["smiles"], 2.3, 0.1)
        updated = recommend([measured], self.pool, 4)
        self.assertEqual(len(updated), 3)
        self.assertTrue(all(math.isfinite(r["acquisition"]) for r in updated))
        self.assertTrue(all(r["predicted_force_nN"] == 2.3 for r in updated))

    def test_bad_identity_or_history(self):
        for token in ("", "C=C", "C1CC1", "C(N)C", "Cl", None):
            with self.subTest(token=token), self.assertRaises(ValueError):
                chain_key(token)
        with self.assertRaises(ValueError):
            recommend(self.history, [dict(id="h1", smiles="CCC")], 1)
        with self.assertRaises(ValueError):
            recommend(self.history + [obs("h3", "OCCN", 9, 0.9)], self.pool, 1)
        with self.assertRaises(ValueError):
            recommend([dict(self.history[0], bo_eligible=False)], self.pool, 1)
        for n in (-1, 2.5, True):
            with self.subTest(n=n), self.assertRaises(ValueError):
                recommend(self.history, self.pool, n)


if __name__ == "__main__":
    unittest.main()
