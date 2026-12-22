"""Cross-report comparison preserves event multiplicity and evidence boundaries."""

import sys
from unittest.mock import patch

import unittest
import io
import json
from contextlib import redirect_stdout, redirect_stderr
from tempfile import TemporaryDirectory
from pathlib import Path

from erroroadrunner import main as cli
from errlib.junit_history import compare_junit, main


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))

    def test_compare(self):
        tmp_path = self.directory

        old, new = tmp_path / "old.xml", tmp_path / "new.xml"
        failure = '<failure message="ValueError: private-marker"/>'
        old.write_text(f'<testsuite><testcase>{failure * 2}<error/></testcase></testsuite>')
        new.write_text(f'''<testsuites xmlns="urn:junit"><testsuite>
            <error>ValueError: private-marker</error>
            <testcase name="private-marker">{failure * 2}
            <error>ValueError: private-marker</error><error/><system-out>private-marker</system-out>
            <failure>TypeError: other</failure><skipped/></testcase></testsuite></testsuites>''')
        with patch.object(sys, "argv", ["compare", str(old), str(new)]):
            main()
        output = self.output.getvalue()
        assert "private-marker" not in output
        rows = json.loads(output)
        assert [(r["status"], r["previous_event"]) for r in rows] == [
            ("new", None), ("repeated", 1), ("repeated", 1),
            ("new", None), ("unclassified", None), ("new", None),
        ]
        self.output.seek(0)
        self.output.truncate()
        assert cli(["junit-history", str(old), str(new)]) == 0
        assert json.loads(self.output.getvalue()) == rows
        assert rows[0]["scope"] == "testsuite"
        assert [r["event"] for r in rows] == list(range(1, 7))


    def test_invalid_inputs(self):
        tmp_path = self.directory
        good, bad = tmp_path / "ok.xml", tmp_path / "bad.xml"
        good.write_text("<testsuite/>")
        assert compare_junit(good, good) == []
        for xml in ("<other/>", "<testsuite>", "<!DOCTYPE testsuite><testsuite/>"):
            bad.write_text(xml)
            for pair in ((bad, good), (good, bad)):
                with patch.object(sys, "argv", ["compare", *map(str, pair)]), self.assertRaises(SystemExit) as exc:
                    main()
                assert exc.exception.code == 2
                assert not self.output.getvalue()


# 🪪 identities, history, attempts, the failure ledger and Flutter conversion (received from PySaiyanWeBoo #617)

import hashlib
import xml.etree.ElementTree as ET

from errlib import junit_history as jh

SHA = "a" * 40


def ndjson(events):
    return "\n".join(json.dumps(e) for e in events)


def flutter_case(tid, sid, name, result="success", **done):
    return [{"type": "testStart", "test": {"id": tid, "suiteID": sid, "name": name}}, {"type": "testDone", "testID": tid, "result": result, **done}]


def sample(test="test_one", kind="failure", report="run-specific"):
    return {"category": "test_failure", "context": {"repository": "myon-bioinformatics/flutter_navigation_basic", "report_id": report, "commit_sha": None},
            "value": {"class": "test_oracle", "test": test, "kind": kind}}


class IdentityHistoryTests(unittest.TestCase):
    def test_the_fingerprint_ignores_run_specific_context(self):
        a = jh.junit_history_load(json.dumps(sample(report="first")) + "\n")
        b = jh.junit_history_load(json.dumps(sample(report="second")) + "\n")
        self.assertEqual(a[0]["fingerprint"], b[0]["fingerprint"])
        token = json.dumps({"class": "test_oracle", "kind": "failure", "repository": "myon-bioinformatics/flutter_navigation_basic", "test": "test_one"}, separators=(",", ":"))
        self.assertEqual(a[0]["fingerprint"], "junit-basic-v1:" + hashlib.sha256(token.encode()).hexdigest())
        self.assertEqual(len({x["fingerprint"] for x in jh.junit_history_load([sample(kind=k) for k in ("failure", "error")])}), 2)

    def test_new_recurring_and_resolved_with_counts(self):
        rows = lambda name, count: jh.junit_history_load([sample(name)] * count)
        report = jh.junit_history(rows("same", 2) + rows("new", 1), rows("old", 1) + rows("same", 1), commit_sha=SHA, run_id="42", previous_commit_sha="b" * 40, previous_run_id="41")
        self.assertEqual(report["summary"], {"new": 1, "recurring": 1, "resolved": 1})
        recurring = next(x for x in report["findings"] if x["status"] == "recurring")
        self.assertEqual((recurring["previous_count"], recurring["current_count"]), (1, 2))
        self.assertEqual([f["fingerprint"] for f in report["findings"]], sorted(f["fingerprint"] for f in report["findings"]))
        self.assertEqual((report["schema"], report["fingerprint_scope"]), ("junit-history/1", "repository+class+test+kind (not root cause)"))

    def test_bad_history_input_is_an_error(self):
        for kwargs in ({"commit_sha": "invalid", "run_id": "42"}, {"commit_sha": SHA, "run_id": "4x"}, {"commit_sha": SHA, "run_id": "42", "previous_commit_sha": "zz"},
                       {"commit_sha": SHA, "run_id": "42", "previous_run_id": "-1"}, {"commit_sha": SHA + "\n", "run_id": "42"}):
            with self.assertRaises(ValueError, msg=kwargs):
                jh.junit_history([], [], **kwargs)
        for records in ([{"category": "test_failure", "context": {}, "value": {}}], [{"category": "test_failure", "context": [], "value": {}}],
                        [{"category": "test_failure", "context": {"repository": "a/b"}, "value": {"class": "", "test": "t", "kind": "failure"}}],
                        '{"category": "test_failure"}\n{broken', '{"a": NaN}'):
            with self.assertRaises(ValueError, msg=records):
                jh.junit_history_load(records)
        self.assertEqual(jh.junit_history_load([{"category": "other"}, 5, None]), [])

    def test_failure_records_drop_parameters_and_messages(self):
        cases = [{"class": "tests.test_a[py3]", "name": "test_x[1-2]", "kind": "failure"}, {"class": "tests.test_a", "name": "test_x[3-4]", "kind": "error"},
                 {"class": "", "name": "solo", "kind": "failure"}, {"class": "c", "name": "fine", "kind": None}]
        got = jh.failure_records(cases, "o/n")
        self.assertEqual([r["value"] for r in got["records"]], [{"class": "tests.test_a", "test": "test_x", "kind": "failure"}, {"class": "tests.test_a", "test": "test_x", "kind": "error"},
                                                               {"class": "(none)", "test": "solo", "kind": "failure"}])
        self.assertFalse(got["truncated"])
        many = [{"class": "c", "name": f"t{i}", "kind": "failure"} for i in range(7)]
        self.assertEqual((len(jh.failure_records(many, max_cases=5)["records"]), jh.failure_records(many, max_cases=5)["truncated"]), (5, True))
        self.assertFalse(jh.failure_records(many, max_cases=7)["truncated"])
        for repo in ("", "no-slash", "a/b/c", "a/ b", None):
            with self.assertRaises(ValueError, msg=repo):
                jh.failure_records(cases, repo)

    def test_two_reports_diff_by_identity(self):
        suite = lambda *names: ('<testsuites xmlns="urn:junit"><testsuite>' + "".join(f'<testcase classname="c" name="{n}"><failure message="private-marker"/></testcase>' for n in names)
                                + '<testcase name="fine"/></testsuite></testsuites>')
        directory = Path(self.enterContext(TemporaryDirectory()))
        old, new = directory / "old.xml", directory / "new.xml"
        old.write_text(suite("same", "gone"))
        new.write_text(suite("same", "new", "same[2]"))
        diff = jh.compare_junit(old, new, identity=True)
        self.assertEqual(diff["summary"], {"new": 1, "recurring": 1, "resolved": 1})
        recurring = next(f for f in diff["findings"] if f["status"] == "recurring")
        self.assertEqual((recurring["current_count"], recurring["previous_count"]), (2, 1), "a parameterized failure shares its identity")
        self.assertEqual((diff["schema"], recurring["identity"]["repository"]), ("junit-diff/1", "local/report"))
        output = io.StringIO()
        with redirect_stdout(output):
            assert cli(["junit-history", "--identity", str(old), str(new)]) == 0
        self.assertNotIn("private-marker", output.getvalue())
        self.assertEqual(json.loads(output.getvalue()), diff)


class AttemptLedgerTests(unittest.TestCase):
    def test_attempt_records_say_when_a_retry_recovered(self):
        first, second = {"exit_code": 1}, {"exit_code": 0}
        self.assertEqual({k: jh.attempt_history("deno", ["a.ts"], [first, second])[k] for k in ("initial_failed", "flaky_recovered")}, {"initial_failed": True, "flaky_recovered": True})
        self.assertFalse(jh.attempt_history("deno", ["a.ts"], [first, first])["flaky_recovered"])
        self.assertFalse(jh.attempt_history("deno", ["a.ts"], [second])["initial_failed"])

    def test_the_failure_ledger_accumulates_without_raw_text_and_rejects_corruption(self):
        attempts = [{"failures": [{"kind": "failure", "message_sha256": "a" * 64}]}]
        once = jh.failure_ledger_update(None, "node", attempts)
        twice = jh.failure_ledger_update(once, "node", attempts)
        self.assertEqual((once["schema"], next(iter(once["patterns"].values()))["occurrences"], next(iter(twice["patterns"].values()))["occurrences"]), ("failure-patterns/1", 1, 2))
        for broken in ({"schema": "x", "patterns": {}}, {"schema": "failure-patterns/1", "patterns": []}, [], "text"):
            with self.assertRaises(ValueError, msg=broken):
                jh.failure_ledger_update(broken, "node", attempts)
        many = [{"failures": [{"kind": "failure", "message_sha256": f"{i:064x}"} for i in range(jh.LEDGER_MAX_PATTERNS + 1)]}]
        with self.assertRaises(ValueError):
            jh.failure_ledger_update(None, "node", many)
        path = Path(self.enterContext(TemporaryDirectory())) / "patterns.json"
        jh.failure_ledger_file(path, "node", attempts)
        jh.failure_ledger_file(path, "node", attempts)
        self.assertEqual(next(iter(json.loads(path.read_text())["patterns"].values()))["occurrences"], 2)
        path.write_text("{broken")
        with self.assertRaises(ValueError):
            jh.failure_ledger_file(path, "node", attempts)
        self.assertEqual(path.read_text(), "{broken")


class FlutterMachineJunitTests(unittest.TestCase):
    def convert(self, events):
        return jh.flutter_machine_junit(ndjson(events))

    def test_skip_hidden_failure_and_suite_identity_follow_the_protocol(self):
        suite = lambda sid, path: {"type": "suite", "suite": {"id": sid, "path": path}}
        events = [suite(0, "test/a_test.dart"), suite(1, "test/b_test.dart"), *flutter_case(1, 0, "loading test/a_test.dart", hidden=True), *flutter_case(2, 0, "same name"),
                  *flutter_case(3, 1, "same name"), {"type": "testStart", "test": {"id": 4, "suiteID": 1, "name": "skip me", "metadata": {"skipReason": "known: gap"}}},
                  {"type": "testDone", "testID": 4, "result": "success", "skipped": True}, {"type": "testStart", "test": {"id": 5, "suiteID": 1, "name": "fails"}},
                  {"type": "error", "testID": 5, "error": "expected true"}, {"type": "testDone", "testID": 5, "result": "failure"}, {"type": "done", "success": False}]
        done = self.convert(events)
        cases = ET.fromstring(done["xml"].encode()).findall("testcase")
        self.assertEqual(done["tests"], 4)
        self.assertEqual([(c.get("classname"), c.get("name")) for c in cases],
                         [("test/a_test.dart", "same name"), ("test/b_test.dart", "same name"), ("test/b_test.dart", "skip me"), ("test/b_test.dart", "fails")])
        self.assertEqual(cases[2].find("skipped").get("message"), "known: gap")
        self.assertEqual(cases[3].find("failure").text, "expected true")

    def test_incomplete_or_inconsistent_events_are_rejected(self):
        done = {"type": "done", "success": True}
        bad = {
            "only hidden": [*flutter_case(1, 0, "loading x", hidden=True), done],
            "no done": [{"type": "testStart", "test": {"id": 1, "name": "x"}}, {"type": "testDone", "testID": 1, "result": "success"}],
            "never completed": [{"type": "testStart", "test": {"id": 1, "name": "x"}}, done],
            "bad result": [*flutter_case(1, 0, "x", result="weird"), done],
            "duplicate id": [*flutter_case(1, 0, "x"), {"type": "testStart", "test": {"id": 1, "name": "y"}}, done],
            "boolean id": [{"type": "testStart", "test": {"id": True, "name": "x"}}, done],
            "nameless": [*flutter_case(1, 0, ""), done],
            "orphan error": [{"type": "error", "testID": 9, "error": "e"}, *flutter_case(1, 0, "x"), done],
            "repeated completion": [*flutter_case(1, 0, "x"), {"type": "testDone", "testID": 1, "result": "success"}, done],
        }
        for name, events in bad.items():
            with self.assertRaises(ValueError, msg=name):
                self.convert(events)
        for text in ("{broken", "42", "[]", '{"a": NaN}'):
            with self.assertRaises(ValueError, msg=text):
                jh.flutter_machine_junit(text)

    def test_the_converted_xml_is_exact_and_always_parses(self):
        events = [{"type": "suite", "suite": {"id": 0, "path": 'test/<a>&"b".dart'}}, *flutter_case(1, 0, 'x < y & "z"\ttab'), {"type": "testStart", "test": {"id": 2, "suiteID": 0, "name": "bad"}},
                  {"type": "error", "testID": 2, "error": "boom \x1b[31mred\x1b[0m < & >", "stackTrace": "line1\nline2"}, {"type": "testDone", "testID": 2, "result": "failure"},
                  {"type": "testStart", "test": {"id": 3, "suiteID": 0, "name": "gap", "metadata": {"skipReason": 'xfail: "q"'}}},
                  {"type": "testDone", "testID": 3, "result": "success", "skipped": True}, {"type": "testStart", "test": {"id": 4, "suiteID": 0, "name": "empty failure"}},
                  {"type": "testDone", "testID": 4, "result": "error"}, {"type": "done", "success": False}]
        xml = self.convert(events)["xml"]
        self.assertEqual(xml, '<?xml version="1.0" encoding="UTF-8"?>\n<testsuite name="flutter" tests="4">\n'   # 🏷 written by Ironmate's structure_to_xml
                              '  <testcase name=\'x &lt; y &amp; "z"&#9;tab\' classname=\'test/&lt;a&gt;&amp;"b".dart\'></testcase>\n'
                              '  <testcase name="bad" classname=\'test/&lt;a&gt;&amp;"b".dart\'><failure message="Flutter test failure">boom \ufffd[31mred\ufffd[0m &lt; &amp; &gt;\nline1\nline2</failure></testcase>\n'
                              '  <testcase name="gap" classname=\'test/&lt;a&gt;&amp;"b".dart\'><skipped message=\'xfail: "q"\'></skipped></testcase>\n'
                              '  <testcase name="empty failure" classname=\'test/&lt;a&gt;&amp;"b".dart\'><error message="Flutter test error"></error></testcase>\n</testsuite>\n')
        self.assertEqual(ET.fromstring(xml.encode()).findall("testcase")[0].get("name"), 'x < y & "z"\ttab')
        directory = Path(self.enterContext(TemporaryDirectory()))
        (directory / "flutter.xml").write_text(xml, encoding="utf-8")
        self.assertEqual([r["status"] for r in compare_junit(directory / "flutter.xml", directory / "flutter.xml")], ["repeated", "repeated"])
