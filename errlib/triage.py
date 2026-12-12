"""Read-only failure triage CLI (stdlib only)."""

from __future__ import annotations

import argparse, collections, fnmatch, functools, json, os, re, shutil, stat, subprocess, sys, xml.etree.ElementTree as ET, zipfile
from dataclasses import dataclass, field; from pathlib import Path; from typing import Iterator, Sequence

from errlib.error_input import python_exception_candidate
from errlib.junit_redact import redact_text
from errlib.project_version import resolve_version

__version__ = resolve_version()

# Stable exit codes (documented in README).
EXIT_OK = 0
EXIT_DIGEST_FAILURES = 1
EXIT_USAGE = 2

DIGEST_DEFAULT_JSON = ("route-audit.json", "*receipt*.json", "browser.json")
DIGEST_DEFAULT_KEYS = ("schema", "stage", "failed_step", "last_capture", "error")
DIGEST_DEFAULT_MAX_BYTES = 50_000_000

MAX_READ_BYTES = 10 * 1024 * 1024
MAX_XML_TAGS = 100_000
MAX_FRAMES = 2_000
MAX_ENV_NAMES_LISTED = 40

# Terminal sequences stripped before removing remaining C0/C1 controls.
_CSI_BODY = r"[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]"
TERMINAL_SEQUENCE_PATTERNS = (
    re.compile(r"\x1b\][^\x07\x1b\n\u009c]*(?:\x07|\x1b\\|\u009c)?"),
    re.compile(r"\x1bP[^\x1b\n\u009c]*(?:\x1b\\|\u009c)?"),
    re.compile(r"\x1b\[" + _CSI_BODY),
    re.compile(r"\x9b" + _CSI_BODY),
    re.compile(r"\u009d[^\u009c\n]*\u009c?"),
    re.compile(r"\u0090[^\u009c\n]*\u009c?"),
    re.compile(r"\x1b_[^\n\u009c]*(?:\x1b\\|\u009c)?"),
    re.compile(r"\x1b\^[^\n\u009c]*(?:\x1b\\|\u009c)?"),
    re.compile(r"\x1bX[^\n\u009c]*(?:\x1b\\|\u009c)?"),
    re.compile(r"\x1bc"),
)
PYTHON_BUILTIN_EXCEPTIONS = frozenset(
    {
        "BaseException",
        "Exception",
        "GeneratorExit",
        "KeyboardInterrupt",
        "SystemExit",
        "StopIteration",
        "StopAsyncIteration",
    }
)

PYTHON_FRAME_RE = re.compile(
    r'^  File "(?P<file>[^"]+)", line (?P<line>\d+)(?:, in (?P<func>.*))?$'
)
PYTHON_EXCEPTION_SUMMARY_RE = re.compile(
    r"^(?P<exc>[A-Za-z_][\w.]*)(?::\s*(?P<msg>.*))?$"
)
PYTHON_CHAIN_MARKERS = (
    "During handling of the above exception, another exception occurred:",
    "The above exception was the direct cause of the following exception:",
)
SYNTAX_ERROR_LINE_RE = re.compile(
    r"^(?P<exc>SyntaxError)(?::\s*(?P<msg>.*))?$"
)
NODE_ERROR_HEADLINE_RE = re.compile(
    r"^(?P<head>(?:[A-Za-z_][\w]*(?:Error|Warning|Rejection)|Unhandled\s+rejection(?:\s+\([^)]+\))?))"
    r"\s*:\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
NODE_SCRIPT_LOC_LINE_RE = re.compile(
    r"^(?P<file>(?!node:)(?:/[^\s:]+|\[[^\]]+\]|[^\s:]+)):(?P<line>\d+)\s*$"
)
NODE_CORE_ERROR_RE = re.compile(
    r"^(?P<head>(?:TypeError|ReferenceError|SyntaxError|RangeError|EvalError|URIError|AggregateError))\s*:\s*(?P<rest>.*)$",
)
NODE_CAPITAL_ERROR_RE = re.compile(r"^Error:\s*(?P<rest>.*)$")
NODE_ERROR_BRACKET_CODE_RE = re.compile(
    r"^Error \[(?P<code>ERR_[A-Z0-9_]+)\]:\s*(?P<rest>.*)$"
)
NODE_CAUSE_RE = re.compile(r"^\[cause\]:\s*(?P<rest>.+)$", re.IGNORECASE)
NPM_ERR_RE = re.compile(r"^npm ERR!\s+(?P<rest>.+)$", re.IGNORECASE)
JEST_FAILURE_BULLET_RE = re.compile(r"^●\s+(?P<rest>.+)$")
COMPILER_LOWERCASE_ERROR_RE = re.compile(r"^error:\s+")
EXCEPTION_GROUP_SUMMARY_RE = re.compile(
    r"^(?P<exc>(?:Base)?ExceptionGroup)(?::\s*(?P<msg>.*))?$"
)
EXCEPTION_GROUP_TB_START_RE = re.compile(
    r"^\s*\+ Exception Group Traceback \(most recent call last\):"
)
EXCEPTION_GROUP_BORDER_RE = re.compile(r"^\s*\+[-+].*$")
NODE_ERR_ASSERTION_RE = re.compile(
    r"^AssertionError\s+\[ERR_ASSERTION\]:\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
DENO_WRAPPED_ERROR_RE = re.compile(
    r"^error:\s*(?:Uncaught\b.*?\s+)?(?P<head>[A-Za-z_][\w]*Error)\s*:\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
RUSTC_ERROR_CODE_RE = re.compile(r"^error\[E\d+\]:\s*(?P<rest>.+)$")
RUSTC_ARROW_RE = re.compile(r"^\s*-->\s+(?P<file>\S+):(?P<line>\d+):(?P<col>\d+)")
GCC_ERROR_RE = re.compile(
    r"^(?P<file>[^:\s]+):\d+:\d+:\s+error:\s*(?P<rest>.+)$"
)
DART_COMPILER_ERROR_RE = re.compile(
    r"^(?P<file>\S+\.dart):(?P<line>\d+):(?P<col>\d+):\s*Error:\s*(?P<rest>.+)$"
)
GO_PANIC_RE = re.compile(r"^panic:\s*(?P<rest>.+)$")
GO_COMPILER_ERROR_RE = re.compile(
    r"^(?P<file>\S+\.go):(?P<line>\d+):(?P<col>\d+):\s*(?P<rest>.+)$"
)
TYPESCRIPT_COMPILER_ERROR_RE = re.compile(
    r"^(?P<file>\S+?):(?P<line>\d+):(?P<col>\d+)\s+-\s+error\s+(?P<code>TS\d+):\s*(?P<rest>.+)$"
)
TYPESCRIPT_PLAIN_ERROR_RE = re.compile(
    r"^(?P<file>.+?)\((?P<line>\d+),(?P<col>\d+)\):\s*error\s+(?P<code>TS\d+):\s*(?P<rest>.+)$"
)
PYTHON_EXCEPTIONS_WITHOUT_MESSAGE = frozenset(
    {
        "KeyboardInterrupt",
        "MemoryError",
        "SystemExit",
        "GeneratorExit",
        "CancelledError",
        "TimeoutError",
    }
)
NODE_BRACKET_REJECTION_RE = re.compile(
    r"^\[UnhandledPromiseRejection:\s*(?P<rest>.*)\]\s*$",
    re.IGNORECASE,
)
NODE_ERR_CODE_RE = re.compile(
    r"\bcode:\s*['\"]?(ERR_[A-Z0-9_]+|MODULE_NOT_FOUND)['\"]?",
    re.IGNORECASE,
)
NODE_AT_FRAME_RE = re.compile(
    r"^\s*at (?:async )?(?:(?P<func>[^()]+?) \()?(?P<loc>.+):(?P<line>\d+):(?P<col>\d+)\)?(?: \{)?\s*$"
)
NODE_AT_LOOSE_RE = re.compile(
    r"^\s*at (?:async )?(?P<loc>.+):(?P<line>\d+)\s*$"
)
NODE_SYNTAX_PATH_RE = re.compile(
    r"\.(?:ts|tsx|js|mjs|cjs|jsx)(?:\b|:)",
    re.IGNORECASE,
)

LOCK_FILES = (
    "poetry.lock",
    "Pipfile.lock",
    "uv.lock",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "requirements.txt",
    "Cargo.lock",
    "go.sum",
)


@dataclass
class Report:
    found: list[str] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)

    def add_found(self, line: str) -> None:
        self.found.append(sanitize_report_text(line))

    def add_not_found(self, line: str) -> None:
        self.not_found.append(sanitize_report_text(line))

    def add_hint(self, line: str) -> None:
        self.hints.append(sanitize_report_text(line))

    def extend(self, other: Report) -> None:
        self.found.extend(other.found)
        self.not_found.extend(other.not_found)
        self.hints.extend(other.hints)

    def lines(self) -> list[str]:
        out: list[str] = []
        for item in self.found:
            out.append(f"FOUND: {item}")
        for item in self.not_found:
            out.append(f"NOT FOUND: {item}")
        for item in self.hints:
            out.append(f"HINT: {item}")
        return out


def sanitize_report_text(text: str) -> str:
    return strip_terminal_controls(text)


def strip_terminal_controls(text: str) -> str:
    out = text
    for pattern in TERMINAL_SEQUENCE_PATTERNS:
        out = pattern.sub("", out)
    cleaned: list[str] = []
    for ch in out:
        code = ord(ch)
        if ch in "\t\n":
            cleaned.append(ch)
        elif code < 32 or code == 0x7F or 0x80 <= code <= 0x9F:
            continue
        else:
            cleaned.append(ch)
    return "".join(cleaned)


def is_python_exception_type_name(name: str) -> bool:
    short = name.rsplit(".", 1)[-1]
    if short in PYTHON_BUILTIN_EXCEPTIONS or name in PYTHON_BUILTIN_EXCEPTIONS:
        return True
    if short in ("ExceptionGroup", "BaseExceptionGroup"):
        return True
    return bool(
        re.fullmatch(
            r"[A-Za-z_][\w.]*(?:Error|Exception|Warning|Interrupt|Exit|Group)",
            short,
        )
    )


def parse_exception_summary_line(line: str) -> tuple[str, str] | None:
    match = PYTHON_EXCEPTION_SUMMARY_RE.match(line.strip())
    if not match:
        return None
    exc = match.group("exc")
    if not is_python_exception_type_name(exc):
        return None
    return exc, (match.group("msg") or "").strip()


def strip_ansi(text: str) -> str:
    return strip_terminal_controls(text)


def safe_read_text(path: Path, report: Report, *, exact_utf8: bool = False) -> str | None:
    """Read a bounded user path safely; never follow symlinks.

    Exact UTF-8 keeps structured evidence unchanged for identity comparisons
    and rejects decoding errors. Log reads retain terminal-control stripping.
    """
    try:
        raw = path.expanduser()
        if ".." in path.parts:
            report.add_not_found(f"unsafe path (path traversal rejected): {path}")
            return None
        try:
            st = raw.lstat()
        except OSError as exc:
            report.add_not_found(f"file not readable: {path} ({type(exc).__name__})")
            return None
        if stat.S_ISLNK(st.st_mode):
            report.add_not_found(f"symlink not followed: {path}")
            return None
        if stat.S_ISDIR(st.st_mode):
            report.add_not_found(f"not a regular file (directory): {path}")
            return None
        if not stat.S_ISREG(st.st_mode):
            report.add_not_found(f"not a regular file: {path}")
            return None
        size = st.st_size
        if size > MAX_READ_BYTES:
            report.add_found(f"input truncated (size {size} > {MAX_READ_BYTES}): {path}")
        flags = os.O_RDONLY | os.O_NONBLOCK
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(raw, flags)
        try:
            fst = os.fstat(fd)
        except OSError:
            os.close(fd)
            raise
        if fst.st_dev != st.st_dev or fst.st_ino != st.st_ino:
            os.close(fd)
            report.add_not_found(f"file identity changed after open: {path}")
            return None
        if not stat.S_ISREG(fst.st_mode):
            os.close(fd)
            report.add_not_found(f"not a regular file after open: {path}")
            return None
        try:
            with os.fdopen(fd, "rb") as fh:
                data = fh.read(MAX_READ_BYTES)
        except Exception:
            os.close(fd)
            raise
    except OSError as exc:
        report.add_not_found(f"file not readable: {path} ({type(exc).__name__})")
        return None
    try:
        text = data.decode("utf-8", errors="strict" if exact_utf8 else "replace")
    except UnicodeDecodeError:
        report.add_not_found(f"invalid UTF-8 input: {path}")
        return None
    if b"\x00" in data:
        report.add_found(f"binary or nul bytes present in: {path}")
    return text if exact_utf8 else strip_terminal_controls(text)


def read_stream_arg(value: str | None, report: Report, label: str) -> str | None:
    if value is None:
        return None
    if value == "-":
        try:
            data = sys.stdin.buffer.read(MAX_READ_BYTES + 1)
        except OSError as exc:
            report.add_not_found(f"{label} stdin ({type(exc).__name__})")
            return None
        if len(data) > MAX_READ_BYTES:
            report.add_found(f"input truncated (size > {MAX_READ_BYTES}): {label} stdin")
            data = data[:MAX_READ_BYTES]
        text = data.decode("utf-8", errors="replace")
        if b"\x00" in data:
            report.add_found(f"binary or nul bytes present in: {label} stdin")
        return strip_terminal_controls(text)
    return safe_read_text(Path(value), report)


@dataclass(frozen=True)
class StackFrame:
    file: str
    line: int
    func: str = ""

    def format(self) -> str:
        if self.func:
            return f"{self.file}:{self.line} in {self.func}"
        return f"{self.file}:{self.line}"


@dataclass(frozen=True)
class _TraceBlock:
    lines: list[str]
    linked_to_previous: bool


def _normalize_python_trace_line(line: str) -> str:
    if EXCEPTION_GROUP_TB_START_RE.match(line):
        return "Traceback (most recent call last):"
    pipe = re.match(r"^(\s*)\| (.*)$", line)
    if pipe:
        line = f"{pipe.group(1)}{pipe.group(2)}"
    if re.match(r"^\s+File ", line):
        return "  " + line.lstrip()
    return line


def _prepare_python_trace_text(text: str) -> str:
    out: list[str] = []
    for raw in text.splitlines():
        if EXCEPTION_GROUP_BORDER_RE.match(raw):
            continue
        if re.match(r"^\s*\+-+\s*\d+\s*-+", raw):
            continue
        out.append(_normalize_python_trace_line(raw))
    return "\n".join(out)


def _split_python_trace_blocks(text: str) -> tuple[list[_TraceBlock], int]:
    text = _prepare_python_trace_text(text)
    lines = text.splitlines()
    blocks: list[_TraceBlock] = []
    current: list[str] = []
    next_linked = False
    linked = False
    for line in lines:
        if line.startswith("Traceback (most recent call last):"):
            if current:
                blocks.append(_TraceBlock(current, linked))
                current = []
            linked = next_linked
            next_linked = False
            current = [line]
        elif line in PYTHON_CHAIN_MARKERS:
            if current:
                blocks.append(_TraceBlock(current, linked))
                current = []
            next_linked = True
        elif current:
            current.append(line)
        elif SYNTAX_ERROR_LINE_RE.match(line.strip()):
            stripped_syntax = line.strip()
            if _is_node_syntax_error_line(stripped_syntax) or _text_has_node_stack_frames(
                text
            ):
                continue
            if blocks and not blocks[-1].lines[0].startswith("Traceback"):
                blocks[-1].lines.append(line)
            elif current:
                current.append(line)
            else:
                blocks.append(_TraceBlock([line], linked))
                linked = False
                next_linked = False
        elif line.startswith("  File "):
            if current:
                blocks.append(_TraceBlock(current, linked))
            linked = next_linked
            next_linked = False
            current = [line]
    if current:
        blocks.append(_TraceBlock(current, linked))
    unrelated = sum(1 for i, block in enumerate(blocks) if i > 0 and not block.linked_to_previous)
    return blocks, unrelated


def _report_key(label: str, phrase: str) -> str:
    return f"{phrase} ({label})" if label else phrase


def _parse_one_python_block(tb: list[str], report: Report, label: str) -> tuple[str, str]:
    frames: list[StackFrame] = []
    exc_type = ""
    exc_msg = ""
    frame_cap_reported = False
    tail_lines: list[str] = []
    start = 1 if tb and tb[0].startswith("Traceback") else 0
    for line in tb[start:]:
        m = PYTHON_FRAME_RE.match(line)
        if m:
            if len(frames) < MAX_FRAMES:
                frames.append(
                    StackFrame(
                        file=m.group("file"),
                        line=int(m.group("line")),
                        func=(m.group("func") or "").strip(),
                    )
                )
            elif not frame_cap_reported:
                report.add_found(_report_key(label, f"python traceback frame cap reached ({MAX_FRAMES})"))
                frame_cap_reported = True
            continue
        if re.match(r"^    \S", line):
            probe = line.strip()
            if not parse_exception_summary_line(probe) and not EXCEPTION_GROUP_SUMMARY_RE.match(
                probe
            ):
                continue
        stripped = line.strip()
        if not stripped or stripped.startswith("^"):
            continue
        tail_lines.append(stripped)

    for stripped in tail_lines:
        parsed = parse_exception_summary_line(stripped)
        if parsed:
            name, msg = parsed
            if name.endswith("Warning"):
                if not exc_type:
                    exc_type, exc_msg = name, msg
                else:
                    report.add_hint(
                        f"{_report_key(label, 'warning line after traceback')}: {stripped}"
                    )
                continue
            if not exc_type:
                exc_type, exc_msg = name, msg
            else:
                report.add_hint(f"{_report_key(label, 'additional exception line')}: {stripped}")
            continue
        eg = EXCEPTION_GROUP_SUMMARY_RE.match(stripped)
        if eg and not exc_type:
            exc_type = eg.group("exc")
            exc_msg = (eg.group("msg") or "").strip()
            continue
        if re.match(r"^[A-Za-z_][\w.]*:", stripped):
            report.add_hint(f"{_report_key(label, 'trailing colon line')}: {stripped}")
        elif re.match(r"^[A-Za-z_][\w.]*$", stripped):
            report.add_hint(f"{_report_key(label, 'uncertain traceback line')}: {stripped}")

    if exc_type in ("ExceptionGroup", "BaseExceptionGroup"):
        loc = frames[0].format() if frames else ""
        for stripped in tail_lines:
            sub = parse_exception_summary_line(stripped)
            if sub and sub[0] not in ("ExceptionGroup", "BaseExceptionGroup"):
                suffix = f" ({loc})" if loc else ""
                report.add_hint(
                    f"{_report_key(label, 'exception group sub-exception')}: "
                    f"{stripped[:360]}{suffix}"
                )

    if exc_type:
        report.add_found(f"{_report_key(label, 'python exception type')}: {exc_type}")
        if exc_msg:
            report.add_found(f"{_report_key(label, 'python exception message')}: {exc_msg}")
        elif exc_type.rsplit(".", 1)[-1] not in PYTHON_EXCEPTIONS_WITHOUT_MESSAGE:
            report.add_not_found(_report_key(label, "python exception message"))
    else:
        report.add_not_found(_report_key(label, "python exception type"))
        if frames:
            report.add_hint(
                f"{_report_key(label, 'python traceback without exception summary')}: "
                f"{frames[-1].format()}"
            )

    if frames:
        report.add_found(f"{_report_key(label, 'python traceback frame (first)')}: {frames[0].format()}")
        report.add_found(f"{_report_key(label, 'python traceback frame (last)')}: {frames[-1].format()}")
        report.add_found(f"{_report_key(label, 'python traceback frame count')}: {len(frames)}")
    else:
        report.add_not_found(_report_key(label, "python stack frames"))

    return exc_type, exc_msg


def parse_python_traceback(text: str, report: Report, label: str = "") -> None:
    blocks, unrelated_count = _split_python_trace_blocks(text)
    if not blocks:
        if any(m in text for m in PYTHON_CHAIN_MARKERS):
            report.add_hint(
                "python exception chain marker without traceback body: "
                + next(m for m in PYTHON_CHAIN_MARKERS if m in text)[:120]
            )
            return
        if EXCEPTION_GROUP_TB_START_RE.search(text) or "ExceptionGroup" in text:
            report.add_hint("python exception group traceback present but unparsed")
            return
        report.add_not_found("python traceback")
        return

    prefix = label
    block_labels: list[str] = []
    chained_n = 0
    unrelated_n = 0
    for i, block in enumerate(blocks):
        if i == 0:
            block_labels.append(prefix)
        elif block.linked_to_previous:
            chained_n += 1
            block_labels.append(
                f"{prefix}chained-{chained_n}" if prefix else f"chained-{chained_n}"
            )
        else:
            unrelated_n += 1
            block_labels.append(
                f"{prefix}unrelated-{unrelated_n}" if prefix else f"unrelated-{unrelated_n}"
            )

    if chained_n:
        report.add_found(f"python chained traceback blocks: {chained_n}")
    if unrelated_n:
        report.add_found(f"python unrelated traceback blocks: {unrelated_n}")

    last_type = ""
    last_msg = ""
    for block, block_label in zip(blocks, block_labels):
        exc_type, exc_msg = _parse_one_python_block(block.lines, report, block_label)
        if exc_type:
            last_type, last_msg = exc_type, exc_msg

    if last_type or last_msg:
        keywords = " ".join(part for part in (last_type, last_msg) if part)
        report.add_hint(f"web search keywords: {keywords[:500]}")


def parse_syntax_error(text: str, report: Report) -> None:
    for line in text.splitlines():
        m = SYNTAX_ERROR_LINE_RE.match(line.strip())
        if m:
            report.add_found(f"python exception type: {m.group('exc')}")
            msg = (m.group("msg") or "").strip()
            if msg:
                report.add_found(f"python exception message: {msg}")
            else:
                report.add_not_found("python exception message")
            report.add_hint(f"web search keywords: SyntaxError {msg[:400]}")
            return
    report.add_not_found("python syntax error")


def _node_syntax_user_location(text: str) -> StackFrame | None:
    lines = text.splitlines()
    for i, line in enumerate(lines):
        stripped = line.strip()
        m = NODE_SCRIPT_LOC_LINE_RE.match(stripped)
        if not m:
            continue
        file = m.group("file")
        line_no = int(m.group("line"))
        for j in range(i + 1, min(i + 10, len(lines))):
            probe = lines[j]
            stripped_probe = probe.strip()
            if not stripped_probe:
                continue
            if stripped_probe.startswith("at ") or _parse_node_at_line(probe):
                break
            m_core = NODE_CORE_ERROR_RE.match(stripped_probe)
            if m_core:
                if m_core.group("head") == "SyntaxError":
                    return StackFrame(file=file, line=line_no, func="")
                break
            if SYNTAX_ERROR_LINE_RE.match(stripped_probe):
                return StackFrame(file=file, line=line_no, func="")
        for j in range(i + 1, min(i + 10, len(lines))):
            if "SyntaxError:" in lines[j]:
                return StackFrame(file=file, line=line_no, func="")
    return None


def _parse_node_at_line(line: str) -> StackFrame | None:
    m = NODE_AT_FRAME_RE.match(line)
    if m:
        func = (m.group("func") or "").strip()
        return StackFrame(file=m.group("loc"), line=int(m.group("line")), func=func)
    m = NODE_AT_LOOSE_RE.match(line)
    if m:
        return StackFrame(file=m.group("loc"), line=int(m.group("line")), func="")
    return None



def _text_has_node_stack_frames(text: str) -> bool:
    return bool(re.search(r"(?:^|\n)\s*at .+:\d+", text))


def _node_error_follows_line(lines: list[str], index: int) -> bool:
    for j in range(index + 1, min(index + 4, len(lines))):
        probe = lines[j].strip()
        if not probe:
            continue
        if NODE_AT_FRAME_RE.match(lines[j]) or NODE_AT_LOOSE_RE.match(lines[j]):
            return True
        if probe.startswith("at "):
            return True
        break
    return False


def _skip_node_error_line_in_python_context(
    text: str, line_index: int, stripped: str
) -> bool:
    if not _has_python_failure_signal(text):
        return False
    if not parse_exception_summary_line(stripped):
        return False
    if NODE_ERROR_BRACKET_CODE_RE.match(stripped):
        return False
    if NODE_ERR_ASSERTION_RE.match(stripped):
        return False
    if DENO_WRAPPED_ERROR_RE.match(stripped):
        return False
    lines = text.splitlines()
    if _node_error_follows_line(lines, line_index):
        return False
    return True


def _append_node_error_line(error_lines: list[str], stripped: str) -> None:
    m_bracket = NODE_ERROR_BRACKET_CODE_RE.match(stripped)
    if m_bracket:
        code = m_bracket.group("code")
        rest = (m_bracket.group("rest") or "").strip()
        headline = f"Error [{code}]"
        error_lines.append(f"{headline}: {rest}" if rest else f"{headline}:")
        return
    m_assert = NODE_ERR_ASSERTION_RE.match(stripped)
    if m_assert:
        rest = (m_assert.group("rest") or "").strip()
        error_lines.append(f"AssertionError [ERR_ASSERTION]: {rest}" if rest else "AssertionError [ERR_ASSERTION]")
        return
    m_deno = DENO_WRAPPED_ERROR_RE.match(stripped)
    if m_deno:
        rest = (m_deno.group("rest") or "").strip()
        head = m_deno.group("head")
        error_lines.append(f"{head}: {rest}" if rest else f"{head}:")
        return
    m_head = NODE_ERROR_HEADLINE_RE.match(stripped)
    if m_head:
        rest = (m_head.group("rest") or "").strip()
        headline = m_head.group("head")
        error_lines.append(f"{headline}: {rest}" if rest else f"{headline}:")
        return
    m_core = NODE_CORE_ERROR_RE.match(stripped)
    if m_core:
        rest = (m_core.group("rest") or "").strip()
        headline = m_core.group("head")
        error_lines.append(f"{headline}: {rest}" if rest else f"{headline}:")
        return
    m_cap = NODE_CAPITAL_ERROR_RE.match(stripped)
    if m_cap:
        rest = (m_cap.group("rest") or "").strip()
        error_lines.append(f"Error: {rest}" if rest else "Error:")
        return
    m_bracket = NODE_BRACKET_REJECTION_RE.match(stripped)
    if m_bracket:
        error_lines.append(f"[UnhandledPromiseRejection: {m_bracket.group('rest')}]")
        return
    m_npm = NPM_ERR_RE.match(stripped)
    if m_npm:
        error_lines.append(f"npm ERR! {m_npm.group('rest')}")
        return
    m_jest = JEST_FAILURE_BULLET_RE.match(stripped)
    if m_jest:
        error_lines.append(f"Jest: {m_jest.group('rest')}")


def parse_node_stack(text: str, report: Report) -> None:
    error_lines: list[str] = []
    err_codes: list[str] = []
    causes: list[str] = []
    frames_by_error: list[list[StackFrame]] = []
    current_frames: list[StackFrame] = []

    def _flush_frames() -> None:
        nonlocal current_frames
        if current_frames:
            frames_by_error.append(current_frames)
            current_frames = []

    lines = text.splitlines()
    for line_index, line in enumerate(lines):
        stripped = line.strip()
        if _skip_node_error_line_in_python_context(text, line_index, stripped):
            continue
        if (
            parse_exception_summary_line(stripped)
            and not NODE_CORE_ERROR_RE.match(stripped)
            and not NODE_ERROR_HEADLINE_RE.match(stripped)
            and not NODE_CAPITAL_ERROR_RE.match(stripped)
            and not NODE_ERROR_BRACKET_CODE_RE.match(stripped)
        ):
            continue
        if COMPILER_LOWERCASE_ERROR_RE.match(stripped) and not DENO_WRAPPED_ERROR_RE.match(
            stripped
        ):
            continue
        m_cause = NODE_CAUSE_RE.match(stripped)
        if m_cause:
            causes.append(m_cause.group("rest").strip())
            continue
        before = len(error_lines)
        _append_node_error_line(error_lines, stripped)
        if len(error_lines) > before:
            _flush_frames()
        m_bracket_code = NODE_ERROR_BRACKET_CODE_RE.match(stripped)
        if m_bracket_code:
            err_codes.append(m_bracket_code.group("code"))
        m_code = NODE_ERR_CODE_RE.search(stripped)
        if m_code:
            err_codes.append(m_code.group(1))
        frame = _parse_node_at_line(line)
        if frame:
            current_frames.append(frame)

    _flush_frames()

    all_frames = [f for chunk in frames_by_error for f in chunk]

    user_syntax = _node_syntax_user_location(text)
    if user_syntax:
        report.add_found(f"node syntax error location: {user_syntax.format()}")

    if error_lines:
        report.add_found(f"node error lines: {len(error_lines)}")
        report.add_found(f"node error line: {error_lines[0][:500]}")
        for i, err in enumerate(error_lines[1:6], start=2):
            report.add_found(f"node error line {i}: {err[:400]}")
    else:
        report.add_not_found("node error headline")
        if all_frames:
            report.add_hint(
                f"node stack without error headline: {all_frames[-1].format()}"
            )

    if causes:
        report.add_found(f"node error causes: {len(causes)}")
        report.add_found(f"node error cause (first): {causes[0][:400]}")

    if err_codes:
        report.add_found(f"node error code: {err_codes[0]}")

    if all_frames:
        report.add_found(f"node stack frame (first): {all_frames[0].format()}")
        report.add_found(f"node stack frame (last): {all_frames[-1].format()}")
        report.add_found(f"node stack frame count: {len(all_frames)}")
        for i, chunk in enumerate(frames_by_error[:5], start=1):
            if chunk:
                report.add_found(
                    f"node error {i} stack frame (first): {chunk[0].format()}"
                )
    else:
        report.add_not_found("node stack frames")

    if error_lines or err_codes or user_syntax:
        hint = error_lines[0] if error_lines else err_codes[0] if err_codes else ""
        if user_syntax:
            hint = f"{user_syntax.format()} {hint}".strip()
        report.add_hint(f"web search keywords: {hint[:400]}")



def _bounded_xml_iter(root: ET.Element) -> Iterator[ET.Element]:
    count = 0
    for elem in root.iter():
        count += 1
        if count > MAX_XML_TAGS:
            raise ValueError("xml too large")
        yield elem


PYTEST_E_EXC_LINE_RE = re.compile(
    r"^\s*E\s+(?P<exc>[A-Za-z_][\w.]*(?:Error|Exception|Failed|Timeout))(?:\s*:|$)"
)
PYTEST_E_ASSERT_LINE_RE = re.compile(r"^\s*E\s+assert\b")
# ``tests/test_x.py:60: AssertionError`` — the location pytest prints after the excerpt.
PYTEST_LOCATION_EXC_RE = re.compile(
    r"^\s*\S+?:\d+:\s+(?P<exc>[A-Za-z_][\w.]*(?:Error|Exception|Failed|Timeout))\s*$"
)
PYTEST_E_FAILED_LINE_RE = re.compile(r"^\s*E\s+Failed:")
# ``E   StopIteration`` — a builtin whose name has no Error/Exception suffix (or is that bare word).
PYTEST_E_NAME_LINE_RE = re.compile(r"^\s*E\s+(?P<exc>[A-Za-z_][\w.]*)\s*(?::|$)")
PYTEST_DID_NOT_RAISE_RE = re.compile(r"DID NOT RAISE\s+(?:<class '(?P<cls>[^']+)'>|(?P<exc>[A-Za-z_][\w.]*))")
PYTEST_IMPORT_MISMATCH_RE = re.compile(
    r"import file mismatch:\s*imported module '(?P<module>[^']+)' has this __file__ attribute:\s*"
    r"(?P<imported>\S+)\s*which is not the same as the test file we want to collect:\s*(?P<wanted>\S+)",
    re.S,
)
# Playwright reporter block: ``[chromium] › a.spec.ts:12:7 › Suite › title`` then ``Error: ...``.
PLAYWRIGHT_HEADER_RE = re.compile(
    r"^(?:\[(?P<project>[^\]\s]+)\]\s+›\s+)?(?P<location>\S+?\.(?:spec|test)\.[cm]?[jt]sx?:\d+:\d+)\s+›\s+(?P<title>.+)$"
)
PLAYWRIGHT_ERROR_LINE_RE = re.compile(r"^(?P<type>[A-Za-z]*Error):\s+(?P<rest>.+)$")
FLUTTER_TEST_DESCRIPTION_RE = re.compile(r"The test description was:\s*(?P<desc>.+)")
JUNIT_DIFF_LINE_RE = re.compile(r"^\s*[+-]\s+")
DART_ERROR_LINE_RE = re.compile(
    r"(?P<line>\S+\.dart:\d+:\d+:\s+Error:\s*.+)$"
)
DART_NOISE_LINE_RE = re.compile(
    r"^-\s+'Object'\s+is\s+from\s+'dart:core'\."
)
JUNIT_MSG_EXCEPTION_RE = re.compile(
    r"^([A-Za-z_][\w.]*(?:Error|Exception|Failed|Timeout|Exit))(?:\s*:\s*|$)"
)
JUNIT_BARE_EXCEPTION_NAME_RE = re.compile(r"^[A-Za-z_][\w.]+$")
JUNIT_TYPE_ATTR_RE = re.compile(r"[A-Za-z_][\w.$-]{0,79}")
JUNIT_FAILURE_GROUP_CAP = 10


JUnitFailureTypeKey = tuple[str, str, tuple[str, ...]]


@dataclass(frozen=True)
class JUnitFailureGroup:
    type_key: JUnitFailureTypeKey
    display_type: str
    count: int
    first_label: str
    representative_message: str


def _junit_normalize_type_message(line: str) -> str:
    line = line.strip().replace("\r", "")
    line = re.sub(r"'[^']*'|\"[^\"]*\"", "<q>", line)
    line = re.sub(r"\d+", "N", line)
    return line


def _junit_quote_fingerprint(line: str) -> tuple[str, ...]:
    """Stable discriminator for quoted literals before they collapse to <q>."""
    parts = re.findall(r"'([^']*)'|\"([^\"]*)\"", line)
    if not parts:
        return ()
    inner = [p[0] if p[0] else p[1] for p in parts]
    return tuple(re.sub(r"\d+", "N", piece) for piece in inner)


def _junit_line_without_exception_prefix(line: str) -> str:
    m = JUNIT_MSG_EXCEPTION_RE.match(line)
    if m and line.startswith(f"{m.group(1)}:"):
        stripped = line[m.end() :].strip()
        return stripped or line
    return line


def _junit_failure_message_first_line(message: str, blob: str) -> str:
    msg = (message or "").strip()
    first_line = msg.splitlines()[0] if msg else ""
    stripped = first_line.strip()
    if not stripped or stripped == "Flutter test error":
        for line in blob.splitlines():
            if "Error when reading" not in line:
                continue
            marker = ": Error: "
            idx = line.find(marker)
            if idx != -1:
                candidate = line[idx + len(marker) :].strip()
                if candidate.startswith("Error when reading"):
                    return candidate
        dart = _junit_dart_error_line(blob)
        if dart:
            idx = dart.find(": Error: ")
            if idx != -1:
                return dart[idx + len(": Error: ") :].strip()
    if not stripped:
        return next((ln.strip() for ln in blob.splitlines() if ln.strip()), "")
    return stripped


def _junit_representative_message_line(message: str, blob: str, limit: int = 300) -> str:
    """Sanitised first-line text for group output (not normalised for type keys)."""
    first = _junit_failure_message_first_line(message, blob).replace("\r", "")
    return sanitize_report_text(first)[:limit]


def _junit_exception_type_for_type_key(message: str, blob: str, first_line: str) -> str:
    for line in blob.splitlines():
        m = PYTEST_E_EXC_LINE_RE.match(line)
        if m:
            return m.group("exc")
    if first_line.startswith("assert "):
        return "AssertionError"
    if first_line.startswith("Error when"):
        return "Error"
    msg = (message or "").strip()
    if msg:
        head = msg.splitlines()[0]
        m = JUNIT_MSG_EXCEPTION_RE.match(head)
        if m:
            return m.group(1)
        if JUNIT_BARE_EXCEPTION_NAME_RE.match(head.strip()) and head.strip()[0].isupper():
            return head.strip()
    m = JUNIT_MSG_EXCEPTION_RE.match(first_line)
    if m:
        return m.group(1)
    return "Unknown"


def _junit_failure_type_key(blob: str, message: str = "", type_attr: str = "") -> JUnitFailureTypeKey:
    """Type key: exception type + normalized first line of the failure message.

    ``type_attr`` (the JUnit ``type=`` attribute, e.g. Playwright's ``expect.toBeVisible``)
    is used only when nothing in the text names a type.
    """
    first_line = _junit_failure_message_first_line(message, blob)
    exc = _junit_exception_type_for_type_key(message, blob, first_line)
    if exc == "Unknown" and JUNIT_TYPE_ATTR_RE.fullmatch(type_attr.strip()):
        exc = type_attr.strip()
    norm = _junit_normalize_type_message(_junit_line_without_exception_prefix(first_line))
    fp = _junit_quote_fingerprint(first_line)
    return exc, norm, fp


def _junit_group_display_type(exc: str, norm: str) -> str:
    """Format display data without decoding the internal identity or fingerprint."""
    if exc == "Error" and norm.startswith("Error when"):
        return norm
    if norm.startswith(f"{exc}:"):
        return norm
    if norm == exc:
        return exc
    return f"{exc}: {norm}" if norm else exc


def _junit_group_failures(
    labels: Sequence[str],
    messages: Sequence[str],
    blobs: Sequence[str],
    type_attrs: Sequence[str] = (),
) -> list[JUnitFailureGroup]:
    from collections import OrderedDict

    attrs = list(type_attrs) if type_attrs else [""] * len(labels)
    buckets: OrderedDict[JUnitFailureTypeKey, JUnitFailureGroup] = OrderedDict()
    for label, message, blob, type_attr in zip(labels, messages, blobs, attrs, strict=True):
        key = _junit_failure_type_key(blob, message, type_attr)
        if key in buckets:
            prev = buckets[key]
            buckets[key] = JUnitFailureGroup(
                type_key=key,
                display_type=prev.display_type,
                count=prev.count + 1,
                first_label=prev.first_label,
                representative_message=prev.representative_message,
            )
        else:
            rep = _junit_representative_message_line(message, blob)
            buckets[key] = JUnitFailureGroup(
                type_key=key,
                display_type=_junit_group_display_type(key[0], key[1]),
                count=1,
                first_label=label,
                representative_message=rep,
            )
    ranked = sorted(buckets.values(), key=lambda g: (-g.count, g.first_label))
    return ranked


def _junit_emit_failure_groups(
    report: Report,
    source: str,
    labels: Sequence[str],
    messages: Sequence[str],
    blobs: Sequence[str],
    type_attrs: Sequence[str] = (),
) -> None:
    if not labels:
        report.add_not_found(f"junit failure groups ({source})")
        return
    groups = _junit_group_failures(labels, messages, blobs, type_attrs)
    total = len(labels)
    failure_noun = "failure" if total == 1 else "failures"
    group_noun = "group" if len(groups) == 1 else "groups"
    report.add_found(
        f"junit failure groups ({source}): {total} {failure_noun} in "
        f"{len(groups)} {group_noun}"
    )
    shown = groups[:JUNIT_FAILURE_GROUP_CAP]
    if total > 1:
        for idx, group in enumerate(shown, start=1):
            display = group.display_type
            report.add_found(
                f"junit failure group {idx}/{len(groups)} ({source}): "
                f"{group.count}× {display} — first: {group.first_label[:200]} — "
                f"msg: {group.representative_message[:200]}"
            )
    if len(groups) > JUNIT_FAILURE_GROUP_CAP:
        omitted_types = len(groups) - JUNIT_FAILURE_GROUP_CAP
        omitted_failures = total - sum(g.count for g in shown)
        type_noun = "type" if omitted_types == 1 else "types"
        omit_fail_noun = "failure" if omitted_failures == 1 else "failures"
        report.add_found(
            f"junit failure groups truncated ({source}): "
            f"{omitted_types} {type_noun}, {omitted_failures} {omit_fail_noun} omitted"
        )


def _junit_child_text(parent: ET.Element, local_name: str) -> str:
    for child in parent:
        if child.tag.split("}")[-1] == local_name:
            return sanitize_report_text((child.text or "").strip())
    return ""


def _junit_case_label(testcase: ET.Element) -> str:
    classname = (testcase.attrib.get("classname") or "").strip()
    name = (testcase.attrib.get("name") or "").strip()
    if classname and name:
        return f"{classname}::{name}"
    return name or classname or "testcase"


def _junit_failure_blob(testcase: ET.Element, elem: ET.Element) -> str:
    parts: list[str] = []
    msg = sanitize_report_text((elem.attrib.get("message") or "").strip())
    body = sanitize_report_text((elem.text or "").strip())
    if msg and body:
        if body == msg or msg in body:
            parts.append(body)
        elif body in msg:
            parts.append(msg)
        else:
            parts.append(msg)
            parts.append(body)
    elif msg:
        parts.append(msg)
    elif body:
        parts.append(body)
    for extra in ("system-out", "system-err"):
        chunk = _junit_child_text(testcase, extra)
        if chunk:
            parts.append(chunk)
    return "\n".join(parts)


def _junit_flatten_for_report(text: str, limit: int = 400) -> str:
    flat = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")
    return flat[:limit]


def _junit_snippet(elem: ET.Element, testcase: ET.Element | None = None) -> str:
    if testcase is not None:
        blob = _junit_failure_blob(testcase, elem)
        if blob.strip():
            return _junit_flatten_for_report(blob)
        return "failure"
    msg = sanitize_report_text((elem.attrib.get("message") or "").strip())
    body = sanitize_report_text((elem.text or "").strip())
    if msg and body:
        if body == msg or msg in body:
            return _junit_flatten_for_report(body)
        if body in msg:
            return _junit_flatten_for_report(msg)
        if msg not in body:
            return _junit_flatten_for_report(f"{msg}\n{body}")
    if msg:
        return _junit_flatten_for_report(msg)
    if body:
        return _junit_flatten_for_report(body)
    return "failure"


def _junit_is_pytest_collection_failure(error_elem: ET.Element, blob: str) -> bool:
    msg = (error_elem.attrib.get("message") or "").strip().lower()
    if msg == "collection failure":
        return True
    low = blob.lower()
    return "importerror while importing" in low or "collection error" in low


def _junit_pytest_exception_type(blob: str, message: str = "", type_attr: str = "") -> str:
    """Exception type of a pytest failure, with the corpus-measured fallbacks.

    Order: an ``E   SomeError`` line; the trailing ``path:LINE: SomeError`` location
    pytest prints after the source excerpt; a rewritten ``assert`` (pytest raises
    ``AssertionError`` for it by definition); ``E   Failed:`` outcomes such as
    ``DID NOT RAISE``; an ``E   StopIteration`` line naming a builtin exception; the JUnit
    ``type=`` attribute when it is an exception class name (``SetupError``). Each fallback
    was a "partial" class in the harvested corpus.
    """
    for line in blob.splitlines():
        m = PYTEST_E_EXC_LINE_RE.match(line)
        if m:
            name = m.group("exc")
            if name not in PYTHON_BUILTIN_EXCEPTIONS:
                return name
    for line in blob.splitlines():
        m = PYTEST_LOCATION_EXC_RE.match(line)
        if m and m.group("exc") not in PYTHON_BUILTIN_EXCEPTIONS:
            return m.group("exc")
    head = (message or "").strip().splitlines()
    first_message_line = head[0].strip() if head else ""
    if first_message_line.startswith("assert ") or first_message_line == "assert" or any(
        PYTEST_E_ASSERT_LINE_RE.match(line) for line in blob.splitlines()
    ):
        return "AssertionError"
    if any(PYTEST_E_FAILED_LINE_RE.match(line) for line in blob.splitlines()):
        return "Failed"
    for line in blob.splitlines():
        m = PYTEST_E_NAME_LINE_RE.match(line)
        if m and m.group("exc").rsplit(".", 1)[-1] in PYTHON_BUILTIN_EXCEPTIONS:
            return m.group("exc")
    attr = (type_attr or "").strip()
    if JUNIT_BARE_EXCEPTION_NAME_RE.match(attr) and is_python_exception_type_name(attr):
        return attr
    return ""


def _junit_did_not_raise_hint(blob: str) -> str:
    m = PYTEST_DID_NOT_RAISE_RE.search(blob)
    if not m:
        return ""
    expected = m.group("cls") or m.group("exc")
    return (
        f"pytest.raises({expected}) finished without an exception (DID NOT RAISE); "
        "the code path inside the with-block no longer raises, or raises a different type"
    )


def _junit_playwright_block(blob: str) -> tuple[str, str, bool]:
    """(project/location header, first Error line, has call log) from a Playwright reporter block."""
    header = ""
    error_line = ""
    for line in blob.splitlines():
        stripped = line.strip()
        if not header:
            m = PLAYWRIGHT_HEADER_RE.match(stripped)
            if m:
                title = m.group("title").rstrip("─ ").strip()
                project = f"[{m.group('project')}] " if m.group("project") else ""
                header = f"{project}{m.group('location')} › {title}"
                continue
        if header and not error_line:
            m = PLAYWRIGHT_ERROR_LINE_RE.match(stripped)
            if m:
                error_line = stripped
        if header and error_line:
            break
    return header[:300], error_line[:300], header != "" and "Call log:" in blob


def _junit_flutter_test_description(message: str, blob: str) -> str:
    if (message or "").strip() != "Flutter test error":
        return ""
    if "See exception logs above" not in blob:
        return ""
    m = FLUTTER_TEST_DESCRIPTION_RE.search(blob)
    return m.group("desc").strip()[:300] if m else ""


def _junit_import_mismatch(blobs: Sequence[str]) -> tuple[str, str, str] | None:
    """(module, already-imported path, path collection wants) from pytest's import file mismatch."""
    for blob in blobs:
        m = PYTEST_IMPORT_MISMATCH_RE.search(blob)
        if m:
            return m.group("module"), m.group("imported").strip(), m.group("wanted").strip()
    return None


def _junit_import_mismatch_found(blobs: Sequence[str]) -> str:
    found = _junit_import_mismatch(blobs)
    if found is None:
        return ""
    module, imported, wanted = found
    return f"module '{module}' imported from {imported}, collection wants {wanted}"[:500]


def _junit_import_mismatch_hint(blobs: Sequence[str]) -> str:
    found = _junit_import_mismatch(blobs)
    if found is None:
        return ""
    module, imported, wanted = found
    return (
        f"pytest import file mismatch: module '{module}' is already imported from "
        f"{imported} but collection wants {wanted}; give test files unique basenames, "
        "add __init__.py to each tests directory, or run pytest with --import-mode=importlib"
    )[:500]


def _junit_pytest_assert_hint(blob: str) -> str:
    for line in blob.splitlines():
        if PYTEST_E_ASSERT_LINE_RE.match(line):
            return line.strip()[:300]
    return ""


def _junit_diff_hint(blob: str) -> str:
    lines = [
        ln
        for ln in blob.splitlines()
        if JUNIT_DIFF_LINE_RE.match(ln) and not DART_NOISE_LINE_RE.match(ln.strip())
    ]
    if not lines:
        return ""
    return " ".join(lines[:6])[:400]


def _junit_dart_error_line(blob: str) -> str:
    for line in blob.splitlines():
        stripped = line.strip()
        if not stripped or DART_NOISE_LINE_RE.match(stripped):
            continue
        if stripped.startswith("Try correcting") or stripped.startswith("^"):
            continue
        m = DART_ERROR_LINE_RE.match(stripped)
        if m:
            return m.group("line")[:400]
    return ""


def _junit_testsuite_collection_errors(root: ET.Element) -> list[str]:
    """Pytest/JUnit collection failures reported as <error> directly under <testsuite>."""
    out: list[str] = []
    for suite in root.iter():
        if suite.tag.split("}")[-1] != "testsuite":
            continue
        for child in suite:
            if child.tag.split("}")[-1] != "error":
                continue
            msg = sanitize_report_text((child.attrib.get("message") or "").strip())
            body = sanitize_report_text((child.text or "").strip())
            if msg and body:
                out.append(_junit_flatten_for_report(f"{msg}\n{body}"))
            elif msg:
                out.append(msg[:300])
            elif body:
                out.append(_junit_flatten_for_report(body))
    return out


def _junit_framework_hint(classname: str) -> str:
    lowered = classname.lower()
    if "playwright" in lowered or classname.startswith("e2e."):
        return "playwright"
    if re.search(r"\.(?:spec|test)\.[cm]?[jt]sx?$", lowered):
        return "playwright"
    if "flutter" in lowered or "dart" in lowered:
        return "flutter/dart"
    if classname.startswith("tests.") or "." in classname:
        return "pytest/python"
    return ""


def parse_junit_xml(text: str, source: str, report: Report) -> None:
    try:
        root = parse_junit_document(text.encode("utf-8"))
    except ValueError:
        report.add_not_found(f"junit xml parse ({source})")
        return

    failures: list[str] = []
    errors: list[str] = []
    skipped: list[str] = []
    failure_blobs: list[str] = []
    failing_labels: list[str] = []
    failing_messages: list[str] = []
    failing_group_blobs: list[str] = []
    failing_type_attrs: list[str] = []
    failing_testcases: list[ET.Element] = []
    first_classname = ""
    primary_type_attr = ""
    collection_errors: list[str] = []
    collection_blobs: list[str] = []
    try:
        for elem in _bounded_xml_iter(root):
            tag = elem.tag.split("}")[-1]
            if tag == "testcase":
                testcase = elem
                label = _junit_case_label(testcase)
                for child in testcase:
                    child_tag = child.tag.split("}")[-1]
                    # Group <failure> and non-collection <error> in one type space; collection
                    # errors stay on the junit collection errors path (not grouped here).
                    if child_tag == "failure":
                        if not first_classname:
                            first_classname = (testcase.attrib.get("classname") or "").strip()
                        failing_testcases.append(testcase)
                        blob = _junit_failure_blob(testcase, child)
                        if not failure_blobs:
                            primary_type_attr = child.attrib.get("type") or ""
                        failure_blobs.append(blob)
                        failures.append(_junit_snippet(child, testcase))
                        msg_attr = sanitize_report_text(
                            (child.attrib.get("message") or "").strip()
                        )
                        failing_labels.append(label)
                        failing_messages.append(msg_attr)
                        failing_group_blobs.append(blob)
                        failing_type_attrs.append(sanitize_report_text(child.attrib.get("type") or ""))
                    elif child_tag == "error":
                        if not first_classname:
                            first_classname = (testcase.attrib.get("classname") or "").strip()
                        failing_testcases.append(testcase)
                        blob = _junit_failure_blob(testcase, child)
                        if not failure_blobs:
                            primary_type_attr = child.attrib.get("type") or ""
                        failure_blobs.append(blob)
                        errors.append(_junit_snippet(child, testcase))
                        if not _junit_is_pytest_collection_failure(child, blob):
                            msg_attr = sanitize_report_text(
                                (child.attrib.get("message") or "").strip()
                            )
                            failing_labels.append(label)
                            failing_messages.append(msg_attr)
                            failing_group_blobs.append(blob)
                            failing_type_attrs.append(sanitize_report_text(child.attrib.get("type") or ""))
                        if _junit_is_pytest_collection_failure(child, blob):
                            collection_blobs.append(blob)
                            msg = (child.attrib.get("message") or "").strip()
                            if msg:
                                collection_errors.append(
                                    _junit_flatten_for_report(f"{msg}\n{blob[:200]}")
                                )
                            else:
                                collection_errors.append(label)
                    elif child_tag == "skipped":
                        msg = sanitize_report_text((child.attrib.get("message") or "").strip())
                        body = sanitize_report_text((child.text or "").strip())
                        if msg:
                            skipped.append(msg[:300])
                        elif body:
                            skipped.append(body.splitlines()[0][:300])
                        else:
                            skipped.append("skipped")
        collection_errors.extend(_junit_testsuite_collection_errors(root))
    except ValueError:
        report.add_found(f"junit xml truncated (tag limit) ({source})")

    if failures:
        report.add_found(f"junit failures ({source}): {len(failures)}")
        report.add_found(f"junit failure (first) ({source}): {failures[0]}")
        if len(failures) > 1:
            report.add_found(f"junit failure (last) ({source}): {failures[-1]}")
    else:
        report.add_not_found(f"junit failures ({source})")

    if errors:
        report.add_found(f"junit errors ({source}): {len(errors)}")
        if errors:
            report.add_found(f"junit error (first) ({source}): {errors[0]}")
    else:
        report.add_not_found(f"junit errors ({source})")

    _junit_emit_failure_groups(
        report,
        source,
        failing_labels,
        failing_messages,
        failing_group_blobs,
        failing_type_attrs,
    )

    if skipped:
        report.add_found(f"junit skipped ({source}): {len(skipped)}")
        report.add_found(f"junit skipped (first) ({source}): {skipped[0]}")
    else:
        report.add_not_found(f"junit skipped ({source})")

    primary_blob = failure_blobs[0] if failure_blobs else ""
    if first_classname:
        report.add_found(f"junit testcase classname (first) ({source}): {first_classname[:200]}")
        fw = _junit_framework_hint(first_classname)
        if fw:
            report.add_hint(f"junit framework guess ({source}): {fw}")

    if primary_blob:
        primary_message = failing_messages[0] if failing_messages else ""
        exc_type = _junit_pytest_exception_type(primary_blob, primary_message, primary_type_attr)
        if exc_type:
            report.add_found(f"junit pytest exception type ({source}): {exc_type}")
        else:
            report.add_not_found(f"junit pytest exception type ({source})")
        did_not_raise = _junit_did_not_raise_hint(primary_blob)
        if did_not_raise:
            report.add_hint(f"junit pytest outcome ({source}): {did_not_raise}")
        pw_header, pw_error, pw_call_log = _junit_playwright_block(primary_blob)
        if pw_header:
            report.add_found(f"junit playwright test ({source}): {pw_header}")
            if pw_error:
                report.add_found(f"junit playwright error ({source}): {pw_error}")
            if pw_call_log:
                report.add_hint(
                    f"junit playwright call log ({source}): the failure text carries the "
                    "locator/expect call log; read it before changing timeouts"
                )
        flutter_desc = _junit_flutter_test_description(primary_message, primary_blob)
        if flutter_desc:
            report.add_found(f"junit flutter test description ({source}): {flutter_desc}")
            report.add_hint(
                f"junit flutter detail ({source}): this JUnit XML omits the exception block; "
                "read 'EXCEPTION CAUGHT BY FLUTTER TEST FRAMEWORK' from the runner output (--log) "
                "or pass the `flutter test --machine` JSON lines with --test-events"
            )
        assert_hint = _junit_pytest_assert_hint(primary_blob)
        if assert_hint:
            report.add_hint(f"junit pytest assert line ({source}): {assert_hint}")
        diff_hint = _junit_diff_hint(primary_blob)
        if diff_hint:
            report.add_hint(f"junit assertion diff ({source}): {diff_hint}")
        if "Timeout" in primary_blob or "timed out" in primary_blob.lower():
            report.add_hint(f"junit timeout signal ({source}): possible timeout in failure text")
        dart_err = _junit_dart_error_line(primary_blob)
        if dart_err:
            report.add_found(f"junit dart error (first) ({source}): {dart_err}")
        else:
            report.add_not_found(f"junit dart error (first) ({source})")
        syserr = ""
        if failing_testcases:
            syserr = _junit_child_text(failing_testcases[0], "system-err")
        if syserr:
            report.add_found(
                f"junit system-err (first line) ({source}): {syserr.splitlines()[0][:300]}"
            )
        else:
            report.add_not_found(f"junit system-err ({source})")

    if collection_errors:
        report.add_found(f"junit collection errors ({source}): {len(collection_errors)}")
        report.add_found(f"junit collection error (first) ({source}): {collection_errors[0][:300]}")
        mismatch_found = _junit_import_mismatch_found(collection_blobs)
        if mismatch_found:
            report.add_found(f"junit collection import mismatch ({source}): {mismatch_found}")
        mismatch = _junit_import_mismatch_hint(collection_blobs)
        if mismatch:
            report.add_hint(f"junit collection ({source}): {mismatch}")
    else:
        report.add_not_found(f"junit collection errors ({source})")

    if failures or errors:
        sample = failures[0] if failures else errors[0]
        report.add_hint(f"web search keywords ({source}): {sample[:400]}")


TEST_EVENTS_THROWN_RE = re.compile(r"^The following (?P<type>[A-Za-z_][\w.]*) was thrown", re.M)
TEST_EVENTS_EXPECT_RE = re.compile(r"^\s*(?P<key>Expected|Actual|Which):\s*(?P<value>.+)$", re.M)
TEST_EVENTS_CAUGHT_LINE_RE = re.compile(
    r"caught by the test expectation on the following line:\s*\n\s*(?P<loc>\S+ line \d+)", re.M
)
TEST_EVENTS_FRAME_RE = re.compile(r"\((?P<loc>(?:file://|package:)\S+?:\d+:\d+)\)")
TEST_EVENTS_MAX_RECORDS = 200_000


def parse_test_events(text: str, source: str, report: Report) -> None:
    """``flutter test --machine`` / ``dart test --reporter json`` lines.

    The JUnit XML written from these events keeps only "Test failed. See exception
    logs above."; the exception block itself travels in ``print`` events of the same
    testID. Pair them so the report carries the thrown type, the Expected/Actual
    lines and the failing test file line.
    """
    names: dict[int, str] = {}
    prints: dict[int, list[str]] = {}
    errors: list[tuple[int, str, str]] = []
    failed_done = 0
    records = 0
    invalid = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        records += 1
        if records > TEST_EVENTS_MAX_RECORDS:
            report.add_found(f"test-events truncated (record limit) ({source})")
            break
        try:
            event = json.loads(stripped)
        except ValueError:
            invalid += 1
            continue
        if not isinstance(event, dict):
            invalid += 1
            continue
        kind = event.get("type")
        if kind == "testStart":
            test = event.get("test")
            if isinstance(test, dict) and isinstance(test.get("id"), int):
                names[test["id"]] = str(test.get("name") or "")
        elif kind == "print":
            test_id = event.get("testID")
            if isinstance(test_id, int):
                prints.setdefault(test_id, []).append(str(event.get("message") or ""))
        elif kind == "error":
            test_id = event.get("testID") if isinstance(event.get("testID"), int) else -1
            errors.append((test_id, str(event.get("error") or ""), str(event.get("stackTrace") or "")))
        elif kind == "testDone" and event.get("result") not in (None, "success"):
            failed_done += 1
    if records == 0 or records == invalid:
        report.add_not_found(f"test-events json records ({source})")
        return
    if invalid:
        report.add_found(f"test-events invalid lines ({source}): {invalid}")
    if not errors:
        report.add_not_found(f"test-events errors ({source})")
        if failed_done:
            report.add_found(f"test-events failed testDone ({source}): {failed_done}")
        return
    report.add_found(f"test-events errors ({source}): {len(errors)}")
    test_id, error_text, stack = errors[0]
    name = sanitize_report_text(names.get(test_id, ""))[:200]
    first_line = sanitize_report_text(next((ln.strip() for ln in error_text.splitlines() if ln.strip()), ""))
    label = f"{name} — " if name else ""
    report.add_found(f"test-events error (first) ({source}): {label}{first_line[:300]}")
    block = "\n".join(prints.get(test_id, []))
    block = strip_terminal_controls(block)
    thrown = TEST_EVENTS_THROWN_RE.search(block)
    if thrown:
        report.add_found(f"test-events exception type ({source}): {thrown.group('type')}")
    else:
        report.add_not_found(f"test-events exception type ({source})")
    expectations = [f"{m.group('key')}: {m.group('value').strip()}" for m in TEST_EVENTS_EXPECT_RE.finditer(block)]
    if expectations:
        report.add_hint(
            f"test-events expectation ({source}): " + sanitize_report_text(" | ".join(expectations[:3]))[:400]
        )
    caught = TEST_EVENTS_CAUGHT_LINE_RE.search(block)
    frame = caught.group("loc") if caught else ""
    if not frame:
        m = TEST_EVENTS_FRAME_RE.search(block) or TEST_EVENTS_FRAME_RE.search(stack)
        frame = m.group("loc") if m else ""
    if frame:
        report.add_found(f"test-events location ({source}): {sanitize_report_text(frame)[:300]}")
    else:
        report.add_not_found(f"test-events location ({source})")
    if block and not thrown and not expectations:
        report.add_hint(
            f"test-events detail ({source}): print output exists for the failing test "
            "but no thrown-type or expectation lines were recognized"
        )


def _has_syntax_error_line(text: str) -> bool:
    if _text_has_node_stack_frames(text) and "Traceback (most recent call last):" not in text:
        return False
    for line in text.splitlines():
        stripped = line.strip()
        if SYNTAX_ERROR_LINE_RE.match(stripped) and not _is_node_syntax_error_line(stripped):
            return True
    return False


def _is_node_syntax_error_line(stripped: str) -> bool:
    m = SYNTAX_ERROR_LINE_RE.match(stripped)
    if not m:
        return False
    msg = (m.group("msg") or "").strip()
    return bool(NODE_SYNTAX_PATH_RE.search(msg) or msg.startswith("/"))



@functools.lru_cache(maxsize=64)  # ⚡ a pure function of the text; the Node error scan asks it once per line with the whole log (O(n²))
def _has_python_failure_signal(text: str) -> bool:
    if "Traceback (most recent call last):" in text or any(m in text for m in PYTHON_CHAIN_MARKERS):
        return True
    if EXCEPTION_GROUP_TB_START_RE.search(text):
        return True
    if _has_syntax_error_line(text):
        return True
    if "ExceptionGroup" in text or "BaseExceptionGroup" in text:
        return True
    return False


def _hint_best_effort_compilers(text: str, report: Report) -> bool:
    lines = text.splitlines()
    structured = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if DENO_WRAPPED_ERROR_RE.match(stripped):
            continue
        m_rust = RUSTC_ERROR_CODE_RE.match(stripped)
        if m_rust:
            loc = ""
            if i + 1 < len(lines):
                m_arrow = RUSTC_ARROW_RE.match(lines[i + 1].strip())
                if m_arrow:
                    loc = f" {m_arrow.group('file')}:{m_arrow.group('line')}:{m_arrow.group('col')}"
            report.add_hint(f"rustc error (best effort):{loc} {stripped[:360]}")
            structured = True
            continue
        m_gcc = GCC_ERROR_RE.match(stripped)
        if m_gcc:
            report.add_hint(f"gcc error (best effort): {stripped[:400]}")
            structured = True
            continue
        m_dart = DART_COMPILER_ERROR_RE.match(stripped)
        if m_dart:
            report.add_hint(
                f"dart error (best effort): {m_dart.group('file')}:"
                f"{m_dart.group('line')}: {m_dart.group('rest')[:300]}"
            )
            structured = True
            continue
        m_go_panic = GO_PANIC_RE.match(stripped)
        if m_go_panic:
            report.add_hint(f"go panic (best effort): {stripped[:400]}")
            structured = True
            continue
        m_go_comp = GO_COMPILER_ERROR_RE.match(stripped)
        if m_go_comp:
            report.add_hint(
                f"go compiler error (best effort): {m_go_comp.group('file')}:"
                f"{m_go_comp.group('line')}:{m_go_comp.group('col')}: {m_go_comp.group('rest')[:300]}"
            )
            structured = True
            continue
        m_tsc = TYPESCRIPT_COMPILER_ERROR_RE.match(stripped) or TYPESCRIPT_PLAIN_ERROR_RE.match(stripped)
        if m_tsc:
            report.add_hint(
                f"typescript error (best effort): {m_tsc.group('file')}:"
                f"{m_tsc.group('line')}:{m_tsc.group('col')}: {m_tsc.group('code')}: {m_tsc.group('rest')[:300]}"
            )
            structured = True
            continue
        if COMPILER_LOWERCASE_ERROR_RE.match(stripped):
            report.add_hint(f"compiler error line (not node): {stripped[:400]}")
    return structured


def _should_parse_node_stack(text: str) -> bool:
    if not _looks_like_node_failure(text):
        return False
    if not _has_python_failure_signal(text):
        return True
    return bool(
        re.search(r"\n\s*at .+:\d+", text)
        or NPM_ERR_RE.search(text)
        or NODE_ERR_ASSERTION_RE.search(text)
        or DENO_WRAPPED_ERROR_RE.search(text)
        or JEST_FAILURE_BULLET_RE.search(text)
        or NODE_ERR_CODE_RE.search(text)
    )


def _looks_like_node_failure(text: str) -> bool:
    for line in text.splitlines():
        stripped = line.strip()
        if COMPILER_LOWERCASE_ERROR_RE.match(stripped):
            continue
        if _is_node_syntax_error_line(stripped):
            return True
        if NODE_AT_LOOSE_RE.match(line) or NODE_AT_FRAME_RE.match(line):
            return True
        if SYNTAX_ERROR_LINE_RE.match(stripped):
            continue
        if NODE_ERROR_BRACKET_CODE_RE.match(stripped):
            return True
        if NODE_ERROR_HEADLINE_RE.match(stripped) or NODE_CORE_ERROR_RE.match(stripped):
            return True
        if NPM_ERR_RE.match(stripped) or JEST_FAILURE_BULLET_RE.match(stripped):
            return True
    if NODE_ERR_CODE_RE.search(text):
        return True
    if NODE_BRACKET_REJECTION_RE.search(text):
        return True
    return bool(re.search(r"\n\s*at .+:\d+:\d+", text))


def embedded_failure_signals(text: str) -> bool:
    if not text.strip():
        return False
    if _has_python_failure_signal(text) or _looks_like_node_failure(text):
        return True
    return any(COMPILER_LOWERCASE_ERROR_RE.match(ln.strip()) for ln in text.splitlines())


def detect_and_parse_log(text: str, report: Report, label_suffix: str = "") -> None:
    if not text.strip():
        report.add_not_found("log text (empty)")
        return
    label = label_suffix.strip()
    parsed = False
    if _has_python_failure_signal(text):
        parse_python_traceback(text, report, label=label)
        parsed = True
    if _should_parse_node_stack(text):
        parse_node_stack(text, report)
        parsed = True
    compiler_structured = _hint_best_effort_compilers(text, report)
    if not parsed and not compiler_structured:
        report.add_not_found("recognized failure pattern in log/stderr")



def collect_runtime_facts(report: Report, root: Path | None) -> None:
    report.add_found(f"python version: {sys.version.split()[0]} ({sys.implementation.name})")

    node = shutil.which("node")
    if node:
        try:
            out = subprocess.run(
                [node, "-v"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            ver = (out.stdout or out.stderr or "").strip()
            if ver:
                report.add_found(f"node version: {ver}")
            else:
                report.add_not_found("node version")
        except (OSError, subprocess.TimeoutExpired):
            report.add_not_found("node version")
    else:
        report.add_not_found("node binary")

    gh = shutil.which("gh")
    if gh:
        try:
            out = subprocess.run(
                [gh, "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            first = (out.stdout or "").splitlines()
            if first:
                report.add_found(f"gh version: {first[0].strip()}")
            else:
                report.add_not_found("gh version")
        except (OSError, subprocess.TimeoutExpired):
            report.add_not_found("gh version")
    else:
        report.add_not_found("gh binary")

    search_root = root if root is not None else Path.cwd()
    present = [name for name in LOCK_FILES if (search_root / name).is_file()]
    if present:
        report.add_found(f"lock files present: {', '.join(sorted(present))}")
    else:
        report.add_not_found("lock files in project root")

    names = sorted(os.environ)
    report.add_found(f"environment variable count: {len(names)}")
    if names:
        sample = names[:MAX_ENV_NAMES_LISTED]
        suffix = "" if len(names) <= MAX_ENV_NAMES_LISTED else ", ..."
        report.add_found(f"environment variable names: {', '.join(sample)}{suffix}")


def triage(
    *,
    exit_code: int | None,
    stderr_text: str | None,
    log_text: str | None,
    actions_log_text: str | None = None,
    junit_paths: Sequence[str],
    project_root: Path | None,
    test_events_paths: Sequence[str] = (),
    runtime_facts: Report | None = None,
) -> Report:
    """Analyze each input; reuse runtime facts only when explicitly supplied for the same batch."""
    report = Report()

    if exit_code is not None:
        report.add_found(f"exit code: {exit_code}")
        if exit_code == 0:
            report.add_hint("exit code is zero; only a minimal report unless failure evidence is supplied")
    else:
        report.add_not_found("exit code")

    texts: list[tuple[str, str]] = []
    if stderr_text is not None:
        texts.append(("stderr", stderr_text))
    if log_text is not None:
        texts.append(("log", log_text))

    if not texts and not junit_paths and not test_events_paths and actions_log_text is None:
        if exit_code == 0:
            report.add_not_found("failure evidence (none supplied)")
        else:
            report.add_not_found("failure evidence (no stderr, log, junit, test events, or actions log)")

    for label, text in texts:
        text = strip_terminal_controls(text)
        if not text.strip():
            report.add_not_found(f"{label} text (empty)")
            continue
        detect_and_parse_log(text, report)

    if actions_log_text is not None:
        from errlib.actions_log import parse_actions_log

        if not actions_log_text.strip():
            report.add_not_found("actions log text (empty)")
        else:
            parse_actions_log(actions_log_text, "actions-log", report)

    for raw_path in junit_paths:
        path = Path(raw_path)
        xml_text = safe_read_text(path, report)
        if xml_text is None:
            continue
        parse_junit_xml(xml_text, str(path), report)

    for raw_path in test_events_paths:
        path = Path(raw_path)
        events_text = safe_read_text(path, report)
        if events_text is None:
            continue
        parse_test_events(events_text, str(path), report)

    if runtime_facts is None:
        collect_runtime_facts(report, project_root)
    else:
        report.extend(runtime_facts)
    return report


def _digest_collapse(text: str, width: int) -> str:
    flat = re.sub(r"\s+", " ", text or "").strip()
    if len(flat) <= width:
        return flat
    return flat[: max(width - 1, 0)] + "…"


def _digest_members(source: str, max_bytes: int) -> Iterator[tuple[str, bytes | None, int]]:
    """Yield (name, data_or_None, size) for zip, directory, or single file."""
    if os.path.isdir(source):
        for root, _dirs, files in sorted(os.walk(source)):
            for fname in sorted(files):
                path = os.path.join(root, fname)
                size = os.path.getsize(path)
                name = os.path.relpath(path, source)
                if size > max_bytes:
                    yield name, None, size
                else:
                    with open(path, "rb") as handle:
                        yield name, handle.read(), size
    elif os.path.splitext(source)[1].lower() == ".zip" or zipfile.is_zipfile(source):
        with zipfile.ZipFile(source) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                if info.file_size > max_bytes:
                    yield info.filename, None, info.file_size
                else:
                    yield info.filename, archive.read(info), info.file_size
    elif os.path.isfile(source):
        size = os.path.getsize(source)
        base = os.path.basename(source)
        if size > max_bytes:
            yield base, None, size
        else:
            with open(source, "rb") as handle:
                yield base, handle.read(), size
    else:
        raise FileNotFoundError(source)


def parse_junit_document(data: bytes) -> ET.Element:
    """🏷 Ironmate's bounded XML parse (no DTD/entity declarations, size, depth and node limits)."""
    from errlib.xml_structure import parse_xml_element
    return parse_xml_element(data)


def parse_junit_file(path: Path) -> ET.Element:
    """Bound file reads for the local sentinel, squad and archive inputs."""
    from errlib.xml_structure import MAX_XML_BYTES

    with path.open("rb") as stream:
        return parse_junit_document(stream.read(MAX_XML_BYTES + 1))


def _junit_observations(root: ET.Element):
    """Bounded, namespace-independent testcase and suite outcome inventory."""
    if root.tag.split("}")[-1] not in ("testsuite", "testsuites"):
        raise ValueError(f"unsupported root: {root.tag}")
    for element in _bounded_xml_iter(root):
        tag = element.tag.split("}")[-1]
        if tag not in ("testcase", "testsuite"):
            continue
        allowed = ("failure", "error", "skipped") if tag == "testcase" else ("error",)
        outcomes = []
        for child in element:
            kind = child.tag.split("}")[-1]
            if kind in allowed:
                outcomes.append((kind, child))
        yield tag, element, outcomes


def validate_junit_paths(paths: Sequence[str]) -> bool:
    """Validate complete saved JUnit inputs and return whether they contain failures.

    Both testcase failures/errors and suite-level collection errors are evidence.
    Match local XML names just as the diagnostic parser does, including namespaced
    JUnit. Scan every document completely so an early failure cannot hide an
    unreadable, malformed, or oversized input later in the requested set.
    """
    if not paths:
        raise ValueError("at least one JUnit input is required")
    failed = False
    for raw in paths:
        read_report = Report()
        text = safe_read_text(Path(raw), read_report)
        if text is None:
            raise ValueError(f"cannot read JUnit {raw}: {'; '.join(read_report.not_found)}")
        # The shared reader tolerates truncation for text triage; saved XML must
        # be complete even if a valid document happens to fit before the limit.
        if any(line.startswith("input truncated (") for line in read_report.found):
            raise ValueError(f"JUnit input exceeds {MAX_READ_BYTES} bytes: {raw}")
        try:
            root = parse_junit_document(text.encode("utf-8"))
            for _, _, outcomes in _junit_observations(root):
                failed = any(kind in ("failure", "error") for kind, _ in outcomes) or failed
        except ValueError as exc:
            raise ValueError(f"invalid JUnit {raw}: {exc}") from exc
    return failed


def _digest_failure_detail(elem: ET.Element, width: int) -> str:
    msg = redact_text(sanitize_report_text((elem.attrib.get("message") or "").strip()))
    body = redact_text(sanitize_report_text((elem.text or "").strip()))
    if msg:
        raw = f"{msg} | {body}" if body else msg
    else:
        raw = body
    return _digest_collapse(raw, width)


def junit_timing(root: ET.Element, *, limit: int = 20) -> dict:
    """Summarize measured testcase seconds, not wall-clock time.

    Missing/invalid durations are not zeros. Keep reports separate so matrix
    jobs and retries cannot be mistaken for one serial run. Suite durations
    are not added to cases (nested suites may count the same time twice).
    """
    import math

    if root.tag.split("}")[-1] not in ("testsuite", "testsuites"):
        raise ValueError("unsupported JUnit root")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("timing limit must be between 1 and 100")
    timed, classes, parameterized = [], {}, {}
    total = missing = invalid = fast = 0
    for case in _bounded_xml_iter(root):
        if case.tag.split("}")[-1] != "testcase":
            continue
        total += 1
        value = case.get("time")
        if value is None:
            missing += 1
            continue
        try:
            seconds = float(value)
            if not math.isfinite(seconds) or not 0 <= seconds <= 1e12:
                raise ValueError("invalid duration")
        except (ValueError, OverflowError):
            invalid += 1
            continue
        # Redact before returning names to a saved report or an agent.
        classname = redact_text(sanitize_report_text(case.get("classname") or "(unknown)"))
        label = redact_text(sanitize_report_text(_junit_case_label(case)))
        timed.append({"case": label[:500], "seconds": seconds})
        classes.setdefault(classname[:500], []).append(seconds)
        # A pytest-style parameterized display name is an observational group,
        # not an identity or proof that two checks are interchangeable.
        raw_class = (case.get("classname") or "").strip()
        name = (case.get("name") or "").strip()
        match = re.fullmatch(r"(test_\w+)\[.*\]", name, flags=re.DOTALL)
        if raw_class and match:
            parameterized.setdefault((raw_class, match.group(1)), []).append(seconds)
        fast += seconds < 0.01
    timed.sort(key=lambda row: (-row["seconds"], row["case"]))
    class_rows = [{"classname": name, "cases": len(values), "seconds": math.fsum(values)}
                  for name, values in classes.items()]
    class_rows.sort(key=lambda row: (-row["seconds"], row["classname"]))
    group_rows = [
        {"test": redact_text(sanitize_report_text(f"{classname}::{name}"))[:500],
         "cases": len(values), "seconds": math.fsum(values)}
        for (classname, name), values in parameterized.items()
    ]
    group_rows.sort(key=lambda row: (-row["seconds"], row["test"]))
    return {
        "cases": total, "timed_cases": len(timed), "missing_duration": missing,
        "invalid_duration": invalid, "under_10ms": fast,
        "case_seconds": math.fsum(row["seconds"] for row in timed) if timed else None,
        "complete": total > 0 and len(timed) == total,
        "slow_cases": timed[:limit], "slow_classes": class_rows[:limit],
        "slow_parameterized_groups": group_rows[:limit],
    }


def _digest_junit_summary(
    name: str, data: bytes, width: int, failures: list[str],
    collection_failures: list[str], timing_records: list[dict] | None = None,
) -> str:
    root = parse_junit_document(data)
    totals: collections.Counter[str] = collections.Counter()
    pending, pending_collection = [], []
    for tag, element, outcomes in _junit_observations(root):
        if tag == "testcase":
            totals["tests"] += 1
            totals["skipped"] += any(kind == "skipped" for kind, _ in outcomes)
            for kind, node in outcomes:
                if kind == "skipped":
                    continue
                totals[kind + "s"] += 1
                title = _junit_case_label(element)
                detail = _digest_failure_detail(node, width)
                pending.append(f"FAIL {name} {title}: {detail}")
        else:
            for _, node in outcomes:
                totals["collection_errors"] += 1
                title = _digest_collapse(redact_text(sanitize_report_text(element.get("name") or "(unnamed suite)")), width)
                detail = _digest_failure_detail(node, width)
                pending_collection.append(f"FAIL {name} [collection] {title}: {detail}")
    # Do not publish partial counts or timing after an invalid document.
    if timing_records is not None:
        timing_records.append({"report": name, **junit_timing(root)})
    failures.extend(pending)
    collection_failures.extend(pending_collection)
    summary = (
        f"junit {name}: tests={totals['tests']} failures={totals['failures']} "
        f"errors={totals['errors']} skipped={totals['skipped']}"
    )
    if totals["collection_errors"]:
        summary += f" collection_errors={totals['collection_errors']}"
    return summary


def _digest_browser_evidence(name: str, doc: dict, width: int, failures: list[str]) -> str:
    """Read BTK v2 outcome facts, without executing its plan or trusting totals."""
    shots, summary = doc.get("shots"), doc.get("summary")
    if not isinstance(shots, list) or not shots or not isinstance(summary, dict):
        raise ValueError("invalid btk-evidence-gif/2 shots or summary")
    counts = {"pass": 0, "fail": 0}
    pending = []
    for index, shot in enumerate(shots):
        if not isinstance(shot, dict) or shot.get("status") not in ("pass", "fail"):
            raise ValueError("invalid btk-evidence-gif/2 shot status")
        counts[shot["status"]] += 1
        if shot["status"] == "fail":
            detail = json.dumps({"shot": shot.get("label", index),
                                 "url": shot.get("url"), "errors": shot.get("errors", [])},
                                ensure_ascii=False)
            pending.append(f"FAIL {name} " + _digest_collapse(redact_text(detail), width))
    if any(type(summary.get(k)) is not int or summary[k] != n for k, n in counts.items()):
        raise ValueError("btk-evidence-gif/2 summary disagrees with shots")
    failures.extend(pending)
    commit = _digest_collapse(redact_text(str(doc.get("commit") or "unknown")), width)
    return (f"browser {name}: pass={counts['pass']} fail={counts['fail']} "
            f"commit={commit}")


def _digest_receipt(name: str, data: bytes, keys: Sequence[str], width: int,
                    evidence_failures: list[str] | None = None) -> str:
    try:
        doc = json.loads(data)
    except ValueError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc
    if not isinstance(doc, dict):
        return f"json {name}: {type(doc).__name__}"
    if doc.get("schema") == "btk-evidence-gif/2" and evidence_failures is not None:
        return _digest_browser_evidence(name, doc, width, evidence_failures)
    picked = {k: doc[k] for k in keys if k in doc}
    payload = redact_text(json.dumps(picked, ensure_ascii=False, sort_keys=False))
    return f"json {name}: " + _digest_collapse(payload, width * 2)


def digest(
    sources: Sequence[str],
    *,
    width: int = 240,
    limit: int = 20,
    json_patterns: Sequence[str] = DIGEST_DEFAULT_JSON,
    keys: Sequence[str] = DIGEST_DEFAULT_KEYS,
    max_bytes: int = DIGEST_DEFAULT_MAX_BYTES,
    list_members: bool = False,
    timing_records: list[dict] | None = None,
) -> tuple[list[str], int, int]:
    """Summarize CI artifact zips/directories without extracting (see ``digest`` subcommand)."""
    lines: list[str] = []
    failures: list[str] = []
    evidence_failures: list[str] = []
    collection_failures: list[str] = []
    problems = 0
    other: collections.Counter[str] = collections.Counter()
    skipped: list[str] = []
    listed: list[str] = []
    for source in sources:
        for member_name, data, size in _digest_members(source, max_bytes):
            label = (
                member_name
                if len(sources) == 1
                else f"{os.path.basename(source)}:{member_name}"
            )
            if data is None:
                skipped.append(f"{label} ({size} bytes)")
                problems += 1
                continue
            base = os.path.basename(member_name)
            try:
                if member_name.lower().endswith(".xml"):
                    lines.append(_digest_junit_summary(label, data, width, failures,
                                                       collection_failures, timing_records))
                elif member_name.lower().endswith(".json") and any(
                    fnmatch.fnmatch(base, pattern) for pattern in json_patterns
                ):
                    lines.append(_digest_receipt(label, data, keys, width, evidence_failures))
                else:
                    ext = os.path.splitext(member_name)[1].lower() or "(none)"
                    other[ext] += 1
                    listed.append(label)
            except ValueError as exc:
                lines.append(f"problem {label}: {exc}")
                problems += 1
    all_failures = failures + collection_failures + evidence_failures
    shown = all_failures[:limit]
    lines.extend(shown)
    if len(all_failures) > len(shown):
        lines.append(
            f"... {len(all_failures) - len(shown)} more failing record(s); raise --limit"
        )
    if other:
        lines.append(
            "other: " + ", ".join(f"{ext}×{n}" for ext, n in sorted(other.items()))
        )
    if list_members:
        lines.extend(f"  {item}" for item in listed)
    if skipped:
        lines.append("skipped (over --max-bytes): " + ", ".join(skipped))
    lines.append(f"failing testcases: {len(failures)}")
    lines.append(f"unverifiable inputs: {problems}")
    if collection_failures:
        lines.append(f"collection errors: {len(collection_failures)}")
    if evidence_failures:
        lines.append(f"failing browser shots: {len(evidence_failures)}")
    return lines, len(all_failures), problems


def build_digest_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="err-o-roadrunner digest",
        description="Digest CI artifact zips/directories without extracting to disk.",
    )
    parser.add_argument(
        "sources",
        nargs="+",
        help="zip file, directory, or .xml/.json file",
    )
    parser.add_argument(
        "--width",
        type=int,
        default=240,
        help="characters kept per failure message (default 240)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="failing records printed (default 20)",
    )
    parser.add_argument(
        "--json",
        action="append",
        dest="json_patterns",
        metavar="GLOB",
        help="JSON member basename pattern to summarize (repeatable)",
    )
    parser.add_argument(
        "--keys",
        default=",".join(DIGEST_DEFAULT_KEYS),
        help="comma-separated JSON fields to keep",
    )
    parser.add_argument(
        "--max-bytes",
        type=int,
        default=DIGEST_DEFAULT_MAX_BYTES,
        help="skip members larger than this",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        dest="list_members",
        help="also name the uncategorized members",
    )
    parser.add_argument("--timing-json", type=Path, metavar="PATH",
                        help="save per-JUnit measured case times and slowest classes/cases")
    return parser


def run_digest(argv: Sequence[str] | None = None) -> int:
    parser = build_digest_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        if code in (0, None):
            return EXIT_OK
        return EXIT_USAGE
    timing_records = [] if args.timing_json is not None else None
    try:
        lines, failing, problems = digest(
            args.sources,
            width=args.width,
            limit=args.limit,
            json_patterns=tuple(args.json_patterns or DIGEST_DEFAULT_JSON),
            keys=tuple(k for k in args.keys.split(",") if k),
            max_bytes=args.max_bytes,
            list_members=args.list_members,
            timing_records=timing_records,
        )
        if timing_records is not None:
            payload = {"schema": "erroroadrunner-junit-timing/1",
                       "unit": "seconds", "scope": "reported_testcase_durations_not_wall_clock",
                       "complete": bool(timing_records) and not problems and all(r["complete"] for r in timing_records),
                       "unverifiable_inputs": problems, "reports": timing_records}
            # Refuse to overwrite an existing file (including an input report).
            with args.timing_json.open("x", encoding="utf-8") as out:
                json.dump(payload, out, ensure_ascii=False, indent=2, allow_nan=False)
                out.write("\n")
    except (OSError, zipfile.BadZipFile) as exc:
        print(f"triage digest: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except FileNotFoundError as exc:
        print(f"triage digest: {exc}", file=sys.stderr)
        return EXIT_USAGE
    print("\n".join(lines))
    if problems:
        return EXIT_USAGE
    return EXIT_DIGEST_FAILURES if failing else EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="err-o-roadrunner",
        description="Read-only triage after a failure (stdlib only, no network).",
    )
    parser.add_argument(
        "error_text", nargs="*", metavar="ERROR",
        help="Error text to analyze directly; quote multiline text or use -- before text beginning with a dash.",
    )
    parser.add_argument(
        "--exit-code",
        type=int,
        default=None,
        help="Process exit code from the failed command.",
    )
    parser.add_argument(
        "--paste", action="store_true",
        help="Read pasted error text from stdin until EOF (Ctrl-D on Unix, Ctrl-Z then Enter on Windows).",
    )
    parser.add_argument(
        "--stderr",
        metavar="PATH",
        help='Stderr capture file, or "-" for stdin (after other flags).',
    )
    parser.add_argument(
        "--log",
        metavar="PATH",
        help="Log file path (same safety rules as --stderr).",
    )
    parser.add_argument(
        "--actions-log",
        metavar="PATH",
        help="Downloaded GitHub Actions job log (same safety rules as --stderr).",
    )
    parser.add_argument(
        "--junit",
        action="append",
        default=[],
        metavar="PATH",
        help="JUnit XML file (repeatable).",
    )
    parser.add_argument(
        "--test-events",
        action="append",
        default=[],
        metavar="PATH",
        help="JSON lines from `flutter test --machine` or `dart test --reporter json` (repeatable).",
    )
    parser.add_argument(
        "--project-root",
        metavar="DIR",
        default=".",
        help="Directory for lock-file detection (default: current directory).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    help="show the version and exit")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    else:
        argv = list(argv)
    if argv and argv[0] == "digest":
        return run_digest(argv[1:])
    return run_triage(argv)


def run_triage(argv: Sequence[str] | None = None) -> int:
    """Analyze supplied evidence without dispatching monitoring or squads."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        if code in (0, None):
            return EXIT_OK
        return EXIT_USAGE

    if sum((bool(args.error_text), args.stderr is not None, args.paste)) > 1:
        print("error: choose only one of direct error text, --stderr, or --paste", file=sys.stderr)
        return EXIT_USAGE
    if args.paste and sys.stdin.isatty():
        print("Paste the error, then press Ctrl-D (Unix) or Ctrl-Z and Enter (Windows).", file=sys.stderr, flush=True)
    report = Report()
    stderr_text = (strip_terminal_controls(" ".join(args.error_text))
                   if args.error_text else read_stream_arg("-" if args.paste else args.stderr, report, "stderr"))
    log_text = read_stream_arg(args.log, report, "log")
    actions_log_text = read_stream_arg(args.actions_log, report, "actions-log")

    root: Path | None
    try:
        root = Path(args.project_root).resolve()
        if not root.is_dir():
            report.add_not_found(f"project root: {args.project_root}")
            root = None
    except OSError:
        report.add_not_found(f"project root: {args.project_root}")
        root = None

    main_report = triage(
        exit_code=args.exit_code,
        stderr_text=stderr_text,
        log_text=log_text,
        actions_log_text=actions_log_text,
        junit_paths=args.junit,
        project_root=root,
        test_events_paths=args.test_events,
    )
    if args.error_text and stderr_text and not _has_python_failure_signal(stderr_text):
        candidate = python_exception_candidate(stderr_text)
        if candidate:
            main_report.add_hint(f"possible Python exception (single line; language unconfirmed): {candidate}")
    main_report.extend(report)

    for line in main_report.lines():
        print(line)

    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
