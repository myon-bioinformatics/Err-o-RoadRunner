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
