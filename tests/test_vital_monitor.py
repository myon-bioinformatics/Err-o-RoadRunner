"""Unit tests for errlib.vital_monitor."""

from __future__ import annotations

import math
import unittest

from errlib.vital_monitor import evaluate_vitals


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


if __name__ == "__main__":
    unittest.main()
