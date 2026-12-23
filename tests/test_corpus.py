"""Harvested corpus validation, run by the harvest workflow's "Validate corpus" step: JUnit goldens, JSON/JSONL structure, no redaction leaks.

- junit_corpus_golden: Golden tests for real failed-run JUnit XML corpus.
- results_corpus: Structural checks for the JSON / JSONL failure corpus (non-JUnit result formats).
- fixture_redaction_scan: Scan all checked-in fixture XML and synthetic logs for redaction leaks.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from unittest import mock

import pytest

from errlib import triage as TRIAGE_MOD
from errlib.corpus import read_corpus_rows
from errlib.junit_redact import find_corpus_leaks
from tests.support import EMPTY, FIXTURES, assert_junit_group_counts, corpus_triage, normalize_report, triage_cli


# ──── junit_corpus_golden ─────────────────────────────────────────

CORPUS = FIXTURES / "junit_corpus"
MANIFEST = FIXTURES / "corpus.jsonl"
CORPUS_ENTRIES = read_corpus_rows(MANIFEST)
JUNIT_ENTRIES = [entry for entry in CORPUS_ENTRIES if "xml" in entry]


@pytest.fixture(scope="module")
def corpus_report():
    return corpus_triage(EMPTY)


@pytest.mark.junit_corpus
@pytest.mark.parametrize(
    "entry",
    JUNIT_ENTRIES,
    ids=lambda e: e["id"],
)
def test_junit_corpus_golden(entry: dict, corpus_report) -> None:
    xml_path = CORPUS / entry["xml"]
    with xml_path.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == entry["sha256"]
    golden_path = CORPUS / entry["golden"]
    expected = normalize_report(golden_path.read_text(encoding="utf-8"))
    with mock.patch.object(TRIAGE_MOD, "_junit_emit_failure_groups", wraps=TRIAGE_MOD._junit_emit_failure_groups) as emit:
        report = corpus_report(xml_path)
    actual = normalize_report(report)
    assert actual == expected
    # 群の件数の合計＝失敗数, on this same triage run (no second read of the corpus).
    assert_junit_group_counts(xml_path, emit, report.splitlines())
    assert re.search(r"FOUND: junit failures|FOUND: junit errors", actual)


@pytest.mark.junit_corpus
@pytest.mark.parametrize("entry", JUNIT_ENTRIES[:1] + JUNIT_ENTRIES[-1:], ids=lambda e: e["id"])
def test_junit_corpus_cli_parity(entry: dict, corpus_report) -> None:
    # Keep real independent CLI checks as well as the full per-case golden assertions.
    xml_path = CORPUS / entry["xml"]
    assert normalize_report(corpus_report(xml_path)) == normalize_report(triage_cli("--junit", xml_path))


def _source_evidence(row: dict) -> tuple:
    # Legacy rows identify the artifact by name. A payload hash alone
    # cannot prove that the original run and archive member were recovered.
    return tuple(row[field] for field in ("repo", "run_id", "artifact", "source_file", "sha256"))


@pytest.mark.parametrize("field,value", [
    ("repo", "example/other"), ("run_id", 2), ("artifact", "other"),
    ("source_file", "other/junit.xml"), ("sha256", "different"),
])
def test_unavailable_evidence_requires_matching_source_and_payload(field, value) -> None:
    original = {"repo": "example/repo", "run_id": 1, "artifact": "tests",
                "source_file": "controlled-failure/junit.xml", "sha256": "same"}
    candidate = {**original, field: value}
    assert _source_evidence(original) not in {_source_evidence(candidate)}
    assert _source_evidence(original) in {_source_evidence(candidate), _source_evidence(original.copy())}


def test_junit_evidence_identity_and_unavailable_records() -> None:
    ids = [entry["id"] for entry in JUNIT_ENTRIES]
    assert len(ids) == len(set(ids))
    for key in ("xml", "golden"):
        assert len({entry[key] for entry in JUNIT_ENTRIES}) == len(ids)

    # The suffix identifies the archive member path, not its contents.
    artifact_members = set()
    for entry in JUNIT_ENTRIES:
        if "artifact_id" not in entry:
            continue
        member = (entry["repo"], entry["run_id"], entry["artifact_id"], entry["source_file"])
        assert member not in artifact_members
        artifact_members.add(member)
        source_key = hashlib.sha256(entry["source_file"].encode("utf-8")).hexdigest()
        assert entry["id"].endswith(f"_{entry['artifact_id']}_{source_key}")
        assert entry["xml"] == f"cases/{entry['id']}.xml"
        assert entry["golden"] == f"golden/{entry['id']}.out"

    ledger = json.loads((CORPUS / "unavailable-evidence.json").read_text(encoding="utf-8"))
    assert ledger["schema"] == "junit-corpus-unavailable-evidence/1"
    by_id = {entry["id"]: entry for entry in JUNIT_ENTRIES}
    assert ledger["reason"] == "legacy-id-collision-no-matching-xml"
    assert ledger["records"]
    available_sources = {_source_evidence(entry) for entry in JUNIT_ENTRIES if "source_file" in entry}
    seen = set()
    for record in ledger["records"]:
        original = record["original_manifest_row"]
        live = by_id[original["id"]]
        assert live["repo"] == original["repo"]
        assert live["run_id"] == original["run_id"]
        assert live["artifact"] == original["artifact"]
        assert live["source_file"] != original["source_file"]
        assert live["sha256"] == record["surviving_sha256"]
        assert _source_evidence(original) not in available_sources
        identity = (original["id"], original["sha256"])
        assert identity not in seen
        seen.add(identity)


# ──── results_corpus ──────────────────────────────────────────────

RESULTS_CORPUS = FIXTURES / "results_corpus"
ENTRIES = [entry for entry in CORPUS_ENTRIES if "data" in entry]


def test_manifest_ids_unique() -> None:
    ids = [e["id"] for e in ENTRIES]
    assert len(ids) == len(set(ids))


def _validate_results_corpus_entry(path: Path, entry: dict) -> None:
    payload = path.read_bytes()
    assert hashlib.sha256(payload).hexdigest() == entry.get("sha256"), f"sha256 mismatch: {path}"
    text = payload.decode("utf-8")
    assert entry["repo"].startswith("myon-bioinformatics/")
    assert entry["format"]
    if path.suffix == ".jsonl":
        records = [json.loads(line) for line in text.splitlines() if line.strip()]
        assert records and len(records) == entry.get("records", len(records))
    else:
        assert json.loads(text)
    assert find_corpus_leaks(text) == []


@pytest.mark.junit_corpus
@pytest.mark.parametrize("entry", ENTRIES, ids=lambda e: e["id"])
def test_results_corpus_entry(entry: dict) -> None:
    _validate_results_corpus_entry(RESULTS_CORPUS / entry["data"], entry)


@pytest.mark.junit_corpus
@pytest.mark.parametrize("suffix,payload,records", [
    (".json", b'{"status":"failed"}\n', 1),
    (".jsonl", b'{"status":"failed"}\n{"status":"error"}\n', 2),
])
@pytest.mark.parametrize("mutation", ["unchanged", "missing-sha256", "changed-sha256", "changed-bytes"])
def test_results_corpus_content_integrity(tmp_path: Path, suffix: str, payload: bytes, records: int,
                                          mutation: str) -> None:
    path = tmp_path / f"result{suffix}"
    entry = {"repo": "myon-bioinformatics/example", "format": suffix[1:],
             "records": records, "sha256": hashlib.sha256(payload).hexdigest()}
    if mutation == "missing-sha256":
        del entry["sha256"]
    elif mutation == "changed-sha256":
        entry["sha256"] = "0" * 64
    elif mutation == "changed-bytes":
        # A syntactically valid, semantically identical JSON value is still
        # different evidence when the original bytes have changed.
        payload = payload.replace(b'":"', b'": "')
    path.write_bytes(payload)
    if mutation == "unchanged":
        _validate_results_corpus_entry(path, entry)
    else:
        with pytest.raises(AssertionError, match="sha256 mismatch"):
            _validate_results_corpus_entry(path, entry)


# ──── fixture_redaction_scan ──────────────────────────────────────



# Full GitHub Actions job captures; runner paths are intentional test inputs.
LOG_SCAN_SKIP_PREFIX = FIXTURES / "actions_logs" / "real"
SCAN_SUFFIXES = (".xml", ".out", ".log", ".stderr", ".json", ".jsonl")


def _fixture_scan_paths() -> list[Path]:
    paths: list[Path] = []
    for path in sorted(FIXTURES.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix not in SCAN_SUFFIXES:
            continue
        if path.is_relative_to(LOG_SCAN_SKIP_PREFIX):
            continue
        paths.append(path)
    return paths


@pytest.mark.junit_corpus
@pytest.mark.parametrize(
    "fixture_path",
    _fixture_scan_paths(),
    ids=lambda p: p.relative_to(FIXTURES).as_posix(),
)
def test_fixture_file_has_no_redaction_leaks(fixture_path: Path) -> None:
    text = fixture_path.read_text(encoding="utf-8", errors="replace")
    leaks = find_corpus_leaks(text)
    assert not leaks, f"{fixture_path.relative_to(FIXTURES)}: {', '.join(leaks)}"
