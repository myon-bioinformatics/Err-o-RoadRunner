"""Integrated entry: command control and analysis of saved failure evidence."""

from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

from tests.support import Command, ROOT, run_command


def _cli(*args: str):
    return run_command(Command((sys.executable, "-m", "erroroadrunner", *args)), cwd=ROOT)


@pytest.mark.parametrize("subcommand", [(), ("triage",)], ids=["implicit", "explicit"])
def test_triage_accepts_existing_error_arguments(subcommand: tuple[str, ...], tmp_path: Path) -> None:
    result = _cli(
        *subcommand,
        "--project-root", str(tmp_path),
        "--exit-code", "1",
        "ModuleNotFoundError:", "No", "module", "named", "missing_example",
    )
    assert result.returncode == 0, result.stderr
    assert "HINT: possible Python exception (single line; language unconfirmed): ModuleNotFoundError" in result.stdout
    assert "HINT:" in result.stdout


def test_run_preserves_child_arguments_and_output(tmp_path: Path) -> None:
    report = tmp_path / "unused.json"
    args = ["--version", "a b", "semi;colon", "dollar$value"]
    result = _cli(
        "run", "--report-json", str(report), "--",
        sys.executable, "-c", "import json, sys; print(json.dumps(sys.argv[1:]))", *args,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == args
    assert not report.exists()


@pytest.mark.parametrize(
    "entry",
    [
        ("-m", "erroroadrunner", "run"),
        (str(ROOT / "erroroadrunner.py"), "run"),
    ],
    ids=["module-run", "script-run"],
)
def test_monitor_entries_use_the_failure_controller(entry: tuple[str, ...], tmp_path: Path) -> None:
    report = tmp_path / "failure.json"
    result = run_command(
        Command((
            sys.executable, *entry, "--squads", "none", "--report-json", str(report),
            "--", sys.executable, "-c", "raise SystemExit(7)",
        )),
        cwd=ROOT,
    )
    assert result.returncode == 7, result.stderr
    doc = json.loads(report.read_text(encoding="utf-8"))
    assert doc["mode"] == "escalated"
    assert doc["outcome"]["exit_code"] == 7
    assert "non_zero_exit" in doc["escalation_reasons"]


def test_retired_monitor_alias_cannot_launch_a_child(tmp_path: Path) -> None:
    report = tmp_path / "retired.json"
    result = _cli("sentinel", "--report-json", str(report), "--",
                  sys.executable, "-c", "raise SystemExit(7)")
    assert result.returncode == 2, result.stderr
    assert not report.exists()


def test_squad_analyzes_saved_failures_without_a_child_command(tmp_path: Path) -> None:
    report = tmp_path / "investigation.json"
    result = _cli(
        "squad", "--junit", str(ROOT / "tests/fixtures/junit_fail.xml"),
        "--project-root", str(tmp_path), "--squads", "all", "--offline",
        "--report-json", str(report),
    )
    assert result.returncode == 0, result.stderr
    doc = json.loads(report.read_text(encoding="utf-8"))
    assert doc["schema"] == "sentinel-report/v1"
    assert doc["mode"] == "evidence"
    assert doc["command"]["argv"] == []
    assert doc["command"]["reproduce_command"] == ""
    assert doc["outcome"]["exit_code"] is None
    assert doc["outcome"]["raw_exit_code"] is None
    assert doc["records"][0]["error_type"] == "AssertionError"
    assert doc["records"][0]["test_id"] == "tests.test_fail::test_widget"
    assert {item["name"] for item in doc["squads"]} == {"code", "history", "web"}
    assert next(item for item in doc["squads"] if item["name"] == "web")["status"] == "skipped"
    assert "FOUND:" in result.stdout


def test_squad_accepts_valid_junit_without_fabricating_a_failure(tmp_path: Path) -> None:
    report = tmp_path / "investigation.json"
    result = _cli(
        "squad", "--junit", str(ROOT / "tests/fixtures/junit_ok.xml"),
        "--project-root", str(tmp_path), "--squads", "none", "--report-json", str(report),
    )
    assert result.returncode == 0, result.stderr
    doc = json.loads(report.read_text(encoding="utf-8"))
    assert doc["mode"] == "evidence"
    assert not doc["records"]
    assert not doc["outcome"]["junit_failure"]
    assert "non_zero_exit" not in doc["escalation_reasons"]
    assert doc["groups"]["error_count"] == 0
    assert not doc["groups"]["buckets"]
    assert not doc["fix_candidates"]


@pytest.mark.parametrize("kind", ["namespace", "collection"])
def test_squad_recognizes_junit_variants(kind: str, tmp_path: Path) -> None:
    if kind == "namespace":
        xml = (ROOT / "tests/fixtures/junit_fail.xml").read_text(encoding="utf-8")
        xml = xml.replace("<testsuite ", '<testsuite xmlns="urn:junit" ', 1)
    else:
        xml = (
            '<testsuite name="pytest" tests="0" errors="1">'
            '<error message="ImportError: could not collect tests">'
            'ImportError: could not collect tests</error></testsuite>'
        )
    path = tmp_path / "junit.xml"
    path.write_text(xml, encoding="utf-8")
    report = tmp_path / "investigation.json"
    result = _cli(
        "squad", "--junit", str(path), "--project-root", str(tmp_path),
        "--squads", "none", "--report-json", str(report),
    )
    assert result.returncode == 0, result.stderr
    doc = json.loads(report.read_text(encoding="utf-8"))
    assert doc["outcome"]["junit_failure"] is True
    assert "junit_failure" in doc["escalation_reasons"]
    assert "non_zero_exit" not in doc["escalation_reasons"]
    assert doc["outcome"]["exit_code"] is None
    if kind == "namespace":
        assert doc["records"][0]["error_type"] == "AssertionError"
    else:
        assert not doc["records"]  # Collection failed before any testcase existed.
        assert any("could not collect tests" in line for line in doc["triage"]["found"])


@pytest.mark.parametrize(
    "evidence",
    [None, "<testsuite>", "<document />", '<!DOCTYPE testsuite [<!ENTITY x "boom">]><testsuite />'],
    ids=["missing", "malformed", "not-junit", "unsafe-xml"],
)
def test_squad_rejects_unverifiable_evidence(evidence: str | None, tmp_path: Path) -> None:
    path = tmp_path / "input.xml"
    report = tmp_path / "report.json"
    if evidence is not None:
        path.write_text(evidence, encoding="utf-8")
    result = _cli("squad", "--junit", str(path), "--report-json", str(report))
    assert result.returncode == 2
    assert result.stderr
    assert not report.exists()


def test_squad_validates_every_input_before_reporting(tmp_path: Path) -> None:
    malformed = tmp_path / "incomplete.xml"
    malformed.write_text("<testsuite>", encoding="utf-8")
    report = tmp_path / "report.json"
    result = _cli(
        "squad", "--junit", str(ROOT / "tests/fixtures/junit_fail.xml"),
        "--junit", str(malformed), "--report-json", str(report),
    )
    assert result.returncode == 2
    assert not report.exists()


def test_squad_requires_junit_and_does_not_accept_a_wrapped_command(tmp_path: Path) -> None:
    assert _cli("squad").returncode == 2
    marker = tmp_path / "should-not-run"
    result = _cli(
        "squad", "--junit", str(ROOT / "tests/fixtures/junit_fail.xml"), "--",
        sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).touch()",
    )
    assert result.returncode == 2
    assert not marker.exists()


def test_digest_failure_status_is_preserved() -> None:
    result = _cli("digest", str(ROOT / "tests/fixtures/junit_fail.xml"))
    assert result.returncode == 1, result.stderr
    assert "FAIL junit_fail.xml tests.test_fail::test_widget" in result.stdout


def test_squad_pretest_actions_failure_without_junit(tmp_path):
    log = tmp_path / "setup.log"
    # Exact job-log API format: timestamped groups, not an abbreviated gh run-view table.
    log.write_text(
        "2000-01-01T00:00:00.0000000Z ##[group]Run Install dependencies\n"
        "2000-01-01T00:00:01.0000000Z ##[endgroup]\n"
        "2000-01-01T00:00:02.0000000Z ##[error]The action 'Install dependencies' has timed out after 15 minutes.\n"
        "2000-01-01T00:00:03.0000000Z ##[group]Run Upload JUnit\n"
        "2000-01-01T00:00:04.0000000Z ##[warning]No files were found to upload.\n",
        encoding="utf-8",
    )
    report = tmp_path / "investigation.json"
    result = _cli("squad", "--actions-log", str(log), "--squads", "none", "--offline",
                  "--format", "short", "--project-root", str(tmp_path), "--report-json", str(report))
    assert result.returncode == 0, result.stderr
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["schema"] == "sentinel-report/v1" and data["mode"] == "evidence"
    assert data["command"]["argv"] == [] and data["outcome"]["exit_code"] is None
    assert not data["outcome"]["junit_failure"] and not data["records"]
    assert data["evidence"]["junit_paths"] == [] and data["evidence"]["actions_log_path"]
    assert "actions_log_evidence" in data["escalation_reasons"]
    assert any("failing step" in line and "Install dependencies" in line for line in data["triage"]["found"])
    assert any("cancel or timeout signal" in line for line in data["triage"]["found"])
    assert "Actions/JUnit evidence" in result.stdout
    assert data["next_investigation_steps"] and any("do not assume tests ran" in s for s in data["next_investigation_steps"])


@pytest.mark.parametrize("kind", ["missing", "empty", "oversized", "directory"])
def test_squad_rejects_incomplete_actions_log_even_with_valid_junit(tmp_path, kind):
    path = tmp_path / "setup.log"
    if kind == "empty":
        path.write_text("  \n", encoding="utf-8")
    elif kind == "oversized":
        from errlib.triage import MAX_READ_BYTES
        with path.open("wb") as stream:
            stream.truncate(MAX_READ_BYTES + 1)
    elif kind == "directory":
        path.mkdir()
    report = tmp_path / "investigation.json"
    result = _cli("squad", "--actions-log", str(path),
                  "--junit", str(ROOT / "tests/fixtures/junit_ok.xml"),
                  "--report-json", str(report))
    assert result.returncode == 2
    assert not report.exists()
