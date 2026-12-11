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

import math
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
