import unittest
from unittest.mock import patch

from scripts import replay_usage as usage


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(repo="o/r", id="case", date="2026-01-01", run_id=7,
                        sha256="0" * 64, xml="inputs/setup_error.junit.xml")
        self.live = dict(failure_count=1, error_count=None, exception_type="AssertionError")
        self.case = dict(context=dict(repository="o/r", report_id="case"),
                         value=dict(kind="failure"))
        self.receipt = dict(truncated=False, cases=[self.case])

    def test_latest_and_missing(self):
        policy = dict(org="o", repos=["r", "missing"], repository_aliases={"o/old": "o/r"})
        newest = dict(self.row, date="2026-02-01", repo="o/old")
        selected = usage.latest([(newest, []), (self.row, [])], policy)
        self.assertEqual(selected["o/r"], newest)
        self.assertEqual(usage.replay(("o/missing", selected["o/missing"], None))["status"], "missing")

    def test_interpretation(self):
        for changes, expected in [({}, "matched"), ({"truncated": True}, "incomplete"),
                                  ({"cases": []}, "incomplete"),
                                  ({"cases": [self.case] * 2}, "count_mismatch")]:
            with self.subTest(expected=expected):
                self.assertEqual(usage.compare(self.row, self.receipt | changes,
                                               self.live, self.live), expected)
        saved = dict(self.live, exception_type="ValueError")
        self.assertEqual(usage.compare(self.row, self.receipt, self.live, saved), "changed")
        self.case["context"]["report_id"] = "other"
        self.assertEqual(usage.compare(self.row, self.receipt, self.live, self.live),
                         "context_mismatch")

    def test_digest_before_dispatch(self):
        with patch.object(usage, "launch") as launch:
            self.assertEqual(usage.replay(("o/r", self.row, None))["status"], "digest_mismatch")
            launch.assert_not_called()

    def test_real_producer(self):
        row = dict(self.row, sha256=usage._sha256(usage.CORPUS / self.row["xml"]))
        [(repo, _, plan)] = usage.observe({"o/r": row})
        self.assertEqual((repo, plan[0], plan[1]), ("o/r", "1", str(usage.EMPTY.resolve())))
        self.assertIn("junit errors", plan[2])
