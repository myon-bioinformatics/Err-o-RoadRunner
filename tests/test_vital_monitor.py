"""Unit tests for errlib.vital_monitor."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import math
import unittest

from errlib.vital_monitor import WorkObservation, evaluate_vitals, validate_work_receipt


class VitalMonitorTests(unittest.TestCase):
    def test_normal_rhythm_passes_without_alerts(self) -> None:
        rhythm = [60.0, 64.0, 58.0, 62.0, 61.0, 65.0, 59.0]
        res = evaluate_vitals(rhythm, lo=50.0, hi=90.0, flatline_window=4)
        self.assertEqual(res["status"], "ok")
        self.assertFalse(res["error_triggered"])
        self.assertEqual(res["high_alerts"], [])
        self.assertEqual(res["low_alerts"], [])
        self.assertEqual(res["flatline_spans"], [])
        self.assertEqual(res["y_guides"], [50.0, 70.0, 90.0])

    def test_detects_high_spike_low_drop_and_flatline(self) -> None:
        series = [62.0, 120.0, 60.0, 35.0, 60.0, 60.0, 60.0, 60.0, 60.0]
        res = evaluate_vitals(series, lo=50.0, hi=90.0, flatline_window=4, flatline_eps=1e-9)
        self.assertEqual(res["status"], "alert")
        self.assertTrue(res["error_triggered"])
        self.assertEqual(res["high_alerts"], [1])
        self.assertEqual(res["low_alerts"], [3])
        self.assertEqual(res["flatline_spans"], [(4, 8)])

    def test_invalid_inputs_rejected(self) -> None:
        with self.assertRaises(ValueError):
            evaluate_vitals([], lo=0.0, hi=10.0)
        with self.assertRaises(ValueError):
            evaluate_vitals([1.0, math.nan], lo=0.0, hi=10.0)
        with self.assertRaises(ValueError):
            evaluate_vitals([True, 2.0], lo=0.0, hi=10.0)  # type: ignore[list-item]
        with self.assertRaises(ValueError):
            evaluate_vitals([5.0], lo=10.0, hi=5.0)
        with self.assertRaises(ValueError):
            evaluate_vitals([5.0], lo=0.0, hi=10.0, flatline_window=1)
        with self.assertRaises(ValueError):
            evaluate_vitals([5.0], lo=0.0, hi=10.0, baseline=20.0)


class WorkObservationTests(unittest.TestCase):
    def test_measured_repeats_are_advisory_and_separate_from_varied_or_intentional_work(self):
        observer = WorkObservation(source_commit_sha="1" * 40, execution_identity_sha256="2" * 64)
        # Caller measures nonoverlapping selected boundaries (exclusive within the observed scope).
        private_value = b"synthetic-private-payload"
        observer.record("markdown.classify_toon", private_value, 8_000_000)
        observer.record("markdown.classify_toon", private_value, 9_000_000)
        observer.record("markdown.classify_toon", private_value, 7_000_000, expected_repeat=True)
        for index in range(100):
            observer.record("markdown.cheap", str(index).encode(), 1_000)
        # Identical bytes in another operation are not the same work identity.
        observer.record("markdown.other", private_value, 2_000_000)
        observer.record("markdown.other", None, 1_000_000)
        receipt = observer.receipt()
        validate_work_receipt(receipt)
        self.assertFalse(receipt["complete"])
        rows = {row['operation']: row for row in receipt['operations']}
        self.assertEqual(receipt['operations'][0]['operation'], 'markdown.classify_toon')
        self.assertEqual(rows['markdown.classify_toon'], {
            'operation':'markdown.classify_toon','calls':3,'unique_inputs':1,'repeat_calls':2,
            'unknown_input_calls':0,'capacity_excluded_calls':0,'exclusive_ns':24_000_000,
            'repeat_exclusive_ns':16_000_000,'expected_repeat_calls':1,'expected_repeat_exclusive_ns':7_000_000})
        self.assertEqual((rows['markdown.cheap']['unique_inputs'], rows['markdown.cheap']['repeat_calls']), (100, 0))
        self.assertEqual((rows['markdown.other']['unique_inputs'], rows['markdown.other']['unknown_input_calls']), (1, 1))
        raw = json.dumps(receipt)
        self.assertNotIn(private_value.decode(), raw)
        self.assertNotIn(hashlib.sha256(private_value).hexdigest(), raw)
        self.assertNotIn(observer._secret.hex(), raw)
        for _, token in observer._seen:
            self.assertNotIn(token.hex(), raw)
        self.assertEqual(receipt['source_commit_sha'], '1' * 40)
        self.assertEqual(receipt['execution_identity_sha256'], '2' * 64)
        fresh = WorkObservation()
        self.assertFalse(fresh.receipt()['complete'])  # absent evidence is not completeness
        fresh.record("markdown.classify_toon", private_value, 8_000_000)
        self.assertEqual(fresh.receipt()['operations'][0]['repeat_calls'], 0)
        self.assertNotEqual(observer._secret, fresh._secret)

    def test_capacity_is_bounded_without_stopping_existing_identities(self):
        observer = WorkObservation(max_identities=2, max_operations=2)
        observer.record('one', b'a', 3)
        observer.record('one', b'b', 5)
        observer.record('one', b'not-kept', 11)
        observer.record('one', b'not-kept', 13)
        observer.record('one', b'a', 17)
        observer.record('two', None, 19)
        observer.record('three', b'x', 23)
        receipt = observer.receipt()
        validate_work_receipt(receipt)
        self.assertFalse(receipt['complete'])
        self.assertEqual(len(observer._seen), 2)
        self.assertEqual((receipt['identity_limit'], receipt['operation_limit']), (2, 2))
        bad = observer.receipt(); bad['identity_limit'] = 3
        with self.assertRaises(ValueError):
            validate_work_receipt(bad)
        self.assertEqual(receipt['omitted_operation_calls'], 1)
        self.assertEqual(receipt['omitted_operation_exclusive_ns'], 23)
        one = receipt['operations'][0]
        self.assertEqual((one['calls'], one['unique_inputs'], one['capacity_excluded_calls'], one['repeat_calls']), (5, 2, 2, 1))
        self.assertEqual((one['exclusive_ns'], one['repeat_exclusive_ns']), (49,17))

    def test_parallel_completions_count_exactly_but_do_not_create_savings_claim(self):
        observer = WorkObservation()
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as workers:
            list(workers.map(lambda i: observer.record('public.operation', bytes([i % 4]), 5), range(1000)))
        receipt = observer.receipt()
        validate_work_receipt(receipt)
        self.assertTrue(receipt['complete'])
        self.assertEqual((receipt['operations'][0]['calls'], receipt['operations'][0]['unique_inputs'],
                          receipt['operations'][0]['repeat_calls'], receipt['operations'][0]['exclusive_ns']), (1000,4,996,5000))
        self.assertIn('not_wall_clock_or_savings', receipt['scope'])
        self.assertNotIn('wall_clock', receipt)

    def test_invalid_work_observations_and_report_arithmetic_are_refused(self):
        for options in ({'max_identities':0}, {'max_operations':True}, {'source_commit_sha':'bad'},
                        {'execution_identity_sha256':'wrong'}):
            with self.assertRaises(ValueError):
                WorkObservation(**options)
        observer = WorkObservation()
        for args in (("private payload with spaces", b'a', 1), ("op", "raw string", 1), ("op", b'a', -1), ("op", b'a', True)):
            with self.assertRaises(ValueError):
                observer.record(*args)
        with self.assertRaises(ValueError):
            observer.record('op', b'a', 1, expected_repeat='yes')
        observer.record('op', b'a', 1)
        observer.record('op', b'a', 2)
        for key, value in (('calls', 3), ('repeat_exclusive_ns', 99), ('expected_repeat_calls', 3), ('exclusive_ns', True), ('payload', 'not allowed')):
            bad = observer.receipt()
            bad['operations'][0][key] = value
            with self.assertRaises(ValueError):
                validate_work_receipt(bad)
        bad = observer.receipt(); bad['complete'] = False
        with self.assertRaises(ValueError):
            validate_work_receipt(bad)
        bad = observer.receipt(); bad['operations'].append(bad['operations'][0])
        with self.assertRaises(ValueError):
            validate_work_receipt(bad)


if __name__ == "__main__":
    unittest.main()
