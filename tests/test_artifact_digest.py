"""artifact digest subcommand: zip/dir/file sources, JUnit, JSON receipts, bounds."""

from __future__ import annotations

import json, zipfile
from pathlib import Path

import pytest

from errlib.triage import digest


from tests.support import load_vendored

_cli_args = load_vendored("err_o_roadrunner_cli_args", "vendor/cli_args.py")
CliResult = _cli_args.CliResult
run_cli = _cli_args.run_cli

ROOT = Path(__file__).resolve().parents[1]
TRIAGE = ROOT / "erroroadrunner.py"

JUNIT = b"""<testsuite tests="3"><testcase classname="a.B" name="ok"/>
<testcase classname="a.B" name="bad"><failure message="boom">line1
   line2 trace</failure></testcase>
<testcase name="err"><error message="E">x</error></testcase>
<testcase name="skip"><skipped/></testcase></testsuite>"""
RECEIPT = json.dumps(
    {
        "schema": "route-audit/1",
        "stage": "failed",
        "failed_step": "find-door-item",
        "huge": "x" * 5000,
    }
).encode()


def make_zip(path: Path, **members: bytes) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name.replace("__", "/"), data)


def test_zip_digest_counts_failures_and_picks_receipt_keys(tmp_path: Path) -> None:
    z = tmp_path / "a.zip"
    make_zip(z, **{"junit__r.xml": JUNIT, "t__route-audit.json": RECEIPT, "t__shot.png": b"\x89PNG"})
    lines, failing, problems = digest([str(z)])
    text = "\n".join(lines)
    assert failing == 2
    assert problems == 0
    assert "junit junit/r.xml: tests=4 failures=1 errors=1 skipped=1" in text
    assert "FAIL junit/r.xml a.B::bad: boom | line1 line2 trace" in text
    assert '"failed_step": "find-door-item"' in text and "xxxx" not in text
    assert "other: .png×1" in text


@pytest.mark.parametrize("suffix", [".zip", ".ZIP"])
@pytest.mark.parametrize("damage", ["empty", "not-zip", "truncated"])
def test_explicit_corrupt_zip_is_an_input_error(tmp_path: Path, suffix: str, damage: str) -> None:
    source = tmp_path / ("artifact" + suffix)
    if damage == "truncated":
        make_zip(source, **{"r.xml": JUNIT})
        # Remove the end-of-central-directory record from a real archive.
        source.write_bytes(source.read_bytes()[:-22])
    else:
        source.write_bytes(b"" if damage == "empty" else b"not a ZIP archive")

    with pytest.raises(zipfile.BadZipFile):
        digest([str(source)])
    result = run_cli(TRIAGE, "digest", str(source), python_options=("-S",), cwd=ROOT)
    assert result.returncode == 2
    assert result.stderr.startswith("triage digest:")
    assert result.stdout == ""


@pytest.mark.parametrize("name", ["artifact", "artifact.bin", "artifact.ZIP"])
def test_zip_content_detection_preserves_member_diagnosis(tmp_path: Path, name: str) -> None:
    source = tmp_path / name
    make_zip(source, **{"r.xml": JUNIT})
    assert digest([str(source)])[1:] == (2, 0)
    result = run_cli(TRIAGE, "digest", str(source), python_options=("-S",), cwd=ROOT)
    assert result.returncode == 1
    assert "junit r.xml: tests=4 failures=1 errors=1 skipped=1" in result.stdout


@pytest.mark.parametrize("name", ["output.log", "notes.txt"])
def test_plain_text_inputs_remain_other_files(tmp_path: Path, name: str) -> None:
    source = tmp_path / name
    source.write_text("plain text input\n", encoding="utf-8")
    lines, failing, problems = digest([str(source)])
    assert (failing, problems) == (0, 0)
    assert f"other: {source.suffix}×1" in lines
    result = run_cli(TRIAGE, "digest", str(source), python_options=("-S",), cwd=ROOT)
    assert result.returncode == 0
    assert "plain text input" not in result.stdout


@pytest.mark.parametrize("namespace", ["", ' xmlns="urn:junit"'])
@pytest.mark.parametrize("wrapped", [False, True])
def test_digest_matches_saved_junit_outcome_inventory(tmp_path, namespace, wrapped):
    from errlib.triage import validate_junit_paths

    suite = ('<testsuite' + namespace + ' name="collect">'
             '<testcase name="ok"/><testcase name="skip"><skipped/></testcase>'
             '<testcase classname="a.B" name="bad"><failure message="boom"/></testcase>'
             '<testcase name="err"><error message="bad"/></testcase>'
             '<error message="collection failure">ImportError: missing module</error>'
             '</testsuite>')
    raw = (('<testsuites>' + suite + '</testsuites>') if wrapped else suite).encode()
    xml = tmp_path / "report.xml"
    xml.write_bytes(raw)
    archive = tmp_path / "report.zip"
    make_zip(archive, **{"report.xml": raw})
    assert validate_junit_paths([str(xml)])
    for source in (xml, archive):
        timing = []
        lines, failures, problems = digest([str(source)], timing_records=timing)
        assert (failures, problems) == (3, 0)
        assert "junit report.xml: tests=4 failures=1 errors=1 skipped=1 collection_errors=1" in lines
        assert "failing testcases: 2" in lines
        assert "collection errors: 1" in lines
        assert any("FAIL report.xml [collection] collect: collection failure | ImportError" in line
                   for line in lines)
        assert timing[0]["cases"] == 4
        result = run_cli(TRIAGE, "digest", str(source), python_options=("-S",), cwd=ROOT)
        assert result.returncode == 1
        assert "collection errors: 1" in result.stdout
    assert xml.read_bytes() == raw


@pytest.mark.parametrize("raw, code", [
    (b'<j:testsuite xmlns:j="urn:junit" name="collect"><j:error message="ImportError"/></j:testsuite>', 1),
    (b'<testsuite xmlns="urn:junit"><testcase name="ok"/></testsuite>', 0),
    (b'<testsuite name="collect"><error message="collection failure"/></testsuite>', 1),
    (b'<coverage><testcase name="not-a-junit-test"/></coverage>', 2),
])
def test_digest_collection_only_namespaces_and_wrong_root(tmp_path, raw, code):
    from errlib.triage import validate_junit_paths

    path = tmp_path / "report.xml"
    path.write_bytes(raw)
    archive = tmp_path / "report.zip"
    make_zip(archive, **{"report.xml": raw})
    if code == 2:
        with pytest.raises(ValueError, match="unsupported root"):
            validate_junit_paths([str(path)])
    else:
        assert validate_junit_paths([str(path)]) == (code == 1)
    for source in (path, archive):
        records = []
        lines, failures, problems = digest([str(source)], timing_records=records)
        assert (failures, problems) == (int(code == 1), int(code == 2))
        assert "failing testcases: 0" in lines
        if code == 1:
            assert "collection errors: 1" in lines
            assert records[0]["cases"] == 0
        if code == 2:
            assert records == []
            assert any("unsupported root" in line for line in lines)
        result = run_cli(TRIAGE, "digest", str(source), python_options=("-S",), cwd=ROOT)
        assert result.returncode == code


def test_digest_mixed_collection_error_and_unverifiable_input(tmp_path):
    archive = tmp_path / "reports.zip"
    make_zip(archive, **{
        "collection.xml": b'<testsuite name="collect"><error message="ImportError"/></testsuite>',
        "wrong.xml": b'<coverage/>',
    })
    lines, failures, problems = digest([str(archive)])
    assert (failures, problems) == (1, 1)
    assert "failing testcases: 0" in lines
    assert "collection errors: 1" in lines
    assert "unverifiable inputs: 1" in lines
    assert run_cli(TRIAGE, "digest", str(archive), python_options=("-S",), cwd=ROOT).returncode == 2


def test_limit_and_width_bound_the_output(tmp_path: Path) -> None:
    z = tmp_path / "a.zip"
    make_zip(z, **{"r.xml": JUNIT})
    lines, failing, problems = digest([str(z)], limit=1, width=12)
    assert failing == 2
    assert problems == 0
    assert any(line.startswith("... 1 more") for line in lines)
    assert max(len(line) for line in lines if line.startswith("FAIL")) < 60


@pytest.mark.parametrize("name", ["d", "d.zip"])
def test_directory_and_single_file_sources(tmp_path: Path, name: str) -> None:
    directory = tmp_path / name
    directory.mkdir()
    (directory / "r.xml").write_bytes(JUNIT)
    assert digest([str(directory)])[1:] == (2, 0)
    assert digest([str(directory / "r.xml")])[1:] == (2, 0)


def test_doctype_invalid_xml_and_oversize_count_as_unverifiable(tmp_path: Path) -> None:
    z = tmp_path / "a.zip"
    make_zip(
        z,
        **{
            "evil.xml": b'<!DOCTYPE x [<!ENTITY a "b">]><x/>',
            "bad.xml": b"<x>",
            "big.bin": b"0" * 100,
        },
    )
    lines, failing, problems = digest([str(z)], max_bytes=50)
    text = "\n".join(lines)
    assert failing == 0
    assert problems == 3
    assert "problem evil.xml: DTD and entity declarations are unsupported" in text and "problem bad.xml: invalid XML" in text
    assert "skipped (over --max-bytes): big.bin (100 bytes)" in text
    assert "unverifiable inputs: 3" in text


@pytest.mark.parametrize("raw", [
    b'<!DOCTYPE testsuite [<!ENTITY x "expanded">]><testsuite><testcase name="t"><failure>&x;</failure></testcase></testsuite>',
    b'<!DOCTYPE testsuite SYSTEM "https://example.invalid/unsafe.dtd"><testsuite/>',
    b'<testsuite><testcase>',
    b'<testsuite>' + b'<a>' * 256 + b'</a>' * 256 + b'</testsuite>',
])
def test_junit_readers_share_ironmate_rejection(raw, tmp_path):
    from errlib.junit_redact import redact_xml_document
    from errlib.sentinel import junit_has_failures
    from errlib.squad import parse_junit_failure_records
    from errlib.triage import Report, parse_junit_xml, validate_junit_paths
    from scripts import harvest_corpus

    path = tmp_path / "input.xml"
    path.write_bytes(raw)
    report = Report()
    parse_junit_xml(raw.decode("utf-8"), str(path), report)
    assert any("junit xml parse" in line for line in report.not_found)
    assert not report.found
    with pytest.raises(ValueError):
        redact_xml_document(raw.decode("utf-8"))
    with pytest.raises(ValueError):
        validate_junit_paths([str(path)])
    # These observational APIs retain their no-observed-failure return shape.
    # They do not establish that a malformed producer report passed.
    assert not junit_has_failures(path)
    assert parse_junit_failure_records(path) == []
    assert not harvest_corpus.is_valid_result(path)
    failures = []
    assert harvest_corpus._harvest_file("test", {"databaseId": 1}, "junit", path,
                                       "input.xml", failures) is None
    assert len(failures) == 1 and failures[0].stage == "parse_xml"
    assert digest([str(path)])[1:] == (0, 1)
    assert path.read_bytes() == raw


def test_shared_junit_file_read_is_bounded(tmp_path, monkeypatch):
    from errlib import xml_structure
    from errlib.triage import parse_junit_file

    path = tmp_path / "large.xml"
    path.write_bytes(b"<testsuite/>" + b" " * 100)
    # Force a small file-read budget without allocating a large fixture.
    monkeypatch.setattr(xml_structure, "MAX_XML_BYTES", 16)
    with pytest.raises(ValueError):
        parse_junit_file(path)


def test_cli_exit_codes_and_python_dash_S(tmp_path: Path) -> None:
    ok = tmp_path / "ok.xml"
    ok.write_bytes(b'<testsuite><testcase name="a"/></testsuite>')
    bad = tmp_path / "bad.xml"
    bad.write_bytes(JUNIT)
    malformed = tmp_path / "malformed.xml"
    malformed.write_bytes(b"<testsuite>")
    unsafe = tmp_path / "unsafe.xml"
    unsafe.write_bytes(b'<!DOCTYPE testsuite><testsuite/>')

    def run(*args: str) -> CliResult:
        return run_cli(TRIAGE, "digest", *args, python_options=("-S",), cwd=ROOT)

    assert run(str(ok)).returncode == 0
    assert run(str(bad)).returncode == 1
    assert run(str(malformed)).returncode == 2
    assert run(str(unsafe)).returncode == 2
    missing = run(str(tmp_path / "nope.zip"))
    assert missing.returncode == 2 and "nope.zip" in missing.stderr


def test_mixed_multiple_files_preserve_separate_failure_and_problem_counts(tmp_path: Path) -> None:
    valid = tmp_path / "valid.xml"
    valid.write_bytes(b'<testsuite><testcase name="bad"><failure message="no"/></testcase></testsuite>')
    unsafe = tmp_path / "unsafe.xml"
    unsafe.write_bytes(b'<!DOCTYPE testsuite><testsuite/>')
    lines, failing, problems = digest([str(valid), str(unsafe)])
    text = "\n".join(lines)
    assert failing == 1
    assert problems == 1
    assert "one.zip:" not in text
    assert "valid.xml" in text and "unsafe.xml" in text
    assert "failing testcases: 1" in text
    assert "unverifiable inputs: 1" in text
    result = run_cli(TRIAGE, "digest", str(valid), str(unsafe), python_options=("-S",), cwd=ROOT)
    assert result.returncode == 2


def test_invalid_receipt_json_is_an_input_problem_and_exits_nonzero(tmp_path: Path) -> None:
    receipt = tmp_path / "route-audit.json"
    receipt.write_text('{"stage":', encoding="utf-8")
    lines, failing, problems = digest([str(receipt)])
    assert failing == 0
    assert problems == 1
    assert any(line.startswith("problem route-audit.json: invalid JSON") for line in lines)

    result = run_cli(TRIAGE, "digest", str(receipt), python_options=("-S",), cwd=ROOT)
    assert result.returncode == 2


def test_unmatched_json_is_not_summarized_only_extension_count(tmp_path: Path) -> None:
    z = tmp_path / "a.zip"
    secret = json.dumps({"token": "ghp_" + "A" * 40, "note": "keep out"}).encode()
    make_zip(z, **{"misc__package-lock.json": secret})
    lines, failing, problems = digest([str(z)])
    text = "\n".join(lines)
    assert failing == 0
    assert problems == 0
    assert "json " not in text
    assert "ghp_" not in text
    assert "other: .json×1" in text


def test_passing_testcase_emits_no_fail_line(tmp_path: Path) -> None:
    z = tmp_path / "a.zip"
    make_zip(z, **{"r.xml": b'<testsuite><testcase classname="a" name="ok"/></testsuite>'})
    lines, failing, problems = digest([str(z)])
    text = "\n".join(lines)
    assert failing == 0
    assert problems == 0
    assert text.count("FAIL ") == 0
    assert "junit r.xml: tests=1 failures=0 errors=0 skipped=0" in text


def test_list_members_names_other_files_without_dumping_contents(tmp_path: Path) -> None:
    z = tmp_path / "a.zip"
    make_zip(z, **{"data__secret.bin": b"TOPSECRET", "nested__log.txt": b"hello"})
    lines, _, _ = digest([str(z)], list_members=True)
    text = "\n".join(lines)
    assert "TOPSECRET" not in text
    assert "  data/secret.bin" in text or "  nested/log.txt" in text
    assert "other:" in text


def test_multi_source_labels_include_archive_basename(tmp_path: Path) -> None:
    z1 = tmp_path / "one.zip"
    z2 = tmp_path / "two.zip"
    make_zip(z1, **{"a.xml": b'<testsuite><testcase name="x"><failure message="f"/></testcase></testsuite>'})
    make_zip(z2, **{"b.xml": b'<testsuite><testcase name="y"><failure message="g"/></testcase></testsuite>'})
    lines, failing, problems = digest([str(z1), str(z2)])
    assert failing == 2
    assert problems == 0
    joined = "\n".join(lines)
    assert "one.zip:a.xml" in joined
    assert "two.zip:b.xml" in joined


def browser_receipt(status="fail", **updates):
    doc = {"schema": "btk-evidence-gif/2", "commit": "a" * 40,
           "summary": {"pass": int(status == "pass"), "fail": int(status == "fail")},
           "shots": [{"status": status, "label": "mobile", "url": "/index.html",
                      "errors": ["page failed ghp_" + "A" * 40]}]}
    doc.update(updates)
    return json.dumps(doc).encode()


def test_browser_receipts_aggregate_with_junit_and_redact(tmp_path):
    z = tmp_path / "fleet.zip"
    make_zip(z, **{"btk__browser.json": browser_receipt(),
                   "web__browser.json": browser_receipt("pass"), "junit.xml": JUNIT})
    lines, failures, problems = digest([str(z)])
    text = "\n".join(lines)
    assert (failures, problems) == (3, 0)
    assert "browser btk/browser.json: pass=0 fail=1" in text
    assert '"shot": "mobile"' in text and '"url": "/index.html"' in text
    assert "ghp_" + "A" * 40 not in text
    assert "failing browser shots: 1" in text
    assert sum(line.startswith("FAIL") for line in lines) == 3
    assert sum(line.startswith("FAIL") for line in digest([str(z)], limit=1)[0]) == 1


def test_browser_receipt_cli_codes_and_custom_names(tmp_path):
    path = tmp_path / "capture.json"
    def run():
        return run_cli(TRIAGE, "digest", str(path), "--json", "capture.json", python_options=("-S",))
    path.write_bytes(browser_receipt())
    assert run().returncode == 1
    path.write_bytes(browser_receipt("pass"))
    assert run().returncode == 0
    for updates in ({"summary": {"pass": 0, "fail": 0}}, {"shots": []},
                    {"shots": [{"status": "unknown"}]},
                    {"summary": {"pass": False, "fail": True}}):
        path.write_bytes(browser_receipt(**updates))
        result = run()
        assert result.returncode == 2 and "problem capture.json" in result.stdout


def test_digest_timing_reports_measured_missing_and_invalid_separately(tmp_path):
    z = tmp_path / "timings.zip"
    make_zip(z, **{"a.xml": b'<testsuites time="999"><testsuite time="88"><testcase classname="a.B" name="slow" time="2.5"/><testcase classname="a.B" name="fast" time="0.009"/><testcase name="missing"/><testcase name="invalid" time="NaN"/><testcase name="negative" time="-1"/><testcase name="overflow" time="1e999"/></testsuite></testsuites>',
                   "b.xml": b'<testsuite><testcase classname="a.B" name="slow" time="1"/></testsuite>'})
    records = []
    baseline = digest([str(z)])
    assert digest([str(z)], timing_records=records) == baseline
    a, b = records
    assert (a["cases"], a["timed_cases"], a["missing_duration"], a["invalid_duration"]) == (6, 2, 1, 3)
    assert a["case_seconds"] == 2.509 and a["under_10ms"] == 1
    assert a["slow_cases"][0] == {"case": "a.B::slow", "seconds": 2.5}
    assert a["slow_classes"] == [{"classname": "a.B", "cases": 2, "seconds": 2.509}]
    assert not a["complete"] and b["complete"] and b["case_seconds"] == 1


def test_timing_groups_parameterized_cases_without_merging_classes_or_reports(tmp_path):
    z = tmp_path / "groups.zip"
    make_zip(z, **{
        "a.xml": b'<testsuite><testcase classname="tests.a" name="test_many[a]" time="2"/>'
                 b'<testcase classname="tests.a" name="test_many[b[nested]]" time="3"/>'
                 b'<testcase classname="tests.b" name="test_many[a]" time="4"/>'
                 b'<testcase classname="tests.a" name="test_many" time="9"/>'
                 b'<testcase classname="tests.a" name="test_many[invalid]" time="NaN"/>'
                 b'<testcase classname="tests.a" name="test_many[missing]"/>'
                 b'<testcase name="test_many[unknown-class]" time="1"/>'
                 b'<testcase classname="tests.a" name="not_pytest[a]" time="1"/></testsuite>',
        "b.xml": b'<testsuite><testcase classname="tests.a" name="test_many[a]" time="7"/></testsuite>',
    })
    records = []
    digest([str(z)], timing_records=records)
    a, b = records
    assert a["case_seconds"] == 20 and not a["complete"]
    assert a["slow_parameterized_groups"] == [
        {"test": "tests.a::test_many", "cases": 2, "seconds": 5},
        {"test": "tests.b::test_many", "cases": 1, "seconds": 4},
    ]
    assert b["slow_parameterized_groups"] == [
        {"test": "tests.a::test_many", "cases": 1, "seconds": 7},
    ]


def test_digest_timing_cli_preserves_failure_exit_and_marks_partial(tmp_path):
    z = tmp_path / "timings.zip"
    make_zip(z, **{"bad.xml": b'<testsuite><testcase name="bad" time="3"><failure/></testcase></testsuite>',
                   "invalid.xml": b"<testsuite>"})
    report = tmp_path / "timing.json"
    result = run_cli(TRIAGE, "digest", str(z), "--timing-json", str(report), python_options=("-S",))
    assert result.returncode == 2
    payload = json.loads(report.read_text())
    assert payload["schema"] == "erroroadrunner-junit-timing/1"
    assert not payload["complete"] and payload["unverifiable_inputs"] == 1
    assert payload["reports"][0]["case_seconds"] == 3
    again = run_cli(TRIAGE, "digest", str(z), "--timing-json", str(report), python_options=("-S",))
    assert again.returncode == 2 and json.loads(report.read_text()) == payload


def test_digest_timing_namespaced_and_empty_report(tmp_path):
    from errlib.triage import junit_timing, parse_junit_document
    root = parse_junit_document(b'<testsuite xmlns="urn:junit"><testcase name="n" time="0"/></testsuite>')
    assert junit_timing(root)["complete"] and junit_timing(root)["case_seconds"] == 0
    empty = junit_timing(parse_junit_document(b"<testsuite/>"))
    assert not empty["complete"] and empty["case_seconds"] is None
