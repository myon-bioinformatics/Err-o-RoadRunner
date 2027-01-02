"""Golden sentinel benchmarks over the JUnit corpus (tests/golden/benchmarks) and their normalization.

- bench_flutter: Golden benchmark: Flutter core JUnit records and dart-compile cascade.
- bench_large: Golden benchmark: Err-o-RoadRunner version-matrix JUnit (165KB single artifact).
- bench_matrix: Golden benchmark: CI matrix variants (yourself run 37583297348).
- bench_windows: Golden benchmark: Windows cli_args JUnit corpus (Case B).
- benchmark_aoi: Golden benchmark: Aoi corpus short stdout and report stability.
- benchmark_util: the benchmark normalization helpers in tests/support.py.
"""

from __future__ import annotations

import hashlib, json, re

import pytest

from errlib import squad
from errlib.squad import parse_matrix_variant
from scripts.cli_support import read_toon
from tests.support import (
    CORPUS_CASES,
    corpus_cases,
    median_merge_records_seconds,
    normalize_report_benchmark,
    normalize_short_benchmark,
    records_without,
    ROOT,
    run_benchmark,
)


BENCHMARK_REPORTS = ROOT / "tests/golden/benchmarks/reports.toon"
BENCHMARK_NAMES = {
    "aoi_37561005125", "cli_args_windows", "eorr_version_matrix",
    "flutter_core", "yourself_matrix",
}


def _restore_benchmark_reports(document):
    """Restore the normalized historical report fixtures in their original JSON layout."""
    if (not isinstance(document, dict) or set(document) != {"schema", "reports"}
            or document["schema"] != "eorr-benchmark-goldens/1"
            or not isinstance(document["reports"], dict)
            or set(document["reports"]) != BENCHMARK_NAMES):
        raise ValueError("invalid benchmark TOON report inventory")
    reports = {}
    for name, row in document["reports"].items():
        if not isinstance(row, dict) or set(row) != {"sha256", "report"} or not isinstance(row["report"], dict):
            raise ValueError("invalid benchmark report: " + name)
        text = json.dumps(row["report"], ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != row["sha256"]:
            raise ValueError("benchmark report digest mismatch: " + name)
        reports[name] = text
    return reports


def _benchmark_report(directory):
    return json.loads(_restore_benchmark_reports(read_toon(BENCHMARK_REPORTS))[directory.name])


# ──── bench_flutter ───────────────────────────────────────────────

FLUTTER_CORE_CASES = sorted(
    (
        ROOT
        / "tests/fixtures/junit_corpus/cases/flutter_navigation_basic_38139683688_junit-flutter-core-0_78.xml",
        ROOT
        / "tests/fixtures/junit_corpus/cases/flutter_navigation_basic_38139683688_junit-flutter-core-1_77.xml",
    )
)
FLUTTER_GOLDEN = ROOT / "tests/golden/benchmarks/flutter_core"


def _flutter_core_paths() -> list[str]:
    return [str(p) for p in FLUTTER_CORE_CASES]


@pytest.mark.sentinel
def test_flutter_core_benchmark_short_stdout_matches_golden() -> None:
    short_text, _report = run_benchmark(_flutter_core_paths())
    golden = normalize_short_benchmark(
        (FLUTTER_GOLDEN / "short.txt").read_text(encoding="utf-8")
    )
    assert normalize_short_benchmark(short_text) == golden


@pytest.mark.sentinel
def test_flutter_core_benchmark_records_match_golden_except_language() -> None:
    _short_text, report = run_benchmark(_flutter_core_paths())
    golden_doc = _benchmark_report(FLUTTER_GOLDEN)
    assert records_without(report, "language") == records_without(golden_doc, "language")
    records = report.get("records") or []
    assert len(records) == 12
    assert all(len(rec.get("variants") or []) == 2 for rec in records)
    languages = {rec.get("language") for rec in records}
    assert languages == {"dart"}
    error_types = {rec.get("error_type") for rec in records}
    assert "Unknown" not in error_types
    assert error_types == {"DartMissingImport"}


@pytest.mark.sentinel
@pytest.mark.sentinel
def test_flutter_core_primary_import_location() -> None:
    records = squad.load_failure_records_for_escalation(_flutter_core_paths())
    rec = records[0]
    assert rec.get("source_file") == "lib/shared/catalog/catalog_search.dart"
    assert rec.get("line") == 1
    assert rec.get("source_file_secondary") == "lib/shared/catalog/catalog_search.dart"
    assert rec.get("line_secondary") == 7


@pytest.mark.sentinel
def test_flutter_core_dart_compile_cascade_hypothesis() -> None:
    records = squad.load_failure_records_for_escalation(_flutter_core_paths())
    hyps = squad.build_cascade_hypotheses(records, ROOT, ("code",))
    dart_hyps = [h for h in hyps if h.get("summary") == "dart-compile-cascade"]
    assert len(dart_hyps) == 1
    hyp = dart_hyps[0]
    assert hyp.get("confidence") == "high"
    assert len(hyp.get("explains") or []) == 12


@pytest.mark.sentinel
def test_flutter_core_benchmark_no_missing_command_fix() -> None:
    _short_text, report = run_benchmark(_flutter_core_paths())
    kinds = {cand.get("kind") for cand in report.get("fix_candidates") or []}
    assert "missing_command" not in kinds


# ──── bench_large ─────────────────────────────────────────────────

EORR_CASE = (
    ROOT
    / "tests/fixtures/junit_corpus/cases/Err-o-RoadRunner_38216257471_junit-py3.10_junit.xml"
)
AOI_GLOB = "Aoi_37561005125_junit-py3.*_*.xml"
SMALL_CASE = corpus_cases(AOI_GLOB)[0]
EORR_GOLDEN = ROOT / "tests/golden/benchmarks/eorr_version_matrix"
STALE_SUMMARY = "stale installed metadata or env override"


def _triage_group_lines(doc: dict) -> list[str]:
    return [
        line
        for line in doc.get("triage", {}).get("found") or []
        if re.search(r"junit failure group \d+/\d+", line)
    ]


@pytest.mark.sentinel
def test_eorr_benchmark_short_stdout_matches_golden() -> None:
    short_text, _report = run_benchmark([str(EORR_CASE)], squads="code,history")
    golden = normalize_short_benchmark(
        (EORR_GOLDEN / "short.txt").read_text(encoding="utf-8")
    )
    assert normalize_short_benchmark(short_text) == golden


@pytest.mark.sentinel
def test_eorr_benchmark_report_matches_golden_core_fields() -> None:
    _short_text, report = run_benchmark([str(EORR_CASE)], squads="code,history")
    golden_doc = _benchmark_report(EORR_GOLDEN)

    assert len(report.get("records") or []) == 64
    assert all(rec.get("assert_left") and rec.get("assert_right") for rec in report["records"])
    assert len(_triage_group_lines(report)) == 3
    assert report.get("top_causes") == golden_doc.get("top_causes")
    assert len(report.get("top_causes") or []) == 3

    summaries = {hyp.get("summary") for hyp in report.get("hypotheses") or []}
    assert STALE_SUMMARY in summaries
    stale = next(h for h in report["hypotheses"] if h.get("summary") == STALE_SUMMARY)
    assert len(stale.get("explains") or []) >= 2

    fixes = report.get("fix_candidates") or []
    assert any(
        STALE_SUMMARY in (fix.get("suggestion") or "")
        or "pip install -e ." in (fix.get("suggestion") or "")
        for fix in fixes
    )


@pytest.mark.sentinel
def test_eorr_max_records_omitted_count() -> None:
    _short_text, report = run_benchmark([str(EORR_CASE)], squads="none", max_records=10)
    assert len(report.get("records") or []) == 10
    assert report.get("records_omitted") == 54


@pytest.mark.sentinel
def test_eorr_parse_perf_relative_to_small_baseline() -> None:
    baseline = median_merge_records_seconds(SMALL_CASE)
    target = median_merge_records_seconds(str(EORR_CASE))
    assert target < baseline * 25 + 0.05, (
        f"eorr parse median {target:.4f}s vs small baseline {baseline:.4f}s"
    )


@pytest.mark.sentinel
def test_extract_assert_operands_redacts_and_caps() -> None:
    blob = "E       AssertionError: assert '/home/runner/work/pkg' == '7.7.7'\n"
    left, right = squad.extract_assert_operands("", blob, "")
    assert left is not None and "runner/work" not in left and "<" in left
    assert right == "'7.7.7'"
    home_left, _ = squad.extract_assert_operands("assert '/home/u/x' == 'ok'", "", "")
    assert home_left is not None and "<path>" in home_left and "/home/u" not in home_left
    long_val = "'" + ("x" * 120) + "'"
    left2, _ = squad.extract_assert_operands(f"assert {long_val} == '1'", "", "")
    assert left2 is not None and len(left2) <= 80


# ──── bench_matrix ────────────────────────────────────────────────

YOURSELF_GLOB = "yourself_37583297348_test-report-*_junit.xml"
YOURSELF_GOLDEN = ROOT / "tests/golden/benchmarks/yourself_matrix"


@pytest.mark.parametrize(
    ("artifact", "expected"),
    [
        (
            "repo_37583297348_test-report-ubuntu-latest-py3.10_junit.xml",
            {
                "os": "ubuntu-latest",
                "python": "py3.10",
                "flavor": "test-report",
            },
        ),
        (
            "Aoi_37561005125_junit-py3.11_foo.xml",
            {"python": "py3.11", "flavor": "junit"},
        ),
        (
            "Ironmate_38012731947_junit-controlled-py3.12_59.xml",
            {"python": "py3.12", "flavor": "controlled"},
        ),
    ],
)
def test_parse_matrix_variant(artifact: str, expected: dict[str, str]) -> None:
    assert parse_matrix_variant(artifact) == expected


@pytest.mark.sentinel
def test_yourself_matrix_benchmark_short_stdout_matches_golden() -> None:
    short_text, _report = run_benchmark(corpus_cases(YOURSELF_GLOB))
    golden = normalize_short_benchmark(
        (YOURSELF_GOLDEN / "short.txt").read_text(encoding="utf-8")
    )
    assert normalize_short_benchmark(short_text) == golden


@pytest.mark.sentinel
def test_yourself_matrix_report_has_invariant_hypothesis_and_matrix() -> None:
    short_text, report = run_benchmark(corpus_cases(YOURSELF_GLOB))
    assert len(report.get("records") or []) == 1
    record = report["records"][0]
    assert len(record.get("variants") or []) == 5
    assert record.get("variant_axes", {}).get("os") == [
        "macos-latest",
        "ubuntu-latest",
        "windows-latest",
    ]
    matrix = report.get("matrix") or {}
    assert matrix.get("total") == 7
    assert matrix.get("failing") == 7
    assert matrix.get("axes") == {"flavor": 1, "os": 3, "python": 5}
    hypotheses = report.get("hypotheses") or []
    invariant = [h for h in hypotheses if h.get("summary") == "matrix-invariant failure"]
    assert len(invariant) == 1
    assert invariant[0].get("classification") == "invariant"
    assert "M fails on all 7 variants (os: 3/3, python: 5/5)" in short_text
    golden_doc = _benchmark_report(YOURSELF_GOLDEN)
    normalized = normalize_report_benchmark(report)
    assert normalized.get("matrix") == golden_doc.get("matrix")
    assert normalized.get("hypotheses") == golden_doc.get("hypotheses")


# ──── bench_windows ───────────────────────────────────────────────

WINDOWS_GLOB = "cli_args_38186*junit-core-windows*.xml"
WINDOWS_CASES = sorted(CORPUS_CASES.glob(WINDOWS_GLOB))
WINDOWS_GOLDEN = ROOT / "tests/golden/benchmarks/cli_args_windows"


@pytest.mark.sentinel
def test_windows_cli_args_benchmark_has_five_junit_variants() -> None:
    assert len(WINDOWS_CASES) == 5


@pytest.mark.sentinel
def test_windows_cli_args_benchmark_short_stdout_matches_golden() -> None:
    short_text, _report = run_benchmark(corpus_cases(WINDOWS_GLOB))
    golden = normalize_short_benchmark(
        (WINDOWS_GOLDEN / "short.txt").read_text(encoding="utf-8")
    )
    assert normalize_short_benchmark(short_text) == golden
    assert "junit failures (5 variants): 1" in short_text


@pytest.mark.sentinel
def test_windows_cli_args_benchmark_records_match_golden() -> None:
    _short_text, report = run_benchmark(corpus_cases(WINDOWS_GLOB))
    golden_doc = _benchmark_report(WINDOWS_GOLDEN)
    assert records_without(report, "language") == records_without(golden_doc, "language")
    records = report.get("records") or []
    assert len(records) == 1
    rec = records[0]
    assert rec.get("error_type") != "Unknown"
    assert str(rec.get("variant") or "").startswith("windows:")
    variants = rec.get("variants") or []
    assert len(variants) == 5
    assert all(str(v).startswith("windows:") for v in variants)
    axes = rec.get("variant_axes") or {}
    assert axes.get("os") == ["windows"]
    assert len(axes.get("flavor") or []) == 5
    assert rec.get("expected_exception") == "FileExistsError"
    assert rec.get("source_file") == "tests/test_cli_args.py"
    assert rec.get("line") in (304, 311)
    assert rec.get("language") == "python"


@pytest.mark.sentinel
def test_windows_cli_args_platform_specific_hypothesis() -> None:
    records = squad.load_failure_records_for_escalation(corpus_cases(WINDOWS_GLOB))
    hyps = squad.build_cascade_hypotheses(records, ROOT, ("code",))
    platform = [h for h in hyps if h.get("summary") == "platform-specific failure"]
    assert platform
    assert platform[0]["confidence"] == "medium"
    test_id = "tests.test_cli_args::test_exclusive_output_never_overwrites_existing_file_or_symlink"
    assert test_id in platform[0]["explains"]

    enriched = squad.enrich_fix_candidates(
        [{"verify_command": "pytest", "id": "F0", "kind": "generic"}],
        platform,
    )
    assert enriched[0]["kind"] == "platform_specific"


# ──── benchmark_aoi ───────────────────────────────────────────────

AOI_GOLDEN = ROOT / "tests/golden/benchmarks/aoi_37561005125"


@pytest.mark.sentinel
def test_aoi_benchmark_short_stdout_matches_golden() -> None:
    short_text, _report = run_benchmark(corpus_cases(AOI_GLOB))
    golden = normalize_short_benchmark(
        (AOI_GOLDEN / "short.txt").read_text(encoding="utf-8")
    )
    assert normalize_short_benchmark(short_text) == golden


@pytest.mark.sentinel
def test_aoi_benchmark_records_match_golden_except_language() -> None:
    _short_text, report = run_benchmark(corpus_cases(AOI_GLOB))
    golden_doc = _benchmark_report(AOI_GOLDEN)
    assert records_without(report, "language", "assert_left", "assert_right") == records_without(golden_doc, "language", "assert_left", "assert_right")
    languages = {rec.get("language") for rec in report.get("records") or []}
    assert languages == {"python"}


# ──── benchmark_util ──────────────────────────────────────────────

_FORBIDDEN_ENV_VALUE_RE = re.compile(
    r'"(?:HOME|PATH|PWD|OLDPWD|CURSOR_[A-Z0-9_]+)":\s*"(?!<(?:masked|redacted)>)[^"]+'
)


def test_normalize_short_benchmark_masks_tool_versions() -> None:
    raw = (
        "F cmd\n"
        "  python version: 3.12.3 (cpython)\n"
        "  node version: v22.23.4\n"
        "  gh version: gh version 2.102.0 (2026-09-30)\n"
        "== 1 failed in 0.01s ==\n"
    )
    out = normalize_short_benchmark(raw)
    assert "3.12.3" not in out
    assert "python version: <masked>" in out
    assert "node version: <masked>" in out
    assert "gh version: <masked>" in out


@pytest.mark.sentinel
def test_normalize_report_benchmark_clears_environment_values() -> None:
    doc = {
        "environment": {
            "variable_count": 2,
            "variable_names": ["HOME", "PATH"],
            "values_redacted": {"HOME": "/secret", "PATH": "/bin"},
        }
    }
    out = normalize_report_benchmark(doc)
    assert out["environment"]["values_redacted"] == {}
    assert out["environment"]["variable_names"] == ["<masked>"]


@pytest.mark.sentinel
def test_benchmark_golden_reports_contain_no_raw_env_values() -> None:
    reports = _restore_benchmark_reports(read_toon(BENCHMARK_REPORTS))
    assert set(reports) == BENCHMARK_NAMES
    assert not list(BENCHMARK_REPORTS.parent.glob("*/report.json"))
    for name, text in reports.items():
        assert not _FORBIDDEN_ENV_VALUE_RE.search(text), (
            f"{name} contains raw HOME/PATH/CURSOR_* env values"
        )
        doc = json.loads(text)
        values = (doc.get("environment") or {}).get("values_redacted") or {}
        assert values == {}, f"{name} values_redacted must be empty"


@pytest.mark.sentinel
def test_native_benchmark_reports_reject_missing_and_changed_evidence() -> None:
    document = read_toon(BENCHMARK_REPORTS)
    name = sorted(BENCHMARK_NAMES)[0]
    old = document["reports"].pop(name)
    with pytest.raises(ValueError, match="inventory"):
        _restore_benchmark_reports(document)
    document["reports"][name] = old
    old["report"]["unexpected"] = True
    with pytest.raises(ValueError, match="digest"):
        _restore_benchmark_reports(document)
