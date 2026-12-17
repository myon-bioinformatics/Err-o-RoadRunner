"""Compare matching-scope JUnit reports offline.

python -m errlib.junit_history previous.xml current.xml

Each event index is one-based in document order (failures and errors only).
A match indicates a repeated diagnostic pattern, never proof of a shared cause.
Only observed events are compared. Absence does not establish resolution.
"""

import argparse
import json
from pathlib import Path

from errlib.triage import (
    _bounded_xml_iter,
    _junit_failure_type_key,
    parse_junit_file,
    sanitize_report_text,
)


def _events(path: Path):
    root = parse_junit_file(path)
    if root.tag.split("}")[-1] not in ("testsuite", "testsuites"):
        raise ValueError("expected a JUnit testsuite or testsuites")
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


def compare_junit(previous: Path, current: Path) -> list[dict]:
    """Locate the first matching prior event without exporting diagnostic text."""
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


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("current", type=Path)
    args = parser.parse_args(argv)
    try:
        rows = compare_junit(args.previous, args.current)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(rows))


if __name__ == "__main__":
    main()
