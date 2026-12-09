"""Small, dependency-free helpers for interpreting directly supplied errors."""
from __future__ import annotations

import builtins
import re


def python_exception_candidate(text: str) -> str | None:
    """Return a conservative candidate for a single-line built-in exception."""
    match = re.fullmatch(r"([A-Za-z_][A-Za-z_0-9]*):\s*([^\n]*)", text.strip())
    if match is None:
        return None
    name, message = match.groups()
    candidate = getattr(builtins, name, None)
    if not isinstance(candidate, type) or not issubclass(candidate, BaseException):
        return None
    return f"{name}: {message[:400]}"


_RICHNESS_KEYS = (
    "junit pytest exception type",
    "junit dart error (first)",
    "junit collection error (first)",
    "junit system-err (first line)",
    "junit testcase classname (first)",
    "junit playwright error",
    "junit collection import mismatch",
)

def report_richness(lines):
    """Assess existing FOUND lines, not the cause or correctness of a failure.

    A failure/error marker is required; each distinct recognized evidence key
    counts once. Keep key order stable for saved graph and corpus receipts.
    """
    found = [line for line in lines if line.startswith("FOUND:")]
    keys = [key for key in _RICHNESS_KEYS if any(key in line for line in found)]
    has_failure = any("junit failures" in line or "junit errors" in line for line in found)
    classification = "unknown"
    if has_failure and keys:
        classification = "well_handled" if len(keys) >= 2 else "partial"
    return {"classification": classification, "found_keys": keys}
