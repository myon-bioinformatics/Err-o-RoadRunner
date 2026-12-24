"""Error squads, per-testcase JUnit records and matrix hypotheses.

- squad: Error squads and per-testcase JUnit failure records.
- matrix_classification: Matrix hypotheses require the same failure, not only the same testcase.
"""

from __future__ import annotations

import json, os, statistics, subprocess, sys, time
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import pytest

from errlib import squad
from errlib.sentinel import RunOutcome, WatchState
from erroroadrunner import (
    build_escalation_report,
    build_groups,
    dedupe_multisource_triage,
    parse_group_by,
    parse_squads_flag,
    resolve_default_corpus_dirs,
)
from tests.support import CORPUS_CASES, corpus_cases, ROOT, run_benchmark


from tests.support import load_vendored

cli_args = load_vendored("err_o_roadrunner_cli_args", "vendor/cli_args.py")


# ──── squad ───────────────────────────────────────────────────────

AOI_GLOB = "Aoi_37561005125_junit-py3.*_*.xml"
AOI_CASES = sorted(CORPUS_CASES.glob(AOI_GLOB))
SENTINEL = ROOT / "erroroadrunner.py"


@pytest.fixture
def contamination_root(tmp_path: Path) -> Path:
    (tmp_path / "neighbors.py").write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "sets.py").write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "inbox").mkdir()
    (tmp_path / "inbox" / "__init__.py").write_text("", encoding="utf-8")
    return tmp_path


@pytest.mark.sentinel
def test_aoi_merged_records_distinct_error_types_and_variants() -> None:
    records = squad.load_failure_records_for_escalation(corpus_cases(AOI_GLOB))
    assert len(records) == 19
    assert all(len(rec.get("variants") or []) == 5 for rec in records)
    error_types = {rec["error_type"] for rec in records}
    assert len(error_types) >= 7
    assert "JUnitFailure" not in error_types

    errors = squad.records_to_normalized_errors(records)
    groups = build_groups(errors, group_by=parse_group_by("error_type"), sort="count")
    assert groups["error_count"] == 19
    assert len(groups["buckets"]) >= 7


@pytest.mark.sentinel
def test_aoi_h1_without_fake_repo_modules() -> None:
    records = squad.load_failure_records_for_escalation(corpus_cases(AOI_GLOB))
    hyps = squad.merge_squad_hypotheses([], records=records, project_root=ROOT)
    import_hyp = next(
        h for h in hyps if h.get("summary") == "import-path contamination"
    )
    assert import_hyp["confidence"] == "medium"
    assert len(import_hyp.get("explains") or []) >= 2


@pytest.mark.sentinel
def test_merge_hypotheses_assigns_unique_ids_for_multiple_cascades() -> None:
    flutter_paths = [
        str(
            ROOT
            / "tests/fixtures/junit_corpus/cases/flutter_navigation_basic_38139683688_junit-flutter-core-0_78.xml"
        ),
        str(
            ROOT
            / "tests/fixtures/junit_corpus/cases/flutter_navigation_basic_38139683688_junit-flutter-core-1_77.xml"
        ),
    ]
    records = squad.load_failure_records_for_escalation(corpus_cases(AOI_GLOB) + flutter_paths)
    hyps = squad.merge_squad_hypotheses([], records=records, project_root=ROOT)
    summaries = {h.get("summary") for h in hyps}
    assert "import-path contamination" in summaries
    assert "dart-compile-cascade" in summaries
    ids = [h.get("id") for h in hyps]
    assert len(ids) == len(set(ids))
    assert set(ids) == {"H1", "H2"}


def test_traceback_location_shortcut_keeps_dart_and_python_locations() -> None:
    # Text without ".dart" skips the Dart scans; the import-site pattern ignores case, so the shortcut must too.
    assert squad._traceback_location("tests/test_a.py:12: \nE   AssertionError") == ("tests/test_a.py", 12, "", None)
    assert squad._traceback_location("LIB/APP.DART:3:8: Error: Error when reading 'x'") == ("LIB/APP.DART", 3, "", None)
    assert squad._traceback_location(
        "lib/a.dart:3:8: Error: Error when reading 'x'\nlib/b.dart:7:1: Error: Type 'T' not found."
    ) == ("lib/a.dart", 3, "lib/b.dart", 7)


@pytest.mark.sentinel
def test_normalize_signature_strips_did_you_mean() -> None:
    import erroroadrunner
    from errlib import error_input

    assert erroroadrunner.normalize_signature is error_input.normalize_signature is squad.normalize_signature
    a = squad.normalize_signature("No module named 'sets'")
    b = squad.normalize_signature("No module named 'sets'. Did you mean: 'tests'?")
    assert a == b


@pytest.mark.sentinel
def test_benchmark_default_corpus_keeps_nineteen_records(tmp_path: Path) -> None:
    import json

    junit_args = sum([["--junit", str(p)] for p in AOI_CASES], [])
    report = tmp_path / "bench.json"
    proc = cli_args.run_cli(
        SENTINEL,
        "run",
        "--squads",
        "code,history",
        "--offline",
        "--report-json",
        str(report),
        *junit_args,
        "--",
        "sh",
        "-c",
        "exit 0",
        cwd=ROOT,
    )
    assert proc.returncode == 0, proc.stderr
    doc = json.loads(report.read_text(encoding="utf-8"))
    records = doc.get("records") or []
    assert len(records) == 19
    assert all(len(rec.get("variants") or []) == 5 for rec in records)
    h1 = next(h for h in doc.get("hypotheses") or [] if h.get("id") == "H1")
    assert len(h1.get("explains") or []) <= len(records)
    assert len(h1["explains"]) >= 2


@pytest.mark.sentinel
def test_triage_dedupe_across_identical_junit_files(tmp_path: Path) -> None:
    import json

    junit_args = sum([["--junit", str(p)] for p in AOI_CASES], [])
    report = tmp_path / "r.json"

    def _run(extra_junit: list[str]) -> dict:
        proc = cli_args.run_cli(
            SENTINEL,
            "run",
            "--squads",
            "none",
            "--report-json",
            str(report),
            *extra_junit,
            "--",
            "sh",
            "-c",
            "exit 0",
            cwd=ROOT,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(report.read_text(encoding="utf-8"))

    multi = _run(junit_args)
    single = _run(["--junit", str(AOI_CASES[0])])
    assert len(multi["triage"]["found"]) == len(single["triage"]["found"])
    assert len(multi["triage"]["found"]) < 92
    assert any("variants" in line for line in multi["triage"]["found"])


@pytest.mark.sentinel
def test_short_stdout_dedupes_junit_variants(tmp_path: Path) -> None:
    junit_args = sum([["--junit", str(p)] for p in AOI_CASES], [])
    proc = cli_args.run_cli(
        SENTINEL,
        "run",
        "--squads",
        "none",
        "--format",
        "short",
        *junit_args,
        "--",
        "sh",
        "-c",
        "exit 0",
        cwd=ROOT,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.count("variants") >= 1
    assert proc.stdout.count("junit failures") == 1


@pytest.mark.sentinel
def test_porcelain_stdout_dedupes_junit_variants(tmp_path: Path) -> None:
    junit_args = sum([["--junit", str(p)] for p in AOI_CASES], [])
    proc = cli_args.run_cli(
        SENTINEL,
        "run",
        "--squads",
        "none",
        "--format",
        "porcelain",
        *junit_args,
        "--",
        "sh",
        "-c",
        "exit 0",
        cwd=ROOT,
    )
    assert proc.returncode == 0, proc.stderr
    found_rows = [ln for ln in proc.stdout.splitlines() if ln.startswith("F\tfound\t")]
    junit_rows = [ln for ln in found_rows if "junit failures" in ln]
    assert len(junit_rows) == 1
    assert "variants" in junit_rows[0]


@pytest.mark.sentinel
def test_default_corpus_dir_when_present() -> None:
    resolved = resolve_default_corpus_dirs([], ROOT)
    assert resolved
    assert "junit_corpus" in resolved[0]


@pytest.mark.sentinel
def test_squad_timeout_does_not_block_other_squads() -> None:
    def slow_code(_ctx: squad.SquadContext) -> dict:
        time.sleep(2.0)
        return {
            "name": squad.SQUAD_CODE,
            "status": "ok",
            "elapsed_ms": 2000,
            "findings": [],
            "hypotheses": [],
        }

    with mock.patch.dict(squad._SQUAD_RUNNERS, {squad.SQUAD_CODE: slow_code}):
        pack = squad.run_error_squads(
            enabled=frozenset({squad.SQUAD_CODE, squad.SQUAD_HISTORY}),
            records=[],
            project_root=ROOT,
            junit_paths=[],
            corpus_dirs=[],
            offline=True,
            web_endpoints=[],
            squad_timeout=0.15,
            squad_budget=5.0,
            squad_workers=2,
        )
    by_name = {s["name"]: s for s in pack["squads"]}
    assert by_name[squad.SQUAD_CODE]["status"] == "timeout"
    assert by_name[squad.SQUAD_HISTORY]["status"] in ("ok", "skipped")


@pytest.mark.sentinel
def test_web_squad_offline_skips_network_and_redacts_queries() -> None:
    records = [
        {
            "error_type": "ModuleNotFoundError",
            "message": f"token=abc secret at {ROOT / 'nagoyaction/tests/test_inbox.py'}",
            "signature": "no module",
            "test_id": "pkg.tests.test_x::test_y",
            "source_file": "nagoyaction/tests/test_inbox.py",
            "line": 10,
            "variants": ["py3.12"],
        }
    ]
    with mock.patch("urllib.request.urlopen") as urlopen_mock:
        pack = squad.run_error_squads(
            enabled=frozenset({squad.SQUAD_WEB}),
            records=records,
            project_root=ROOT,
            junit_paths=[],
            corpus_dirs=[],
            offline=True,
            web_endpoints=[],
            squad_timeout=1.0,
            squad_budget=5.0,
            squad_workers=1,
        )
    urlopen_mock.assert_not_called()
    web = next(s for s in pack["squads"] if s["name"] == squad.SQUAD_WEB)
    assert web["status"] == "skipped"
    joined = " ".join(web.get("queries") or [])
    assert "token=abc" not in joined
    assert str(ROOT) not in joined
    assert "test_inbox" not in joined.lower() or "<path>" in joined.lower()


@pytest.mark.sentinel
def test_web_squad_not_in_default_squads() -> None:
    assert squad.SQUAD_WEB not in squad.DEFAULT_SQUADS
    assert squad.SQUAD_WEB not in parse_squads_flag("code,history")


@pytest.mark.sentinel
def test_history_squad_git_blame_and_log(tmp_path: Path) -> None:
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    sample = tmp_path / "sample.py"
    sample.write_text("def f():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "sample.py"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        },
    )
    records = [
        {
            "error_type": "AssertionError",
            "message": "assert False",
            "signature": "assert false",
            "test_id": "t::test_x",
            "source_file": "sample.py",
            "line": 2,
            "variants": ["py3.12"],
        }
    ]
    pack = squad.run_error_squads(
        enabled=frozenset({squad.SQUAD_HISTORY}),
        records=records,
        project_root=tmp_path,
        project_root_explicit=True,
        junit_paths=[],
        corpus_dirs=[],
        offline=True,
        web_endpoints=[],
        squad_timeout=5.0,
        squad_budget=10.0,
        squad_workers=1,
    )
    hist = pack["squads"][0]
    assert hist["status"] == "ok"
    assert hist["findings"]


@pytest.mark.sentinel
def test_sys_path_insert_flagged_in_code_squad(tmp_path: Path) -> None:
    conftest = tmp_path / "conftest.py"
    conftest.write_text("import sys\nsys.path.insert(0, 'bogus')\n", encoding="utf-8")
    test_file = tmp_path / "test_sample.py"
    test_file.write_text("def test_x():\n    assert True\n", encoding="utf-8")
    pack = squad.run_code_squad(
        squad.SquadContext(
            records=[
                {
                    "test_id": "t::test_x",
                    "source_file": "test_sample.py",
                    "line": 2,
                }
            ],
            project_root=tmp_path,
            project_root_explicit=True,
            junit_paths=(),
            corpus_dirs=(),
            offline=True,
            web_endpoints=(),
            timeout=5.0,
        )
    )
    kinds = {f.get("kind") for f in pack["findings"]}
    assert "sys.path.insert" in kinds


@pytest.mark.sentinel
def test_code_squad_aoi_does_not_flag_err_o_roadrunner_tests() -> None:
    records = squad.load_failure_records_for_escalation(corpus_cases(AOI_GLOB))
    pack = squad.run_code_squad(
        squad.SquadContext(
            records=records,
            project_root=ROOT,
            project_root_explicit=False,
            junit_paths=tuple(corpus_cases(AOI_GLOB)),
            corpus_dirs=(),
            offline=True,
            web_endpoints=(),
            timeout=5.0,
        )
    )
    flagged = {
        f.get("file", "")
        for f in pack["findings"]
        if f.get("kind") in ("sys.path.insert", "sys.modules")
    }
    assert not flagged
    for finding in pack["findings"]:
        file_ref = str(finding.get("file") or "")
        assert "/workspace" not in file_ref
        assert "test_harvest_corpus" not in file_ref
        assert "test_squad.py" not in file_ref


@pytest.mark.sentinel
def test_identity_only_records_keep_the_fields_the_history_indexes_read() -> None:
    """The corpus indexes skip per-line detail scans; what they read must not change."""
    identity = ("error_type", "message", "signature", "test_id", "variant", "artifact")
    compared = 0
    for path in AOI_CASES:
        full = squad.parse_junit_failure_records(path)
        assert squad.parse_junit_failure_records(path, identity_only=True) == [
            {key: record[key] for key in identity} for record in full
        ]
        compared += len(full)
    assert compared > 0
    assert any("source_file" in record for record in squad.parse_junit_failure_records(AOI_CASES[0]))


@pytest.mark.sentinel
def test_corpus_index_normalizes_exact_repeated_messages_once_per_scan(tmp_path: Path) -> None:
    for source in AOI_CASES:
        (tmp_path / source.name).write_bytes(source.read_bytes())
    # Keep malformed evidence in the scan: it must still be ignored by the parser.
    (tmp_path / "broken.xml").write_text("<testsuite>", encoding="utf-8")

    parse = squad.parse_junit_failure_records

    def uncached(path, *, identity_only=False, _signature_for=None):
        return parse(path, identity_only=identity_only)

    with mock.patch.object(squad, "parse_junit_failure_records", side_effect=uncached):
        with mock.patch.object(squad, "normalize_signature", wraps=squad.normalize_signature) as baseline:
            expected = squad._build_corpus_indexes(tmp_path)
    inputs = [call.args[0] for call in baseline.call_args_list]
    assert 0 < len(set(inputs)) < len(inputs)
    assert max(map(len, inputs)) <= 1024
    assert len(set(inputs)) <= 128

    with mock.patch.object(squad, "normalize_signature", wraps=squad.normalize_signature) as observed:
        assert squad._build_corpus_indexes(tmp_path) == expected
        assert observed.call_count == len(set(inputs))
        # An independent scan starts with an empty normalization cache.
        assert squad._build_corpus_indexes(tmp_path) == expected
        assert observed.call_count == 2 * len(set(inputs))


@pytest.mark.sentinel
def test_corpus_index_does_not_retain_oversized_or_evicted_messages(tmp_path: Path) -> None:
    root = ET.Element("testsuite")
    small = "repeat exact message"
    large = "long " + "x" * 1024
    messages = [small, *[f"unique {i}" for i in range(128)], small, large, large]
    for i, message in enumerate(messages):
        case = ET.SubElement(root, "testcase", classname="test_example", name=f"test_{i}")
        ET.SubElement(case, "failure", message=message).text = message
    ET.ElementTree(root).write(tmp_path / "example.xml", encoding="utf-8")
    parse = squad.parse_junit_failure_records

    def uncached(path, *, identity_only=False, _signature_for=None):
        return parse(path, identity_only=identity_only)

    with mock.patch.object(squad, "parse_junit_failure_records", side_effect=uncached):
        expected = squad._build_corpus_indexes(tmp_path)
    with mock.patch.object(squad, "normalize_signature", wraps=squad.normalize_signature) as observed:
        assert squad._build_corpus_indexes(tmp_path) == expected
        assert observed.call_count == len(messages)
        assert [call.args[0] for call in observed.call_args_list] == messages


def test_history_corpus_matches_earlier_aoi_runs() -> None:
    corpus = str(ROOT / "tests/fixtures/junit_corpus/cases")
    records = squad.load_failure_records_for_escalation(corpus_cases(AOI_GLOB))
    target_runs = {"37559206978", "37560026164"}
    pack = squad.run_error_squads(
        enabled=frozenset({squad.SQUAD_HISTORY}),
        records=records,
        project_root=ROOT,
        junit_paths=tuple(corpus_cases(AOI_GLOB)),
        corpus_dirs=(corpus,),
        offline=True,
        web_endpoints=(),
        # The product defaults: a cold index of the whole corpus must fit them, not a warm cache from an earlier test.
        squad_timeout=squad.DEFAULT_SQUAD_TIMEOUT,
        squad_budget=squad.DEFAULT_SQUAD_BUDGET,
        squad_workers=1,
    )
    hist = pack["squads"][0]
    assert hist["status"] == "ok", hist
    run_hits = {
        rid
        for finding in hist.get("findings") or []
        for rid in finding.get("corpus_run_ids") or []
        if rid in target_runs
    }
    assert run_hits


@pytest.mark.sentinel
def test_code_squad_skips_repo_walk_without_resolved_tests(tmp_path: Path) -> None:
    (tmp_path / "conftest.py").write_text("import sys\nsys.path.insert(0, 'x')\n", encoding="utf-8")
    pack = squad.run_code_squad(
        squad.SquadContext(
            records=[],
            project_root=tmp_path,
            project_root_explicit=False,
            junit_paths=(),
            corpus_dirs=(),
            offline=True,
            web_endpoints=(),
            timeout=5.0,
        )
    )
    assert not any(f.get("kind") == "sys.path.insert" for f in pack["findings"])


@pytest.mark.sentinel
def test_sentinel_exit_code_unchanged_with_squads(tmp_path: Path) -> None:
    junit = AOI_CASES[0]
    common = ["--junit", str(junit), "--report-json", str(tmp_path / "a.json")]
    wrapped = ["--", "sh", "-c", "exit 0"]
    code_none = cli_args.run_cli(SENTINEL, "run", *common, "--squads", "none", *wrapped, cwd=ROOT).returncode
    code_squads = cli_args.run_cli(
        SENTINEL, "run", *common, "--squads", "code,history", "--offline", *wrapped, cwd=ROOT
    ).returncode
    assert code_none == code_squads == 0


_STOP_PATH_IMPORT_PROBE = """
import sys
from pathlib import Path

root = Path({root})
sys.path.insert(0, str(root))
from erroroadrunner import main

before = set(sys.modules)
code = main(["run", "--", "true"])
assert code == 0
after = set(sys.modules)
new = after - before
bad = sorted(
    name
    for name in new
    if name in {{"errlib.triage", "errlib.squad"}}
    or name.startswith("urllib")
    or name == "http.client"
)
if bad:
    raise SystemExit("stop path imported: " + ", ".join(bad))
"""


def _median_subprocess_seconds(cmd: list[str], *, rounds: int = 8) -> float:
    command = cli_args.Command(cmd)
    cli_args.run_command(command, cwd=ROOT)
    samples: list[float] = []
    for _ in range(rounds):
        started = time.perf_counter()
        cli_args.run_command(command, cwd=ROOT)
        samples.append(time.perf_counter() - started)
    return statistics.median(samples)


@pytest.mark.sentinel
def test_run_stop_path_does_not_import_triage_squad_or_urllib() -> None:
    probe = _STOP_PATH_IMPORT_PROBE.format(root=repr(str(ROOT)))
    completed = cli_args.run_command(cli_args.Command((sys.executable, "-c", probe)), cwd=ROOT)
    assert completed.returncode == 0, completed.stderr or completed.stdout


@pytest.mark.sentinel
def test_sentinel_stop_path_timing_sane_vs_baseline() -> None:
    baseline_cmd = [sys.executable, "-c", "pass"]
    sentinel_cmd = [sys.executable, str(SENTINEL), "run", "--", "true"]
    baseline = _median_subprocess_seconds(baseline_cmd)
    sentinel = _median_subprocess_seconds(sentinel_cmd)
    assert sentinel < 0.5, f"sentinel -- true median {sentinel:.3f}s exceeds 500ms"
    assert sentinel < baseline * 6 + 0.08, (
        f"sentinel median {sentinel:.3f}s vs baseline {baseline:.3f}s"
    )


@pytest.mark.sentinel
def test_squad_budget_with_single_worker() -> None:
    def slow_code(_ctx: squad.SquadContext) -> dict:
        time.sleep(0.35)
        return {
            "name": squad.SQUAD_CODE,
            "status": "ok",
            "elapsed_ms": 350,
            "findings": [],
            "hypotheses": [],
        }

    def slow_history(_ctx: squad.SquadContext) -> dict:
        time.sleep(0.35)
        return {
            "name": squad.SQUAD_HISTORY,
            "status": "ok",
            "elapsed_ms": 350,
            "findings": [],
            "hypotheses": [],
        }

    with mock.patch.dict(
        squad._SQUAD_RUNNERS,
        {squad.SQUAD_CODE: slow_code, squad.SQUAD_HISTORY: slow_history},
    ):
        started = time.monotonic()
        pack = squad.run_error_squads(
            enabled=frozenset({squad.SQUAD_CODE, squad.SQUAD_HISTORY}),
            records=[],
            project_root=ROOT,
            junit_paths=[],
            corpus_dirs=[],
            offline=True,
            web_endpoints=[],
            squad_timeout=2.0,
            squad_budget=0.35,
            squad_workers=1,
        )
        elapsed = time.monotonic() - started
    assert elapsed < 0.55, f"squads exceeded budget wall time ({elapsed:.3f}s)"
    statuses = {item["status"] for item in pack["squads"]}
    assert statuses & {"timeout", "skipped"}


@pytest.mark.sentinel
def test_escalation_report_includes_squad_fields(contamination_root: Path) -> None:
    state = WatchState(command_argv=["pytest", "-q"], cwd=str(ROOT))
    outcome = RunOutcome(exit_code=1, effective_exit_code=1, junit_failure=True)
    doc = build_escalation_report(
        state,
        outcome,
        project_root=contamination_root,
        project_root_explicit=True,
        junit_paths=corpus_cases(AOI_GLOB),
        corpus_dirs=[str(ROOT / "tests/fixtures/junit_corpus/cases")],
        actions_log_path=None,
        hooks=[],
        hook_timeout=5.0,
        squads_enabled=frozenset({squad.SQUAD_CODE, squad.SQUAD_HISTORY}),
        squad_offline=True,
    )
    assert doc.get("records")
    assert doc.get("squads")
    assert any(h.get("id") == "H1" for h in doc.get("hypotheses") or [])
    top = (doc.get("fix_candidates") or [None])[0]
    assert top and top.get("kind") == "import_cascade"
    assert top.get("source_squads")


@pytest.mark.sentinel
def test_dedupe_multisource_triage_helper() -> None:
    structured = {
        "found": [
            "junit failures (a.xml): 19",
            "junit failures (b.xml): 19",
        ],
        "not_found": [],
        "hints": [],
    }
    out = dedupe_multisource_triage(structured, junit_artifact_count=5)
    assert len(out["found"]) == 1
    assert "5 variants" in out["found"][0]


# ──── matrix_classification ───────────────────────────────────────

def _junit(path: Path, failures: list[tuple[str, str]]) -> str:
    suite = ET.Element("testsuite", tests="1", failures=str(len(failures)))
    case = ET.SubElement(suite, "testcase", classname="matrix", name="test_shared")
    for error_type, message in failures:
        failure = ET.SubElement(case, "failure", type=error_type, message=f"{error_type}: {message}")
        failure.text = f"{error_type}: {message}"
    ET.ElementTree(suite).write(path, encoding="unicode")
    return str(path)


@pytest.mark.sentinel
@pytest.mark.parametrize(
    ("inside_artifact", "failing_python", "passing_python"),
    [(Path(), "3.11", "3.15"), (Path("results"), "3.11", "3.15"), (Path(), "3.x", "3.15")],
    ids=["direct", "nested", "latest-lane"],
)
def test_downloaded_artifact_directories_preserve_passing_matrix_variants(
    tmp_path: Path, inside_artifact: Path, failing_python: str, passing_python: str,
) -> None:
    paths = []
    for python, failures in ((failing_python, [("ValueError", "alpha")]), (passing_python, [])):
        path = tmp_path / f"junit-py{python}" / inside_artifact / "junit.xml"
        path.parent.mkdir(parents=True)
        paths.append(_junit(path, failures))
    report_path = tmp_path / "report.json"
    result = cli_args.run_cli(
        ROOT / "erroroadrunner.py", "squad",
        "--junit", paths[0], "--junit", paths[1], "--project-root", str(tmp_path),
        "--squads", "none", "--offline", "--format", "short",
        "--report-json", str(report_path), cwd=ROOT,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["matrix"] == {
        "total": 2, "failing": 1, "axes": {"python": 2, "flavor": 1},
    }
    record = report["records"][0]
    assert record["artifact"] == f"junit-py{failing_python}"
    assert record["variants"] == [f"py{failing_python}"]
    assert record["variant_axes"]["python"] == [f"py{failing_python}"]
    assert [hyp["classification"] for hyp in report["hypotheses"]] == ["python-specific"]
    assert "M fails on all" not in result.stdout
    assert squad.parse_matrix_variant(paths[1]) == {"python": f"py{passing_python}", "flavor": "junit"}


@pytest.mark.sentinel
@pytest.mark.parametrize(
    "relative_path",
    ["junit-py3.15/junit-py3.11.xml", "junit-py3.15/junit-py3.11/results/junit.xml"],
    ids=["basename-precedence", "nearest-artifact-directory"],
)
def test_artifact_metadata_uses_the_most_specific_known_name(tmp_path: Path, relative_path: str) -> None:
    path = tmp_path / relative_path
    path.parent.mkdir(parents=True)
    _junit(path, [("ValueError", "alpha")])
    record = squad.merge_failure_records([path])[0]
    assert record["variants"] == ["py3.11"]
    assert record["variant_axes"]["python"] == ["py3.11"]
    assert squad.parse_matrix_variant(str(path)) == {"python": "py3.11", "flavor": "junit"}


@pytest.mark.sentinel
@pytest.mark.parametrize("directory", ["cache-3.15", "tmp-junit-py3.15", "junit-unrecognized"])
def test_artifact_metadata_ignores_arbitrary_parent_directories(tmp_path: Path, directory: str) -> None:
    path = tmp_path / directory / "junit.xml"
    path.parent.mkdir()
    _junit(path, [("ValueError", "alpha")])
    record = squad.merge_failure_records([path])[0]
    assert record["artifact"] == "junit.xml"
    assert record["variant"] == "unknown"
    assert record["variants"] == []
    assert not record.get("variant_axes")
    assert squad.parse_matrix_variant(str(path)) is None


@pytest.mark.sentinel
@pytest.mark.parametrize(
    ("other_os", "other_python", "classification"),
    [("windows", "3.12", "os-specific"), ("ubuntu", "3.13", "python-specific")],
)
def test_no_squads_preserves_axis_specific_hypotheses(
    tmp_path: Path, other_os: str, other_python: str, classification: str,
) -> None:
    paths = [
        _junit(tmp_path / "test-report-ubuntu-latest-py3.12.xml", [("ValueError", "alpha")]),
        _junit(tmp_path / f"test-report-{other_os}-latest-py{other_python}.xml", []),
    ]
    short, report = run_benchmark(paths, squads="none")
    assert [hyp["classification"] for hyp in report["hypotheses"]] == [classification]
    assert report["squads"] == []
    assert "M fails on all" not in short


@pytest.mark.sentinel
@pytest.mark.parametrize(
    ("first", "second"),
    [
        (("ValueError", "alpha"), ("ValueError", "beta")),
        (("ValueError", "shared message"), ("TypeError", "shared message")),
    ],
)
def test_different_failures_in_one_testcase_are_not_matrix_invariant(
    tmp_path: Path, first: tuple[str, str], second: tuple[str, str],
) -> None:
    paths = [
        _junit(tmp_path / "test-report-ubuntu-latest-py3.12.xml", [first]),
        _junit(tmp_path / "test-report-windows-latest-py3.12.xml", [second]),
    ]
    short, report = run_benchmark(paths, squads="none")
    # Preserve the existing public testcase grouping; classify its failures separately.
    assert len(report["records"]) == 1
    assert report["matrix"]["failing"] == 2
    assert [hyp["classification"] for hyp in report["hypotheses"]] == ["os-specific"]
    assert "M fails on all" not in short


@pytest.mark.sentinel
def test_shared_failure_remains_invariant_without_exposing_private_cells(tmp_path: Path) -> None:
    shared = ("ValueError", "shared message")
    paths = [
        _junit(tmp_path / "test-report-ubuntu-latest-py3.12.xml", [shared, ("TypeError", "other")]),
        _junit(tmp_path / "test-report-windows-latest-py3.12.xml", [shared]),
    ]
    short, report = run_benchmark(paths, squads="none")
    assert "invariant" in [hyp["classification"] for hyp in report["hypotheses"]]
    assert "M fails on all 2 variants" in short
    assert not any(key.startswith("matrix_") for record in report["records"] for key in record)

# Synthetic producer receipts model the already integrated follow-main/1 fields.
def _follow_main_audit(*exits, status="failed", phase=None, superseded_by=None):
    history = [{"commit_sha": "a" * 40, "tree_sha": "b" * 40,
                "exit_code": code, "elapsed_ms": 1000 * i}
               for i, code in enumerate(exits, 1)]
    if superseded_by:
        history[-1]["superseded_by"] = superseded_by
    return {"schema": "follow-main/1", "status": status, "pushed": status == "pushed",
            "check_runs": len(history), "check_history": history,
            "check_elapsed_ms": sum(row["elapsed_ms"] for row in history),
            "conflict_phase": phase, "error": "private raw diagnostic text"}


@pytest.mark.sentinel
@pytest.mark.parametrize("exits,phase,expected", [
    ((), "before_check", "before_check_gate_failure"),
    ((0,), "after_check", "post_check_gate_failure"),
    ((0, 7), "after_check", "check_failed"),
    ((None,), None, "check_outcome_unobserved"),
    ((None,), "during_check", "check_superseded"),
])
def test_follow_main_checkpoint_triage_distinguishes_boundaries(exits, phase, expected):
    audit = _follow_main_audit(*exits, phase=phase,
                               superseded_by="c" * 40 if phase == "during_check" else None)
    observed = squad.observe_follow_main_audit(audit)
    assert observed["diagnosis"] == expected
    assert observed["conflict_phase"] == phase
    assert [row["exit_code"] for row in observed["checks"]] == list(exits)
    assert observed["check_elapsed_ms"] == audit["check_elapsed_ms"]
    assert not observed["provenance_verified"] and not observed["rerun_performed"]
    assert "private raw diagnostic" not in json.dumps(observed)


@pytest.mark.sentinel
def test_follow_main_missing_history_is_unknown_not_pass():
    audit = _follow_main_audit(0)
    del audit["check_history"]
    observed = squad.observe_follow_main_audit(audit)
    assert observed["diagnosis"] == "needs_evidence"
    assert observed["checks"] == [] and observed["check_elapsed_ms"] is None
    assert not observed["check_history_available"]
    published = squad.observe_follow_main_audit(_follow_main_audit(0, status="pushed"))
    assert published["diagnosis"] == "publication_reported"
    assert not published["provenance_verified"]


@pytest.mark.sentinel
@pytest.mark.parametrize("change", [
    {"check_runs": 2}, {"check_runs": True}, {"check_elapsed_ms": 0},
    {"check_history": [{"commit_sha": "bad"}]}, {"pushed": True},
    {"conflict_phase": "mid_check"},
    {"check_history": [{"commit_sha": "a" * 40, "tree_sha": "b" * 40, "exit_code": 0,
                        "elapsed_ms": 1000, "superseded_by": "c" * 40}]},
    {"check_history": [{"commit_sha": "a" * 40, "tree_sha": "b" * 40, "exit_code": None,
                        "elapsed_ms": 1000, "superseded_by": "short"}]},
])
def test_follow_main_rejects_inconsistent_evidence(change):
    audit = _follow_main_audit(0)
    audit.update(change)
    with pytest.raises(ValueError):
        squad.observe_follow_main_audit(audit)


# Models TopOntoLogy's merged candidate receipt: NagoyAction checkout_scope_report plus run/attempt.
def _checkout_scope(gate="passed", commit="a" * 40, run="49390120449", attempt="1"):
    verdicts = {"NagoyAction": True, "ONTO": {"passed": True, "failed": False, "incomplete": None}[gate]}
    scope = "follow-main-check/" + commit + (f"/run-{run}/attempt-{attempt}" if run else "")
    return {"report": {"schema": "nagoyaction-checkout-scope-report/1", "scope": scope, "gate": gate,
                       "verdicts": verdicts, "inventory": {"complete": gate != "incomplete"}},
            "selection": [], **({"run_id": run, "run_attempt": attempt} if run else {})}


def _scoped_audit(*exits):
    audit = _follow_main_audit(*exits)
    audit.update(last_check_commit_sha="a" * 40, junit_commit_sha="a" * 40)
    return audit


@pytest.mark.sentinel
@pytest.mark.parametrize("gate,expected", [
    ("passed", "check_failed"),
    ("failed", "dependency_scope_mismatch"),
    ("incomplete", "dependency_observation_missing"),
])
def test_follow_main_checkout_scope_separates_candidate_and_dependency_failures(gate, expected):
    observed = squad.observe_follow_main_audit(_scoped_audit(1), _checkout_scope(gate))
    assert observed["diagnosis"] == expected
    assert observed["checkout_scope"] == {
        "scope": "follow-main-check/" + "a" * 40 + "/run-49390120449/attempt-1",
        "commit_sha": "a" * 40, "run_id": "49390120449", "run_attempt": "1", "gate": gate,
        "unmatched": [] if gate == "passed" else ["ONTO"], "inventory_complete": gate != "incomplete"}
    assert not observed["provenance_verified"]
    local = squad.observe_follow_main_audit(_scoped_audit(0, 1), _checkout_scope(gate, run=None))
    assert local["diagnosis"] == expected and local["checkout_scope"]["run_id"] is None
    assert squad.observe_follow_main_audit(_scoped_audit(1))["checkout_scope"] is None


@pytest.mark.sentinel
@pytest.mark.parametrize("audit_change,scope_change", [
    ({}, {"commit": "c" * 40}),
    ({"junit_commit_sha": "c" * 40}, {}),
    ({"last_check_commit_sha": None, "junit_commit_sha": None, "check_history": None}, {}),
    ({}, {"attempt": "2", "report_scope": "1"}),
    ({}, {"gate": "failed", "exit": 0}),
    ({}, {"superseded": True}),
    ({}, {"verdict": 0}),
    ({}, {"verdict": False}),
    ({}, {"scope": "follow-main-check/" + "a" * 40 + "/run-1"}),
    ({}, {"schema": "nagoyaction-role-test-report/1"}),
])
def test_follow_main_checkout_scope_rejects_reuse_and_contradiction(audit_change, scope_change):
    exit_code = scope_change.get("exit", 1)
    audit = _scoped_audit(exit_code)
    audit.update(audit_change)
    if audit.get("check_history") is None:
        audit.pop("check_history")
    if scope_change.get("superseded"):
        audit["check_history"][-1].update(exit_code=None, superseded_by="c" * 40)
    evidence = _checkout_scope(scope_change.get("gate", "passed"), scope_change.get("commit", "a" * 40),
                               attempt=scope_change.get("attempt", "1"))
    report = evidence["report"]
    if "report_scope" in scope_change:
        report["scope"] = report["scope"].rsplit("-", 1)[0] + "-" + scope_change["report_scope"]
    if "verdict" in scope_change:
        report["verdicts"]["ONTO"] = scope_change["verdict"]
    report.update({key: scope_change[key] for key in ("scope", "schema") if key in scope_change})
    with pytest.raises(ValueError):
        squad.observe_follow_main_audit(audit, evidence)


def _candidate_junit(path, *receipts, failed=True):
    cases = "".join(f'<testcase classname="topontology.follow_main" name="checkout_scope" time="0">'
                    f'{"<failure message=\"checkout scope gate\"/>" if failed else ""}'
                    f'<system-out>{json.dumps(receipt)}</system-out></testcase>' for receipt in receipts)
    path.write_text(f'<testsuites><testsuite name="candidate" tests="{len(receipts) + 1}">'
                    f'<testcase classname="ordinary" name="test_ok" time="0"><system-out>{{"report": 1}}</system-out>'
                    f'</testcase>{cases}</testsuite></testsuites>', encoding="utf-8")


@pytest.mark.sentinel
def test_squad_binds_candidate_junit_checkout_scope_to_follow_main_audit(tmp_path, capsys):
    from erroroadrunner import run_squad
    source = tmp_path / "follow-main-audit.json"
    source.write_text(json.dumps(_scoped_audit(1)), encoding="utf-8")
    junit = tmp_path / "follow-main-junit.xml"
    _candidate_junit(junit, _checkout_scope("incomplete"))
    output = tmp_path / "report.json"
    assert run_squad(["--follow-main-audit", str(source), "--junit", str(junit), "--offline",
                      "--squads", "none", "--report-json", str(output)]) == 0
    doc = json.loads(output.read_text(encoding="utf-8"))
    assert doc["checkpoint_observation"]["diagnosis"] == "dependency_observation_missing"
    assert doc["checkpoint_observation"]["checkout_scope"]["unmatched"] == ["ONTO"]
    assert "checkout scope gate=incomplete" in capsys.readouterr().out
    plain = tmp_path / "main-junit.xml"
    _candidate_junit(plain)
    assert run_squad(["--follow-main-audit", str(source), "--junit", str(plain), "--offline",
                      "--squads", "none", "--report-json", str(output)]) == 0
    assert json.loads(output.read_text(encoding="utf-8"))["checkpoint_observation"]["checkout_scope"] is None
    _candidate_junit(junit, _checkout_scope("failed"), _checkout_scope("passed"))
    assert run_squad(["--follow-main-audit", str(source), "--junit", str(junit), "--offline",
                      "--squads", "none", "--report-json", str(output)]) == 2
    _candidate_junit(junit, _checkout_scope("passed", commit="c" * 40), failed=False)
    assert run_squad(["--follow-main-audit", str(source), "--junit", str(junit), "--offline",
                      "--squads", "none", "--report-json", str(output)]) == 2


@pytest.mark.sentinel
def test_squad_reads_follow_main_audit_without_running_or_relabeling(tmp_path, capsys):
    from erroroadrunner import run_squad
    source = tmp_path / "follow-main-audit.json"
    source.write_text(json.dumps(_follow_main_audit(0, phase="after_check")), encoding="utf-8")
    before = source.read_bytes()
    output = tmp_path / "report.json"
    assert run_squad(["--follow-main-audit", str(source), "--offline",
                      "--squads", "none", "--report-json", str(output)]) == 0
    doc = json.loads(output.read_text(encoding="utf-8"))
    assert doc["mode"] == "evidence"
    assert doc["outcome"]["exit_code"] is None
    assert doc["checkpoint_observation"]["diagnosis"] == "post_check_gate_failure"
    assert "post_check_gate_failure" in capsys.readouterr().out
    assert source.read_bytes() == before
    assert "private raw diagnostic" not in output.read_text()

@pytest.mark.sentinel
def test_squad_follow_main_input_cannot_be_report_destination(tmp_path):
    from erroroadrunner import run_squad
    source = tmp_path / "follow-main-audit.json"
    source.write_text(json.dumps(_follow_main_audit(0)), encoding="utf-8")
    before = source.read_bytes()
    assert run_squad(["--follow-main-audit", str(source), "--offline",
                      "--report-json", str(source)]) == 2
    assert source.read_bytes() == before

# Matches NagoyAction #130's merged collect receipt contract; no child is run by squad.
def _pipeline_receipt(run_id="a" * 32):
    rows = []
    for sequence, (name, needs, status, code, kind) in enumerate([
        ("first", [], "failed", 7, "nonzero_exit"),
        ("dependent", ["first"], "blocked", None, None),
        ("independent", [], "completed", 0, None),
        ("slow", [], "failed", 124, "timeout"),
        ("after-timeout", [], "blocked", None, None),
    ], 1):
        row = {"pipeline": "collect", "step": name, "sequence": sequence, "run_id": run_id,
               "needs": needs, "timeout_seconds": 5, "failure_policy": "collect",
               "argv": ["python", "private command payload"], "started": "2026-12-05T00:00:00+00:00"}
        if status == "blocked":
            row.update(status=status, skipped=True, blocked_by=["first" if sequence == 2 else "slow"])
        else:
            rows.append({**row, "status": "started"})
            row.update(status=status, elapsed_ms=5100 if kind == "timeout" else 3,
                       effective_exit_code=code, ended="2026-12-05T00:00:05+00:00")
            if kind:
                row["failure_kind"] = kind
            if kind != "timeout":
                row["returncode"] = code
        rows.append(row)
    return rows


def _receipt_jsonl(rows):
    return "".join(json.dumps(row) + "\n" for row in rows)


@pytest.mark.sentinel
def test_pipeline_receipt_preserves_multiple_failures_and_independent_runs():
    first, second = _pipeline_receipt(), _pipeline_receipt("b" * 32)
    report = squad.observe_pipeline_receipts(_receipt_jsonl(first + second[:-1]))
    assert len(report["runs"]) == 2
    run = report["runs"][0]
    assert [r["status"] for r in run["steps"]] == ["failed", "blocked", "completed", "failed", "blocked"]
    assert run["steps"][1]["blocked_by"] == [1]
    assert run["steps"][4]["blocked_by"] == [4]
    assert run["steps"][3]["returncode"] is None
    assert run["steps"][3]["elapsed_ms"] == 5100
    assert run["failure_boundaries"] == [
        {"sequence": 1, "symptom": "nonzero_exit", "previous": None, "next": 2, "needs": []},
        {"sequence": 4, "symptom": "timeout", "previous": 3, "next": 5, "needs": []},
    ]
    assert len(report["runs"][1]["steps"]) == 4
    assert not run["plan_coverage_verified"] and not report["provenance_verified"]
    assert not report["rerun_performed"]
    assert "private command payload" not in json.dumps(report)


@pytest.mark.sentinel
def test_pipeline_receipt_unmatched_start_is_not_a_failed_or_passed_child():
    report = squad.observe_pipeline_receipts(_receipt_jsonl(_pipeline_receipt()[:1]))
    run = report["runs"][0]
    assert run["steps"][0]["status"] == "outcome_unobserved"
    assert run["failure_boundaries"][0]["symptom"] == "outcome_unobserved"
    assert "returncode" not in run["steps"][0]


@pytest.mark.sentinel
def test_pipeline_receipt_requires_pipeline_key_but_allows_unnamed_plan():
    rows = [{**row, "pipeline": None} for row in _pipeline_receipt()]
    assert len(squad.observe_pipeline_receipts(_receipt_jsonl(rows))["runs"]) == 1
    del rows[0]["pipeline"]
    with pytest.raises(ValueError, match="invalid pipeline receipt identity"):
        squad.observe_pipeline_receipts(_receipt_jsonl(rows))


@pytest.mark.sentinel
@pytest.mark.parametrize("mutation", [
    lambda rows: rows[1:],
    lambda rows: rows[:2] + rows[1:],
    lambda rows: [*rows[:1], {**rows[1], "argv": ["changed"]}, *rows[2:]],
    lambda rows: [*rows[:1], {**rows[1], "effective_exit_code": 0}, *rows[2:]],
    lambda rows: [*rows[:2], {**rows[2], "blocked_by": []}, *rows[3:]],
    lambda rows: [*rows[:-1], {**rows[-1], "status": "started", "skipped": False}],
])
def test_pipeline_receipt_rejects_missing_duplicate_or_contradictory_evidence(mutation):
    with pytest.raises(ValueError):
        squad.observe_pipeline_receipts(_receipt_jsonl(mutation(_pipeline_receipt())))


@pytest.mark.sentinel
def test_squad_pipeline_receipt_cli_is_read_only_and_does_not_invent_junit(tmp_path, capsys):
    from erroroadrunner import run_squad
    path = tmp_path / "receipt.jsonl"
    path.write_text(_receipt_jsonl(_pipeline_receipt()), encoding="utf-8")
    before = path.read_bytes()
    output = tmp_path / "report.json"
    args = ["--pipeline-receipt", str(path), "--offline", "--squads", "none", "--report-json"]
    assert run_squad([*args, str(output)]) == 0
    doc = json.loads(output.read_text(encoding="utf-8"))
    assert doc["mode"] == "evidence"
    assert doc["outcome"]["exit_code"] is None
    assert not doc.get("records")
    assert doc["pipeline_observation"]["runs"][0]["steps"][3]["failure_kind"] == "timeout"
    assert "pipeline boundaries" in capsys.readouterr().out
    assert "private command payload" not in output.read_text()
    assert run_squad([*args, str(path)]) == 2
    assert path.read_bytes() == before


def _role_test_report():
    """Synthetic producer-shaped evidence; no CI success or provenance claim."""
    verdicts = {"negative": False, "missing": None, "unaccepted": None}
    metrics = {"counts": {"numerator": 0, "denominator": 1, "total": 3,
                           "inconclusive": 2, "rate": 0.0},
               "weighted": {"numerator": 0.0, "denominator": 1.0, "total": 3.0,
                            "inconclusive": 2.0, "rate": 0.0},
               "count_coverage": 1 / 3, "weight_coverage": 1 / 3}
    nodes = [{"id": "role/observe", "type": "Role", "label": "observe"},
             {"id": "function/fixture:observe", "type": "Implementation", "label": "fixture:observe"}]
    nodes += [{"id": "proposition/" + name, "type": "Proposition", "label": name} for name in verdicts]
    nodes += [{"id": "test/" + name, "type": "TestCase", "label": name} for name in ("observed", "failed")]
    edges = [["role/observe", "implemented_by", "function/fixture:observe"]]
    edges += [["proposition/" + name, "constrains", "role/observe"] for name in verdicts]
    edges += [["test/" + test, "checks", "proposition/" + name]
              for test, name in (("observed", "negative"), ("observed", "missing"), ("failed", "unaccepted"))]
    return {"schema": "nagoyaction-role-test-report/1", "scope": "synthetic/run-1/attempt-1",
            "plan": {"schema": "nagoyaction-role-test-plan/1", "definition_sha256": "a" * 64,
                     "basis": "declared_bindings_and_priority_factors", "required_tests": ["failed", "observed"],
                     "ready_layers": [["failed", "observed"]],
                     "priorities": {name: {"lower": 0.0, "upper": 0.0, "unknown_factors": [], "factors": {}}
                                    for name in ("observed", "failed")},
                     "priority_policy": "required_then_upper_then_lower_then_id_within_ready_layer",
                     "graph": {"nodes": nodes, "edges": edges}},
            "inventory": {"expected_count": 2, "observed_count": 2, "missing": [],
                          "unexpected": [], "duplicates": [], "complete": True},
            "conformance": {"schema": "onto-execution-conformance/1", "complete": True, "passed": False,
                            "missing_ids": [], "satisfied_ids": ["test/observed"],
                            "findings": [{"id": "test/failed", "kind": "failed"}]},
            "accepted_test_ids": ["observed"], "status_counts": {"failed": 1, "passed": 1},
            "status_count_unit": "observed_rows_before_id_reconciliation",
            "evaluations": [{"test": test, "proposition": prop, "condition_result": raw, "verdict": verdict}
                            for test, prop, raw, verdict in (("observed", "negative", False, False),
                                ("observed", "missing", None, None), ("failed", "unaccepted", True, None))],
            "propositions": verdicts, "roles": {"observe": False}, "uncovered_propositions": [],
            "metrics": metrics, "required_metrics": json.loads(json.dumps(metrics)),
            "density": {"planned_propositions_per_role": {"count": 3, "exposure": 1, "rate": 3.0, "none_reason": None},
                        "satisfied_propositions_per_role": {"count": 0, "exposure": 1, "rate": 0.0, "none_reason": None},
                        "unit": "unique_propositions/declared_role"}, "gate": "failed"}


@pytest.mark.sentinel
def test_role_test_observation_preserves_false_unknown_and_unaccepted_raw_true():
    report = _role_test_report()
    original = json.loads(json.dumps(report))
    observed = squad.observe_role_test_report(report, expected_scope=report["scope"], expected_plan_sha256="a" * 64)
    assert observed == {"schema": "errorr-role-test-observation/1", "report": original,
                        "provenance_verified": False, "rerun_performed": False}
    assert [row["condition_result"] for row in observed["report"]["evaluations"]] == [False, None, True]
    assert [row["verdict"] for row in observed["report"]["evaluations"]] == [False, None, None]
    observed["report"]["plan"]["graph"]["nodes"][0]["label"] = "changed"
    observed["report"]["metrics"]["counts"]["rate"] = 1
    assert report == original


@pytest.mark.sentinel
@pytest.mark.parametrize("mutation", [
    lambda r: r.update(schema="nagoyaction-role-test-report/2"),
    lambda r: r["plan"].update(schema="nagoyaction-role-test-plan/2"),
    lambda r: r["evaluations"][0].update(condition_result=0),
    lambda r: r["evaluations"][2].update(verdict=1),
    lambda r: r["propositions"].update(negative=0),
    lambda r: r["roles"].update(observe=1),
    lambda r: r["evaluations"].append(dict(r["evaluations"][0])),
    lambda r: r["accepted_test_ids"].append("observed"),
    lambda r: r["accepted_test_ids"].append("not-declared"),
    lambda r: r["evaluations"][0].update(test="not-declared"),
    lambda r: r["evaluations"][0].update(proposition="not-declared"),
    lambda r: r["evaluations"][0].update(verdict=True),
    lambda r: r["evaluations"][2].update(verdict=True),
    lambda r: r["metrics"]["weighted"].update(rate=float("nan")),
    lambda r: r["plan"].update(priorities={f"test-{i}": {} for i in range(5001)}),
    lambda r: r["plan"].pop("graph"),
    lambda r: r.update(inventory={}),
    lambda r: r.update(evaluations=[]),
    lambda r: r["roles"].update(**{"not-in-plan": None}),
    lambda r: (r["propositions"].pop("negative"), r.update(evaluations=r["evaluations"][1:])),
    lambda r: r.update(conformance={}),
    lambda r: r["conformance"].update(schema="onto-execution-conformance/2"),
])
def test_role_test_observation_rejects_ambiguous_or_malformed_handoff(mutation):
    report = _role_test_report()
    mutation(report)
    with pytest.raises(ValueError):
        squad.observe_role_test_report(report, expected_scope="synthetic/run-1/attempt-1", expected_plan_sha256="a" * 64)


@pytest.mark.sentinel
@pytest.mark.parametrize("scope,sha", [("synthetic/run-1/attempt-2", "a" * 64),
                                       ("synthetic/run-1/attempt-1", "b" * 64),
                                       ("synthetic/run-1/attempt-1", "main")])
def test_role_test_observation_requires_independent_exact_identity(scope, sha):
    with pytest.raises(ValueError):
        squad.observe_role_test_report(_role_test_report(), expected_scope=scope, expected_plan_sha256=sha)


def _role_test_args(source):
    return ["--role-test-report", str(source), "--role-test-scope", "synthetic/run-1/attempt-1",
            "--role-test-plan-sha256", "a" * 64, "--offline", "--squads", "none"]


@pytest.mark.sentinel
def test_squad_role_test_report_reads_without_rerunning_or_inventing_junit(tmp_path, capsys):
    from erroroadrunner import run_squad
    source, output = tmp_path / "role-tests.json", tmp_path / "observed.json"
    report = _role_test_report()
    source.write_text(json.dumps(report), encoding="utf-8")
    before = source.read_bytes()
    assert run_squad([*_role_test_args(source), "--report-json", str(output)]) == 0
    doc = json.loads(output.read_text(encoding="utf-8"))
    assert doc["mode"] == "evidence" and doc["outcome"]["exit_code"] is None
    assert not doc.get("records")
    assert doc["role_test_observation"]["report"] == report
    assert doc["role_test_observation"]["rerun_performed"] is False
    assert source.read_bytes() == before
    capsys.readouterr()


@pytest.mark.sentinel
@pytest.mark.parametrize("destination", ["same", "hardlink", "summary"])
def test_squad_role_test_report_never_overwrites_evidence(tmp_path, monkeypatch, destination):
    from erroroadrunner import run_squad
    source, output = tmp_path / "role-tests.json", tmp_path / "observed.json"
    source.write_text(json.dumps(_role_test_report()), encoding="utf-8")
    before = source.read_bytes()
    args = _role_test_args(source)
    if destination == "summary":
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(source))
        args += ["--summary", "--report-json", str(output)]
    else:
        if destination == "hardlink":
            os.link(source, output)
        args += ["--report-json", str(source if destination == "same" else output)]
    assert run_squad(args) == 2
    assert source.read_bytes() == before


@pytest.mark.sentinel
@pytest.mark.parametrize("payload", ["", "{", "[]", "null"])
def test_squad_role_test_report_rejects_empty_or_malformed_json(tmp_path, payload):
    from erroroadrunner import run_squad
    source, output = tmp_path / "role-tests.json", tmp_path / "observed.json"
    source.write_text(payload, encoding="utf-8")
    assert run_squad([*_role_test_args(source), "--report-json", str(output)]) == 2
    assert source.read_text(encoding="utf-8") == payload and not output.exists()


@pytest.mark.sentinel
@pytest.mark.parametrize("duplicate", ["scope", "verdict"])
def test_squad_role_test_report_rejects_duplicate_json_keys_without_writes(tmp_path, duplicate):
    from erroroadrunner import run_squad
    source, output = tmp_path / "role-tests.json", tmp_path / "observed.json"
    report = _role_test_report()
    if duplicate == "verdict":
        report["evaluations"][0].update(condition_result=True, verdict=True)
        report["propositions"]["negative"], report["roles"]["observe"] = True, None
        for metric in ("metrics", "required_metrics"):
            for axis in ("counts", "weighted"):
                report[metric][axis].update(numerator=1, rate=1.0)
        report["density"]["satisfied_propositions_per_role"].update(count=1, rate=1.0)
    payload = json.dumps(report)
    payload = (payload.replace('"scope":', '"scope": "wrong-attempt", "scope":', 1)
               if duplicate == "scope" else payload.replace('"verdict": true', '"verdict": false, "verdict": true', 1))
    assert json.loads(payload) == report  # Last-key-wins would hide the contradiction.
    source.write_text(payload, encoding="utf-8")
    output.write_text("previous evidence\n", encoding="utf-8")
    before, previous = source.read_bytes(), output.read_bytes()
    assert run_squad([*_role_test_args(source), "--report-json", str(output)]) == 2
    assert source.read_bytes() == before and output.read_bytes() == previous


@pytest.mark.sentinel
@pytest.mark.parametrize("flags", [["--role-test-scope", "synthetic/run-1/attempt-1"],
                                    ["--role-test-plan-sha256", "a" * 64], ["--role-test-report", "missing.json"]])
def test_squad_role_test_report_identity_flags_are_all_required(tmp_path, flags):
    from erroroadrunner import run_squad
    # Another valid input cannot hide incomplete role-report arguments.
    source, output = tmp_path / "checkpoint.json", tmp_path / "observed.json"
    source.write_text(json.dumps(_follow_main_audit(0)), encoding="utf-8")
    assert run_squad(["--follow-main-audit", str(source), "--offline", "--squads", "none",
                      "--report-json", str(output), *flags]) == 2
    assert not output.exists()


def _parent_audit_snapshot():
    return {"schema": "parent-audit/1", "owner": "example",
            "generated_at": "2026-11-10T00:00:00Z",
            "repositories": ["alpha", "beta"], "truncated": [], "errors": [],
            "records": [
                {"id": "alpha#1", "repository": "alpha", "kind": "issue", "labels": ["bug"]},
                {"id": "alpha#2", "repository": "alpha", "kind": "pr", "ci": "FAILED",
                 "head_sha": "a" * 40},
                {"id": "beta#1", "repository": "beta", "kind": "issue"}]}


@pytest.mark.sentinel
def test_parent_audit_preserves_repository_records_but_not_live_status():
    snapshot = _parent_audit_snapshot()
    snapshot["errors"] = [{"repository": "beta", "error": "unavailable"}]
    snapshot["truncated"] = ["beta"]
    result = squad.observe_parent_audit(snapshot, "alpha")
    assert result["schema"] == "github-repository-observations/1"
    assert result["generated_at"] == snapshot["generated_at"]
    assert [row["raw"] for row in result["report"]["records"]] == snapshot["records"][:2]
    assert result["report"]["counts"] == {"issue": 1, "pr": 1}
    assert not result["report"]["unknown"]
    assert result["report"]["records"][1]["derived"]["observed_ci"] == "FAILED"
    assert result["current_ci_failed"] is None
    assert result["provenance_verified"] is False and result["rerun_performed"] is False


@pytest.mark.sentinel
@pytest.mark.parametrize("change", [
    {"generated_at": None}, {"generated_at": "2026-11-11T00:00:00"},
    {"owner": ""}, {"truncated": ["alpha"]},
    {"errors": [{"repository": "alpha", "error": "unavailable"}]}, {"errors": None},
])
def test_parent_audit_metadata_gap_retains_raw_observations(change):
    snapshot = {**_parent_audit_snapshot(), **change}
    result = squad.observe_parent_audit(snapshot, "alpha")
    assert result["report"]["unknown"]
    assert [r["raw"] for r in result["report"]["records"]] == snapshot["records"][:2]
    assert result["current_ci_failed"] is None


@pytest.mark.sentinel
@pytest.mark.parametrize("change", [
    {"ci": None}, {"ci": "UNKNOWN"}, {"ci": "unexpected"}, {"head_sha": None},
    {"head_sha": "invalid"}, {"ci_head": "b" * 40},
])
def test_parent_audit_invalid_ci_or_head_is_unknown(change):
    snapshot = _parent_audit_snapshot()
    snapshot["records"][1].update(change)
    result = squad.observe_parent_audit(snapshot, "alpha")
    assert result["report"]["unknown"][0]["key"] == "alpha#2"
    assert result["report"]["records"][1]["raw"] == snapshot["records"][1]
    assert result["report"]["records"][1]["derived"]["observed_ci"] is None


@pytest.mark.sentinel
@pytest.mark.parametrize("state", ["FAILED", "RUNNING", "INCOMPLETE", "NO CHECKS", "COMPLETE"])
def test_parent_audit_observed_ci_state_is_not_current_proof(state):
    snapshot = _parent_audit_snapshot()
    snapshot["records"][1]["ci"] = state
    result = squad.observe_parent_audit(snapshot, "alpha")
    assert not result["report"]["unknown"]
    assert result["report"]["records"][1]["derived"]["observed_ci"] == state
    assert result["current_ci_failed"] is None


@pytest.mark.sentinel
def test_parent_audit_duplicate_or_absent_repository_is_not_silent():
    snapshot = _parent_audit_snapshot()
    snapshot["records"].append(dict(snapshot["records"][1]))
    result = squad.observe_parent_audit(snapshot, "alpha")
    assert len(result["report"]["records"]) == 2
    assert result["report"]["unknown"][0]["reason"] == "duplicate record identity"
    missing = squad.observe_parent_audit(snapshot, "missing")
    assert not missing["report"]["records"] and missing["report"]["unknown"]
    assert missing["current_ci_failed"] is None


@pytest.mark.sentinel
def test_squad_parent_audit_receives_saved_snapshot_without_execution(tmp_path, capsys):
    from erroroadrunner import run_squad

    source, output = tmp_path / "audit.json", tmp_path / "observed.json"
    snapshot = _parent_audit_snapshot()
    source.write_text(json.dumps(snapshot), encoding="utf-8")
    before = source.read_bytes()
    args = ["--parent-audit", str(source), "--repository", "alpha",
            "--offline", "--squads", "none", "--format", "short"]
    assert run_squad([*args, "--report-json", str(output)]) == 0
    assert capsys.readouterr().out.startswith("Saved evidence (no command executed)\n")
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["mode"] == "evidence"
    assert result["outcome"]["exit_code"] is None
    assert result["command"]["argv"] == []
    assert result["parent_audit_observation"] == squad.observe_parent_audit(snapshot, "alpha")
    assert not result.get("records")
    assert run_squad([*args, "--report-json", str(source)]) == 2
    assert source.read_bytes() == before
    assert run_squad(["--parent-audit", str(source), "--offline"]) == 2
    assert run_squad(["--repository", "alpha", "--offline"]) == 2


@pytest.mark.sentinel
@pytest.mark.parametrize("stamp", ["2026-11-00T24:00:00Z", "2026-11-01T00:00:00Z"])
def test_squad_parent_audit_cli_retains_unknowns_and_timestamp(tmp_path, stamp):
    from datetime import datetime

    source, output = tmp_path / "audit.json", tmp_path / "observed.json"
    snapshot = {**_parent_audit_snapshot(), "generated_at": stamp, "truncated": ["alpha"]}
    source.write_text(json.dumps(snapshot), encoding="utf-8")
    before = source.read_bytes()
    result = cli_args.run_cli(
        SENTINEL, "squad", "--parent-audit", str(source), "--repository", "alpha",
        "--offline", "--squads", "none", "--format", "short", "--report-json", str(output),
        cwd=ROOT,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("Saved evidence (no command executed)\n")
    observation = json.loads(output.read_text(encoding="utf-8"))["parent_audit_observation"]
    assert observation["generated_at"] == stamp
    assert [row["raw"] for row in observation["report"]["records"]] == snapshot["records"][:2]
    reasons = {item["reason"] for item in observation["report"]["unknown"]}
    expected = {"repository observation truncated"}
    # Retain the report contract across CPython's day-zero/end-of-day parsing change.
    try:
        datetime.fromisoformat(stamp)
    except ValueError:
        expected.add("snapshot observation time unavailable or invalid")
    assert reasons == expected
    assert observation["current_ci_failed"] is None
    assert observation["provenance_verified"] is False
    assert observation["rerun_performed"] is False
    assert source.read_bytes() == before
