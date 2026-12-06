"""Scalar temporal evaluation without filtering away scientifically important samples.

Callers supply the immediate observations on each side of a request. In
particular, QC failures must never be removed before finding those neighbors.
"""

from __future__ import annotations

from decimal import Decimal
import math
from numbers import Real
from typing import Any, Mapping


def seconds_ns(seconds: float | int | str) -> int:
    """Convert a declared number of seconds without binary float rounding."""
    value = Decimal(str(seconds)) * 1_000_000_000
    if not value.is_finite() or value != value.to_integral_value():
        raise ValueError("seconds must be finite and represent whole nanoseconds")
    return int(value)


def _get(config: Any, key: str, default: Any = None) -> Any:
    return config.get(key, default) if isinstance(config, Mapping) else getattr(config, key, default)


def _exceeds_limit(elapsed_ns: int, seconds: float | None) -> bool:
    return seconds is not None and elapsed_ns > Decimal(str(seconds)) * 1_000_000_000


def _references(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    fields = ("segment_uuid", "record_id", "sample_id", "config_digest", "calibration_revision")
    return [{key: row.get(key) for key in fields} for row in rows]


def evaluate(
    channel: str,
    timestamp_ns: int,
    config: Any,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    *,
    units: str | None,
    latest: bool = False,
) -> dict[str, Any]:
    """Evaluate an instant using immediate event-time neighbors.

    ``before`` is the latest actual sample at or before the instant; ``after``
    is the earliest sample strictly after it. Duplicate times are resolved by
    greatest acquisition number by the storage layer. A nearest tie selects
    the preceding sample. Linear, circular, and nearest evaluation refuse a
    bracket whose endpoints have different configuration revisions. Previous
    holds the preceding actual sample using that sample's revision policy.
    """
    method = "latest" if latest else _get(config, "method", "none")
    allowed = _get(config, "allowed_qc_flags", [1, 2])
    result: dict[str, Any] = {
        "channel": channel,
        "value": None,
        "units": units,
        "timestamp_ns": timestamp_ns,
        "source_timestamps_ns": [],
        "source_records": [],
        "method": method,
        "status": "unavailable",
        "qc": 9 if before is None and after is None else None,
        "data_gap": before is None and after is None,
        "usable": False,
        "reason": "no_observations",
        "age_seconds": None,
    }

    def sources(rows: list[dict[str, Any]]) -> None:
        result["source_timestamps_ns"] = [row["event_time_ns"] for row in rows]
        result["source_records"] = _references(rows)
        # QARTOD missing has precedence over fail, suspect, not evaluated, pass.
        result["qc"] = max(row["qc"] for row in rows)
        if rows:
            result["units"] = rows[0].get("units", units)

    def usable(rows: list[dict[str, Any]]) -> bool:
        sources(rows)
        if any(row.get("value") is None or row["qc"] == 9 or
               (isinstance(row.get("value"), Real) and not math.isfinite(row["value"]))
               for row in rows):
            result["reason"] = "missing_value"
            return False
        if any(row["qc"] not in allowed for row in rows):
            result["reason"] = "qc_rejected"
            return False
        if len({row.get("config_digest") for row in rows}) > 1:
            result["reason"] = "configuration_revision_boundary"
            return False
        return True

    if before is not None and (latest or before["event_time_ns"] == timestamp_ns):
        accepted = usable([before])
        result["value"] = before.get("value")
        result["status"] = "observed"
        result["method"] = "latest" if latest else "exact"
        result["usable"] = accepted
        result["reason"] = None if accepted else result["reason"]
        if latest:
            age = timestamp_ns - before["event_time_ns"]
            result["age_seconds"] = age / 1_000_000_000
            maximum = _get(config, "max_age_seconds")
            if _exceeds_limit(age, maximum):
                result.update(status="stale", usable=False, reason="maximum_age_exceeded", data_gap=True)
        return result

    if latest or method == "none":
        result["reason"] = "no_preceding_observation" if latest else "no_exact_observation"
        return result

    if method in ("nearest", "previous"):
        if method == "nearest" and before and after and before.get("config_digest") != after.get("config_digest"):
            sources([before, after])
            result["reason"] = "configuration_revision_boundary"
            return result
        candidates = [before] if method == "previous" else [row for row in (before, after) if row]
        candidates = [row for row in candidates if row is not None]
        if not candidates:
            result["reason"] = "no_preceding_observation" if method == "previous" else "no_observations"
            return result
        chosen = min(candidates, key=lambda row: abs(row["event_time_ns"] - timestamp_ns))
        if not usable([chosen]):
            return result
        distance = abs(chosen["event_time_ns"] - timestamp_ns)
        limit_key = "max_age_seconds" if method == "previous" else "max_distance_seconds"
        maximum = _get(config, limit_key)
        if _exceeds_limit(distance, maximum):
            result["reason"] = "maximum_age_exceeded" if method == "previous" else "maximum_distance_exceeded"
            result.update(data_gap=True, qc=9)
            return result
        result.update(value=chosen["value"], status="held" if method == "previous" else "observed", usable=True, reason=None)
        if method == "previous":
            result["age_seconds"] = distance / 1_000_000_000
        return result

    if method not in ("linear", "circular_linear"):
        raise ValueError(f"unsupported interpolation method: {method}")
    if before is None or after is None:
        result["reason"] = "not_bracketed"
        return result
    rows = [before, after]
    if not usable(rows):
        return result
    gap = after["event_time_ns"] - before["event_time_ns"]
    maximum = _get(config, "max_gap_seconds")
    if _exceeds_limit(gap, maximum):
        result["reason"] = "maximum_gap_exceeded"
        result.update(data_gap=True, qc=9)
        return result
    values = [row["value"] for row in rows]
    if any(not isinstance(value, Real) or isinstance(value, bool) for value in values):
        result["reason"] = "scalar_numeric_values_required"
        return result
    left, right = values
    fraction = (timestamp_ns - before["event_time_ns"]) / gap
    if method == "circular_linear":
        period = _get(config, "period", 360.0)
        left, right = left % period, right % period
        difference = (right - left + period / 2) % period - period / 2
        value = (left + fraction * difference) % period
    else:
        # A convex weighted sum avoids overflow in right-left when finite
        # endpoints have large magnitudes and opposite signs.
        value = (1 - fraction) * left + fraction * right
    if not math.isfinite(value):
        result["reason"] = "nonfinite_interpolation_result"
        return result
    result.update(value=value, status="interpolated", usable=True, reason=None)
    return result
