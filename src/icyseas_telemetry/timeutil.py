"""Explicit UTC nanosecond timestamps without floating-point datetime conversion."""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, DecimalException, localcontext

MIN_NS = -(2**63)
MAX_NS = 2**63 - 1
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_ISO = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[Tt ](\d{2}:\d{2}:\d{2})"
    r"(?:\.(\d{1,9}))?([Zz]|[+-]\d{2}:?\d{2})$"
)


def ensure_ns(value: int) -> int:
    """Require the canonical signed 64-bit integer representation."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("timestamp must be an integer number of nanoseconds")
    if not MIN_NS <= value <= MAX_NS:
        raise ValueError("timestamp exceeds signed 64-bit nanosecond range")
    return value


def parse_ns(value: int | str) -> int:
    """Parse canonical integer ns or ISO 8601 with a mandatory UTC offset.

    Fractional seconds may contain up to nine digits. Numeric strings require
    an explicit unit through :func:`numeric_ns`; their unit is never guessed.
    """
    if isinstance(value, int):
        return ensure_ns(value)
    if not isinstance(value, str):
        raise ValueError("timestamp must be integer nanoseconds or ISO 8601 text")
    match = _ISO.fullmatch(value)
    if match is None:
        raise ValueError("timestamp must be ISO 8601 with an explicit UTC offset and at most nine fractional digits")
    date, clock, fraction, offset = match.groups()
    if offset.lower() == "z":
        offset = "+00:00"
    elif ":" not in offset:
        offset = offset[:3] + ":" + offset[3:]
    # fromisoformat permits offsets beyond 23 hours only through normalization
    # in some Python versions; validate the source components explicitly.
    if int(offset[1:3]) > 23 or int(offset[4:6]) > 59:
        raise ValueError("invalid UTC offset")
    dt = datetime.fromisoformat(f"{date}T{clock}{offset}").astimezone(timezone.utc)
    delta = dt - _EPOCH
    seconds = delta.days * 86400 + delta.seconds
    return ensure_ns(seconds * 1_000_000_000 + int((fraction or "").ljust(9, "0")))


def numeric_ns(value: int | float | str | Decimal, unit: str) -> int:
    """Convert an explicitly declared Unix unit, rejecting sub-ns precision."""
    scales = {"s": 1_000_000_000, "ms": 1_000_000, "us": 1000, "ns": 1}
    if unit not in scales or isinstance(value, bool):
        raise ValueError("numeric timestamps require unit s, ms, us, or ns")
    try:
        native = Decimal(str(value))
        with localcontext() as context:
            # Scaling must not round a long decimal token before detecting
            # sub-ns precision. The largest scale contributes nine digits.
            context.prec = max(context.prec, len(native.as_tuple().digits) + 10)
            ns = native * scales[unit]
        if not ns.is_finite() or ns != ns.to_integral_value():
            raise ValueError("timestamp is nonfinite or has sub-nanosecond precision")
        if not MIN_NS <= ns <= MAX_NS:
            raise ValueError("timestamp exceeds signed 64-bit nanosecond range")
        return ensure_ns(int(ns))
    except (DecimalException, TypeError) as exc:
        raise ValueError("invalid numeric timestamp") from exc


def labview_ns(value: str | Decimal, utc_offset_seconds: int = 0) -> int:
    """Convert decimal seconds from 1904-01-01, without float intermediates.

    The offset declares how the recorded clock relates to UTC. Zero declares
    the standard LabVIEW UTC epoch; nonzero offsets require source evidence.
    This normalizes a clock representation, not its synchronization error.
    """
    if isinstance(value, (float, bool)):
        raise ValueError("LabVIEW timestamps require exact decimal text")
    try:
        native = Decimal(value)
        with localcontext() as context:
            context.prec = max(40, len(native.as_tuple().digits) + 20)
            unix_seconds = native - Decimal(2_082_844_800) - Decimal(utc_offset_seconds)
        return numeric_ns(unix_seconds, "s")
    except (DecimalException, TypeError) as exc:
        raise ValueError("invalid LabVIEW timestamp") from exc


def format_ns(value: int) -> str:
    """Format UTC with exactly nine fractional digits, including before 1970."""
    seconds, fraction = divmod(ensure_ns(value), 1_000_000_000)
    dt = _EPOCH + timedelta(seconds=seconds)
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + f".{fraction:09d}Z"


def now_ns() -> int:
    """Return reception/acquisition wall time; never infer device event time."""
    return ensure_ns(time.time_ns())
