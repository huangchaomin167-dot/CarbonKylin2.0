import unittest

from dftb_bo.dftb_results import parse_force_curve, parse_slurm_accounting, validate_result


def curve_text(steps=90):
    return '\n'.join(f'{i * .01:.2f} {10 - abs(i - 11) * .1:.8f}' for i in range(1, steps + 1))


class AccountingTests(unittest.TestCase):
    def test_exact_allocation_only(self):
        text = 'JobIDRaw|State|ExitCode\n42.batch|COMPLETED|0:0\n420|COMPLETED|0:0\n42|CANCELLED by 1000|0:15\n42.extern|COMPLETED|0:0'
        self.assertEqual(parse_slurm_accounting(text, '42'), {'job_id': '42', 'state': 'CANCELLED', 'exit_code': '0:15'})
        self.assertIsNone(parse_slurm_accounting('42.batch|COMPLETED|0:0', '42'))
        self.assertIsNone(parse_slurm_accounting('', '42'))

    def test_suffix_and_delimiter(self):
        self.assertEqual(parse_slurm_accounting('42|CANCELLED+|0:0|', '42')['state'], 'CANCELLED')
        self.assertEqual(parse_slurm_accounting('42|COMPLETED+|0:0', '42')['state'], 'COMPLETED')
        self.assertEqual(parse_slurm_accounting('42|OUT_OF_ME+|1:0', '42')['state'], 'OUT_OF_ME')

    def test_malformed_stdout_rejected(self):
        for text in ('connection error', '42|COMPLETED', '42|COMPLETED|zero', '42|COMPLETED|0:0|extra', '42|COMPLETED|0:0\n42|FAILED|1:0'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_slurm_accounting(text, '42')


class CurveTests(unittest.TestCase):
    def test_units_and_tolerance(self):
        self.assertEqual(parse_force_curve('.0100001 9.69691\n.02 -1.5', 2), [(.0100001, 9.69691), (.02, -1.5)])

    def test_malformed_curves(self):
        for text in ('.01 1', '.02 1\n.01 2', '.01 1\n.01 2', '.01 nan\n.02 1', '.01 inf\n.02 1', '.01 1 extra\n.02 2', '.01 x\n.02 2', '.01 1\n\n.02 2'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_force_curve(text, 2)


class ResultTests(unittest.TestCase):
    def setUp(self):
        self.accounting = {'job_id': '42', 'state': 'COMPLETED', 'exit_code': '0:0'}

    def test_complete_90_step_result(self):
        result = validate_result('molecule', self.accounting, curve_text(), range(1, 91))
        self.assertEqual(result.status, 'succeeded')
        self.assertEqual(result.observation.peak_force, 10.)
        self.assertEqual(result.observation.strain, .11)
        self.assertEqual(result.observation.source, 'remote_dftb')

    def test_cancelled_partial_curve_never_gets_label(self):
        result = validate_result('molecule', {**self.accounting, 'state': 'CANCELLED'}, curve_text(16), range(1, 17))
        self.assertEqual(result.status, 'failed')
        self.assertIsNone(result.observation)
        self.assertIn('scheduler_failure', result.error)

    def test_missing_convergence_and_curve(self):
        for steps, initial, text in ((range(1, 90), True, curve_text()), (range(1, 91), False, curve_text()), ([1] * 90, True, curve_text()), (range(1, 91), True, curve_text(16))):
            result = validate_result('m', self.accounting, text, steps, initial_converged=initial)
            self.assertEqual(result.status, 'failed')
            self.assertIsNone(result.observation)

    def test_boundary_peak_needs_review(self):
        result = validate_result('m', self.accounting, '.01 1\n.02 2', [1, 2], 2)
        self.assertIn('needs_review', result.error)
        self.assertIsNone(result.observation)

    def test_reviewed_operational_window_accepts_boundary_with_censor_flag(self):
        result = validate_result('m', self.accounting, '.01 1\n.02 2', [1, 2], 2,
                                 accept_right_boundary=True)
        self.assertEqual(result.status, 'succeeded')
        self.assertEqual((result.observation.peak_force, result.observation.strain), (2., .02))
        self.assertEqual(result.observation.source, 'remote_dftb_observed_window_max_right_censored')

    def test_valid_zero_is_not_failure(self):
        result = validate_result('m', self.accounting, '.01 -1\n.02 0\n.03 -2', [1, 2, 3], 3)
        self.assertEqual(result.status, 'succeeded')
        self.assertEqual(result.observation.peak_force, 0.)

    def test_unconfirmed_scheduler_keeps_pending(self):
        for state in ('PENDING', 'RUNNING', 'COMPLETING', 'PREEMPTED', 'UNKNOWN', 'OUT_OF_ME'):
            with self.subTest(state=state), self.assertRaises(ValueError):
                validate_result('m', {**self.accounting, 'state': state}, '', [])
        with self.assertRaises(ValueError):
            validate_result('m', None, '', [])

    def test_exit_code_must_be_zero_status_and_signal(self):
        for code in ('1:0', '0:15', '0', ''):
            result = validate_result('m', {**self.accounting, 'exit_code': code}, curve_text(), range(1, 91))
            self.assertEqual(result.status, 'failed')
            self.assertIsNone(result.observation)


if __name__ == '__main__':
    unittest.main()
