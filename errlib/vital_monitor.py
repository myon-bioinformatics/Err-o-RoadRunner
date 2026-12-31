"""ECG/heartbeat-style vital monitor for error & stall detection (stdlib only).

Watches a numeric vital-sign series (latency, hit rate, frame cadence, etc.)
against a normal band ``[lo, hi]`` and detects:
- high spikes (above ``hi``),
- low drops (below ``lo``), and
- flatlines (consecutive runs with variation <= ``flatline_eps``).

Emits a structured evidence receipt ready for Err-o-RoadRunner triage or
DRAgoWing ``series_figure(..., y_guides=...)`` plotting.
"""

from __future__ import annotations

import hmac
import math
import re
import secrets
import threading
from typing import Any, Dict, Iterable, List, Tuple


def _finite_real(value: Any, name: str) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{name} must be a finite real number")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be a finite real number")
    return out


def evaluate_vitals(
    samples: Iterable[float],
    *,
    lo: float,
    hi: float,
    flatline_window: int | None = 4,
    flatline_eps: float = 1e-9,
    baseline: float | None = None,
) -> Dict[str, Any]:
    """Evaluate a 1D vital series against ``[lo, hi]`` and flatline bounds."""
    if isinstance(samples, (str, bytes)) or not hasattr(samples, "__iter__"):
        raise ValueError("samples must be an iterable of finite real numbers")
    vals = [_finite_real(v, f"samples[{i}]") for i, v in enumerate(samples)]
    if not vals:
        raise ValueError("samples must not be empty")

    lo_f = _finite_real(lo, "lo")
    hi_f = _finite_real(hi, "hi")
    if lo_f >= hi_f:
        raise ValueError("lo must be strictly less than hi")

    if baseline is None:
        base_f = 0.5 * (lo_f + hi_f)
    else:
        base_f = _finite_real(baseline, "baseline")
        if not lo_f <= base_f <= hi_f:
            raise ValueError("baseline must lie within [lo, hi]")

    if flatline_window is not None and (type(flatline_window) is not int or flatline_window < 2):
        raise ValueError("flatline_window must be None or an integer >= 2")
    eps_f = _finite_real(flatline_eps, "flatline_eps")
    if eps_f < 0.0:
        raise ValueError("flatline_eps must be nonnegative")

    high_alerts = [i for i, v in enumerate(vals) if v > hi_f]
    low_alerts = [i for i, v in enumerate(vals) if v < lo_f]

    flatline_spans: List[Tuple[int, int]] = []
    if flatline_window is not None and len(vals) >= flatline_window:
        i = 0
        while i <= len(vals) - flatline_window:
            end = i + flatline_window
            seg = vals[i:end]
            if max(seg) - min(seg) <= eps_f:
                while end < len(vals):
                    ext = vals[i:end + 1]
                    if max(ext) - min(ext) <= eps_f:
                        end += 1
                    else:
                        break
                flatline_spans.append((i, end - 1))
                i = end
            else:
                i += 1

    error_triggered = bool(high_alerts or low_alerts or flatline_spans)
    return {
        "status": "alert" if error_triggered else "ok",
        "error_triggered": error_triggered,
        "high_alerts": high_alerts,
        "low_alerts": low_alerts,
        "flatline_spans": flatline_spans,
        "summary": {
            "count": len(vals),
            "min": min(vals),
            "max": max(vals),
            "mean": sum(vals) / len(vals),
            "latest": vals[-1],
        },
        "y_guides": [lo_f, base_f, hi_f],
    }


WORK_SCHEMA = "erroroadrunner-work-receipt/1"
WORK_SCOPE = "exclusive_elapsed_ns_within_observed_boundaries_not_wall_clock_or_savings"
_WORK_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.:-]{0,127}\Z")
_WORK_COUNTERS = ("calls", "unique_inputs", "repeat_calls", "unknown_input_calls", "capacity_excluded_calls",
                  "exclusive_ns", "repeat_exclusive_ns", "expected_repeat_calls", "expected_repeat_exclusive_ns")


def _work_count(value, name):
    if type(value) is not int or value < 0 or value.bit_length() > 128:
        raise ValueError(f"invalid work observation {name}")
    return value


def _work_sha(value, size, name):
    if value is not None and (not isinstance(value, str) or re.fullmatch(rf"[0-9a-f]{{{size}}}", value) is None):
        raise ValueError(f"invalid work observation {name}")
    return value


class WorkObservation:
    """One attempt's explicit, bounded observations of completed operation calls.

    A producer supplies a static code operation name, the complete input identity
    as bytes (including options/context that affect results), or None if unknown,
    and measured elapsed nanoseconds exclusive of other observed child spans.
    An inclusive clock around a disjoint selected boundary is equivalent within
    that scope. Record completion order, not call-start order. No profiling or
    payload inspection is performed, and elapsed sums are not wall time/savings.
    A repeat is evidence to review, not proof of equivalent outputs or caching safety.
    """

    def __init__(self, *, max_identities=16384, max_operations=128,
                 source_commit_sha=None, execution_identity_sha256=None):
        if type(max_identities) is not int or not 1 <= max_identities <= 100000:
            raise ValueError("max_identities must be 1..100000")
        if type(max_operations) is not int or not 1 <= max_operations <= 1024:
            raise ValueError("max_operations must be 1..1024")
        self._source_commit_sha = _work_sha(source_commit_sha, 40, "source_commit_sha")
        self._execution_identity_sha256 = _work_sha(execution_identity_sha256, 64, "execution_identity_sha256")
        self._max_identities, self._max_operations = max_identities, max_operations
        self._secret = secrets.token_bytes(32)  # Never serialized: opaque, attempt-local identity.
        self._seen = set()
        self._rows = {}
        self._omitted_calls = self._omitted_ns = 0
        self._lock = threading.Lock()

    def record(self, operation: str, input_identity: bytes | None, exclusive_ns: int, *, expected_repeat=False):
        """Record completion; hashes, input bytes, results, and the key are not exported.

        The caller declares intentional repeated work for that completed call. An
        omitted/incomplete key cannot be inferred from timing or call name alone.
        Bounded capacity omits new identities/operations without stopping the run.
        """
        if not isinstance(operation, str) or _WORK_NAME.fullmatch(operation) is None:
            raise ValueError("operation must be a static ASCII code name")
        if input_identity is not None and type(input_identity) is not bytes:
            raise ValueError("input_identity must be explicitly supplied bytes or None")
        elapsed = _work_count(exclusive_ns, "exclusive_ns")
        if type(expected_repeat) is not bool:
            raise ValueError("expected_repeat must be a bool")
        identity = None if input_identity is None else (operation, hmac.digest(self._secret, input_identity, "sha256"))
        with self._lock:
            if operation not in self._rows:
                if len(self._rows) == self._max_operations:
                    self._omitted_calls += 1
                    self._omitted_ns += elapsed
                    return
                self._rows[operation] = dict.fromkeys(_WORK_COUNTERS, 0)
            row = self._rows[operation]
            row["calls"] += 1
            row["exclusive_ns"] += elapsed
            if identity is None:
                row["unknown_input_calls"] += 1
            elif identity in self._seen:
                row["repeat_calls"] += 1
                row["repeat_exclusive_ns"] += elapsed
                if expected_repeat:
                    row["expected_repeat_calls"] += 1
                    row["expected_repeat_exclusive_ns"] += elapsed
            elif len(self._seen) == self._max_identities:
                row["capacity_excluded_calls"] += 1
            else:
                self._seen.add(identity)
                row["unique_inputs"] += 1

    def receipt(self) -> dict:
        """Return aggregate evidence for this one observed attempt, not a cross-run ledger.

        An optional existing execution-identity file SHA identifies the caller's
        receipt (not revalidated here). No input digest, body, output, or secret
        appears in the exported document. Complete means every recorded call had
        an identity and capacity, not that every call in the process was observed.
        """
        with self._lock:
            rows = [{"operation": name, **row} for name, row in self._rows.items()]
            omitted, omitted_ns = self._omitted_calls, self._omitted_ns
        rows.sort(key=lambda row: (-(row["repeat_exclusive_ns"] - row["expected_repeat_exclusive_ns"]), row["operation"]))
        return {"schema": WORK_SCHEMA, "scope": WORK_SCOPE,
                "source_commit_sha": self._source_commit_sha,
                "execution_identity_sha256": self._execution_identity_sha256,
                "identity_limit": self._max_identities, "operation_limit": self._max_operations,
                "complete": bool(rows) and not omitted and all(not (row["unknown_input_calls"] or row["capacity_excluded_calls"]) for row in rows),
                "omitted_operation_calls": omitted, "omitted_operation_exclusive_ns": omitted_ns,
                "operations": rows}


def validate_work_receipt(doc: dict) -> None:
    """Check the aggregate receipt's range, arithmetic and bounded shape, not the producer's identity assertion."""
    fields = {"schema", "scope", "source_commit_sha", "execution_identity_sha256", "complete",
              "identity_limit", "operation_limit", "omitted_operation_calls", "omitted_operation_exclusive_ns", "operations"}
    if (not isinstance(doc, dict) or set(doc) != fields or doc["schema"] != WORK_SCHEMA
            or doc["scope"] != WORK_SCOPE or type(doc["complete"]) is not bool):
        raise ValueError("invalid work observation receipt shape or scope")
    _work_sha(doc["source_commit_sha"], 40, "source_commit_sha")
    _work_sha(doc["execution_identity_sha256"], 64, "execution_identity_sha256")
    omitted = _work_count(doc["omitted_operation_calls"], "omitted_operation_calls")
    omitted_ns = _work_count(doc["omitted_operation_exclusive_ns"], "omitted_operation_exclusive_ns")
    rows = doc["operations"]
    identity_limit = _work_count(doc["identity_limit"], "identity_limit")
    operation_limit = _work_count(doc["operation_limit"], "operation_limit")
    if (not 1 <= identity_limit <= 100000 or not 1 <= operation_limit <= 1024 or not isinstance(rows, list)
            or len(rows) > operation_limit or (omitted and len(rows) != operation_limit) or (not omitted and omitted_ns)):
        raise ValueError("invalid work observation operations, capacity or omitted duration")
    seen = set()
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {"operation", *_WORK_COUNTERS}
                or not isinstance(row["operation"], str) or _WORK_NAME.fullmatch(row["operation"]) is None
                or row["operation"] in seen):
            raise ValueError("invalid or repeated work observation operation")
        seen.add(row["operation"])
        for key in _WORK_COUNTERS:
            _work_count(row[key], key)
        if (not row["calls"] or row["calls"] != row["unique_inputs"] + row["repeat_calls"] + row["unknown_input_calls"] + row["capacity_excluded_calls"]
                or (row["repeat_calls"] and not row["unique_inputs"])
                or not row["expected_repeat_calls"] <= row["repeat_calls"]
                or not row["expected_repeat_exclusive_ns"] <= row["repeat_exclusive_ns"] <= row["exclusive_ns"]
                or (not row["repeat_calls"] and row["repeat_exclusive_ns"])
                or (not row["expected_repeat_calls"] and row["expected_repeat_exclusive_ns"])
                or (row["expected_repeat_calls"] == row["repeat_calls"] and row["expected_repeat_exclusive_ns"] != row["repeat_exclusive_ns"])):
            raise ValueError("work observation counts or durations disagree")
    identities = sum(row["unique_inputs"] for row in rows)
    if identities > identity_limit or (any(row["capacity_excluded_calls"] for row in rows) and identities != identity_limit):
        raise ValueError("work observation identity capacity disagrees with counts")
    if doc["complete"] != (bool(rows) and not omitted and all(not (row["unknown_input_calls"] or row["capacity_excluded_calls"]) for row in rows)):
        raise ValueError("work observation completeness disagrees with omitted calls")
