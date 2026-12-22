"""Unified Err-o-RoadRunner entry point and failure investigation control."""

from __future__ import annotations

import argparse
import functools
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence, TYPE_CHECKING

from errlib.project_version import resolve_version
from errlib.sentinel import (
    DEFAULT_RING_BYTES, EXIT_MODE_CHILD, EXIT_MODE_SIGNAL, EXIT_USAGE,
    RunOutcome, WatchState, is_stop_signal,
    normalized_child_exit, probe_process_group, resolve_sentinel_exit, run_wrapped_command,
    stderr_has_python_traceback,
)

if TYPE_CHECKING:
    from errlib.triage import Report

__version__ = resolve_version(package_dir=Path(__file__).resolve().parent)

SCHEMA_VERSION = "sentinel-report/v1"
DEFAULT_HOOK_TIMEOUT = 30
DEFAULT_MAX_FIXES = 5
DEFAULT_MAX_RECORDS = 200
OUTPUT_LINE_MAX = 200
FORMAT_FULL = "full"
FORMAT_SHORT = "short"
FORMAT_PORCELAIN = "porcelain"
FORMAT_TABLE = "table"
OUTPUT_FORMATS = (FORMAT_FULL, FORMAT_SHORT, FORMAT_PORCELAIN, FORMAT_TABLE)
TB_SHORT = "short"
TB_LINE = "line"
TB_NO = "no"
TB_STYLES = (TB_SHORT, TB_LINE, TB_NO)
CONFIDENCE_RANK = {"high": 0, "medium": 1, "low": 2}
FIX_KINDS = (
    "python_import",
    "missing_command",
    "permission",
    "timeout",
    "node_module",
    "assertion",
    "junit",
    "syntax",
    "actions_step",
    "generic",
)
GROUP_BY_KEYS = (
    "error_type",
    "language",
    "phase",
    "signature",
    "location",
    "kind",
)
DEFAULT_GROUP_BY: tuple[str, ...] = ("error_type",)
SORT_COUNT = "count"
SORT_FIRST_SEEN = "first_seen"
SORT_NAME = "name"
GROUP_SORT_OPTIONS = (SORT_COUNT, SORT_FIRST_SEEN, SORT_NAME)
DEFAULT_SQUAD_TIMEOUT = 10.0
DEFAULT_SQUAD_BUDGET = 30.0
DEFAULT_SQUAD_WORKERS = 3
DEFAULT_SQUADS = ("code", "history")
_SQUAD_NAMES = frozenset({"web", "code", "history"})
_TRIAGE_PER_FILE_SOURCE_RE = re.compile(r" \([^)]+\)(?=:)")


def shell_join(argv: Sequence[str]) -> str:
    return " ".join(shlex.quote(part) for part in argv)


def triage(
    *,
    exit_code: int | None = None,
    stderr_text: str | None = None,
    log_text: str | None = None,
    actions_log_text: str | None = None,
    junit_paths: Sequence[str] = (),
    project_root: Path | None = None,
    test_events_paths: Sequence[str] = (),
    runtime_facts: Report | None = None,
) -> Report:
    """Diagnose only the evidence supplied through the public API."""
    from errlib.triage import triage as triage_fn

    return triage_fn(
        exit_code=exit_code, stderr_text=stderr_text, log_text=log_text,
        actions_log_text=actions_log_text, junit_paths=junit_paths,
        project_root=project_root, test_events_paths=test_events_paths, runtime_facts=runtime_facts,
    )


def _call_triage(**kwargs: Any) -> Report:
    return triage(**kwargs)


def guide(text: str, guide: dict | None = None, *, k: int = 3) -> list[dict]:
    """Find treatment guidance using a supplied or locally built index."""
    from errlib.guide import build, explain

    return explain(text, build() if guide is None else guide, k=k)


def diagnose(**kwargs: Any) -> Report:
    """Analyze evidence using the existing diagnostic engine."""
    return triage(**kwargs)


def _redact_text(text: str) -> str:
    from errlib.junit_redact import redact_text

    return redact_text(text)


def _redact_argv(argv: Sequence[str]) -> list[str]:
    return [_redact_text(part) for part in argv]


def _redact_command_block(argv: Sequence[str], cwd: str | None) -> dict[str, Any]:
    safe_argv = _redact_argv(argv)
    block: dict[str, Any] = {
        "argv": safe_argv,
        "reproduce_command": _redact_text(shell_join(safe_argv)),
    }
    if cwd is not None:
        block["cwd"] = _redact_text(cwd)
    return block


def _redact_fix_candidates(candidates: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    redacted: list[dict[str, Any]] = []
    for cand in candidates:
        entry = dict(cand)
        if "verify_command" in entry:
            entry["verify_command"] = _redact_text(str(entry["verify_command"]))
        redacted.append(entry)
    return redacted


def summarize_environment() -> dict[str, Any]:
    """Snapshot environment names once without reading any variable values."""
    names = sorted(os.environ)
    return {
        "variable_count": len(names),
        "variable_names": names[:40],
        "variable_names_truncated": len(names) > 40,
        "values_redacted": dict.fromkeys(names, "<redacted>"),
    }


def parse_squads_flag(value: str) -> frozenset[str]:
    raw = (value or "").strip().lower()
    if not raw or raw == "none":
        return frozenset()
    if raw == "all":
        return frozenset(_SQUAD_NAMES)
    names = {part.strip().lower() for part in raw.split(",") if part.strip()}
    unknown = names - _SQUAD_NAMES
    if unknown:
        raise ValueError(f"invalid --squads names: {', '.join(sorted(unknown))}")
    return frozenset(names)


def _triage_line_dedupe_key(line: str) -> str:
    key = _TRIAGE_PER_FILE_SOURCE_RE.sub("", line, count=1)
    key = re.sub(r"\.?\s*Did you mean:\s*(?:<q>|'[^']*'|\"[^\"]*\")", "", key, flags=re.I)
    key = re.sub(r"(No module named <q>)\?", r"\1", key)
    key = re.sub(r"\?\s*$", "", key)
    return key


def _annotate_triage_variants(line: str, variant_count: int) -> str:
    if variant_count <= 1:
        return line
    return _TRIAGE_PER_FILE_SOURCE_RE.sub(f" ({variant_count} variants)", line, count=1)


def dedupe_multisource_triage(
    structured: dict[str, list[str]],
    *,
    junit_artifact_count: int = 0,
) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for field in ("found", "not_found", "hints"):
        buckets: dict[str, list[str]] = {}
        for line in structured.get(field) or []:
            key = _triage_line_dedupe_key(line)
            buckets.setdefault(key, []).append(line)
        kept: list[str] = []
        for key, lines in buckets.items():
            variant_n = len(lines)
            if junit_artifact_count > 1:
                variant_n = max(variant_n, junit_artifact_count)
            kept.append(_annotate_triage_variants(lines[0], variant_n))
        out[field] = kept
    return out


def resolve_default_corpus_dirs(
    explicit: Sequence[str],
    project_root: Path | None,
) -> list[str]:
    if explicit:
        return list(explicit)
    if project_root is None:
        return []
    for rel in ("tests/fixtures/junit_corpus/cases", "tests/fixtures/junit_corpus"):
        candidate = project_root / rel
        if candidate.is_dir():
            return [str(candidate)]
    return []


@functools.lru_cache(maxsize=1)
def _squad_module() -> Any:
    from errlib import squad as squad_mod

    return squad_mod


def report_to_structured(report: Report) -> dict[str, list[str]]:
    return _redact_triage_structured(
        {
            "found": list(report.found),
            "not_found": list(report.not_found),
            "hints": list(report.hints),
        }
    )


def _redact_triage_structured(structured: dict[str, list[str]]) -> dict[str, list[str]]:
    return {
        "found": [_redact_text(line) for line in structured.get("found") or []],
        "not_found": [_redact_text(line) for line in structured.get("not_found") or []],
        "hints": [_redact_text(line) for line in structured.get("hints") or []],
    }


def _cap_output_line(text: str, *, preserve_tabs: bool = False) -> str:
    cleaned = _redact_text(text.replace("\n", " "))
    if not preserve_tabs:
        cleaned = cleaned.replace("\t", " ")
    if len(cleaned) <= OUTPUT_LINE_MAX:
        return cleaned
    return cleaned[: OUTPUT_LINE_MAX - 1] + "…"


@dataclass(frozen=True)
class _FixRule:
    kind: str
    found_re: re.Pattern[str]
    hint_re: re.Pattern[str] | None
    confidence_found: str
    suggestion: str
    loc_re: re.Pattern[str] | None = None


@functools.lru_cache(maxsize=1)
def _phase_rules() -> tuple[tuple[re.Pattern[str], str], ...]:
    return (
        (re.compile(r"junit collection error|collection errors", re.I), "collect"),
        (re.compile(r"collect only|error during collection", re.I), "collect"),
        (re.compile(r"ModuleNotFoundError|ImportError|cannot import", re.I), "import"),
        (re.compile(r"setup|fixture setup", re.I), "setup"),
        (re.compile(r"teardown", re.I), "teardown"),
        (re.compile(r"junit failure|AssertionError|expect\(locator\)", re.I), "test"),
        (re.compile(r"timed out|exit code: 124", re.I), "timeout"),
    )


@functools.lru_cache(maxsize=1)
def _error_type_rules() -> tuple[tuple[re.Pattern[str], str, str], ...]:
    return (
        (re.compile(r"exit code: 124|timed out after", re.I), "Timeout", "shell"),
        (re.compile(r"python exception type: ModuleNotFoundError", re.I), "ModuleNotFoundError", "python"),
        (re.compile(r"python exception type: ImportError", re.I), "ImportError", "python"),
        (re.compile(r"python exception type: TypeError", re.I), "TypeError", "python"),
        (re.compile(r"python exception type: SyntaxError", re.I), "SyntaxError", "python"),
        (re.compile(r"python exception type: AssertionError", re.I), "AssertionError", "python"),
        (re.compile(r"ValidationError|pydantic.*validation", re.I), "ValidationError", "python"),
        (re.compile(r"sqlite3\.OperationalError|OperationalError.*(?:sqlite|database)", re.I), "sqlite3.OperationalError", "python"),
        (re.compile(r"psycopg(?:2|3)?\.(?:errors\.)?\w+|PsycopgError", re.I), "psycopg.Error", "python"),
        (re.compile(r"SQLAlchemyError|sqlalchemy\.exc\.\w+", re.I), "SQLAlchemyError", "python"),
        (re.compile(r"node error|Cannot find module|ERR_MODULE_NOT_FOUND", re.I), "NodeError", "node"),
        (re.compile(r"junit failure|junit error", re.I), "JUnitFailure", "junit"),
        (re.compile(r"actions log failing|actions log ::error::", re.I), "ActionsStepFailure", "actions"),
        (re.compile(r"exit code: 127|FileNotFoundError", re.I), "CommandNotFound", "shell"),
        (re.compile(r"exit code: 126|PermissionError", re.I), "PermissionDenied", "shell"),
    )


@functools.lru_cache(maxsize=1)
def _language_hints() -> tuple[tuple[re.Pattern[str], str], ...]:
    return (
        (re.compile(r"python exception|python traceback", re.I), "python"),
        (re.compile(r"node error|Cannot find module", re.I), "node"),
        (re.compile(r"junit ", re.I), "junit"),
        (re.compile(r"actions log", re.I), "actions"),
        (re.compile(r"exit code: 12[467]", re.I), "shell"),
    )


@functools.lru_cache(maxsize=1)
def _signature_patterns() -> tuple[re.Pattern[str], ...]:
    return (
        re.compile(r"(?:/[\w.~$-]+)+|(?:[A-Za-z]:\\[\w.~$-\\]+)+|<repo>[\w./-]*"),
        re.compile(r"\b\d+(?:\.\d+)?\b"),
        re.compile(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            re.I,
        ),
        re.compile(r"\b0x[0-9a-f]+\b", re.I),
    )


@functools.lru_cache(maxsize=1)
def _location_line_patterns() -> tuple[re.Pattern[str], ...]:
    return (
        re.compile(r"python traceback frame \(first\): (?P<loc>[^:]+):(?P<line>\d+)"),
        re.compile(r"frame \(first\): (?P<loc>[^:]+):(?P<line>\d+)"),
        re.compile(r"file=(?P<loc>[^,]+),line=(?P<line>\d+)"),
        re.compile(r"(?P<loc>[\w./-]+\.spec\.[jt]s):(?P<line>\d+)"),
        re.compile(r"junit testcase classname \(first\).*?: (?P<loc>[^\s]+)"),
    )


@functools.lru_cache(maxsize=1)
def _fix_rules() -> tuple[_FixRule, ...]:
    return (
    _FixRule(
        "python_import",
        re.compile(r"python exception type: ModuleNotFoundError", re.I),
        re.compile(r"ModuleNotFoundError|No module named", re.I),
        "high",
        "Add the missing dependency to your environment (pip install / lockfile) and re-run.",
        re.compile(r"No module named ['\"](?P<mod>[^'\"]+)"),
    ),
    _FixRule(
        "python_import",
        re.compile(r"python exception type: ImportError", re.I),
        re.compile(r"ImportError|cannot import name", re.I),
        "medium",
        "Resolve the import path or install the package providing the symbol.",
        None,
    ),
    _FixRule(
        "missing_command",
        re.compile(r"exit code: 127"),
        re.compile(r"FileNotFoundError|command not found|No such file", re.I),
        "high",
        "Install the missing executable or fix PATH so the command is discoverable.",
        None,
    ),
    _FixRule(
        "permission",
        re.compile(r"exit code: 126"),
        re.compile(r"PermissionError|exec format error", re.I),
        "high",
        "chmod +x the script or invoke it via an interpreter (e.g. sh script.sh).",
        None,
    ),
    _FixRule(
        "timeout",
        re.compile(r"exit code: 124"),
        re.compile(r"timed out|timeout", re.I),
        "high",
        "Re-run with a higher --timeout or profile slow steps.",
        None,
    ),
    _FixRule(
        "node_module",
        re.compile(r"Cannot find module", re.I),
        re.compile(r"ERR_MODULE_NOT_FOUND|Cannot find module", re.I),
        "high",
        "Run npm ci (or pnpm/yarn install) to restore node_modules from the lockfile.",
        re.compile(r"Cannot find module ['\"](?P<mod>[^'\"]+)"),
    ),
    _FixRule(
        "assertion",
        re.compile(r"python exception type: AssertionError", re.I),
        re.compile(r"AssertionError|assert .* failed", re.I),
        "medium",
        "Open the failing assertion site and compare expected vs actual values.",
        re.compile(r"(?P<loc>[^:]+):(?P<line>\d+)"),
    ),
    _FixRule(
        "junit",
        re.compile(r"junit failure \(first\)", re.I),
        re.compile(r"junit failure|expect\(locator\)", re.I),
        "high",
        "Open the first failing testcase in the JUnit XML and read the message/stack.",
        re.compile(
            r"(?P<loc>[\w./-]+\.(?:py|spec\.js|spec\.ts|test\.[jt]s))(?::(?P<line>\d+))?",
            re.I,
        ),
    ),
    _FixRule(
        "syntax",
        re.compile(r"python exception type: SyntaxError", re.I),
        re.compile(r"SyntaxError|Unexpected token", re.I),
        "high",
        "Fix the syntax error at the reported file and line.",
        re.compile(r"file=(?P<loc>[^,]+),line=(?P<line>\d+)|(?P<loc2>[^:]+):(?P<line2>\d+)"),
    ),
    _FixRule(
        "actions_step",
        re.compile(r"actions log failing step", re.I),
        re.compile(r"actions log ::error::", re.I),
        "medium",
        "Download the full GitHub Actions log for the failing step and reproduce locally.",
        None,
    ),
    _FixRule(
        "generic",
        re.compile(r"exit code: (?!0\b)\d+"),
        None,
        "low",
        "Re-run reproduce_command with verbose logging and inspect stderr.",
        None,
    ),
    )


def _location_from_evidence(rule: _FixRule, evidence: Sequence[str]) -> dict[str, str]:
    blob = " ".join(evidence)
    if rule.loc_re:
        match = rule.loc_re.search(blob)
        if match:
            groups = match.groupdict()
            loc = groups.get("loc") or groups.get("loc2") or ""
            line = groups.get("line") or groups.get("line2") or ""
            out: dict[str, str] = {}
            if loc:
                out["loc"] = loc
            if line:
                out["line"] = line
            if out:
                return out
    for line in evidence:
        for pattern in _location_line_patterns():
            match = pattern.search(line)
            if match:
                return {k: v for k, v in match.groupdict().items() if v}
    return {}


def _hint_is_dart_file_read_context(line: str) -> bool:
    return (
        "Error when reading" in line
        or "FileSystemException" in line
        or "(OS Error: No such file or directory" in line
    )


def _missing_command_hint_evidence(hints: Sequence[str]) -> list[str]:
    evidence: list[str] = []
    for line in hints:
        if not re.search(r"FileNotFoundError|command not found|No such file", line, re.I):
            continue
        if _hint_is_dart_file_read_context(line):
            continue
        evidence.append(line)
    return evidence


def build_fix_candidates(
    structured: dict[str, list[str]],
    *,
    reproduce_command: str,
    max_fixes: int = DEFAULT_MAX_FIXES,
) -> list[dict[str, Any]]:
    found = structured.get("found") or []
    hints = structured.get("hints") or []
    raw: list[tuple[_FixRule, str, Sequence[str]]] = []

    for rule in _fix_rules():
        ev_found = [ln for ln in found if rule.found_re.search(ln)]
        if ev_found:
            raw.append((rule, rule.confidence_found, ev_found))
            continue
        if rule.kind == "missing_command":
            if any(_hint_is_dart_file_read_context(line) for line in hints):
                continue
            ev_hint = _missing_command_hint_evidence(hints)
            if ev_hint:
                raw.append((rule, "low", ev_hint))
            continue
        if rule.hint_re:
            ev_hint = [ln for ln in hints if rule.hint_re.search(ln)]
            if ev_hint:
                raw.append((rule, "low", ev_hint))

    deduped: dict[tuple[str, str], tuple[_FixRule, str, list[str]]] = {}
    for rule, conf, evidence in raw:
        loc = _location_from_evidence(rule, evidence)
        loc_key = loc.get("loc", "")
        key = (rule.kind, loc_key)
        prev = deduped.get(key)
        merged = list(evidence)
        if prev:
            merged = list(dict.fromkeys([*prev[2], *evidence]))
            conf = prev[1] if CONFIDENCE_RANK[prev[1]] <= CONFIDENCE_RANK[conf] else conf
            rule = prev[0]
        deduped[key] = (rule, conf, merged)

    ordered = sorted(
        deduped.values(),
        key=lambda item: (CONFIDENCE_RANK[item[1]], -len(item[2]), item[0].kind),
    )

    candidates: list[dict[str, Any]] = []
    for idx, (rule, confidence, evidence) in enumerate(ordered[: max(0, max_fixes)], start=1):
        location = _location_from_evidence(rule, evidence)
        candidates.append(
            {
                "id": f"F{idx}",
                "kind": rule.kind,
                "confidence": confidence,
                "evidence": [_redact_text(line) for line in evidence],
                "location": location,
                "suggestion": rule.suggestion,
                "verify_command": reproduce_command,
            }
        )
    if any(cand.get("kind") == "dart_import" for cand in candidates):
        candidates = [
            cand for cand in candidates if cand.get("kind") != "missing_command"
        ]
    return candidates


def parse_group_by(value: str) -> tuple[str, ...]:
    keys = [part.strip() for part in value.split(",") if part.strip()]
    if not keys:
        return DEFAULT_GROUP_BY
    invalid = [k for k in keys if k not in GROUP_BY_KEYS]
    if invalid:
        raise ValueError(f"invalid --group-by keys: {', '.join(invalid)}")
    return tuple(keys)


def normalize_signature(message: str) -> str:
    text = message.strip()
    path_re, number_re, uuid_re, hex_re = _signature_patterns()
    text = path_re.sub("<path>", text)
    text = uuid_re.sub("<id>", text)
    text = hex_re.sub("<id>", text)
    text = number_re.sub("<n>", text)
    text = " ".join(text.split())
    if len(text) > 160:
        text = text[:159] + "…"
    return text or "generic"


def _classify_error_type_language(text: str) -> tuple[str, str]:
    for pattern, etype, lang in _error_type_rules():
        if pattern.search(text):
            return etype, lang
    match = re.search(r"python exception type: (?P<etype>[A-Za-z_][\w.]*)", text, re.I)
    if match:
        return match.group("etype"), "python"
    for pattern, lang in _language_hints():
        if pattern.search(text):
            return "generic", lang
    return "generic", "generic"


def _classify_phase(text: str, outcome: RunOutcome) -> str:
    if outcome.timed_out:
        return "timeout"
    for pattern, phase in _phase_rules():
        if pattern.search(text):
            return phase
    if outcome.junit_failure and "junit" in text.lower():
        return "test"
    return "runtime"


def _classify_kind(text: str, error_type: str) -> str:
    for rule in _fix_rules():
        if rule.found_re.search(text):
            return rule.kind
    if error_type in ("ModuleNotFoundError", "ImportError"):
        return "python_import"
    if error_type == "ValidationError":
        return "generic"
    if error_type in ("sqlite3.OperationalError", "psycopg.Error", "SQLAlchemyError"):
        return "generic"
    return "generic"


def _parse_location_from_line(line: str) -> dict[str, str]:
    for pattern in _location_line_patterns():
        match = pattern.search(line)
        if match:
            return {k: v for k, v in match.groupdict().items() if v}
    return {}


def _traceback_frame_from_found(found: Sequence[str]) -> dict[str, str]:
    for line in found:
        loc = _parse_location_from_line(line)
        if loc:
            return loc
    return {}


def _location_key(location: dict[str, str]) -> str:
    if not location:
        return ""
    loc = location.get("loc", "")
    line = location.get("line", "")
    return f"{loc}:{line}" if line else loc


def _message_from_found_lines(found: Sequence[str], index: int) -> str:
    line = found[index]
    msg_match = re.search(r"python exception message: (.+)", line)
    if msg_match:
        return msg_match.group(1)
    if "python exception type:" in line:
        for look in found[index + 1 : index + 4]:
            follow = re.search(r"python exception message: (.+)", look)
            if follow:
                return follow.group(1)
    for pattern in (
        re.compile(r"junit failure \(first\).*?: (.+)", re.I),
        re.compile(r"node error line: (.+)", re.I),
        re.compile(r"actions log workflow error \(first\).*?: (.+)", re.I),
    ):
        match = pattern.search(line)
        if match:
            return match.group(1)
    return line


def _is_error_seed_line(line: str) -> bool:
    seeds = (
        "python exception type:",
        "junit failure (first)",
        "junit error (first)",
        "node error line:",
        "actions log failing step",
        "actions log workflow error (first)",
        "exit code: 127",
        "exit code: 126",
        "exit code: 124",
    )
    return any(token in line for token in seeds)


def extract_normalized_errors(
    structured: dict[str, list[str]],
    outcome: RunOutcome,
) -> list[dict[str, Any]]:
    found = structured.get("found") or []
    errors: list[dict[str, Any]] = []
    for idx, line in enumerate(found):
        if not _is_error_seed_line(line):
            continue
        message = _message_from_found_lines(found, idx)
        error_type, language = _classify_error_type_language(line + " " + message)
        if outcome.timed_out or "exit code: 124" in line:
            error_type = "Timeout"
            language = "shell"
        phase = _classify_phase(line + " " + message, outcome)
        location = _parse_location_from_line(line)
        if not location and idx + 1 < len(found):
            location = _parse_location_from_line(found[idx + 1])
        if not location:
            location = _traceback_frame_from_found(found)
        kind = _classify_kind(line, error_type)
        errors.append(
            {
                "error_type": error_type,
                "language": language,
                "phase": phase,
                "signature": normalize_signature(message),
                "location": location,
                "kind": kind,
                "first_seen": idx,
                "message": message[:500],
                "source_line": line,
            }
        )

    if not errors:
        blob = "\n".join(found)
        error_type, language = _classify_error_type_language(blob)
        phase = _classify_phase(blob, outcome)
        if outcome.timed_out:
            error_type = "Timeout"
            language = "shell"
            phase = "timeout"
        elif outcome.exception_type:
            error_type = outcome.exception_type
            language = "python"
        fallback_location = _traceback_frame_from_found(found) or _parse_location_from_line(blob)
        errors.append(
            {
                "error_type": error_type,
                "language": language,
                "phase": phase,
                "signature": normalize_signature(blob[:300] or "failure"),
                "location": fallback_location,
                "kind": _classify_kind(blob, error_type),
                "first_seen": 0,
                "message": blob[:300] or "failure",
                "source_line": found[0] if found else "",
            }
        )
    return errors


def _bucket_name(key: dict[str, str], group_by: Sequence[str]) -> str:
    parts = [f"{field}={key.get(field, 'generic')}" for field in group_by]
    return ", ".join(parts)


def build_groups(
    errors: Sequence[dict[str, Any]],
    *,
    group_by: Sequence[str],
    sort: str,
) -> dict[str, Any]:
    buckets_map: dict[tuple[tuple[str, str], ...], list[dict[str, Any]]] = {}
    for err in errors:
        key_dict: dict[str, str] = {}
        for field in group_by:
            if field == "location":
                key_dict[field] = _location_key(err.get("location") or {})
            else:
                key_dict[field] = str(err.get(field) or "generic")
        key_tuple = tuple(sorted(key_dict.items()))
        buckets_map.setdefault(key_tuple, []).append(err)

    buckets: list[dict[str, Any]] = []
    for key_tuple, members in buckets_map.items():
        key_dict = dict(key_tuple)
        buckets.append(
            {
                "key": key_dict,
                "count": len(members),
                "first_seen": min(m["first_seen"] for m in members),
                "name": _bucket_name(key_dict, group_by),
                "errors": list(members),
            }
        )

    if sort == SORT_FIRST_SEEN:
        buckets.sort(key=lambda b: (b["first_seen"], b["name"]))
    elif sort == SORT_NAME:
        buckets.sort(key=lambda b: b["name"])
    else:
        buckets.sort(key=lambda b: (-b["count"], b["first_seen"], b["name"]))

    return {
        "group_by": list(group_by),
        "sort": sort,
        "buckets": buckets,
        "error_count": len(errors),
    }


def _format_matrix_short_lines(doc: dict[str, Any]) -> list[str]:
    matrix = doc.get("matrix") or {}
    if not matrix:
        return []
    lines: list[str] = []
    for hyp in doc.get("hypotheses") or []:
        if hyp.get("summary") != "matrix-invariant failure":
            continue
        variant_n = int(hyp.get("variant_count") or matrix.get("total") or 0)
        if variant_n <= 0:
            continue
        parts: list[str] = []
        if hyp.get("os_coverage"):
            parts.append(f"os: {hyp['os_coverage']}")
        elif matrix.get("axes", {}).get("os"):
            os_n = matrix["axes"]["os"]
            parts.append(f"os: {os_n}/{os_n}")
        if hyp.get("python_coverage"):
            parts.append(f"python: {hyp['python_coverage']}")
        elif matrix.get("axes", {}).get("python"):
            py_n = matrix["axes"]["python"]
            parts.append(f"python: {py_n}/{py_n}")
        detail = ", ".join(parts)
        if detail:
            lines.append(f"M fails on all {variant_n} variants ({detail})")
        else:
            lines.append(f"M fails on all {variant_n} variants")
    return lines


def _format_groups_short(groups: dict[str, Any], limit: int = 8) -> list[str]:
    lines: list[str] = []
    for bucket in (groups.get("buckets") or [])[:limit]:
        lines.append(
            _cap_output_line(
                f"G {bucket['count']}× {bucket['name']}",
            )
        )
    return lines


def _short_outcome_code(outcome: RunOutcome) -> str | None:
    if outcome.timed_out:
        return "T"
    if outcome.signal_name:
        return "S"
    code = (
        normalized_child_exit(outcome)
        if outcome.exit_code is not None or outcome.effective_exit_code is not None
        else 0
    )
    if code in (126, 127):
        return "X"
    if outcome.exception_type and outcome.exception_type not in (None, "ValueError"):
        return "E"
    if outcome.junit_failure:
        return "F"
    if code not in (None, 0):
        return "F"
    return None


def _classify_triage_short(
    structured: dict[str, list[str]],
    outcome: RunOutcome,
) -> dict[str, int]:
    counts = {"F": 0, "E": 0, "T": 0, "S": 0, "X": 0, "H": 0, "?": 0}
    primary = _short_outcome_code(outcome)
    if primary:
        counts[primary] = 1
    found_joined = "\n".join(structured.get("found") or [])
    if "AssertionError" in found_joined and counts["F"] == 0 and counts["E"] == 0:
        counts["F"] = 1
    if any("python exception type" in ln for ln in structured.get("found") or []):
        if counts["F"] == 0 and counts["E"] == 0:
            counts["E"] = 1
    counts["H"] = len(structured.get("hints") or [])
    counts["?"] = len(structured.get("not_found") or [])
    return counts


def render_stdout_format(
    doc: dict[str, Any],
    *,
    fmt: str,
    tb: str,
    verbose: bool,
    outcome: RunOutcome | None = None,
) -> str:
    if fmt == FORMAT_FULL:
        return _render_full(doc, tb=tb)
    if fmt == FORMAT_SHORT:
        return _render_short(doc, tb=tb, verbose=verbose, outcome=outcome)
    if fmt == FORMAT_PORCELAIN:
        return _render_porcelain(doc)
    if fmt == FORMAT_TABLE:
        return _render_table(doc)
    return ""


def render_stop_stdout(
    *,
    fmt: str,
    exit_code: int,
    elapsed_seconds: float,
) -> str:
    if fmt == FORMAT_PORCELAIN:
        return ""
    if fmt == FORMAT_SHORT:
        return _cap_output_line(
            f"sentinel: STOP exit={exit_code} {elapsed_seconds:.2f}s",
        )
    return ""


def _render_full(doc: dict[str, Any], *, tb: str) -> str:
    lines: list[str] = []
    tri = doc.get("triage") or {}
    for item in tri.get("found", []):
        lines.append(_cap_output_line(f"FOUND: {item}"))
    for item in tri.get("not_found", []):
        lines.append(_cap_output_line(f"NOT FOUND: {item}"))
    for item in tri.get("hints", []):
        lines.append(_cap_output_line(f"HINT: {item}"))
    if tb != TB_NO:
        for cand in doc.get("fix_candidates") or []:
            lines.append(_cap_output_line(f"FIX: [{cand['id']}] {cand['suggestion']}"))
    return "\n".join(lines) + ("\n" if lines else "")


def _render_short(
    doc: dict[str, Any],
    *,
    tb: str,
    verbose: bool,
    outcome: RunOutcome | None,
) -> str:
    structured = doc.get("triage") or {}
    outcome = outcome or RunOutcome(
        exit_code=doc.get("outcome", {}).get("raw_exit_code"),
        effective_exit_code=doc.get("outcome", {}).get("exit_code"),
        timed_out=doc.get("outcome", {}).get("timed_out", False),
        signal_name=doc.get("outcome", {}).get("signal"),
        junit_failure=doc.get("outcome", {}).get("junit_failure", False),
    )
    counts = _classify_triage_short(structured, outcome)
    lines: list[str] = []
    code = _short_outcome_code(outcome) or "F"
    cmd = doc.get("command", {}).get("reproduce_command", "")
    if doc.get("mode") == "evidence":
        evidence = doc.get("evidence") or {}
        lines.append("Saved Actions/JUnit evidence (no command executed)"
                     if evidence.get("actions_log_path") else
                     "JUnit evidence (no command executed)" if evidence.get("junit_paths") else
                     "Saved evidence (no command executed)")
    else:
        lines.append(_cap_output_line(f"{code} {cmd}"))

    if tb != TB_NO:
        for item in (structured.get("found") or [])[:3 if tb == TB_LINE else 8]:
            prefix = "  "
            lines.append(_cap_output_line(f"{prefix}{item}"))

    fixes = doc.get("fix_candidates") or []
    if fixes:
        top = fixes[0]
        lines.append(_cap_output_line(f"fix: [{top['id']}] {top['suggestion']}"))

    groups = doc.get("groups")
    if groups:
        lines.extend(_format_groups_short(groups))

    for squad in doc.get("squads") or []:
        name = squad.get("name", "?")
        status = squad.get("status", "?")
        ms = squad.get("elapsed_ms", 0)
        n_find = len(squad.get("findings") or [])
        lines.append(_cap_output_line(f"S {name} {status} {ms}ms {n_find} findings"))

    for hyp in doc.get("hypotheses") or []:
        if hyp.get("summary") == "matrix-invariant failure":
            continue
        explains = hyp.get("explains") or []
        total = len(doc.get("records") or []) or len(explains)
        lines.append(
            _cap_output_line(
                f"{hyp.get('id', 'H?')} {hyp.get('summary', '')} "
                f"(explains {len(explains)}/{total})"
            )
        )

    for line in _format_matrix_short_lines(doc):
        lines.append(_cap_output_line(line))

    if verbose:
        for item in structured.get("not_found") or []:
            lines.append(_cap_output_line(f"? NOT FOUND: {item}"))

    elapsed = doc.get("timing", {}).get("elapsed_seconds", 0.0)
    parts: list[str] = []
    if counts["F"]:
        parts.append(f"{counts['F']} failed")
    if counts["E"]:
        parts.append(f"{counts['E']} error")
    if counts["T"]:
        parts.append(f"{counts['T']} timeout")
    if counts["S"]:
        parts.append(f"{counts['S']} signal")
    if counts["X"]:
        parts.append(f"{counts['X']} exit126/127")
    if counts["H"]:
        parts.append(f"{counts['H']} hint")
    if verbose and counts["?"]:
        parts.append(f"{counts['?']} not found")
    nfix = len(fixes)
    if nfix:
        parts.append(f"{nfix} fixes")
    summary = ", ".join(parts) if parts else "0 items"
    lines.append(_cap_output_line(f"== {summary} in {elapsed:.2f}s =="))
    return "\n".join(lines) + "\n"


def _render_porcelain(doc: dict[str, Any]) -> str:
    lines: list[str] = []
    header = "\t".join(
        [
            f"# {SCHEMA_VERSION}",
            doc.get("mode", "escalated"),
            doc.get("command", {}).get("reproduce_command", ""),
            str(doc.get("outcome", {}).get("exit_code", "")),
        ]
    )
    lines.append(_cap_output_line(header, preserve_tabs=True))
    tri = doc.get("triage") or {}
    for item in tri.get("found", []):
        lines.append(_cap_output_line("\t".join(["F", "found", item]), preserve_tabs=True))
    for item in tri.get("hints", []):
        lines.append(_cap_output_line("\t".join(["H", "hint", item]), preserve_tabs=True))
    for item in tri.get("not_found", []):
        lines.append(_cap_output_line("\t".join(["?", "not_found", item]), preserve_tabs=True))
    for cand in doc.get("fix_candidates") or []:
        loc = cand.get("location") or {}
        loc_s = loc.get("loc", "")
        line_s = loc.get("line", "")
        lines.append(
            _cap_output_line(
                "\t".join(
                    [
                        "C",
                        cand["id"],
                        cand["kind"],
                        cand["confidence"],
                        loc_s,
                        line_s,
                        cand["suggestion"],
                        cand.get("verify_command", ""),
                    ]
                ),
                preserve_tabs=True,
            )
        )
    for squad in doc.get("squads") or []:
        lines.append(
            _cap_output_line(
                "\t".join(
                    [
                        "squad",
                        str(squad.get("name", "")),
                        str(squad.get("status", "")),
                        str(squad.get("elapsed_ms", 0)),
                        str(len(squad.get("findings") or [])),
                    ]
                ),
                preserve_tabs=True,
            )
        )
    elapsed = doc.get("timing", {}).get("elapsed_seconds", 0.0)
    nfix = len(doc.get("fix_candidates") or [])
    lines.append(
        _cap_output_line(
            f"# totals\tfound={len(tri.get('found', []))}\thints={len(tri.get('hints', []))}"
            f"\tnot_found={len(tri.get('not_found', []))}\tfixes={nfix}\telapsed={elapsed:.3f}",
            preserve_tabs=True,
        )
    )
    return "\n".join(lines) + "\n"


def _render_table(doc: dict[str, Any]) -> str:
    groups = doc.get("groups") or {}
    buckets = groups.get("buckets") or []
    squads = doc.get("squads") or []
    if buckets:
        width = max(len("Group"), *(len(bucket["name"]) for bucket in buckets))
        squad_w = max((len("history"), *(len(str(s.get("name", ""))) for s in squads)), default=8)
        squad_hdr = " ".join(f"{str(s.get('name', '')):>{squad_w}}" for s in squads) if squads else ""
        header = f"{'Group':<{width}} {'Count':>6} {'First':>6}"
        if squad_hdr:
            header = f"{header} {squad_hdr}"
        lines = [header]
        for bucket in buckets:
            row = f"{bucket['name']:<{width}} {bucket['count']:>6} {bucket['first_seen']:>6}"
            if squads:
                row += " " + " ".join(f"{'-':>{squad_w}}" for _ in squads)
            lines.append(row)
        total = groups.get("error_count", sum(b["count"] for b in buckets))
        total_row = f"{'TOTAL':<{width}} {total:>6} {'-':>6}"
        if squads:
            squad_cols = []
            for squad in squads:
                squad_cols.append(f"{str(squad.get('status', '-')):>{squad_w}}")
            total_row += " " + " ".join(squad_cols)
        lines.append(total_row)
        return "\n".join(_cap_output_line(ln) for ln in lines) + "\n"

    tri = doc.get("triage") or {}
    n_found = len(tri.get("found", []))
    n_hint = len(tri.get("hints", []))
    n_nf = len(tri.get("not_found", []))
    n_fix = len(doc.get("fix_candidates") or [])
    width = 14
    lines = [
        f"{'Category':<{width}} {'Found':>6} {'Hint':>6} {'NotFound':>8}",
        f"{'triage':<{width}} {n_found:>6} {n_hint:>6} {n_nf:>8}",
        f"{'fix_candidates':<{width}} {n_fix:>6} {'-':>6} {'-':>8}",
        f"{'TOTAL':<{width}} {n_found + n_fix:>6} {n_hint:>6} {n_nf:>8}",
    ]
    return "\n".join(_cap_output_line(ln) for ln in lines) + "\n"


def _extract_locations(found: Sequence[str]) -> list[dict[str, str]]:
    locations: list[dict[str, str]] = []
    patterns = [
        re.compile(r"frame \(first\): (?P<loc>[^:]+):(?P<line>\d+)"),
        re.compile(r"file=(?P<loc>[^,]+),line=(?P<line>\d+)"),
        re.compile(r"junit testcase classname \(first\): (?P<loc>[^\s]+)"),
    ]
    for line in found:
        for pattern in patterns:
            match = pattern.search(line)
            if match:
                entry = {k: v for k, v in match.groupdict().items() if v}
                if entry:
                    locations.append(entry)
                break
    return locations


def _next_investigation_steps(report: Report, outcome: RunOutcome,
                              nudges: Sequence[dict[str, Any]] = ()) -> list[str]:
    steps: list[str] = []
    if outcome.timed_out:
        said = nudges[-1] if nudges and nudges[-1]["why"] == "🎤" else {}
        steps.append({
            "🧊": "🧊 It was waiting, not working, when the timeout hit: a higher timeout will not help. "
                  "Find what the 🎤 last-words processes wait on (input, a lock, the network, a child).",
            "🌀": "🌀 It was still computing when the timeout hit: re-run with a higher timeout, "
                  "or profile the 🎤 last-words process for a loop that never ends.",
            "💽": "💽 It was stuck on disk I/O when the timeout hit: check the storage it writes to "
                  "before raising the timeout.",
        }.get(said.get("verdict"), "Re-run with a higher timeout or profile slow steps."))
    if outcome.signal_name:
        steps.append(f"Inspect why the process received {outcome.signal_name}.")
    if outcome.junit_failure:
        steps.append("Open the JUnit XML and read the first failure or error testcase.")
    if any("actions log" in line for line in report.found):
        steps.append("Download the full GitHub Actions job log for the failing step.")
    if any("python exception" in line for line in report.found):
        steps.append("Reproduce locally with the same Python version and lock files.")
    if any("node " in line for line in report.found):
        steps.append("Reproduce with the same Node version; check package-lock or lockfile.")
    if report.hints:
        steps.append("Use HINT web search keywords before deeper code archaeology.")
    if not steps:
        steps.append("Re-run the reproduce_command with verbose logging enabled.")
    return steps


def run_diagnostic_hooks(
    hooks: Sequence[str],
    *,
    timeout: float,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for hook in hooks:
        entry: dict[str, Any] = {"command": hook, "exit_code": None, "stdout": "", "stderr": ""}
        try:
            completed = subprocess.run(
                hook,
                shell=True,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            entry["exit_code"] = completed.returncode
            entry["stdout"] = _redact_text((completed.stdout or "")[:8000])
            entry["stderr"] = _redact_text((completed.stderr or "")[:8000])
        except subprocess.TimeoutExpired:
            entry["exit_code"] = None
            entry["stderr"] = f"hook timed out after {timeout}s"
        except OSError as exc:
            entry["stderr"] = _redact_text(str(exc))
        results.append(entry)
    return results


def build_escalation_report(
    state: WatchState,
    outcome: RunOutcome,
    *,
    project_root: Path | None,
    junit_paths: Sequence[str],
    junit_validation_errors: Sequence[str] = (),
    corpus_dirs: Sequence[str] = (),
    actions_log_path: str | None,
    actions_log_text: str | None = None,
    hooks: Sequence[str],
    hook_timeout: float,
    max_fixes: int = DEFAULT_MAX_FIXES,
    max_records: int = DEFAULT_MAX_RECORDS,
    group_by: Sequence[str] = DEFAULT_GROUP_BY,
    sort: str = SORT_COUNT,
    squads_enabled: frozenset[str] | None = None,
    squad_timeout: float = DEFAULT_SQUAD_TIMEOUT,
    squad_budget: float = DEFAULT_SQUAD_BUDGET,
    squad_workers: int = DEFAULT_SQUAD_WORKERS,
    squad_offline: bool = False,
    web_endpoints: Sequence[str] = (),
    project_root_explicit: bool = False,
    evidence_only: bool = False,
) -> dict[str, Any]:
    elapsed = time.monotonic() - state.started_at
    stdout_text = state.stdout_tail.text()
    stderr_text = state.stderr_tail.text()
    log_text = stdout_text if stdout_text.strip() else None
    if stderr_text.strip() and not log_text:
        log_text = None

    if actions_log_path and actions_log_text is None:
        try:
            actions_log_text = Path(actions_log_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            actions_log_text = None

    exit_code = None if evidence_only else normalized_child_exit(outcome)
    if outcome.junit_failure and exit_code == 0:
        exit_code = 1

    from errlib.triage import Report, collect_runtime_facts

    environment = summarize_environment()
    environment["scope"] = "diagnostic_process_at_escalation"
    launch_names = None if evidence_only else state.launch_environment_names
    environment["wrapped_launch"] = (None if launch_names is None else {
        "scope": "popen_environment", "variable_count": len(launch_names),
        "variable_names": list(launch_names[:40]),
        "variable_names_truncated": len(launch_names) > 40,
    })
    runtime_facts = Report()
    collect_runtime_facts(runtime_facts, project_root,
                          environment_names=tuple(environment["values_redacted"]))
    report = _call_triage(
        exit_code=exit_code,
        stderr_text=stderr_text if stderr_text.strip() else None,
        log_text=log_text,
        actions_log_text=actions_log_text,
        junit_paths=junit_paths,
        project_root=project_root,
        runtime_facts=runtime_facts,
    )
    for problem in junit_validation_errors:
        report.add_not_found(f"junit evidence validation: {problem}")

    reasons: list[str] = []
    if outcome.timed_out:
        reasons.append("timeout")
    elif outcome.exit_code not in (None, 0):
        reasons.append("non_zero_exit")
    if outcome.signal_name:
        reasons.append(f"signal:{outcome.signal_name}")
    if outcome.junit_failure:
        reasons.append("junit_failure")
    if junit_validation_errors:
        reasons.append("junit_evidence_invalid")
    if evidence_only and actions_log_text is not None:
        reasons.append("actions_log_evidence")
    if outcome.exception_type:
        reasons.append(f"wrapper:{outcome.exception_type}")
    if outcome.process_errors:
        reasons.append("process_control_failure")
    if stderr_has_python_traceback(stderr_text):
        reasons.append("stderr_traceback")

    structured = dedupe_multisource_triage(
        report_to_structured(report),
        junit_artifact_count=len(junit_paths),
    )
    reported_exit = None if evidence_only else normalized_child_exit(outcome)
    command_block = _redact_command_block(state.command_argv, state.cwd)
    reproduce = command_block["reproduce_command"]
    failure_records: list[dict[str, Any]] = []
    squad_mod = None
    if junit_paths or squads_enabled:
        squad_mod = _squad_module()
    matrix_summary: dict[str, Any] = {}
    junit_path_objs: list[Path] = []
    if squad_mod is not None and junit_paths:
        failure_records = squad_mod.load_failure_records_for_escalation(junit_paths)
        junit_path_objs = squad_mod.collect_junit_paths(junit_paths, ())

    all_failure_records = failure_records
    records_omitted = 0
    if max_records >= 0 and len(failure_records) > max_records:
        records_omitted = len(failure_records) - max_records
        failure_records = failure_records[:max_records]
    if squad_mod is not None and junit_path_objs and all_failure_records:
        matrix_summary = squad_mod.build_report_matrix(junit_path_objs, all_failure_records)

    fix_candidates = _redact_fix_candidates(
        build_fix_candidates(
            structured,
            reproduce_command=reproduce,
            max_fixes=max_fixes,
        )
    )
    if evidence_only and not outcome.junit_failure:
        normalized_errors = []
    elif all_failure_records and squad_mod is not None:
        normalized_errors = squad_mod.records_to_normalized_errors(all_failure_records)
    else:
        normalized_errors = extract_normalized_errors(structured, outcome)
    groups = build_groups(
        normalized_errors,
        group_by=group_by,
        sort=sort,
    )

    squad_pack: dict[str, Any] = {"squads": [], "hypotheses": []}
    if squads_enabled and squad_mod is not None:
        squad_pack = squad_mod.run_error_squads(
            enabled=squads_enabled,
            records=all_failure_records,
            project_root=project_root,
            project_root_explicit=project_root_explicit,
            junit_paths=junit_paths,
            corpus_dirs=corpus_dirs,
            offline=squad_offline,
            web_endpoints=web_endpoints,
            squad_timeout=squad_timeout,
            squad_budget=squad_budget,
            squad_workers=squad_workers,
        )
        fix_candidates = _redact_fix_candidates(
            squad_mod.enrich_fix_candidates(fix_candidates, squad_pack.get("hypotheses") or [])
        )
    elif all_failure_records and squad_mod is not None:
        squad_pack["hypotheses"] = squad_mod.rule_matrix_invariance(
            all_failure_records,
            project_root,
            [],
        )

    doc: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "mode": "evidence" if evidence_only else "escalated",
        "escalation_reasons": reasons,
        "command": command_block,
        "timing": {
            "elapsed_seconds": round(elapsed, 3),
            "started_monotonic": state.started_at,
        },
        "outcome": {
            "exit_code": reported_exit,
            "raw_exit_code": outcome.exit_code,
            "timed_out": outcome.timed_out,
            "signal": outcome.signal_name,
            "termination_signal": outcome.termination_signal,
            "junit_failure": outcome.junit_failure,
        },
        "capture": {
            "stdout_tail": _redact_text(stdout_text),
            "stderr_tail": _redact_text(stderr_text),
        },
        "environment": environment,
        "triage": structured,
        "locations": _extract_locations(structured["found"]),
        "next_investigation_steps": _next_investigation_steps(report, outcome, state.nudges),
        "fix_candidates": fix_candidates,
        "groups": groups,
        "records": (
            squad_mod.records_for_report(failure_records)
            if squad_mod is not None
            else failure_records
        ),
        "matrix": matrix_summary,
        "squads": squad_pack.get("squads") or [],
        "hypotheses": squad_pack.get("hypotheses") or [],
        "human_summary": "",
    }
    if outcome.process_errors:
        doc["outcome"]["process_errors"] = outcome.process_errors
    if state.nudges:
        doc["nudges"] = state.nudges
    if squad_mod is not None and all_failure_records:
        doc["top_causes"] = squad_mod.summarize_top_causes(all_failure_records)
    if records_omitted:
        doc["records_omitted"] = records_omitted
    doc["human_summary"] = _redact_text(
        _human_summary(
            structured,
            reasons,
            state,
            outcome,
            fix_candidates=fix_candidates,
            command_block=command_block,
            evidence_only=evidence_only,
        )
    )
    if evidence_only:
        doc["evidence"] = {"junit_paths": [_redact_text(path) for path in junit_paths]}
        if actions_log_path is not None:
            doc["evidence"]["actions_log_path"] = _redact_text(actions_log_path)
            if not outcome.junit_failure:
                # No command was executed, and a setup failure may precede JUnit.
                doc["next_investigation_steps"] = [
                    "Inspect the failing job/step in the supplied Actions log and verify its run and attempt.",
                    "Use the reported findings and candidates to identify the setup or execution failure; do not assume tests ran.",
                    "Reproduce the failing step using the original checkout and runner environment.",
                ]
        elif not outcome.junit_failure:
            doc["next_investigation_steps"] = ["Supply failing JUnit evidence for a failure investigation."]
    if hooks:
        doc["diagnostic_hooks"] = run_diagnostic_hooks(hooks, timeout=hook_timeout)
    return doc


def _human_summary(
    structured: dict[str, list[str]],
    reasons: Sequence[str],
    state: WatchState,
    outcome: RunOutcome,
    *,
    fix_candidates: Sequence[dict[str, Any]] | None = None,
    command_block: dict[str, Any] | None = None,
    evidence_only: bool = False,
) -> str:
    cmd_display = (command_block or {}).get("reproduce_command") or shell_join(state.command_argv)
    lines = [
        "## Err-o-RoadRunner sentinel (escalated)",
        "",
        f"- **Reasons:** {', '.join(reasons) or 'failure'}",
        f"- **Command:** `{cmd_display}`",
        f"- **Exit code:** {normalized_child_exit(outcome)}",
    ]
    if evidence_only:
        lines = [
            "## Err-o-RoadRunner squad (saved evidence)", "",
            f"- **Reasons:** {', '.join(reasons) or 'requested investigation'}",
            "- **Command:** not executed; analyzing supplied saved evidence",
        ]
    if outcome.timed_out:
        lines.append("- **Timed out:** yes")
    if outcome.signal_name:
        lines.append(f"- **Signal:** {outcome.signal_name}")
    if outcome.termination_signal:
        lines.append(f"- **Termination signal:** {outcome.termination_signal}")
    if state.nudges:
        lines.append(f"- **🐺 Nudges:** {len(state.nudges)} "
                     f"({''.join(n['why'] for n in state.nudges[-8:])}, longest silence "
                     f"{max(n['silence_seconds'] for n in state.nudges):.1f}s)")
        said = state.nudges[-1]
        if said["why"] == "🎤" and said.get("verdict"):
            lines.append(f"- **🎤 Last words:** {said['verdict']} {said['cpu_share']:g} cores — " + "; ".join(
                f"`{who['argv'] or who['comm']}` 👉 {who['wchan'] or _PROC_STATE_ICONS.get(who['state'], who['state'])}"
                for who in said["probe"]["waiting"]))
    for failure in outcome.process_errors:
        lines.append(f"- **Process control:** {failure['phase']} / {failure['operation']}: "
                     f"{failure['error']} (errno={failure['errno']})")
    hints = structured.get("hints") or []
    if hints:
        lines.append("")
        lines.append("### Hints")
        for hint in hints[:5]:
            lines.append(f"- {hint}")
    found = structured.get("found") or []
    if found:
        lines.append("")
        lines.append("### Key findings")
        for item in found[:12]:
            lines.append(f"- {item}")
        if len(found) > 12:
            lines.append(f"- … {len(found) - 12} more FOUND lines in JSON")
    fixes = list(fix_candidates or [])
    if fixes:
        lines.append("")
        lines.append("### Fix candidates")
        for cand in fixes[:8]:
            loc = cand.get("location") or {}
            loc_bit = ""
            if loc.get("loc"):
                loc_bit = f" (`{loc['loc']}`"
                if loc.get("line"):
                    loc_bit += f":{loc['line']}"
                loc_bit += ")"
            lines.append(
                f"- **{cand['id']}** ({cand['kind']}, {cand['confidence']}){loc_bit}: "
                f"{cand['suggestion']}"
            )
    return "\n".join(lines)


def parse_proposition(text: str) -> tuple[str, dict[str, Any]]:
    """``NAME=COL OP VALUE`` (VALUE is JSON) → (NAME, {col, op, value}); the op is PythDRagoras' to judge."""
    name, _, condition = text.partition("=")
    parts = condition.split(None, 2)
    try:
        if not name.strip() or len(parts) != 3:
            raise ValueError
        return name.strip(), {"col": parts[0], "op": parts[1], "value": json.loads(parts[2])}
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{text!r}: expected NAME=COL OP VALUE with a JSON VALUE, e.g. not_hung=hung == false") from None


def sentinel_plan(require: Sequence[tuple[str, dict[str, Any]]] = (),
                  expect: Sequence[tuple[str, dict[str, Any]]] = ()) -> dict[str, Any]:
    """🎭 The declared propositions as a NagoyAction role-test plan for the one test ``run``.

    ``require`` gates, ``expect`` is reported only. This is a declaration: nothing is evaluated.
    """
    declared = [(name, condition, True) for name, condition in require]
    declared += [(name, condition, False) for name, condition in expect]
    return {
        "schema": "nagoyaction-role-tests/1",
        "roles": [{"id": "wrapped_command", "functions": ["erroroadrunner.py:run_command"]}],
        "propositions": [{"id": name, "roles": ["wrapped_command"], "required": required, "weight": 1}
                         for name, _, required in declared],
        "tests": [{"id": "run", "checks": [{"proposition": name, "condition": condition}
                                           for name, condition, _ in declared], "needs": [], "factors": {}}],
        "priority_weights": {},
    }


def sentinel_facts(state: WatchState, outcome: RunOutcome, *, go: bool, coyote: Any = None,
                   chase: dict[str, Any] | None = None) -> dict[str, Any]:
    """📇 One run as a test observation: ``status`` plus flat ``facts`` for declared propositions.

    The facts are scalars and lists of scalars, the shape PythDRagoras ``compare_condition``
    reads; ``status`` and ``facts`` are two of the three fields of a NagoyAction role-evidence
    observation (the caller adds its test ``id``). ``None`` means unknown, never "no": ``hung``
    is True only when the 🎤 last words at a timeout said 🧊, False when the run ended by itself
    or was 🌀/💽 at the kill, and unknown after a timeout without an answer (``--nudge 0`` with
    no traps, or no /proc). This states what was observed; it evaluates nothing.
    """
    nudges, ended = state.nudges, time.monotonic()
    said = nudges[-1] if nudges and nudges[-1]["why"] == "🎤" else {}
    waiting = (said.get("probe") or {}).get("waiting") if said else None
    return {
        "schema": "sentinel-facts/v1",
        "status": "timed_out" if outcome.timed_out else "failed" if go else "passed",
        "facts": {
            "go": go, "exit_code": normalized_child_exit(outcome), "timed_out": outcome.timed_out,
            "signal": outcome.signal_name,
            "elapsed_seconds": round(ended - state.started_at, 3),
            "longest_silence_seconds": (None if coyote is None else
                                        round(max(coyote.rhythm, ended - state.last_output_at), 3)),
            "nudges": None if coyote is None else len(nudges),
            "error_signs": None if coyote is None else sorted({n["scent"] for n in nudges if n.get("scent")}),
            "verdict": said.get("verdict"),
            "hung": (said["verdict"] == "🧊" if "verdict" in said else None) if outcome.timed_out else False,
            "waiting_on": waiting and sorted({who["wchan"] for who in waiting if who["wchan"]}),
            "waiting_commands": waiting and sorted({who["comm"] for who in waiting}),
            "again_failure_ratio": ((chase or {}).get("again") or {}).get("ratio"),
        },
    }


def write_report_json(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    path.write_text(_redact_text(payload), encoding="utf-8")


def append_step_summary(markdown: str) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    try:
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write(markdown)
            if not markdown.endswith("\n"):
                handle.write("\n")
            handle.write("\n")
    except OSError:
        pass


_SCENT_RE = re.compile(
    r"Traceback \(most recent call last\)|\b\w*(?:Error|Exception)\b(?=:)|\bFAILED\b|\bFATAL\b"
    r"|\bpanic:|npm ERR!|::error|^error\b", re.M)
_PROC_STATE_ICONS = {"R": "🏃", "S": "💤", "D": "💽", "Z": "🧟", "T": "⏸️"}
# 🧰 trap kinds: (icon, meaning). Loads add workers; limits go on the child; the rest steer the chase.
_TRAPS = {
    "cpu": ("🏋️", "CPU-burning workers"), "mem": ("🐘", "workers holding 64 MiB each"),
    "io": ("💾", "workers writing and fsyncing 1 MiB"), "nofile": ("📂", "open-file limit on the child"),
    "as": ("📦", "address-space limit on the child, MiB"), "rock": ("🪨", "random pauses up to SECONDS"),
    "seed": ("🎲", "seed for rocks and reruns"), "again": ("🔁", "reruns after a failure"),
    "cliff": ("🏜", "steps to find the nofile/as limit where it breaks"),
}
_WORKER_SCRIPTS = {
    "cpu": "import os\np = os.getppid()\nwhile os.getppid() == p:\n    pass\n",
    "mem": ("import os, time\nb = bytearray(64 << 20)\nfor i in range(0, len(b), 4096):\n    b[i] = 1\n"
            "p = os.getppid()\nwhile os.getppid() == p:\n    time.sleep(0.05)\n"),
    "io": ("import os, tempfile\np = os.getppid()\nblock = os.urandom(1 << 20)\n"
           "with tempfile.TemporaryFile() as f:\n    while os.getppid() == p:\n"
           "        f.seek(0); f.write(block); f.flush(); os.fsync(f.fileno())\n"),
}


def parse_coyote(value: str) -> dict[str, float]:
    """🧰 Parse ``--coyote`` traps, e.g. ``cpu:2,mem:1,io:1,rock:0.2,seed:7,again:5,cliff:6,nofile:256``.

    A bare number means ``cpu:N``; ``0`` or an empty value means off. Each kind appears once.
    """
    traps: dict[str, float] = {}
    for part in filter(None, (bit.strip() for bit in value.split(","))):
        kind, _, amount = part.rpartition(":") if ":" in part else ("cpu", "", part)
        try:
            number = float(amount)
        except ValueError:
            number = float("nan")
        if kind not in _TRAPS or kind in traps or not number >= 0 or number == float("inf"):
            raise argparse.ArgumentTypeError(
                f"{part!r}: expected KIND:N with KIND in {', '.join(_TRAPS)} and finite N >= 0")
        if number:
            traps[kind] = number if kind == "rock" else int(number)
    return traps


def _trap_limits(traps: dict[str, float]) -> dict[str, int] | None:
    limits = {"NOFILE": int(traps["nofile"])} if traps.get("nofile") else {}
    if traps.get("as"):
        limits["AS"] = int(traps["as"]) << 20
    return limits or None


class Coyote:
    """🐺 Chases the wrapped command and nudges it for status at error-related moments.

    - 🔥 an error sign in the output: nudge at once and close in (the pace halves, down to 1/4).
    - 🤫 silence out of the command's own rhythm: twice its longest gap between outputs so far
      (never more than one pace; one pace while it has not spoken). Every such silence becomes the
      new longest gap, so the wait doubles each time, then it nudges each pace until output resumes.
    - ⏳ ``--timeout`` is within one pace: one last nudge before the kill.
    Healthy output lets the runner pull ahead (the pace relaxes back toward ``pace``).
    Each nudge reads the process group's state (CPU, process count, run states) and is kept in
    ``state.nudges`` for the escalation report.

    The runner answers every nudge: 🌀 spinning (a process is running, or the group used half a core or more since
    the last look), 🧊 frozen (it is waiting, not working) or 💽 stuck on disk, plus 👉 the leaf processes it
    waits on and the kernel function each sleeps in. 🎤 ``last_words`` takes that answer once more
    at the very moment of the timeout kill, so a timeout says whether more time could have helped.

    ``traps`` (``--coyote``, see ``parse_coyote``) adds pressure, off by default:
    🧰 each 🔥/🤫 nudge adds one worker of every load kind (cpu, mem, io) up to its count, scaled by
    ``scale``; ``eager`` starts them all at once. 🪨 rocks pause the child's process group
    (SIGSTOP, then SIGCONT) for random spans from a seeded RNG, so ``seed`` replays the same falls.
    Workers live outside the child's group, stop with the command, and exit by themselves if this
    process goes away. Without rocks the child is never signalled.
    """

    def __init__(self, pace: float, *, traps: dict[str, float] | None = None, scale: float = 1.0,
                 eager: bool = False, stream: Any = None) -> None:
        import random

        self.base = self.pace = pace
        self.traps = dict(traps or {})
        self.seed = int(self.traps.get("seed") or random.SystemRandom().randrange(2 ** 31))
        self.rng = random.Random(self.seed)
        self.caps = {kind: int(round(self.traps.get(kind, 0) * scale)) for kind in _WORKER_SCRIPTS}
        self.eager = eager
        self.stream = stream
        self.workers: dict[str, list[subprocess.Popen]] = {kind: [] for kind in _WORKER_SCRIPTS}
        self.rocks: list[dict[str, float]] = []
        self._scent: str | None = None
        self._lock = threading.Lock()
        self._heard_at = time.monotonic()
        self.rhythm = 0.0  # 🥁 the longest gap between outputs so far (0 until the command speaks)
        self._looked: tuple[float, float] | None = None  # (when, CPU seconds) of the last answer
        self._nudging = threading.Lock()

    @property
    def load(self) -> int:
        return sum(len(group) for group in self.workers.values())

    def press(self) -> int:
        """Add one worker of every load kind still below its cap; returns the worker total."""
        for kind, group in self.workers.items():
            if len(group) < self.caps[kind]:
                try:
                    group.append(subprocess.Popen([sys.executable, "-c", _WORKER_SCRIPTS[kind]],
                                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                  stderr=subprocess.DEVNULL))
                except OSError:
                    self.caps[kind] = len(group)
        return self.load

    def release(self) -> None:
        """Stop every worker this coyote started."""
        for worker in (w for group in self.workers.values() for w in group):
            if worker.poll() is None:
                worker.kill()
            try:
                worker.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def summary(self) -> dict[str, Any]:
        """📋 What this coyote set: traps, seed, peak workers per kind and the rocks it dropped."""
        return {"traps": self.traps, "seed": self.seed,
                "peak": {kind: len(group) for kind, group in self.workers.items() if group},
                "rocks": self.rocks[-32:], "rock_count": len(self.rocks)}

    def hear(self, chunk: bytes, label: str) -> None:
        match = _SCENT_RE.search(chunk.decode("utf-8", "replace"))
        with self._lock:
            now = time.monotonic()
            self.rhythm, self._heard_at = max(self.rhythm, now - self._heard_at), now
            if match:
                self._scent = match.group(0)[:40]
            else:
                self.pace = min(self.base, self.pace * 2)

    def chase(self, state: WatchState, pgid: int | None, stop: threading.Event,
              timeout: float | None = None) -> None:
        try:
            self._chase(state, pgid, stop, timeout)
        finally:
            self.release()

    def last_words(self, state: WatchState, pgid: int | None) -> None:
        """🎤 The runner's answer at the moment of the timeout kill (called by the sentinel)."""
        now = time.monotonic()
        self._nudge(state, pgid, "🎤", None, now - state.started_at, now - state.last_output_at, self.pace)

    def _nudge(self, state: WatchState, pgid: int | None, why: str, scent: str | None,
               elapsed: float, silence: float, pace: float) -> None:
        with self._nudging:
            if state.nudges and state.nudges[-1]["why"] == "🎤":
                return  # the last words stay last: no nudge while the kill is under way
            probe = probe_process_group(pgid)
            nudge = {"n": len(state.nudges) + 1, "why": why, "scent": scent,
                     "elapsed_seconds": round(elapsed, 3), "silence_seconds": round(silence, 3),
                     "pace_seconds": round(pace, 3), "probe": probe}
            delta = None
            if probe:
                for who in probe["waiting"]:
                    who["argv"] = _cap_output_line(who["argv"])
                when, cpu = self._looked or (state.started_at, 0.0)
                self._looked = (state.started_at + elapsed, probe["cpu_seconds"])
                delta = probe["cpu_seconds"] - cpu if when != state.started_at else None
                nudge["cpu_share"] = round((probe["cpu_seconds"] - cpu) / max(1e-3, self._looked[0] - when), 2)
                nudge["verdict"] = ("💽" if "D" in probe["states"] else
                                    "🌀" if "R" in probe["states"] or nudge["cpu_share"] >= 0.5 else "🧊")
            if any(self.caps.values()):
                nudge["load"] = self.press() if why in ("🔥", "🤫") else self.load
                nudge["workers"] = {kind: len(group) for kind, group in self.workers.items() if group}
            if self.rocks:
                nudge["rocks"] = len(self.rocks)
            state.nudges.append(nudge)
            del state.nudges[:-64]
            print(nudge_line(nudge, cpu_delta=delta), file=self.stream or sys.stderr, flush=True)

    def _drop_rock(self, state: WatchState, pgid: int | None, stop: threading.Event) -> None:
        import signal

        span = self.rng.uniform(self.traps["rock"] / 10, self.traps["rock"])
        try:
            os.killpg(pgid, signal.SIGSTOP)
        except (OSError, TypeError, AttributeError):
            return
        try:
            stop.wait(span)
        finally:
            try:
                os.killpg(pgid, signal.SIGCONT)
            except OSError:
                pass
        self.rocks.append({"at_seconds": round(time.monotonic() - state.started_at, 3),
                           "seconds": round(span, 4)})

    def _chase(self, state: WatchState, pgid: int | None, stop: threading.Event,
               timeout: float | None) -> None:
        last_nudge = state.started_at
        deadline_warned = False
        rock = self.traps.get("rock")
        next_rock = state.started_at + self.rng.uniform(rock, 4 * rock) if rock else None
        while self.eager and self.load < sum(self.caps.values()):
            if self.press() == 0:
                break
        tick = max(0.005, min(1.0, self.base / 8, rock / 4 if rock else 1.0))
        while not stop.wait(tick):
            now = time.monotonic()
            if next_rock is not None and now >= next_rock:
                self._drop_rock(state, pgid, stop)
                next_rock = time.monotonic() + self.rng.uniform(rock, 4 * rock)
                continue
            elapsed, silence = now - state.started_at, now - state.last_output_at
            with self._lock:
                scent, pace, why = self._scent, self.pace, None
                if scent and now - last_nudge >= self.base / 4:
                    why, self._scent = "🔥", None
                    self.pace = max(self.base / 4, pace / 2)
                elif timeout and not deadline_warned and timeout - elapsed <= pace:
                    why, deadline_warned = "⏳", True
                else:
                    quiet = min(pace, 2 * self.rhythm) if self.rhythm else pace
                    if silence >= quiet and (quiet < pace or now - last_nudge >= pace):
                        why, pace = "🤫", quiet
                        self.rhythm = max(self.rhythm, silence)
            if why is None:
                continue
            last_nudge = now
            self._nudge(state, pgid, why, scent if why == "🔥" else None, elapsed, silence, pace)


def nudge_line(nudge: dict[str, Any], *, cpu_delta: float | None = None) -> str:
    """One emoji line for a nudge (see Coyote)."""
    bits = [f"🐺 #{nudge['n']} {nudge['why']}"]
    if nudge.get("scent"):
        bits.append(_cap_output_line(_redact_text(nudge["scent"])))
    bits += [f"⏱️ {nudge['elapsed_seconds']:.1f}s", f"🤫 {nudge['silence_seconds']:.1f}s",
             f"🎯 {nudge['pace_seconds']:g}s"]
    probe = nudge.get("probe") or {}
    if probe:
        delta = "" if cpu_delta is None else f" (+{cpu_delta:.1f})"
        icons = "".join(_PROC_STATE_ICONS.get(k, k) * v for k, v in sorted(probe["states"].items()))
        bits += [f"🧠 {probe['cpu_seconds']:.1f}s{delta}", f"👥 {probe['processes']} {icons}"]
        bits += [nudge["verdict"]] if nudge.get("verdict") else []
        bits += [f"👉 {who['comm']} {who['wchan']}".rstrip() for who in probe.get("waiting", [])[:2]]
    bits += [f"{_TRAPS[kind][0]}{count}" for kind, count in (nudge.get("workers") or {}).items()]
    if nudge.get("rocks"):
        bits.append(f"🪨{nudge['rocks']}")
    return " ".join(bits)


def _quiet_run(cmd: Sequence[str], *, timeout: float | None, ring_bytes: int, coyote: Coyote | None,
               limits: dict[str, int] | None) -> tuple[bool, int, float]:
    started = time.monotonic()
    state, outcome = run_wrapped_command(cmd, cwd=os.getcwd(), timeout=timeout, env=None,
                                         ring_bytes=ring_bytes, coyote=coyote, forward=False,
                                         limits=limits)
    failed = not is_stop_signal(outcome, junit_failure=False, stderr_text=state.stderr_tail.text(),
                                go_on_stderr_traceback=False)
    return failed, normalized_child_exit(outcome), round(time.monotonic() - started, 3)


def coyote_chase(cmd: Sequence[str], traps: dict[str, float], *, seed: int, timeout: float | None = None,
                 ring_bytes: int = 4096, stream: Any = None) -> dict[str, Any]:
    """🔁 / 🏜 Rerun a failing command quietly and report how often and where it breaks.

    🔁 ``again:K`` reruns K times with the load scaled up from 1/K to the full traps and the rock
    seed moved on by one each time; the result is the failure ratio. 🏜 ``cliff:K`` bisects the
    ``nofile`` (or ``as``, MiB) limit over at most K runs, starting from the trap value (or the
    current soft open-file limit), and reports the largest failing and smallest passing values.
    """
    out = stream or sys.stderr
    record: dict[str, Any] = {}
    runs = int(traps.get("again") or 0)
    if runs:
        attempts = []
        for n in range(1, runs + 1):
            scale = n / runs
            sub = dict(traps, seed=seed + n)
            failed, code, elapsed = _quiet_run(
                cmd, timeout=timeout, ring_bytes=ring_bytes, limits=_trap_limits(traps),
                coyote=Coyote(float("inf"), traps=sub, scale=scale, eager=True, stream=out))
            attempts.append({"n": n, "scale": round(scale, 3), "seed": seed + n, "exit_code": code,
                             "failed": failed, "elapsed_seconds": elapsed})
            print(f"🔁 {n}/{runs} 🏋️×{scale:.2f} 🎲 {seed + n} {'💥' if failed else '✅'} {code}",
                  file=out, flush=True)
        failures = sum(a["failed"] for a in attempts)
        record["again"] = {"runs": runs, "failures": failures, "ratio": round(failures / runs, 3),
                           "attempts": attempts}
    steps_left = int(traps.get("cliff") or 0)
    if steps_left:
        kind = "as" if traps.get("as") and not traps.get("nofile") else "nofile"
        value = int(traps.get(kind) or 0)
        if not value:
            import resource

            value = min(resource.getrlimit(resource.RLIMIT_NOFILE)[0], 1 << 16)
        fail_at, pass_at, steps = None, None, []
        while steps_left and value >= 1 and value not in {s["value"] for s in steps}:
            steps_left -= 1
            limits = {"NOFILE": value} if kind == "nofile" else {"AS": value << 20}
            failed, code, elapsed = _quiet_run(cmd, timeout=timeout, ring_bytes=ring_bytes,
                                               coyote=None, limits=limits)
            steps.append({"value": value, "failed": failed, "exit_code": code, "elapsed_seconds": elapsed})
            print(f"🏜 {_TRAPS[kind][0]} {value} {'💥' if failed else '✅'} {code}", file=out, flush=True)
            if failed:
                fail_at = value if fail_at is None else max(fail_at, value)
            else:
                pass_at = value if pass_at is None else min(pass_at, value)
            if fail_at is not None and pass_at is not None:
                if pass_at - fail_at <= 1:
                    break
                value = (fail_at + pass_at) // 2
            else:
                value = value * 2 if failed else value // 2
        record["cliff"] = {"limit": kind, "unit": "MiB" if kind == "as" else "files",
                           "fails_at": fail_at, "passes_at": pass_at, "steps": steps}
    return record


def coyote_summary_line(record: dict[str, Any]) -> str:
    """📋 One Markdown line for the human summary."""
    bits = [",".join(f"{_TRAPS[k][0]}{k}:{v:g}" for k, v in record.get("traps", {}).items()),
            f"🎲 {record.get('seed')}"]
    if record.get("peak"):
        bits.append("peak " + " ".join(f"{_TRAPS[k][0]}{v}" for k, v in record["peak"].items()))
    if record.get("rock_count"):
        bits.append(f"🪨 {record['rock_count']} rocks")
    if record.get("again"):
        again = record["again"]
        bits.append(f"🔁 {again['failures']}/{again['runs']} failed ({again['ratio']:g})")
    if record.get("cliff"):
        cliff = record["cliff"]
        bits.append(f"🏜 {cliff['limit']} 💥 ≤ {cliff['fails_at']} · ✅ {cliff['passes_at']} {cliff['unit']}")
    return "- **🐺 Traps:** " + " · ".join(bits)


@functools.lru_cache(maxsize=2)
def build_parser(kind: str = "run") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=f"erroroadrunner {kind}",
        description=("Investigate saved JUnit, Actions logs, checkpoint, pipeline, role-test or parent-audit evidence without running a command." if kind == "squad"
                     else "Wrap a command with light monitoring; investigate failures."),
    )
    if kind == "run":
        parser.add_argument(
            "--ring-bytes",
            type=int,
            default=DEFAULT_RING_BYTES,
            help=f"Bytes retained per stdout/stderr stream (default {DEFAULT_RING_BYTES}).",
        )
    if kind == "run":
        parser.add_argument(
            "--timeout",
            type=float,
            default=None,
            metavar="SECONDS",
            help="Kill the wrapped command after this many seconds.",
        )
        parser.add_argument(
            "--nudge",
            type=float,
            default=60.0,
            metavar="SECONDS",
            help=("🐺 Nudge pace: ask the command's process group for its status (stderr) on an "
                  "error sign, on a silence out of its own rhythm (at most this many seconds), and "
                  "before --timeout (0 = off, default 60)."),
        )
        parser.add_argument(
            "--facts-json",
            metavar="PATH",
            help=("📇 Always write (stop and go) this run as one observation: status plus flat facts "
                  "(timed_out, hung, verdict, waiting_on, longest_silence_seconds, ...) for declared "
                  "propositions. `-` writes it to stdout and sends the command's stdout to stderr, "
                  "so it can be piped without a file."),
        )
        for flag, text in (("--require", "must hold (gates)"), ("--expect", "is reported only")):
            parser.add_argument(
                flag, action="append", default=[], type=parse_proposition, metavar="NAME=COL OP VALUE",
                help=(f"🎭 Declare a proposition over the facts that {text}, e.g. 'not_hung=hung == false' "
                      "(repeatable). --facts-json then carries the plan for `nagoyaction role-report`."),
            )
        parser.add_argument(
            "--coyote",
            type=parse_coyote,
            default={},
            metavar="TRAPS",
            help=("🐺🧰 Traps to shake out load- and timing-sensitive errors (default off): "
                  + ", ".join(f"{icon} {kind}:N {text}" for kind, (icon, text) in _TRAPS.items())
                  + ". A bare N = cpu:N."),
        )
    parser.add_argument(
        "--junit",
        action="append",
        default=[],
        metavar="PATH",
        help=("Saved JUnit XML file (repeatable); run also checks failures after command exit."
              if kind == "run" else "Saved JUnit XML file (repeatable)."),
    )
    parser.add_argument(
        "--actions-log",
        metavar="PATH",
        help=("Saved GitHub Actions job log for investigation."
              if kind == "run" else
              "Saved GitHub Actions job log for investigation (squad accepts log-only input)."),
    )
    if kind == "squad":
        parser.add_argument(
            "--parent-audit", metavar="PATH",
            help="Observe saved parent-audit/1 Issue, PR and CI records; no live status is inferred.",
        )
        parser.add_argument(
            "--repository", metavar="NAME",
            help="Repository name in the saved parent audit; required with --parent-audit.",
        )
        parser.add_argument(
            "--follow-main-audit", metavar="PATH",
            help="Inspect saved follow-main/1 checkpoint evidence without rerunning or publishing.",
        )
        parser.add_argument(
            "--pipeline-receipt", metavar="PATH",
            help="Inspect NagoyAction collect JSONL boundaries without executing the pipeline.",
        )
        parser.add_argument(
            "--pipeline-plan", metavar="PATH",
            help="Match receipts against NagoyAction show --json for the same declared plan.",
        )
        parser.add_argument(
            "--role-test-report", metavar="PATH",
            help="Receive NagoyAction's evaluated role-test report without recalculating its verdicts.",
        )
        parser.add_argument(
            "--role-test-scope", metavar="SCOPE",
            help="Independently expected attempt identity; required with --role-test-report.",
        )
        parser.add_argument(
            "--role-test-plan-sha256", metavar="SHA256",
            help="Independently expected definition SHA-256; required with --role-test-report.",
        )
    parser.add_argument(
        "--project-root",
        metavar="DIR",
        default=None,
        help="Project root for lock-file detection and code squad (default: cwd).",
    )
    parser.add_argument(
        "--report-json",
        metavar="PATH",
        help="Write machine-readable escalation report to this path.",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="Append human summary to GITHUB_STEP_SUMMARY when set.",
    )
    if kind == "run":
        parser.add_argument(
            "--hook",
            action="append",
            default=[],
            metavar="SHELL",
            help="Shell command to run on escalation (repeatable).",
        )
    if kind == "run":
        parser.add_argument(
            "--hook-timeout",
            type=float,
            default=DEFAULT_HOOK_TIMEOUT,
            help=f"Seconds per diagnostic hook (default {DEFAULT_HOOK_TIMEOUT}).",
        )
    if kind == "run":
        parser.add_argument(
            "--print-triage",
            action="store_true",
            help="Print triage output to stdout on escalation (uses --format, default full).",
        )
    parser.add_argument(
        "--format",
        choices=OUTPUT_FORMATS,
        default=FORMAT_FULL,
        help=("Stdout report style (default full). Full prints only with --print-triage; "
              "short, porcelain, and table always print on investigation."
              if kind == "run" else
              "Stdout report style (default full = classic FOUND lines)."),
    )
    parser.add_argument(
        "--tb",
        choices=TB_STYLES,
        default=TB_SHORT,
        help="Traceback/detail density for stdout formats (short, line, no).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Include NOT FOUND lines in short format (pytest -v analogue).",
    )
    parser.add_argument(
        "--max-fixes",
        type=int,
        default=DEFAULT_MAX_FIXES,
        metavar="N",
        help=f"Cap fix_candidates in JSON and stdout (default {DEFAULT_MAX_FIXES}).",
    )
    parser.add_argument(
        "--max-records",
        type=int,
        default=DEFAULT_MAX_RECORDS,
        metavar="N",
        help=f"Cap JUnit failure records in JSON; remainder in records_omitted (default {DEFAULT_MAX_RECORDS}).",
    )
    parser.add_argument(
        "--group-by",
        default="error_type",
        metavar="KEY[,KEY]",
        help=(
            "Group normalized errors for groups JSON and short/table stdout "
            f"({', '.join(GROUP_BY_KEYS)}; default error_type)."
        ),
    )
    parser.add_argument(
        "--sort",
        choices=GROUP_SORT_OPTIONS,
        default=SORT_COUNT,
        help="Sort group buckets by count, first_seen, or name (default count).",
    )
    if kind == "run":
        parser.add_argument(
            "--exit-mode",
            choices=(EXIT_MODE_CHILD, EXIT_MODE_SIGNAL),
            default=EXIT_MODE_CHILD,
            help=(
                "child: return wrapped exit code (default, CI-safe). "
                "signal: 0=stop (no investigation), 1=go (investigation ran)."
            ),
        )
    if kind == "run":
        parser.add_argument(
            "--go-on-stderr-traceback",
            action="store_true",
            help=(
                "Treat exit 0 with a Python traceback on stderr as go (default: stop). "
                "Owner default remains exit 0 = stop unless this flag is set."
            ),
        )
    parser.add_argument(
        "--squads",
        default=",".join(DEFAULT_SQUADS),
        metavar="LIST",
        help="Error squads: web,code,history, all, or none (default code,history).",
    )
    parser.add_argument(
        "--squad-timeout",
        type=float,
        default=DEFAULT_SQUAD_TIMEOUT,
        metavar="SEC",
        help=f"Per-squad timeout in seconds (default {DEFAULT_SQUAD_TIMEOUT:g}).",
    )
    parser.add_argument(
        "--squad-budget",
        type=float,
        default=DEFAULT_SQUAD_BUDGET,
        metavar="SEC",
        help=f"Total squad wall-clock budget (default {DEFAULT_SQUAD_BUDGET:g}).",
    )
    parser.add_argument(
        "--squad-workers",
        type=int,
        default=DEFAULT_SQUAD_WORKERS,
        metavar="N",
        help=f"Parallel squad workers (default {DEFAULT_SQUAD_WORKERS}).",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Disable network squads (web squad skipped).",
    )
    parser.add_argument(
        "--corpus",
        action="append",
        default=[],
        metavar="DIR",
        help=(
            "JUnit corpus directory for the history squad signature index (repeatable; "
            "XML files in that directory). When omitted, uses tests/fixtures/junit_corpus/cases "
            "under --project-root if present, else tests/fixtures/junit_corpus."
        ),
    )
    parser.add_argument(
        "--web-endpoint",
        action="append",
        default=[],
        metavar="URL",
        help="Allowlisted URL prefix for web squad (repeatable; default GitHub search API).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    help="show the version and exit")
    if kind == "run":
        parser.add_argument(
            "command",
            nargs=argparse.REMAINDER,
            help="Command after `--` (e.g. erroroadrunner run -- pytest -q).",
        )
    return parser


def _investigation_options(args: argparse.Namespace) -> dict[str, Any]:
    group_by = parse_group_by(args.group_by)
    squads_enabled = parse_squads_flag(args.squads)
    try:
        root = Path(args.project_root if args.project_root is not None else os.getcwd()).resolve()
        project_root = root if root.is_dir() else None
    except OSError:
        project_root = None
    return {
        "project_root": project_root,
        "project_root_explicit": args.project_root is not None,
        "junit_paths": args.junit,
        "corpus_dirs": resolve_default_corpus_dirs(args.corpus, project_root),
        "max_fixes": max(0, args.max_fixes),
        "max_records": max(0, args.max_records),
        "group_by": group_by,
        "sort": args.sort,
        "squads_enabled": squads_enabled,
        "squad_timeout": max(0.1, args.squad_timeout),
        "squad_budget": max(0.1, args.squad_budget),
        "squad_workers": max(1, args.squad_workers),
        "squad_offline": args.offline,
        "web_endpoints": args.web_endpoint,
    }


def _emit_report(doc: dict[str, Any], args: argparse.Namespace, outcome: RunOutcome, *, stdout: bool) -> None:
    if args.report_json:
        write_report_json(Path(args.report_json), doc)
    if args.summary:
        append_step_summary(doc.get("human_summary", ""))
    if stdout:
        text = render_stdout_format(doc, fmt=args.format, tb=args.tb,
                                    verbose=args.verbose > 0, outcome=outcome)
        if text:
            print(text, end="" if text.endswith("\n") else "\n")


def _diagnostic_error(exc: BaseException) -> None:
    # Reporting errors must never replace the result of an already-run child.
    try:
        detail = _cap_output_line(_redact_text(f"{type(exc).__name__}: {exc}"))
        print(f"erroroadrunner: investigation failed: {detail}", file=sys.stderr)
    except Exception:
        pass


def run_command(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code in (0, None) else EXIT_USAGE
    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("sentinel: missing command after `--`", file=sys.stderr)
        return EXIT_USAGE
    try:
        options = _investigation_options(args)
    except ValueError as exc:
        print(f"sentinel: {exc}", file=sys.stderr)
        return EXIT_USAGE

    traps = args.coyote
    coyote = (Coyote(args.nudge if args.nudge > 0 else float("inf"), traps=traps, eager=args.nudge <= 0)
              if args.nudge > 0 or traps else None)
    state, outcome = run_wrapped_command(
        cmd, cwd=os.getcwd(), timeout=args.timeout, env=None,
        ring_bytes=max(1024, args.ring_bytes), coyote=coyote, limits=_trap_limits(traps),
        forward="stderr" if args.facts_json == "-" else True,
    )
    child_exit = normalized_child_exit(outcome)

    def hand_over_facts(go: bool, chase: dict[str, Any] | None = None, *, last: bool = False) -> None:
        if not args.facts_json:
            return
        if not handed or chase:
            observation = sentinel_facts(state, outcome, go=go, coyote=coyote, chase=chase)
            if chase:  # the reruns add their ratio; the first run's times stay
                observation["facts"] = {**handed["facts"], "again_failure_ratio":
                                        observation["facts"]["again_failure_ratio"]}
            if args.require or args.expect:
                observation["plan"] = sentinel_plan(args.require, args.expect)
            handed.update(observation)
        if args.facts_json != "-":
            write_report_json(Path(args.facts_json), handed)
        elif last:  # stdout carries one document, after any rerun
            print(_redact_text(json.dumps(handed, ensure_ascii=False, sort_keys=True)), flush=True)

    handed: dict[str, Any] = {}

    # All diagnostics, including evidence detection, preserve the child result.
    try:
        junit_validation_errors: list[str] = []
        if args.junit:
            from errlib.triage import validate_junit_paths

            for raw in args.junit:
                try:
                    outcome.junit_failure = validate_junit_paths([raw]) or outcome.junit_failure
                except ValueError as exc:
                    junit_validation_errors.append(_cap_output_line(_redact_text(str(exc))))
        if not junit_validation_errors and is_stop_signal(
            outcome, junit_failure=outcome.junit_failure,
            stderr_text=state.stderr_tail.text(),
            go_on_stderr_traceback=args.go_on_stderr_traceback,
        ):
            if args.format == FORMAT_SHORT:
                text = render_stop_stdout(fmt=FORMAT_SHORT, exit_code=child_exit,
                                          elapsed_seconds=time.monotonic() - state.started_at)
                if text:
                    print(text, end="" if text.endswith("\n") else "\n")
            hand_over_facts(False, last=True)
            return resolve_sentinel_exit(child_exit=child_exit, investigated=False,
                                         exit_mode=args.exit_mode)
        hand_over_facts(True)  # before any rerun or investigation, so a later error cannot lose it
        chase = (coyote_chase(cmd, traps, seed=coyote.seed, timeout=args.timeout,
                              ring_bytes=max(1024, args.ring_bytes))
                 if coyote is not None and (traps.get("again") or traps.get("cliff")) else {})
        hand_over_facts(True, chase, last=True)
        doc = build_escalation_report(
            state, outcome, actions_log_path=args.actions_log,
            hooks=args.hook, hook_timeout=args.hook_timeout,
            junit_validation_errors=junit_validation_errors, **options,
        )
        if traps:
            doc["coyote"] = {**coyote.summary(), **chase}
            doc["human_summary"] += "\n" + _redact_text(coyote_summary_line(doc["coyote"]))
        _emit_report(doc, args, outcome, stdout=args.print_triage or args.format != FORMAT_FULL)
    except BaseException as exc:
        _diagnostic_error(exc)
    return resolve_sentinel_exit(child_exit=child_exit, investigated=True, exit_mode=args.exit_mode)


def _read_boundary_evidence(raw: str, args: argparse.Namespace) -> str:
    from errlib.triage import Report, safe_read_text

    source = Path(raw).expanduser()
    destinations = [args.report_json, os.environ.get("GITHUB_STEP_SUMMARY") if args.summary else None]
    for target in destinations:
        if target:
            destination = Path(target)
            if (destination.resolve() == source.resolve()
                    or (destination.exists() and source.exists() and destination.samefile(source))):
                raise ValueError("report destination must not overwrite the input evidence")
    read_report = Report()
    evidence = safe_read_text(source, read_report, exact_utf8=True)
    if (not evidence or not evidence.strip()
            or any(line.startswith(("input truncated (", "binary or nul bytes present"))
                   for line in read_report.found)):
        raise ValueError("boundary evidence is unreadable, empty, or truncated")
    return evidence


def _read_boundary_json(raw: str, args: argparse.Namespace) -> Any:
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON evidence key")
            result[key] = value
        return result
    return json.loads(_read_boundary_evidence(raw, args), object_pairs_hook=unique_object)


def run_squad(argv: Sequence[str] | None = None) -> int:
    """Investigate saved evidence through the same pipeline without running a child."""
    parser = build_parser("squad")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code in (0, None) else EXIT_USAGE
    try:
        args.junit = [str(Path(raw).expanduser()) for raw in args.junit]
        options = _investigation_options(args)
        from errlib.triage import Report, safe_read_text, validate_junit_paths

        if (args.parent_audit is None) != (args.repository is None):
            raise ValueError("--parent-audit and --repository are required together")
        parent_audit = (_squad_module().observe_parent_audit(
            _read_boundary_json(args.parent_audit, args), args.repository)
            if args.parent_audit is not None else None)
        if not any((args.junit, args.actions_log, args.follow_main_audit,
                    args.pipeline_receipt, args.role_test_report, args.parent_audit)):
            raise ValueError("at least one saved evidence input is required")
        role_args = (args.role_test_report, args.role_test_scope, args.role_test_plan_sha256)
        if any(value is not None for value in role_args) and not all(
                value is not None for value in role_args):
            raise ValueError("--role-test-report, --role-test-scope and --role-test-plan-sha256 are required together")
        role_test = (_squad_module().observe_role_test_report(
            _read_boundary_json(args.role_test_report, args),
            expected_scope=args.role_test_scope, expected_plan_sha256=args.role_test_plan_sha256)
            if args.role_test_report is not None else None)
        # Validate saved JUnit once before the checkpoint reads its checkout-scope receipt.
        junit_failure = validate_junit_paths(args.junit) if args.junit else False
        checkpoint = (_squad_module().observe_follow_main_audit(
            _read_boundary_json(args.follow_main_audit, args),
            _squad_module().follow_main_checkout_scope(args.junit))
            if args.follow_main_audit else None)
        if args.pipeline_plan and not args.pipeline_receipt:
            raise ValueError("--pipeline-plan requires --pipeline-receipt")
        plan = None
        if args.pipeline_plan:
            plan = _read_boundary_json(args.pipeline_plan, args)
            if not isinstance(plan, dict):
                raise ValueError("expected pipeline plan object")
        pipeline = (_squad_module().observe_pipeline_receipts(
            _read_boundary_evidence(args.pipeline_receipt, args), plan=plan)
            if args.pipeline_receipt else None)
        actions_text = None
        if args.actions_log:
            read_report = Report()
            actions_text = safe_read_text(Path(args.actions_log).expanduser(), read_report)
            if (not actions_text or not actions_text.strip()
                    or any(line.startswith("input truncated (") for line in read_report.found)):
                raise ValueError("Actions log is unreadable, empty, or truncated")
        state = WatchState(cwd=os.getcwd())
        outcome = RunOutcome(exit_code=None, junit_failure=junit_failure)
        doc = build_escalation_report(
            state, outcome, actions_log_path=args.actions_log, actions_log_text=actions_text, hooks=(),
            hook_timeout=DEFAULT_HOOK_TIMEOUT, evidence_only=True, **options,
        )
        if checkpoint is not None:
            doc["checkpoint_observation"] = checkpoint
            doc["evidence"]["follow_main_audit_path"] = _redact_text(args.follow_main_audit)
            doc["escalation_reasons"].append("follow_main_audit_evidence")
            finding = "follow-main checkpoint: " + checkpoint["diagnosis"]
            if checkpoint["conflict_phase"] is not None:
                finding += " (" + checkpoint["conflict_phase"] + ")"
            if checkpoint["checkout_scope"] is not None:
                finding += "; checkout scope gate=" + checkpoint["checkout_scope"]["gate"]
            doc["triage"]["found"].append(finding)
            doc["human_summary"] += "\n- " + finding + "\n"
            if not args.junit and not args.actions_log:
                doc["next_investigation_steps"] = []
            doc["next_investigation_steps"].append(
                "Verify run/attempt provenance, candidate commit/tree and archived check evidence before deciding whether to resume.")
        if pipeline is not None:
            doc["pipeline_observation"] = pipeline
            doc["evidence"]["pipeline_receipt_path"] = _redact_text(args.pipeline_receipt)
            if args.pipeline_plan:
                doc["evidence"]["pipeline_plan_path"] = _redact_text(args.pipeline_plan)
            doc["escalation_reasons"].append("pipeline_receipt_evidence")
            finding = "pipeline boundaries: " + str(len(pipeline["runs"])) + " observed run(s)"
            doc["triage"]["found"].append(finding)
            doc["human_summary"] += "\n- " + finding + "\n"
            if checkpoint is None and not args.junit and not args.actions_log:
                doc["next_investigation_steps"] = []
            doc["next_investigation_steps"].append(
                "Inspect each failed or unobserved boundary and its adjacent receipts; verify run provenance, declared plan and outputs before resuming.")
        if role_test is not None:
            doc["role_test_observation"] = role_test
            doc["evidence"]["role_test_report_path"] = _redact_text(args.role_test_report)
            doc["escalation_reasons"].append("role_test_report_evidence")
            received = role_test["report"]
            statuses = ", ".join(f"{name}={count}" for name, count in received["status_counts"].items())
            finding = ("role-test evidence: reported gate=" + received["gate"]
                       + "; observed execution rows: " + (statuses or "none"))
            doc["triage"]["found"].append(finding)
            doc["human_summary"] += "\n- " + finding + "\n"
            if checkpoint is None and pipeline is None and not args.junit and not args.actions_log:
                doc["next_investigation_steps"] = []
            doc["next_investigation_steps"].append(
                "Inspect received proposition verdicts, accepted test IDs, inventory and conformance; use original execution evidence for per-test failure details.")
        if parent_audit is not None:
            doc["parent_audit_observation"] = parent_audit
            doc["evidence"]["parent_audit_path"] = _redact_text(args.parent_audit)
            doc["escalation_reasons"].append("parent_audit_evidence")
            observed = parent_audit["report"]
            finding = ("saved parent audit: " + str(len(observed["records"])) + " observed records; "
                       + str(len(observed["unknown"])) + " unknown findings (not live CI)")
            doc["triage"]["found"].append(finding)
            doc["human_summary"] += "\n- " + finding + "\n"
            if checkpoint is None and pipeline is None and role_test is None and not args.junit and not args.actions_log:
                doc["next_investigation_steps"] = []
            doc["next_investigation_steps"].append(
                "Verify the current head, actual check-run evidence and required checks before deciding whether to retry.")
        _emit_report(doc, args, outcome, stdout=True)
        return 0
    except Exception as exc:
        _diagnostic_error(exc)
        return EXIT_USAGE


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("-h", "--help", "--version"):
        parser = argparse.ArgumentParser(
            prog="err-o-roadrunner",
            description="Run commands and coordinate failure triage and specialist investigations.",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog=("Commands:\n"
                    "  run      Monitor a command; investigate only on failure.\n"
                    "  triage   Diagnose supplied logs, errors, JUnit, or test-event evidence.\n"
                    "  diagnose Analyze evidence (same engine as triage).\n"
                    "  squad    Investigate saved JUnit/logs/checkpoint/pipeline/role-test/parent-audit evidence without rerunning tests.\n"
                    "  junit-history  Compare previous and current JUnit failure patterns (--identity: by test).\n"
                    "  digest   Summarize CI artifacts.\n"
                    "  guide    What to do about a failure: build the index, or search it directly.\n\n"
                    "Use erroroadrunner COMMAND --help for command options.\n"
                    "Direct triage arguments are also accepted."),
        )
        parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
        try:
            parser.parse_args(argv)
        except SystemExit as exc:
            return 0 if exc.code in (0, None) else EXIT_USAGE
    if argv and argv[0] == "run":
        return run_command(argv[1:])
    if argv and argv[0] == "squad":
        return run_squad(argv[1:])
    if argv and argv[0] == "guide":
        from errlib.guide import run_guide

        return run_guide(argv[1:])
    if argv and argv[0] == "junit-history":
        from errlib.junit_history import main as compare_reports

        try:
            compare_reports(argv[1:])
        except SystemExit as exc:
            return 0 if exc.code in (0, None) else EXIT_USAGE
        return 0
    if argv and argv[0] == "digest":
        from errlib.triage import run_digest

        return run_digest(argv[1:])
    from errlib.triage import run_triage

    return run_triage(argv[1:] if argv and argv[0] in ("triage", "diagnose") else argv)


if __name__ == "__main__":
    raise SystemExit(main())
