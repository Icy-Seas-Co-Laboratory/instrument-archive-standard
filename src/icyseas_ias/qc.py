"""Sample-local retrieval QC, plus the read-compatible v0.1 causal processor.

History follows acquisition order, including missing observations. Replay prior
values through ``evaluate`` to reconstruct identical state after a restart.
"""
from __future__ import annotations

from collections import deque
import math
from numbers import Real
from typing import Any

from .config import Channel, NUMERIC_TYPES

PASS, NOT_EVALUATED, SUSPECT, FAIL, MISSING = 1, 2, 3, 4, 9


def aggregate(results: dict[str, dict[str, Any]]) -> int:
    flags = [result["flag"] for result in results.values()]
    for flag in (MISSING, FAIL, SUSPECT, NOT_EVALUATED):
        if flag in flags:
            return flag
    return PASS


def _result(flag: int, reason: str | None = None) -> dict[str, Any]:
    return {"flag": flag, "reason": reason}


def _finite(value: Any) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


def evaluate_sample(channel: Channel, value: Any) -> tuple[int, dict[str, dict[str, Any]]]:
    """Evaluate a single parsed value without retaining any temporal state.

    This is the IAS v0.2 retrieval adapter. Frozen channel configuration selects
    the bounds. Rate, flatline, drift, and correction policies do not participate.
    Arrays report the most severe element result; absent/nonfinite values are
    explicitly missing. No sampling frequency or physical bound is inferred.
    """
    numeric = channel.value_type in NUMERIC_TYPES or channel.value_type.endswith('_array')
    values = list(value) if isinstance(value, (list, tuple)) else [value]
    missing = value is None or (numeric and (not values or any(not _finite(item) for item in values)))
    results = {'missing': _result(MISSING if missing else PASS, 'missing or invalid value' if missing else None)}
    if channel.qc.status == 'not_evaluated':
        results['scientific_review'] = _result(NOT_EVALUATED, 'scientific QC not configured or validated')
    bounds = channel.qc.gross_range
    if numeric and bounds:
        if missing:
            results['gross_range'] = _result(NOT_EVALUATED, 'value is missing')
        elif any(item < bounds.fail[0] or item > bounds.fail[1] for item in values):
            results['gross_range'] = _result(FAIL, 'outside fail bounds')
        elif bounds.suspect and any(item < bounds.suspect[0] or item > bounds.suspect[1] for item in values):
            results['gross_range'] = _result(SUSPECT, 'outside suspect bounds')
        else:
            results['gross_range'] = _result(PASS)
    return aggregate(results), results


class QCProcessor:
    """One processor per ingestion pipeline, shared across segment rotations."""

    def __init__(self) -> None:
        self._history: dict[str, deque[tuple[int | None, Any]]] = {}

    def evaluate(self, channel: Channel, value: Any, event_time_ns: int | None
                 ) -> tuple[int, dict[str, dict[str, Any]]]:
        numeric = channel.value_type in NUMERIC_TYPES
        is_missing = value is None or (numeric and not _finite(value))
        if isinstance(value, (list, tuple)):
            is_missing = not value or any(not _finite(item) for item in value)
        results = {"missing": _result(MISSING if is_missing else PASS, "missing or invalid value" if is_missing else None)}
        if channel.qc.status == "not_evaluated":
            results["scientific_review"] = _result(NOT_EVALUATED, "scientific QC not configured or validated")
        if not numeric:
            return aggregate(results), results

        window_size = channel.qc.flatline.window if channel.qc.flatline else 2
        history = self._history.setdefault(channel.key, deque(maxlen=max(2, window_size)))
        gross = channel.qc.gross_range
        if gross:
            if is_missing:
                results["gross_range"] = _result(NOT_EVALUATED, "value is missing")
            elif value < gross.fail[0] or value > gross.fail[1]:
                results["gross_range"] = _result(FAIL, "outside fail bounds")
            elif gross.suspect and (value < gross.suspect[0] or value > gross.suspect[1]):
                results["gross_range"] = _result(SUSPECT, "outside suspect bounds")
            else:
                results["gross_range"] = _result(PASS)

        rate = channel.qc.rate_of_change
        if rate:
            prior = history[-1] if history else None
            if is_missing or prior is None or not _finite(prior[1]) or prior[0] is None or event_time_ns is None:
                results["rate_of_change"] = _result(NOT_EVALUATED, "requires consecutive finite values and event times")
            elif event_time_ns <= prior[0]:
                results["rate_of_change"] = _result(NOT_EVALUATED, "nonincreasing event time in acquisition sequence")
            else:
                observed_rate = abs(value - prior[1]) / ((event_time_ns - prior[0]) / 1_000_000_000)
                flag = FAIL if observed_rate > rate.fail else SUSPECT if rate.suspect is not None and observed_rate > rate.suspect else PASS
                results["rate_of_change"] = _result(flag, f"absolute rate {observed_rate:g} units/s" if flag != PASS else None)

        flatline = channel.qc.flatline
        if flatline:
            trailing = [item[1] for item in list(history)[-(flatline.window - 1):]] + [value]
            if len(trailing) < flatline.window or any(not _finite(item) for item in trailing):
                results["flatline"] = _result(NOT_EVALUATED, "insufficient consecutive finite observation history")
            elif max(trailing) - min(trailing) <= flatline.tolerance:
                results["flatline"] = _result(flatline.flag, "trailing window range is within tolerance")
            else:
                results["flatline"] = _result(PASS)
        history.append((event_time_ns, value))
        return aggregate(results), results


QualityControl = QCProcessor
