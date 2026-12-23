"""Sentinel wrapper: monitoring, escalation, stdout formats, fix candidates.

- sentinel: Sentinel wrapper: idle monitoring, escalation, redaction, and fail-safe behaviour.
- sentinel_formats: Sentinel stdout formats, fix_candidates rules, and error grouping.
- sentinel_missing_command_hints: missing_command fix candidates vs Dart / filesystem hint context.
"""

from __future__ import annotations

import json, statistics, sys, time
from pathlib import Path
from unittest import mock

import pytest

from errlib.junit_redact import find_corpus_leaks
from erroroadrunner import (
    _fix_rules,
    build_escalation_report,
    build_fix_candidates,
    build_groups,
    extract_normalized_errors,
    FORMAT_FULL,
    FORMAT_PORCELAIN,
    FORMAT_SHORT,
    FORMAT_TABLE,
    parse_group_by,
    render_stdout_format,
    render_stop_stdout,
    run_command,
    SCHEMA_VERSION,
)
from errlib.sentinel import (
    EXIT_GO,
    EXIT_STOP,
    is_go_signal,
    is_stop_signal,
    RingBuffer,
    run_wrapped_command,
    RunOutcome,
    TIMEOUT_EXIT,
    WatchState,
)


from tests.support import load_vendored

cli_args = load_vendored("err_o_roadrunner_cli_args", "vendor/cli_args.py")


# ──── sentinel ────────────────────────────────────────────────────

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures"
README_STDERR = FIX / "readme" / "inputs" / "python_module_not_found.stderr"
ACTIONS_LOG = FIX / "actions_logs" / "two_failing_steps.log"


def _run_sentinel(
    *cmd: str,
    env: dict[str, str] | None = None,
    **kwargs: str | bool,
) -> cli_args.CommandResult:
    command = cli_args.Command((sys.executable, "-m", "erroroadrunner", "run"))
    for key, value in kwargs.items():
        flag = "--" + key.replace("_", "-")
        if value is True:
            command = command.flag(flag)
        elif value:
            command = command.option(flag, str(value))
    return cli_args.run_command(command.passthrough(cmd, separator=True), cwd=ROOT, env=cli_args.build_env(env))


@pytest.mark.sentinel
def test_success_does_not_write_report_json(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    proc = _run_sentinel("true", report_json=str(report_path))
    assert proc.returncode == 0
    assert not report_path.exists()


@pytest.mark.sentinel
def test_exit_zero_does_not_invoke_triage_classifier() -> None:
    with mock.patch("erroroadrunner._call_triage") as triage_mock:
        code = run_command(["--", "true"])
    assert code == 0
    triage_mock.assert_not_called()


@pytest.mark.sentinel
def test_junit_not_scanned_on_exit_zero_without_junit_flag() -> None:
    with mock.patch("errlib.triage.validate_junit_paths") as junit_mock:
        assert run_command(["--", "true"]) == 0
    junit_mock.assert_not_called()


@pytest.mark.sentinel
def test_exit_mode_signal_stop_and_go() -> None:
    assert run_command(["--exit-mode", "signal", "--", "true"]) == EXIT_STOP
    assert (
        run_command(["--exit-mode", "signal", "--", "sh", "-c", "exit 3"])
        == EXIT_GO
    )


@pytest.mark.sentinel
def test_missing_command_returns_127_and_escalates(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    missing = "definitely-missing-cmd-err-o-roadrunner-xyz"
    proc = _run_sentinel(missing, report_json=str(report_path), print_triage=True)
    assert proc.returncode == 127
    doc = json.loads(report_path.read_text(encoding="utf-8"))
    assert doc["outcome"]["exit_code"] == 127
    assert any("wrapper:FileNotFoundError" in r for r in doc["escalation_reasons"])


@pytest.mark.sentinel
def test_non_executable_returns_126_and_escalates(tmp_path: Path) -> None:
    script = tmp_path / "not_executable.sh"
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o644)
    report_path = tmp_path / "report.json"
    proc = _run_sentinel(str(script), report_json=str(report_path))
    assert proc.returncode == 126
    doc = json.loads(report_path.read_text(encoding="utf-8"))
    assert doc["outcome"]["exit_code"] == 126


@pytest.mark.sentinel
def test_timeout_exit_code_124_in_child_mode_and_json(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    proc = _run_sentinel(
        sys.executable,
        "-c",
        "import time; time.sleep(30)",
        timeout="0.3",
        report_json=str(report_path),
    )
    assert proc.returncode == TIMEOUT_EXIT
    doc = json.loads(report_path.read_text(encoding="utf-8"))
    assert doc["outcome"]["timed_out"] is True
    assert doc["outcome"]["exit_code"] == TIMEOUT_EXIT
    assert doc["outcome"]["termination_signal"] in ("SIGTERM", "SIGKILL")


@pytest.mark.sentinel
def test_process_group_permission_failure_preserves_timeout(monkeypatch):
    import errno
    import signal
    import subprocess
    from errlib import sentinel as sentinel_mod

    if not sentinel_mod._USE_PROCESS_GROUP:
        pytest.skip("POSIX process groups only")
    proc = mock.Mock(pid=4242, returncode=None)
    proc.stdout = mock.Mock(read=mock.Mock(return_value=b""))
    proc.stderr = mock.Mock(read=mock.Mock(return_value=b""))
    proc.poll.return_value = None
    proc.wait.side_effect = [subprocess.TimeoutExpired("child", 0.1),
                             subprocess.TimeoutExpired("child", 2),
                             subprocess.TimeoutExpired("child", 2)]
    proc.send_signal.side_effect = PermissionError(errno.EPERM, "denied")
    with monkeypatch.context() as patch:
        patch.setattr(sentinel_mod.subprocess, "Popen", lambda *a, **kw: proc)
        patch.setattr(sentinel_mod.os, "killpg",
                      mock.Mock(side_effect=PermissionError(errno.EPERM, "denied")))
        state, outcome = run_wrapped_command(["controlled"], cwd=None, timeout=0.1, env=None)
    assert outcome.timed_out and outcome.effective_exit_code == TIMEOUT_EXIT
    assert outcome.exit_code is None and outcome.termination_signal is None
    assert proc.wait.call_args_list == [mock.call(timeout=0.1), mock.call(timeout=2.0), mock.call(timeout=2.0)]
    assert proc.send_signal.call_args_list == [mock.call(signal.SIGTERM), mock.call(signal.SIGKILL)]
    assert [(row["operation"], row["error"]) for row in outcome.process_errors] == [
        ("killpg", "PermissionError"), ("send_signal", "PermissionError"),
        ("killpg", "PermissionError"), ("send_signal", "PermissionError"), ("wait", "TimeoutExpired")]
    assert outcome.process_errors[0]["errno"] == errno.EPERM
    report = build_escalation_report(state, outcome, project_root=None, junit_paths=[],
                                     actions_log_path=None, hooks=[], hook_timeout=5)
    assert report["outcome"]["exit_code"] == TIMEOUT_EXIT
    assert report["outcome"]["process_errors"] == outcome.process_errors
    assert "process_control_failure" in report["escalation_reasons"]


@pytest.mark.sentinel
def test_process_control_does_not_signal_finished_child(monkeypatch):
    from errlib import sentinel as sentinel_mod

    proc = mock.Mock(pid=4242, returncode=0)
    group = mock.Mock()
    monkeypatch.setattr(sentinel_mod.os, "killpg", group, raising=False)
    errors = []
    assert not sentinel_mod._send_owned_signal(proc, proc.pid, 15, errors=errors, phase="forward")
    group.assert_not_called()
    proc.send_signal.assert_not_called()
    assert not errors


@pytest.mark.sentinel
def test_group_denial_records_direct_child_fallback(monkeypatch):
    import errno
    import signal
    from errlib import sentinel as sentinel_mod

    if not sentinel_mod._USE_PROCESS_GROUP:
        pytest.skip("POSIX process groups only")
    proc = mock.Mock(pid=4242, returncode=None)
    proc.poll.return_value = None
    monkeypatch.setattr(sentinel_mod.os, "killpg",
                        mock.Mock(side_effect=PermissionError(errno.EPERM, "denied")))
    errors = []
    assert sentinel_mod._send_owned_signal(proc, proc.pid, signal.SIGTERM, errors=errors, phase="forward")
    proc.send_signal.assert_called_once_with(signal.SIGTERM)
    assert errors == [{"phase": "forward", "operation": "killpg",
                       "error": "PermissionError", "errno": errno.EPERM}]


@pytest.mark.sentinel
def test_wrapped_command_starts_new_session_on_posix() -> None:
    from errlib import sentinel as sentinel_mod

    if not sentinel_mod._USE_PROCESS_GROUP:
        pytest.skip("POSIX process groups only")
    fake = mock.Mock()
    fake.pid = 4242
    fake.stdout = mock.Mock(read=mock.Mock(return_value=b""))
    fake.stderr = mock.Mock(read=mock.Mock(return_value=b""))
    fake.wait = mock.Mock(return_value=None)
    fake.returncode = 0
    with mock.patch("subprocess.Popen", return_value=fake) as popen_cls:
        run_wrapped_command(["true"], cwd=None, timeout=None, env=None, ring_bytes=4096)
    _, kwargs = popen_cls.call_args
    assert kwargs.get("start_new_session") is True


@pytest.mark.sentinel
def test_exit_zero_traceback_stderr_stops_by_default(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    script = (
        "import sys\n"
        "sys.stderr.write("
        "'Traceback (most recent call last):\\n"
        "  File \"x.py\", line 1\\nRuntimeError: quiet\\n')"
        "\n"
    )
    proc = _run_sentinel(sys.executable, "-c", script, report_json=str(report_path))
    assert proc.returncode == 0
    assert not report_path.exists()


@pytest.mark.sentinel
def test_go_on_stderr_traceback_flag(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    script = (
        "import sys\n"
        "sys.stderr.write("
        "'Traceback (most recent call last):\\n"
        "  File \"x.py\", line 1\\nRuntimeError: loud\\n')"
        "\n"
    )
    proc = _run_sentinel(
        sys.executable,
        "-c",
        script,
        go_on_stderr_traceback=True,
        report_json=str(report_path),
        print_triage=True,
    )
    assert proc.returncode == 0
    assert report_path.is_file()
    doc = json.loads(report_path.read_text(encoding="utf-8"))
    assert "stderr_traceback" in doc["escalation_reasons"]


@pytest.mark.sentinel
def test_python_failure_escalates_json_and_triage(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    secret = "ghp_" + "A" * 40
    env = {"GITHUB_TOKEN": secret, "PYTHONPATH": ""}
    script = (
        "import sys\n"
        "raise ModuleNotFoundError(\"No module named 'totally_missing_pkg_xyz'\")\n"
    )
    proc = _run_sentinel(
        sys.executable,
        "-c",
        script,
        report_json=str(report_path),
        print_triage=True,
        env=env,
    )
    assert proc.returncode != 0
    assert report_path.is_file()
    doc = json.loads(report_path.read_text(encoding="utf-8"))
    assert doc["schema"] == SCHEMA_VERSION
    assert doc["mode"] == "escalated"
    assert "non_zero_exit" in doc["escalation_reasons"]
    assert "ModuleNotFoundError" in "\n".join(doc["triage"]["found"])
    assert "FOUND: python exception type: ModuleNotFoundError" in proc.stdout
    blob = report_path.read_text(encoding="utf-8") + proc.stdout + proc.stderr
    assert secret not in blob
    assert not find_corpus_leaks(blob)


@pytest.mark.sentinel
def test_node_failure_via_log_fixture(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    proc = _run_sentinel(
        "node",
        "-e",
        "console.error('Error: boom'); process.exit(1)",
        report_json=str(report_path),
        print_triage=True,
    )
    assert proc.returncode == 1
    doc = json.loads(report_path.read_text(encoding="utf-8"))
    joined = "\n".join(doc["triage"]["found"] + doc["triage"]["hints"])
    assert "node" in joined.lower() or "exit code" in joined


@pytest.mark.sentinel
@pytest.mark.parametrize("xml", [
    '<testsuite><testcase name="t"><failure message="nope"/></testcase></testsuite>',
    '<testsuite xmlns="urn:junit"><testcase name="t"><failure message="nope"/></testcase></testsuite>',
    '<j:testsuites xmlns:j="urn:junit"><j:testsuite><j:testcase name="t">'
    '<j:error message="nope"/></j:testcase></j:testsuite></j:testsuites>',
    '<testsuite name="collection"><error message="collection failed"/></testsuite>',
])
def test_junit_failure_with_zero_exit(tmp_path: Path, xml: str) -> None:
    junit = tmp_path / "junit.xml"
    junit.write_text(xml, encoding="utf-8")
    report_path = tmp_path / "report.json"
    proc = _run_sentinel(
        "true",
        junit=str(junit),
        report_json=str(report_path),
    )
    assert proc.returncode == 0
    doc = json.loads(report_path.read_text(encoding="utf-8"))
    assert doc["outcome"]["junit_failure"] is True
    assert "junit_failure" in doc["escalation_reasons"]


@pytest.mark.sentinel
@pytest.mark.parametrize("raw", [
    None,
    b"<testsuite>",
    b"<!DOCTYPE testsuite><testsuite/>",
    b"<configuration/>",
    b'<testsuite><testcase name="invalid-\xff"/></testsuite>',
    b'<testsuite><testcase name="invalid-\x01"/></testsuite>',
])
@pytest.mark.parametrize("exit_mode,expected", [("signal", EXIT_GO), ("child", 0)])
def test_invalid_junit_cannot_trigger_stop(tmp_path, raw, exit_mode, expected):
    junit = tmp_path / "unknown.xml"
    if raw is not None:
        junit.write_bytes(raw)
    report = tmp_path / "report.json"
    assert run_command([
        "--exit-mode", exit_mode, "--format", "short", "--junit", str(junit),
        "--report-json", str(report), "--offline", "--squads", "none", "--", "true",
    ]) == expected
    doc = json.loads(report.read_text(encoding="utf-8"))
    assert "junit_evidence_invalid" in doc["escalation_reasons"]
    assert doc["outcome"]["exit_code"] == 0
    assert doc["outcome"]["junit_failure"] is False
    assert any("junit evidence validation:" in row for row in doc["triage"]["not_found"])


@pytest.mark.sentinel
@pytest.mark.parametrize("invalid_first", [False, True])
def test_observed_failure_and_invalid_junit_are_both_preserved(tmp_path, invalid_first):
    failed = tmp_path / "failed.xml"
    failed.write_bytes(b'<testsuite><testcase name="bad"><failure/></testcase></testsuite>')
    invalid = tmp_path / "invalid.xml"
    invalid.write_bytes(b"<testsuite>")
    inputs = [invalid, failed] if invalid_first else [failed, invalid]
    report = tmp_path / "report.json"
    assert run_command([
        "--exit-mode", "signal", "--junit", str(inputs[0]), "--junit", str(inputs[1]),
        "--report-json", str(report), "--offline", "--squads", "none", "--", "true",
    ]) == EXIT_GO
    doc = json.loads(report.read_text(encoding="utf-8"))
    assert {"junit_failure", "junit_evidence_invalid"} <= set(doc["escalation_reasons"])
    assert doc["outcome"]["junit_failure"] is True
    assert any("invalid.xml" in row for row in doc["triage"]["not_found"])
    assert any("junit failures" in row for row in doc["triage"]["found"])


@pytest.mark.sentinel
@pytest.mark.parametrize("raw", [None, b"<testsuite>"])
def test_invalid_junit_preserves_child_failure_report(tmp_path, raw):
    junit = tmp_path / "unknown.xml"
    if raw is not None:
        junit.write_bytes(raw)
    report = tmp_path / "report.json"
    assert run_command([
        "--junit", str(junit), "--report-json", str(report),
        "--offline", "--squads", "none", "--", sys.executable, "-c",
        'import sys; print("RuntimeError: child primary failure", file=sys.stderr); sys.exit(7)',
    ]) == 7
    doc = json.loads(report.read_text(encoding="utf-8"))
    assert {"non_zero_exit", "junit_evidence_invalid"} <= set(doc["escalation_reasons"])
    assert doc["outcome"]["exit_code"] == 7
    assert "child primary failure" in doc["capture"]["stderr_tail"]
    assert any("child primary failure" in row for row in doc["triage"]["found"])


@pytest.mark.sentinel
def test_actions_log_included_in_escalation(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    proc = _run_sentinel(
        "false",
        actions_log=str(ACTIONS_LOG),
        report_json=str(report_path),
        print_triage=True,
    )
    doc = json.loads(report_path.read_text(encoding="utf-8"))
    found = "\n".join(doc["triage"]["found"])
    assert "actions log" in found


@pytest.mark.sentinel
def test_escalation_failure_preserves_child_exit_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report_path = tmp_path / "report.json"
    secret = "private-diagnostic-value"
    with mock.patch(
        "erroroadrunner.build_escalation_report",
        side_effect=RuntimeError(f"api_key={secret}"),
    ):
        code = run_command(
            ["--report-json", str(report_path), "--", "sh", "-c", "exit 7"],
        )
    assert code == 7
    notice = capsys.readouterr().err
    assert "RuntimeError" in notice
    assert secret not in notice
    assert "<redacted>" in notice


@pytest.mark.sentinel
def test_ring_buffer_trims_old_bytes() -> None:
    ring = RingBuffer(20)
    ring.append(b"0123456789", "stdout")
    ring.append(b"abcdefghij", "stdout")
    text = ring.text()
    assert len(text.encode()) <= 20
    assert text.endswith("abcdefghij") or "abc" in text


@pytest.mark.sentinel
def test_stop_path_subprocess_overhead_median() -> None:
    """Fresh interpreter per call; target ~55ms median on dev machines."""
    times: list[float] = []
    for _ in range(12):
        start = time.perf_counter()
        proc = cli_args.run_cli(ROOT / "erroroadrunner.py", "run", "--", "true", cwd=ROOT)
        assert proc.returncode == 0
        times.append(time.perf_counter() - start)
    median = statistics.median(times)
    assert median < 1.5, f"stop path median {median:.3f}s too high"


@pytest.mark.sentinel
def test_diagnostic_hook_runs_on_escalation(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    hook_marker = tmp_path / "hook.ran"
    proc = _run_sentinel(
        "false",
        report_json=str(report_path),
        hook=f"touch {hook_marker}",
    )
    assert proc.returncode != 0
    assert hook_marker.is_file()
    doc = json.loads(report_path.read_text(encoding="utf-8"))
    assert doc.get("diagnostic_hooks")


@pytest.mark.sentinel
def test_build_escalation_from_fixture_stderr() -> None:
    stderr = README_STDERR.read_text(encoding="utf-8")
    state = WatchState(
        command_argv=[sys.executable, "-m", "erroroadrunner"],
        stdout_tail=RingBuffer(4096),
        stderr_tail=RingBuffer(4096),
    )
    state.stderr_tail.append(stderr.encode(), "stderr")
    outcome = RunOutcome(exit_code=1, effective_exit_code=1)
    doc = build_escalation_report(
        state,
        outcome,
        project_root=ROOT,
        junit_paths=[],
        actions_log_path=None,
        hooks=[],
        hook_timeout=5,
    )
    hints = doc["triage"]["hints"]
    assert hints, "expected HINT floor for standard Python stderr"
    assert not any(
        ln == "recognized failure pattern in log/stderr"
        for ln in doc["triage"]["not_found"]
    )


@pytest.mark.sentinel
def test_signal_escalation(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    proc = _run_sentinel(
        sys.executable,
        "-c",
        "import os, signal; os.kill(os.getpid(), signal.SIGTERM)",
        report_json=str(report_path),
    )
    assert proc.returncode != 0
    doc = json.loads(report_path.read_text(encoding="utf-8"))
    assert doc["outcome"]["signal"] == "SIGTERM"
    assert any(r.startswith("signal:") for r in doc["escalation_reasons"])


@pytest.mark.sentinel
def test_stop_and_go_signal_matrix() -> None:
    assert is_go_signal(
        RunOutcome(exit_code=1, effective_exit_code=1),
        junit_failure=False,
        stderr_text="",
        go_on_stderr_traceback=False,
    )
    assert is_stop_signal(
        RunOutcome(exit_code=0, effective_exit_code=0),
        junit_failure=False,
        stderr_text="",
        go_on_stderr_traceback=False,
    )
    assert is_go_signal(
        RunOutcome(exit_code=0, effective_exit_code=0, timed_out=True),
        junit_failure=False,
        stderr_text="",
        go_on_stderr_traceback=False,
    )
    assert is_go_signal(
        RunOutcome(exit_code=0, effective_exit_code=0),
        junit_failure=True,
        stderr_text="",
        go_on_stderr_traceback=False,
    )


@pytest.mark.sentinel
def test_sentinel_marker_runs_on_the_supported_python() -> None:
    """Guardrail: sentinel tests are not skipped on supported CPython (requires-python >=3.12)."""
    assert sys.version_info >= (3, 12)


# ──── sentinel_formats ────────────────────────────────────────────

SENTINEL_FIX = ROOT / "tests" / "fixtures" / "sentinel"
GOLDEN = SENTINEL_FIX / "golden"


def _load_struct(name: str) -> dict[str, list[str]]:
    return json.loads((SENTINEL_FIX / name).read_text(encoding="utf-8"))


def _doc_from_structured(
    structured: dict[str, list[str]],
    outcome: RunOutcome | None = None,
    *,
    group_by: tuple[str, ...] = ("error_type",),
    sort: str = "count",
) -> dict:
    outcome = outcome or RunOutcome(exit_code=1, effective_exit_code=1)
    reproduce = "pytest -q"
    errors = extract_normalized_errors(structured, outcome)
    return {
        "schema": SCHEMA_VERSION,
        "mode": "escalated",
        "triage": structured,
        "command": {"reproduce_command": reproduce},
        "timing": {"elapsed_seconds": 0.0},
        "outcome": {
            "exit_code": outcome.effective_exit_code,
            "raw_exit_code": outcome.exit_code,
            "timed_out": outcome.timed_out,
            "junit_failure": outcome.junit_failure,
        },
        "fix_candidates": build_fix_candidates(structured, reproduce_command=reproduce),
        "groups": build_groups(errors, group_by=group_by, sort=sort),
    }


@pytest.mark.sentinel
def test_parse_group_by_keys() -> None:
    assert parse_group_by("error_type,language") == ("error_type", "language")
    with pytest.raises(ValueError):
        parse_group_by("error_type,bogus")


@pytest.mark.sentinel
@pytest.mark.parametrize(
    "group_by",
    [
        ("error_type",),
        ("language",),
        ("phase",),
        ("signature",),
        ("location",),
        ("kind",),
    ],
)
def test_group_by_golden_keys(group_by: tuple[str, ...]) -> None:
    structured = _load_struct("pydantic_validation.found.json")
    outcome = RunOutcome(exit_code=1, effective_exit_code=1)
    errors = extract_normalized_errors(structured, outcome)
    groups = build_groups(errors, group_by=group_by, sort="count")
    golden_path = GOLDEN / f"groups_{'_'.join(group_by)}_pydantic.txt"
    golden_path.parent.mkdir(parents=True, exist_ok=True)
    rendered = "\n".join(
        f"{b['name']}\t{b['count']}\t{b['first_seen']}" for b in groups["buckets"]
    ) + "\n"
    if not golden_path.exists():
        golden_path.write_text(rendered, encoding="utf-8")
    assert rendered == golden_path.read_text(encoding="utf-8")
    assert groups["buckets"][0]["errors"][0]["error_type"] == "ValidationError"


@pytest.mark.sentinel
def test_sql_error_type_grouping() -> None:
    structured = _load_struct("sql_operational.found.json")
    errors = extract_normalized_errors(structured, RunOutcome(exit_code=1, effective_exit_code=1))
    groups = build_groups(errors, group_by=("error_type",), sort="name")
    assert groups["buckets"][0]["key"]["error_type"] == "sqlite3.OperationalError"


@pytest.mark.sentinel
@pytest.mark.parametrize(
    ("rule", "line"),
    [
        (_fix_rules()[0], "python exception type: ModuleNotFoundError"),
        (_fix_rules()[1], "python exception type: ImportError"),
        (_fix_rules()[2], "exit code: 127"),
        (_fix_rules()[3], "exit code: 126"),
        (_fix_rules()[4], "exit code: 124"),
        (_fix_rules()[5], "Cannot find module '@playwright/test'"),
        (_fix_rules()[6], "python exception type: AssertionError"),
        (_fix_rules()[7], "junit failure (first) (x.xml): tests/view-mode.spec.js:104 expect(locator).toHaveCount"),
        (_fix_rules()[8], "python exception type: SyntaxError"),
        (_fix_rules()[9], "actions log failing step (log): Run tests"),
        (_fix_rules()[10], "exit code: 9"),
    ],
    ids=[r.kind for r in _fix_rules()],
)
def test_fix_rule_regex_matches_fixture_line(rule, line: str) -> None:
    assert rule.found_re.search(line), f"{rule.kind} should match {line}"


@pytest.mark.sentinel
def test_playwright_junit_fix_candidate() -> None:
    structured = {
        "found": [
            "junit failure (first) (j.xml): tests/view-mode.spec.js:104 expect(locator).toHaveCount failed",
            "junit testcase classname (first) (j.xml): view-mode.spec.js",
        ],
        "not_found": [],
        "hints": [],
    }
    fixes = build_fix_candidates(structured, reproduce_command="npx playwright test")
    assert fixes and fixes[0]["kind"] == "junit"
    assert "view-mode.spec.js" in (fixes[0].get("location") or {}).get("loc", "")


@pytest.mark.sentinel
def test_format_full_golden() -> None:
    doc = _doc_from_structured(_load_struct("pydantic_validation.found.json"))
    out = render_stdout_format(doc, fmt=FORMAT_FULL, tb="short", verbose=False)
    path = GOLDEN / "format_full.txt"
    if not path.exists():
        path.write_text(out, encoding="utf-8")
    assert out == path.read_text(encoding="utf-8")


@pytest.mark.sentinel
def test_format_short_golden() -> None:
    doc = _doc_from_structured(_load_struct("pydantic_validation.found.json"))
    out = render_stdout_format(
        doc,
        fmt=FORMAT_SHORT,
        tb="short",
        verbose=True,
        outcome=RunOutcome(exit_code=1, effective_exit_code=1),
    )
    path = GOLDEN / "format_short.txt"
    if not path.exists():
        path.write_text(out, encoding="utf-8")
    assert "==" in out
    assert out == path.read_text(encoding="utf-8")


@pytest.mark.sentinel
def test_format_porcelain_header_and_c_rows() -> None:
    doc = _doc_from_structured(_load_struct("pydantic_validation.found.json"))
    out = render_stdout_format(doc, fmt=FORMAT_PORCELAIN, tb="no", verbose=False)
    assert out.startswith(f"# {SCHEMA_VERSION}\t")
    assert "C\tF1\t" in out
    assert "# totals\t" in out


@pytest.mark.sentinel
def test_format_table_uses_groups() -> None:
    doc = _doc_from_structured(_load_struct("pydantic_validation.found.json"))
    out = render_stdout_format(doc, fmt=FORMAT_TABLE, tb="no", verbose=False)
    assert "Group" in out and "Count" in out
    assert "error_type=ValidationError" in out


@pytest.mark.sentinel
def test_stop_short_line() -> None:
    line = render_stop_stdout(fmt=FORMAT_SHORT, exit_code=0, elapsed_seconds=0.05)
    assert line == "sentinel: STOP exit=0 0.05s"


@pytest.mark.sentinel
def test_stop_porcelain_empty() -> None:
    assert render_stop_stdout(fmt=FORMAT_PORCELAIN, exit_code=0, elapsed_seconds=0.01) == ""


@pytest.mark.sentinel
def test_report_json_includes_fix_candidates_and_groups(tmp_path: Path) -> None:
    report = tmp_path / "r.json"
    proc = _run_sentinel(
        sys.executable,
        "-c",
        "raise ModuleNotFoundError('no_pkg_xyz')",
        report_json=str(report),
        print_triage=True,
    )
    assert proc.returncode != 0
    doc = json.loads(report.read_text(encoding="utf-8"))
    assert doc.get("fix_candidates")
    assert doc.get("groups", {}).get("buckets")


@pytest.mark.sentinel
def test_porcelain_column_order() -> None:
    doc = _doc_from_structured(_load_struct("pydantic_validation.found.json"))
    out = render_stdout_format(doc, fmt=FORMAT_PORCELAIN, tb="no", verbose=False)
    rows = [ln for ln in out.strip().split("\n") if ln]
    header_cols = rows[0].split("\t")
    assert header_cols == [
        f"# {SCHEMA_VERSION}",
        "escalated",
        "pytest -q",
        "1",
    ]
    f_row = next(ln for ln in rows if ln.startswith("F\t"))
    assert f_row.split("\t", 2)[:2] == ["F", "found"]
    c_row = next(ln for ln in rows if ln.startswith("C\t"))
    c_cols = c_row.split("\t")
    assert len(c_cols) == 8
    assert c_cols[0] == "C"
    totals = next(ln for ln in rows if ln.startswith("# totals\t"))
    assert totals.startswith("# totals\tfound=")


@pytest.mark.sentinel
def test_timeout_error_type() -> None:
    structured = {"found": ["exit code: 124"], "not_found": [], "hints": []}
    outcome = RunOutcome(exit_code=124, effective_exit_code=124, timed_out=True)
    errors = extract_normalized_errors(structured, outcome)
    assert errors[0]["error_type"] == "Timeout"


@pytest.mark.sentinel
def test_location_group_uses_traceback_frame() -> None:
    structured = {
        "found": [
            "python exception type: RuntimeError",
            "python traceback frame (first): <string>:1 in <module>",
        ],
        "not_found": [],
        "hints": [],
    }
    errors = extract_normalized_errors(structured, RunOutcome(exit_code=1, effective_exit_code=1))
    groups = build_groups(errors, group_by=("location",), sort="name")
    assert groups["buckets"][0]["key"]["location"] == "<string>:1"


@pytest.mark.sentinel
def test_command_and_capture_secrets_redacted(tmp_path: Path) -> None:
    leak = "api_key=supersecretvalue123"
    report = tmp_path / "r.json"
    proc = _run_sentinel(
        "sh",
        "-c",
        f"printf '%s\\n' '{leak}' 1>&2; exit 1",
        report_json=str(report),
        format="short",
    )
    doc = json.loads(report.read_text(encoding="utf-8"))
    sentinel_stdout = "\n".join(
        ln
        for ln in proc.stdout.splitlines()
        if ln.startswith(("F ", "  ", "fix:", "G ", "==", "FOUND:", "NOT FOUND:", "HINT:"))
    )
    assert "supersecretvalue123" not in json.dumps(doc)
    assert "supersecretvalue123" not in sentinel_stdout
    assert "api_key=<redacted>" in doc["capture"]["stderr_tail"]
    assert "api_key=<redacted>" in doc["command"]["reproduce_command"]
    assert "api_key=<redacted>" in doc["command"]["argv"][-1]
    assert "api_key=<redacted>" in doc["human_summary"]
    assert doc["fix_candidates"][0]["verify_command"].count("api_key=<redacted>") >= 1
    assert proc.stdout.splitlines()[0].startswith("F ")
    assert "api_key=<redacted>" in proc.stdout.splitlines()[0]


@pytest.mark.sentinel
def test_stdout_lines_max_200_chars() -> None:
    long_msg = "x" * 300
    structured = {
        "found": [f"python exception message: {long_msg}"],
        "not_found": [],
        "hints": [],
    }
    doc = _doc_from_structured(structured)
    out = render_stdout_format(doc, fmt=FORMAT_FULL, tb="short", verbose=False)
    for line in out.splitlines():
        assert len(line) <= 200


# ──── sentinel_missing_command_hints ──────────────────────────────

@pytest.mark.sentinel
def test_missing_command_from_exit_127_found() -> None:
    structured = {
        "found": ["exit code: 127"],
        "not_found": [],
        "hints": ["sh: definitely-missing-cmd: command not found"],
    }
    fixes = build_fix_candidates(structured, reproduce_command="missing-cmd")
    assert any(f.get("kind") == "missing_command" for f in fixes)


@pytest.mark.sentinel
def test_missing_command_from_exec_format_hint() -> None:
    structured = {
        "found": ["exit code: 127"],
        "not_found": [],
        "hints": ["/bin/sh: 1: /tmp/foo: No such file or directory"],
    }
    fixes = build_fix_candidates(structured, reproduce_command="sh /tmp/foo")
    assert any(f.get("kind") == "missing_command" for f in fixes)


@pytest.mark.sentinel
def test_missing_command_skipped_for_error_when_reading() -> None:
    structured = {
        "found": ["exit code: 1"],
        "not_found": [],
        "hints": [
            "web search keywords (2 variants): Error when reading "
            "'lib/shared/screens/generic_screen.dart' : No such file or directory"
        ],
    }
    fixes = build_fix_candidates(structured, reproduce_command="flutter test")
    assert not any(f.get("kind") == "missing_command" for f in fixes)


@pytest.mark.sentinel
def test_missing_command_skipped_for_double_quoted_dart_read() -> None:
    structured = {
        "found": ["exit code: 1"],
        "not_found": [],
        "hints": [
            'Error when reading "lib/foo.dart": No such file or directory in pubspec.yaml'
        ],
    }
    fixes = build_fix_candidates(structured, reproduce_command="dart test")
    assert not any(f.get("kind") == "missing_command" for f in fixes)


@pytest.mark.sentinel
def test_missing_command_skipped_for_filesystem_exception_os_error() -> None:
    structured = {
        "found": ["exit code: 1"],
        "not_found": [],
        "hints": [
            "FileSystemException: Cannot open file, path = 'lib/a.dart' "
            "(OS Error: No such file or directory, errno = 2)"
        ],
    }
    fixes = build_fix_candidates(structured, reproduce_command="flutter test")
    assert not any(f.get("kind") == "missing_command" for f in fixes)


@pytest.mark.sentinel
def test_enrich_drops_missing_command_when_dart_import_added() -> None:
    from errlib import squad

    candidates = [
        {
            "id": "F1",
            "kind": "missing_command",
            "confidence": "low",
            "evidence": [],
            "location": {},
            "suggestion": "install cmd",
            "verify_command": "foo",
        }
    ]
    hypotheses = [
        {
            "id": "H1",
            "summary": "dart-compile-cascade",
            "confidence": "high",
            "explains": ["t1"],
            "source_squads": ["code"],
        }
    ]
    out = squad.enrich_fix_candidates(candidates, hypotheses)
    kinds = {c.get("kind") for c in out}
    assert "dart_import" in kinds
    assert "missing_command" not in kinds


@pytest.mark.sentinel
def test_environment_receipt_distinguishes_launch_and_diagnostic_scope(monkeypatch):
    from errlib import triage as triage_module
    from errlib.sentinel import WatchState
    env = {"LAUNCH_ONLY": "value"}
    state, outcome = run_wrapped_command(
        [sys.executable, "-c", "import sys; sys.exit(7)"], cwd=None,
        timeout=5, env=env)
    assert outcome.exit_code == 7
    monkeypatch.setenv("DIAGNOSTIC_ONLY", "different")
    with mock.patch.object(triage_module, "collect_runtime_facts",
                           wraps=triage_module.collect_runtime_facts) as collect:
        doc = build_escalation_report(state, outcome, project_root=None, junit_paths=[],
                                      actions_log_path=None, hooks=[], hook_timeout=5)
    assert collect.call_count == 1
    receipt = doc["environment"]
    assert receipt["scope"] == "diagnostic_process_at_escalation"
    assert receipt["wrapped_launch"]["variable_names"] == ["LAUNCH_ONLY"]
    assert receipt["values_redacted"]["DIAGNOSTIC_ONLY"] == "<redacted>"
    assert "LAUNCH_ONLY" not in receipt["values_redacted"]
    assert f"environment variable count: {receipt['variable_count']}" in doc["triage"]["found"]
    archived = build_escalation_report(WatchState(), RunOutcome(exit_code=None), project_root=None,
                                      junit_paths=[], actions_log_path=None, hooks=[], hook_timeout=5,
                                      evidence_only=True)
    assert archived["environment"]["wrapped_launch"] is None
    assert archived["environment"]["scope"] == "diagnostic_process_at_escalation"


@pytest.mark.sentinel
def test_environment_summary_never_reads_values():
    from erroroadrunner import summarize_environment

    class NamesOnly:
        def __iter__(self):
            return iter(names)

        def keys(self):
            return names

        def __getitem__(self, name):
            raise AssertionError("environment values must not be read")

    names = ["UNRELATED_SETTING", "TOKEN", *(f"VAR_{i:02d}" for i in range(41))]
    with mock.patch("erroroadrunner.os", mock.Mock(environ=NamesOnly())):
        receipt = summarize_environment()

    assert receipt["variable_count"] == len(names)
    assert receipt["variable_names"] == sorted(names)[:40]
    assert receipt["variable_names_truncated"] is True
    assert receipt["values_redacted"] == dict.fromkeys(sorted(names), "<redacted>")


# ──── coyote (🐺 nudges) ──────────────────────────────────────────

def _random_paces(count=3, seed=None):
    """Nudge paces as A×10^-N with random A and N (not fixed 10^(3k) steps)."""
    import random
    rng = random.Random(seed)
    return [rng.randint(2, 9) * 10 ** -rng.randint(1, 2) for _ in range(count)]


def _random_pace_cases(count=3):
    """The same random paces under stable test IDs: a failure keeps its name from run to run (the value is in the traceback)."""
    return [pytest.param(pace, id=f"random{index}") for index, pace in enumerate(_random_paces(count))]


def _coyote_run(script, pace, **kwargs):
    import io
    from erroroadrunner import Coyote
    sink = io.StringIO()
    state, outcome = run_wrapped_command([sys.executable, "-c", script], cwd=None, env=None,
                                         coyote=Coyote(pace, stream=sink), **kwargs)
    return state, outcome, sink.getvalue()


@pytest.mark.sentinel
@pytest.mark.parametrize("pace", _random_pace_cases())
def test_coyote_nudges_a_silent_command(pace):
    state, outcome, lines = _coyote_run(f"import time; time.sleep({pace * 3})", pace, timeout=10)
    assert outcome.exit_code == 0
    silent = [n for n in state.nudges if n["why"] == "🤫"]
    assert silent and lines.count("🐺") == len(state.nudges)
    assert all(n["silence_seconds"] >= pace * 0.9 for n in silent)


@pytest.mark.sentinel
@pytest.mark.parametrize("gap", _random_pace_cases())
def test_coyote_learns_the_rhythm_and_backs_off_by_doubling(gap):
    """🥁 A chatty command that goes quiet is nudged long before one (large) pace, then ever more rarely."""
    gap /= 2
    script = ("import time\nfor _ in range(5):\n    print('tick', flush=True); time.sleep(%r)\n"
              "time.sleep(%r)\nprint('back', flush=True)" % (gap, gap * 12 + 1.0))
    state, outcome, lines = _coyote_run(script, 1.6, timeout=30)  # the chase looks every 1.6/8 = 0.2 s
    silent = [n for n in state.nudges if n["why"] == "🤫"]
    assert outcome.exit_code == 0 and len(state.nudges) == len(silent) <= 12
    early = [n for n in silent if n["pace_seconds"] < 1.6]  # nudged by the rhythm, not by the pace
    assert any(n["elapsed_seconds"] > gap * 5 for n in early)
    waits = [n["silence_seconds"] for n in early]
    assert all(later >= earlier * 1.9 for earlier, later in zip(waits, waits[1:]) if later > earlier)


@pytest.mark.sentinel
@pytest.mark.parametrize("pace", _random_pace_cases())
def test_coyote_closes_in_on_an_error_sign(pace):
    script = ("import sys, time; time.sleep(0.05); print('ValueError: boom', file=sys.stderr, flush=True);"
              f" time.sleep({pace * 2}); sys.exit(3)")
    state, outcome, lines = _coyote_run(script, pace, timeout=10)
    fire = [n for n in state.nudges if n["why"] == "🔥"]
    assert outcome.exit_code == 3 and fire and fire[0]["scent"] == "ValueError"
    after = [n for n in state.nudges if n["n"] > fire[0]["n"]]
    assert after and after[0]["pace_seconds"] < pace
    assert "🔥 ValueError" in lines


@pytest.mark.sentinel
def test_coyote_warns_once_before_timeout_and_never_signals():
    script = "import time\nfor _ in range(30):\n    print('tick', flush=True); time.sleep(0.02)"
    with mock.patch("os.killpg", wraps=__import__("os").killpg) as killpg:
        state, outcome, _ = _coyote_run(script, 0.3, timeout=0.45)
    assert outcome.timed_out
    assert [n["why"] for n in state.nudges].count("⏳") == 1
    assert killpg.call_count <= 2  # only the timeout's TERM/KILL, none from nudges


@pytest.mark.sentinel
def test_coyote_healthy_output_relaxes_pace_and_probe_is_read_only():
    from erroroadrunner import Coyote, nudge_line
    from errlib.sentinel import probe_process_group
    coyote = Coyote(0.4)
    coyote.hear(b"Traceback (most recent call last):\n", "stderr")
    coyote.pace = 0.1
    coyote.hear(b"all good\n", "stdout")
    assert coyote.pace == 0.2
    probe = probe_process_group(__import__("os").getpgrp())
    assert probe == {} or probe["processes"] >= 1
    line = nudge_line({"n": 1, "why": "🤫", "elapsed_seconds": 1, "silence_seconds": 1,
                       "pace_seconds": 0.5, "probe": probe})
    assert line.startswith("🐺 #1 🤫")


@pytest.mark.sentinel
@pytest.mark.skipif(not __import__("os").path.isdir("/proc"), reason="the answer is read from /proc")
@pytest.mark.parametrize("script, verdict, step", [
    ("import time; time.sleep(30)", "🧊", "will not help"),
    ("import threading; lock = threading.Lock(); lock.acquire(); lock.acquire()", "🧊", "will not help"),
    ("while True: pass", "🌀", "higher timeout"),
])
def test_coyote_last_words_tell_a_hang_from_slow_work(tmp_path, capsys, script, verdict, step):
    """🎤 At the timeout kill the runner says whether it was waiting or working, and on what."""
    report = tmp_path / "r.json"
    timeout = _random_paces(1)[0] * 10 + 0.5  # the child must be past its start-up when it is asked
    assert run_command(["--nudge", "60", "--timeout", str(timeout), "--report-json", str(report),
                        "--squads", "none", "--", sys.executable, "-c", script]) == 124
    doc = json.loads(report.read_text(encoding="utf-8"))
    said = doc["nudges"][-1]
    assert (said["why"], said["verdict"]) == ("🎤", verdict)
    who = said["probe"]["waiting"][0]
    assert "python" in who["comm"] and script[:20] in who["argv"]
    assert bool(who["wchan"]) == (verdict == "🧊")
    assert step in doc["next_investigation_steps"][0]
    assert f"🎤 Last words:** {verdict}" in doc["human_summary"]
    assert "🎤" in capsys.readouterr().err


@pytest.mark.sentinel
@pytest.mark.parametrize("script, extra, code, status, expected", [
    ("print('ok')", [], 0, "passed", {"go": False, "timed_out": False, "hung": False, "verdict": None}),
    ("import sys; print('ValueError: boom', file=sys.stderr); sys.exit(3)", [], 3, "failed",
     {"go": True, "timed_out": False, "hung": False, "exit_code": 3}),
    ("import time; time.sleep(30)", ["--timeout", "0.8"], 124, "timed_out",
     {"go": True, "timed_out": True, "hung": True, "verdict": "🧊", "waiting_on": ["hrtimer_nanosleep"]}),
    ("while True: pass", ["--timeout", "0.8"], 124, "timed_out",
     {"timed_out": True, "hung": False, "verdict": "🌀", "waiting_on": []}),
    ("import time; time.sleep(30)", ["--timeout", "0.3", "--nudge", "0"], 124, "timed_out",
     {"timed_out": True, "hung": None, "verdict": None, "nudges": None, "longest_silence_seconds": None}),
])
def test_run_hands_over_facts_on_stop_and_go(tmp_path, script, extra, code, status, expected):
    """📇 --facts-json: every run is one observation; unknown stays None, never False."""
    if expected.get("verdict") and not __import__("os").path.isdir("/proc"):
        pytest.skip("the answer is read from /proc")
    path = tmp_path / "facts.json"
    assert run_command([*extra, "--facts-json", str(path), "--squads", "none",
                        "--", sys.executable, "-c", script]) == code
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert set(doc) == {"schema", "status", "facts"} and doc["status"] == status
    facts = doc["facts"]
    assert {key: facts[key] for key in expected} == expected
    assert all(value is None or type(value) in (bool, int, float, str)
               or (type(value) is list and all(type(item) is str for item in value))
               for value in facts.values())
    if facts["nudges"] is not None and status == "timed_out":
        assert facts["longest_silence_seconds"] >= float(extra[1]) * 0.9


@pytest.mark.sentinel
def test_run_facts_carry_declared_propositions_and_pipe_without_a_file(capfd):
    """🎭 --require/--expect make the plan; --facts-json - leaves stdout to the one document."""
    from erroroadrunner import parse_proposition, sentinel_plan
    assert run_command(["--facts-json", "-", "--squads", "none",
                        "--require", "not_hung=hung == false", "--expect", "quiet=longest_silence_seconds < 300",
                        "--expect", 'lock_free=waiting_on disjoint ["futex_do_wait"]',
                        "--", sys.executable, "-c", "print('child says hi')"]) == 0
    out, err = capfd.readouterr()
    doc = json.loads(out)  # nothing but the document on stdout
    assert "child says hi" in err and doc["status"] == "passed"
    plan = doc["plan"]
    assert plan == sentinel_plan([parse_proposition("not_hung=hung == false")],
                                 [parse_proposition("quiet=longest_silence_seconds < 300"),
                                  parse_proposition('lock_free=waiting_on disjoint ["futex_do_wait"]')])
    assert [(p["id"], p["required"]) for p in plan["propositions"]] == [
        ("not_hung", True), ("quiet", False), ("lock_free", False)]
    assert plan["tests"][0]["id"] == "run" and plan["tests"][0]["checks"][2]["condition"] == {
        "col": "waiting_on", "op": "disjoint", "value": ["futex_do_wait"]}
    assert run_command(["--facts-json", "-", "--squads", "none",
                        "--", sys.executable, "-c", "import sys; sys.exit(3)"]) == 3
    assert "plan" not in json.loads(capfd.readouterr().out)  # nothing declared, nothing carried


@pytest.mark.sentinel
@pytest.mark.parametrize("text", ["", "no_condition", "x=hung ==", "=hung == false", "x=hung == nope"])
def test_run_rejects_a_malformed_proposition(text):
    from erroroadrunner import build_parser
    with pytest.raises(SystemExit):
        build_parser("run").parse_args(["--require", text, "--", "true"])


@pytest.mark.sentinel
def test_run_facts_carry_the_again_ratio(tmp_path):
    path = tmp_path / "facts.json"
    assert run_command(["--coyote", "again:2", "--facts-json", str(path), "--squads", "none",
                        "--", sys.executable, "-c", "import sys; sys.exit(5)"]) == 5
    facts = json.loads(path.read_text(encoding="utf-8"))["facts"]
    assert facts["again_failure_ratio"] == 1.0 and facts["elapsed_seconds"] < 5


@pytest.mark.sentinel
def test_coyote_last_words_stay_last_during_the_kill():
    script = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"
    with mock.patch("errlib.sentinel.TERM_GRACE_SECONDS", 0.6):
        state, outcome, _ = _coyote_run(script, 0.1, timeout=0.5)
    assert outcome.timed_out and [n["why"] for n in state.nudges].index("🎤") == len(state.nudges) - 1


@pytest.mark.sentinel
def test_coyote_last_words_never_block_the_timeout_kill():
    class Mute:
        def hear(self, chunk, label):
            pass

        def chase(self, state, pgid, stop, timeout):
            stop.wait()

        def last_words(self, state, pgid):
            raise RuntimeError("no answer")
    state, outcome = run_wrapped_command([sys.executable, "-c", "import time; time.sleep(30)"],
                                         cwd=None, env=None, timeout=0.3, coyote=Mute())
    assert outcome.timed_out and not state.nudges


@pytest.mark.sentinel
def test_run_reports_nudges_and_zero_disables(tmp_path, capsys):
    report = tmp_path / "r.json"
    script = "import sys, time; time.sleep(0.3); sys.exit(4)"
    assert run_command(["--nudge", "0.05", "--report-json", str(report), "--squads", "none",
                        "--", sys.executable, "-c", script]) == 4
    doc = json.loads(report.read_text(encoding="utf-8"))
    assert doc["nudges"] and "🐺 Nudges:" in doc["human_summary"]
    assert "🐺 #1" in capsys.readouterr().err
    assert run_command(["--nudge", "0", "--report-json", str(report), "--squads", "none",
                        "--", sys.executable, "-c", script]) == 4
    assert "nudges" not in json.loads(report.read_text(encoding="utf-8"))


@pytest.mark.sentinel
@pytest.mark.parametrize("pace", _random_pace_cases(2))
def test_coyote_load_climbs_with_nudges_and_stops_with_the_command(pace):
    import io
    from erroroadrunner import Coyote
    coyote = Coyote(pace, traps={"cpu": 2}, stream=io.StringIO())
    script = ("import sys, time; print('RuntimeError: x', file=sys.stderr, flush=True);"
              f" time.sleep({pace * 4})")
    state, outcome = run_wrapped_command([sys.executable, "-c", script], cwd=None, env=None,
                                         timeout=10, coyote=coyote)
    loads = [n["load"] for n in state.nudges if "load" in n]
    assert outcome.exit_code == 0 and loads and max(loads) <= 2 and loads == sorted(loads)
    assert coyote.workers["cpu"] and all(w.poll() is not None for w in coyote.workers["cpu"])
    assert "🏋️" in coyote.stream.getvalue()


@pytest.mark.sentinel
def test_coyote_without_load_adds_no_workers(tmp_path):
    report = tmp_path / "r.json"
    script = "import sys, time; time.sleep(0.2); sys.exit(5)"
    assert run_command(["--nudge", "0.05", "--coyote", "0", "--report-json", str(report),
                        "--squads", "none", "--", sys.executable, "-c", script]) == 5
    assert all("load" not in n for n in json.loads(report.read_text(encoding="utf-8"))["nudges"])
    assert run_command(["--nudge", "0.05", "--coyote", "1", "--report-json", str(report),
                        "--squads", "none", "--", sys.executable, "-c", script]) == 5
    assert max(n["load"] for n in json.loads(report.read_text(encoding="utf-8"))["nudges"]) == 1


@pytest.mark.sentinel
def test_run_nudge_follows_the_shared_cli_args_declaration():
    """`run --nudge` is cli_args' shared 🐺 declaration (installed entry keeps its own copy)."""
    import argparse
    from erroroadrunner import build_parser
    shared = argparse.ArgumentParser()
    cli_args.add_nudge_arguments(shared)
    ours = next(a for a in build_parser("run")._actions if "--nudge" in a.option_strings)
    theirs = next(a for a in shared._actions if "--nudge" in a.option_strings)
    assert (ours.default, ours.metavar) == (theirs.default, theirs.metavar)
    for value in ("0", "0.05", "7e-2"):
        assert build_parser("run").parse_args(["--nudge", value]).nudge == shared.parse_args(["--nudge", value]).nudge


# ──── coyote traps (🧰 🪨 🏜 🔁 📋) ──────────────────────────────────

_OPEN_60 = "import os\nfs = [open(os.devnull) for _ in range(60)]\n"


@pytest.mark.sentinel
@pytest.mark.parametrize("spec, expected", [
    ("", {}), ("0", {}), ("3", {"cpu": 3}), ("cpu:2,rock:0.05,seed:7", {"cpu": 2, "rock": 0.05, "seed": 7}),
    ("mem:1, io:1 ,again:3,cliff:5,nofile:64,as:512", {"mem": 1, "io": 1, "again": 3, "cliff": 5,
                                                       "nofile": 64, "as": 512}),
])
def test_coyote_traps_parse(spec, expected):
    from erroroadrunner import parse_coyote
    assert parse_coyote(spec) == expected


@pytest.mark.sentinel
@pytest.mark.parametrize("spec", ["dynamite:1", "cpu:-1", "cpu:nan", "rock:inf", "cpu:1,cpu:2", "cpu:x"])
def test_coyote_traps_reject(spec):
    from erroroadrunner import build_parser
    with pytest.raises(SystemExit):
        build_parser("run").parse_args(["--coyote", spec, "--", "true"])


@pytest.mark.sentinel
@pytest.mark.parametrize("scale", _random_pace_cases(2))
def test_coyote_toolbox_starts_every_load_kind_and_cleans_up(scale):
    import io
    from erroroadrunner import Coyote
    coyote = Coyote(float("inf"), traps={"cpu": 1, "mem": 1, "io": 1}, eager=True, stream=io.StringIO())
    state, outcome = run_wrapped_command([sys.executable, "-c", f"import time; time.sleep({0.3 + scale})"],
                                         cwd=None, env=None, timeout=10, coyote=coyote)
    assert outcome.exit_code == 0
    assert coyote.summary()["peak"] == {"cpu": 1, "mem": 1, "io": 1}
    assert all(w.poll() is not None for group in coyote.workers.values() for w in group)


@pytest.mark.sentinel
@pytest.mark.parametrize("rock", _random_pace_cases(2))
def test_coyote_rocks_replay_from_their_seed(rock):
    import io, random
    from erroroadrunner import Coyote
    seed = random.randrange(2 ** 31)
    spans = []
    for _ in range(2):
        coyote = Coyote(float("inf"), traps={"rock": rock, "seed": seed}, stream=io.StringIO())
        state, outcome = run_wrapped_command([sys.executable, "-c", f"import time; time.sleep({rock * 12})"],
                                             cwd=None, env=None, timeout=rock * 12 + 10, coyote=coyote)
        assert outcome.exit_code == 0 and coyote.summary()["seed"] == seed
        spans.append([r["seconds"] for r in coyote.rocks])
    common = min(map(len, spans))
    assert common >= 1 and spans[0][:common] == spans[1][:common]
    assert all(rock / 10 <= s <= rock for s in spans[0])


@pytest.mark.sentinel
def test_coyote_again_reports_failure_ratio_with_rising_load():
    from erroroadrunner import coyote_chase
    import io
    failing = [sys.executable, "-c", "import sys; sys.exit(9)"]
    record = coyote_chase(failing, {"cpu": 2, "again": 3}, seed=5, stream=io.StringIO())["again"]
    assert (record["runs"], record["failures"], record["ratio"]) == (3, 3, 1.0)
    assert [a["scale"] for a in record["attempts"]] == sorted(a["scale"] for a in record["attempts"])
    assert [a["seed"] for a in record["attempts"]] == [6, 7, 8]
    passing = [sys.executable, "-c", "pass"]
    assert coyote_chase(passing, {"again": 2}, seed=1, stream=io.StringIO())["again"]["ratio"] == 0.0


@pytest.mark.sentinel
@pytest.mark.skipif(sys.platform != "linux", reason="POSIX resource limits")
def test_coyote_cliff_finds_the_open_file_limit_where_it_breaks():
    from erroroadrunner import coyote_chase
    import io
    cliff = coyote_chase([sys.executable, "-c", _OPEN_60], {"nofile": 256, "cliff": 12}, seed=1,
                         stream=io.StringIO())["cliff"]
    assert cliff["limit"] == "nofile" and cliff["passes_at"] - cliff["fails_at"] == 1
    assert 60 < cliff["passes_at"] < 256


@pytest.mark.sentinel
@pytest.mark.skipif(sys.platform != "linux", reason="POSIX resource limits")
def test_run_records_traps_and_limits_the_main_run(tmp_path, capsys):
    report = tmp_path / "r.json"
    code = run_command(["--nudge", "0", "--coyote", "nofile:16,again:2,seed:3", "--report-json", str(report),
                        "--squads", "none", "--", sys.executable, "-c", _OPEN_60])
    assert code == 1
    doc = json.loads(report.read_text(encoding="utf-8"))
    trap = doc["coyote"]
    assert trap["traps"] == {"nofile": 16, "again": 2, "seed": 3} and trap["seed"] == 3
    assert trap["again"]["failures"] == 2
    assert "🐺 Traps:" in doc["human_summary"] and "🔁 2/2" in doc["human_summary"]
    assert "🔁 2/2" in capsys.readouterr().err
