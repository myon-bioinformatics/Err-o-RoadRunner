"""Compare matching-scope JUnit reports offline, and keep the JUnit evidence records around a run.

erroroadrunner junit-history previous.xml current.xml
erroroadrunner junit-history --identity previous.xml current.xml

Each event index is one-based in document order (failures and errors only).
A match indicates a repeated diagnostic pattern, never proof of a shared cause.
Only observed events are compared. Absence does not establish resolution.

--identity compares failing test identities instead (repository, class, test, kind; the parameter suffix from "["
removed): new, recurring or resolved, with how often each occurred. Messages never leave the report.

The evidence records (identity fingerprints, run-to-run history, attempts, the failure ledger and the Flutter machine
JSON to JUnit conversion) need only the standard library and Ironmate's xml_structure beside this module, so a consumer
vendors this file as it is (PySaiyanWeBoo does); only compare_junit reads report files, through triage.
"""

import argparse
import hashlib
import json
import re
from pathlib import Path

LEDGER_MAX_PATTERNS = 500
_FLUTTER_RESULTS = ("success", "failure", "error")
_XML_BAD = re.compile("[^\t\n\r -\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_SCOPE = "repository+class+test+kind (not root cause)"


def _junit_root(path: Path):
    from .triage import parse_junit_file

    root = parse_junit_file(path)
    if root.tag.split("}")[-1] not in ("testsuite", "testsuites"):
        raise ValueError("expected a JUnit testsuite or testsuites")
    return root


def _events(path: Path):
    from .triage import _bounded_xml_iter, _junit_failure_type_key, sanitize_report_text

    root = _junit_root(path)
    index = 0
    for parent in _bounded_xml_iter(root):
        scope = parent.tag.split("}")[-1]
        if scope not in ("testsuite", "testcase"):
            continue
        for child in parent:
            kind = child.tag.split("}")[-1]
            if kind not in ("failure", "error") or (scope == "testsuite" and kind != "error"):
                continue
            index += 1
            # Exclude captured streams, even as a fallback for empty diagnostics.
            message = sanitize_report_text(child.get("message", "").strip())
            body = sanitize_report_text((child.text or "").strip())
            key = _junit_failure_type_key(body, message, child.get("type", ""))
            yield index, scope, kind, key if message or body else None


def _identity_cases(root):
    """Each testcase at any depth as ``{"class", "name", "kind"}``; ``kind`` is its first failure/error child, or None."""
    from .triage import _bounded_xml_iter

    local = lambda element: element.tag.split("}")[-1]
    for case in _bounded_xml_iter(root):
        if local(case) == "testcase":
            kind = next((local(c) for c in case if local(c) in ("failure", "error")), None)
            yield {"class": case.get("classname") or "", "name": case.get("name") or "", "kind": kind}


def compare_junit(previous: Path, current: Path, *, identity: bool = False, repository: str = "local/report"):
    """Locate the first matching prior event without exporting diagnostic text.

    With ``identity`` the reports are compared by failing test identity instead and the result is ``junit_diff``'s."""
    if identity:
        records = lambda path: failure_records(_identity_cases(_junit_root(path)), repository)["records"]
        return junit_diff(records(current), records(previous))
    seen = {}
    for index, scope, kind, key in _events(previous):
        if key is not None:
            seen.setdefault((scope, kind, key), index)
    rows = []
    for index, scope, kind, key in _events(current):
        prior = seen.get((scope, kind, key))
        status = "unclassified" if key is None else "repeated" if prior else "new"
        rows.append(dict(event=index, scope=scope, kind=kind, status=status, previous_event=prior))
    return rows


# 🪪 failure identities and their history ---------------------------------------------------------------------------

def failure_records(cases, repository: str = "local/report", *, max_cases: int = 1000) -> dict:
    """Failure identities in the compact corpus shape (``category``, ``context``, ``value``) from ``{"class", "name",
    "kind"}`` cases (``kind`` None when the case passed): class, test and kind of each failing case, the parameter suffix
    (from ``[``) removed, messages and logs omitted. Returns ``{"records", "truncated"}``; more than ``max_cases``
    failures is truncated, not an error."""
    if not isinstance(repository, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("repository must be owner/name")
    records = []
    for case in cases:
        if case["kind"] is None:
            continue
        if len(records) == max_cases:
            return {"records": records, "truncated": True}
        records.append({"category": "test_failure", "context": {"repository": repository},
                        "value": {"class": case["class"].split("[", 1)[0] or "(none)", "test": case["name"].split("[", 1)[0], "kind": case["kind"]}})
    return {"records": records, "truncated": False}


def _refuse_constant(name: str):
    raise ValueError("JSON constants (NaN, Infinity) are not allowed")


def _json_line(line: str):
    return json.loads(line, parse_constant=_refuse_constant)


def _text_lines(text: str) -> list:
    return re.split(r"\r\n|\r|\n", text)


def junit_history_load(records) -> list:
    """Fingerprint failure records (a list of dicts or the text of a JSONL file). Only ``test_failure`` records count. The
    fingerprint is a test-identity fingerprint (repository, class, test, kind), not a root-cause fingerprint, and it
    ignores run-specific context."""
    if isinstance(records, str):
        rows = []
        for number, line in enumerate(_text_lines(records), 1):
            if line.strip():
                try:
                    rows.append((number, _json_line(line)))
                except (ValueError, RecursionError):
                    raise ValueError(f"invalid failure record at line {number}") from None
    else:
        rows = list(enumerate(records, 1))
    result = []
    for number, item in rows:
        if not isinstance(item, dict) or item.get("category") != "test_failure":
            continue
        value, context = item.get("value"), item.get("context")
        if not isinstance(value, dict) or not isinstance(context, dict):
            raise ValueError(f"invalid failure record at line {number}")
        identity = {"repository": context.get("repository"), "class": value.get("class"), "test": value.get("test"), "kind": value.get("kind")}
        if not all(isinstance(v, str) and v for v in identity.values()):
            raise ValueError(f"incomplete failure identity at line {number}")
        token = json.dumps(identity, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        result.append({"fingerprint": "junit-basic-v1:" + hashlib.sha256(token).hexdigest(), "identity": identity})
    return result


def _history_findings(current: list, previous: list) -> list:
    def count(rows):
        grouped = {}
        for row in rows:
            entry = grouped.setdefault(row["fingerprint"], {"identity": row["identity"], "count": 0})
            entry["count"] += 1
        return grouped
    now, old = count(current), count(previous)
    findings = []
    for fingerprint in sorted(now.keys() | old.keys()):
        a, b = now.get(fingerprint), old.get(fingerprint)
        findings.append({"fingerprint": fingerprint, "identity": (a or b)["identity"], "status": "new" if b is None else "resolved" if a is None else "recurring",
                         "current_count": a["count"] if a else 0, "previous_count": b["count"] if b else 0})
    return findings


def _summary(findings: list) -> dict:
    return {s: sum(f["status"] == s for f in findings) for s in ("new", "recurring", "resolved")}


def junit_history(current: list, previous: list, *, commit_sha: str, run_id: str, previous_commit_sha=None, previous_run_id=None) -> dict:
    """Compare the fingerprinted identities (``junit_history_load``) of two consecutive CI runs: new, recurring or
    resolved, with how many times each occurred."""
    if not re.fullmatch(r"[0-9a-fA-F]{40}", commit_sha):
        raise ValueError("commit SHA must contain 40 hex characters")
    if previous_commit_sha is not None and not re.fullmatch(r"[0-9a-fA-F]{40}", previous_commit_sha):
        raise ValueError("previous commit SHA must contain 40 hex characters")
    if not re.fullmatch(r"[0-9]+", run_id) or (previous_run_id is not None and not re.fullmatch(r"[0-9]+", previous_run_id)):
        raise ValueError("run IDs must be decimal")
    findings = _history_findings(current, previous)
    return {"schema": "junit-history/1", "commit_sha": commit_sha, "run_id": run_id, "previous_commit_sha": previous_commit_sha, "previous_run_id": previous_run_id,
            "fingerprint_scope": _SCOPE, "summary": _summary(findings), "findings": findings}


def junit_diff(current_records: list, previous_records: list) -> dict:
    """The same comparison straight from two reports' ``failure_records`` (no commit or run ID needed)."""
    findings = _history_findings(junit_history_load(current_records), junit_history_load(previous_records))
    return {"schema": "junit-diff/1", "fingerprint_scope": _SCOPE, "summary": _summary(findings), "findings": findings}


# 🔁 attempts and the failure ledger --------------------------------------------------------------------------------

def attempt_history(runner: str, files: list, attempts: list, scope: str = "same-selected-files") -> dict:
    """What was run and what happened, with ``initial_failed`` and ``flaky_recovered`` (the first attempt failed and the
    one retry passed). A retry never masks the first failure."""
    return {"schema": "test-attempts/1", "runner": runner, "files": files, "retry_scope": scope, "attempts": attempts,
            "initial_failed": attempts[0]["exit_code"] != 0,
            "flaky_recovered": len(attempts) == 2 and attempts[0]["exit_code"] != 0 and attempts[1]["exit_code"] == 0}


def failure_ledger_update(ledger, runner: str, attempts: list) -> dict:
    """Accumulate failure fingerprints across runs without keeping raw error text (a new ledger when ``ledger`` is None;
    the input is never changed)."""
    if ledger is None:
        data = {"schema": "failure-patterns/1", "patterns": {}}
    else:
        if not isinstance(ledger, dict) or ledger.get("schema") != "failure-patterns/1" or not isinstance(ledger.get("patterns"), dict):
            raise ValueError("invalid failure ledger schema")
        data = {"schema": ledger["schema"], "patterns": {k: dict(v) for k, v in ledger["patterns"].items()}}
    for attempt in attempts:
        for failure in attempt["failures"]:
            key = runner + ":" + failure["kind"] + ":" + failure["message_sha256"]
            pattern = data["patterns"].setdefault(key, {"runner": runner, "kind": failure["kind"], "message_sha256": failure["message_sha256"], "occurrences": 0})
            pattern["occurrences"] += 1
    if len(data["patterns"]) > LEDGER_MAX_PATTERNS:
        raise ValueError(f"failure ledger reached {LEDGER_MAX_PATTERNS} distinct patterns; archive it first")
    return data


def failure_ledger_file(path: Path, runner: str, attempts: list) -> None:
    """``failure_ledger_update`` on a file: a corrupt existing file is refused (and left as it is); the write is atomic."""
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    current = None
    if path.exists():
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError("invalid existing failure ledger; refusing overwrite") from exc
        if not isinstance(current, dict):
            raise ValueError("invalid failure ledger schema")
    data = failure_ledger_update(current, runner, attempts)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temp.replace(path)


# 🐦 Flutter machine JSON to JUnit -----------------------------------------------------------------------------------

def flutter_machine_junit(text: str) -> dict:
    """Convert Flutter machine JSON test events into per-case JUnit XML.

    Follows the Dart test JSON reporter protocol: a skipped test reports ``result: "success"`` with ``skipped: true``;
    hidden pseudo-tests (a successful ``loading <file>``) are dropped but a failed load stays visible, so a compile error
    is never lost; ``classname`` is the suite path, so the same test name in two files keeps two identities. Anything
    incomplete (no ``done``, a test without a result, an orphan or repeated event, no visible test) is a ``ValueError``.
    A boolean is never an ID; characters XML 1.0 cannot carry become U+FFFD, so the result always parses. Returns
    ``{"xml", "tests"}``.
    """
    is_int = lambda value: type(value) is int
    only_dict = lambda value: value if isinstance(value, dict) else {}
    only_str = lambda value: value if isinstance(value, str) else ""
    suites, tests, done = {}, {}, False
    for raw in _text_lines(text):
        if not raw.strip():
            continue
        try:
            event = _json_line(raw)
        except (ValueError, RecursionError):
            raise ValueError("invalid JSON in a Flutter event") from None
        if not isinstance(event, dict):
            raise ValueError("invalid Flutter event")
        kind = event.get("type")
        if kind == "suite":
            suite = only_dict(event.get("suite"))
            if is_int(suite.get("id")):
                suites[suite["id"]] = only_str(suite.get("path")) or "flutter"
        elif kind == "testStart":
            test = only_dict(event.get("test"))
            identifier = test.get("id")
            if not is_int(identifier) or identifier in tests:
                raise ValueError("duplicate or missing Flutter test ID")
            suite_id = test.get("suiteID")
            tests[identifier] = {"name": only_str(test.get("name")), "suite": suites.get(suite_id, "flutter") if is_int(suite_id) else "flutter",
                                 "skip_reason": only_str(only_dict(test.get("metadata")).get("skipReason")),
                                 "result": None, "skipped": False, "hidden": False, "errors": []}
        elif kind == "error":
            identifier = event.get("testID")
            if not is_int(identifier) or identifier not in tests:
                raise ValueError("orphan Flutter error")
            tests[identifier]["errors"].append("\n".join(only_str(event.get(k)) for k in ("error", "stackTrace") if only_str(event.get(k))))
        elif kind == "testDone":
            identifier = event.get("testID")
            if not is_int(identifier) or identifier not in tests or tests[identifier]["result"] is not None:
                raise ValueError("orphan or duplicate Flutter completion")
            item = tests[identifier]
            item["result"], item["skipped"], item["hidden"] = event.get("result"), event.get("skipped") is True, event.get("hidden") is True
        elif kind == "done":
            done = True
    if not done or any(not t["name"] or t["result"] not in _FLUTTER_RESULTS for t in tests.values()):
        raise ValueError("incomplete Flutter machine report")
    visible = [t for _, t in sorted(tests.items()) if not t["hidden"]]
    if not visible:
        raise ValueError("Flutter machine report contains no visible tests")
    from .xml_structure import SCHEMA, structure_to_xml   # 🏷 Ironmate writes the XML (its fixed-SHA copy sits beside this module)

    def node(name, attributes, *children):
        return {"kind": "element", "name": name, "attributes": {k: _XML_BAD.sub("\ufffd", v) for k, v in attributes.items()}, "children": list(children)}

    cases = []
    for item in visible:
        inner = []
        if item["result"] in ("failure", "error"):
            body = _XML_BAD.sub("\ufffd", "\n\n".join(item["errors"]))
            inner.append(node(item["result"], {"message": f'Flutter test {item["result"]}'}, *([{"kind": "text", "text": body}] if body else [])))
        elif item["skipped"]:
            inner.append(node("skipped", {"message": item["skip_reason"]}))
        cases += [{"kind": "text", "text": "\n  "}, node("testcase", {"name": item["name"], "classname": item["suite"]}, *inner)]
    suite = node("testsuite", {"name": "flutter", "tests": str(len(visible))}, *cases, {"kind": "text", "text": "\n"})
    xml = '<?xml version="1.0" encoding="UTF-8"?>\n' + structure_to_xml({"schema": SCHEMA, "children": [suite]}).decode("utf-8") + "\n"
    return {"xml": xml, "tests": len(visible)}


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("current", type=Path)
    parser.add_argument("--identity", action="store_true", help="🪪 compare failing test identities (new, recurring, resolved) instead of events")
    args = parser.parse_args(argv)
    try:
        rows = compare_junit(args.previous, args.current, identity=args.identity)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(rows))


if __name__ == "__main__":
    main()
