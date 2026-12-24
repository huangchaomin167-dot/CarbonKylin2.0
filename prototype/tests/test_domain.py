import unittest

from dftb_bo.domain import RunConfig


class ConfigTests(unittest.TestCase):
    def test_seed_rejected_before_any_evaluation(self):
        for seed in (-1, 2**32, 1.2, True):
            with self.assertRaises(ValueError):
                RunConfig(seed=seed)
        self.assertEqual(RunConfig(seed=2**32-1).seed, 2**32-1)


if __name__ == "__main__":
    unittest.main()
