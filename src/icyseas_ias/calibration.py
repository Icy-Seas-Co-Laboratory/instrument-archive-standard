"""Small explicit calibration transforms with device and time applicability."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from .transformations import calibrate_scalar
from .config import Channel
from .timeutil import parse_ns


def apply(value: Any, channel: Channel, device_uuid: UUID | str,
          event_time_ns: int | None) -> tuple[Any, str | None, list[str]]:
    """Return calibrated value, applied revision, and applicability diagnostics.

    No configured calibration means the native value is returned unchanged.
    An inapplicable calibration produces no derived value; the caller retains
    the native value in the source record/sample provenance.
    """
    calibration = channel.calibration
    if calibration is None:
        return value, None, []
    if calibration.device_uuid != UUID(str(device_uuid)) or calibration.channel_key != channel.key:
        return None, None, ["calibration binding does not match device and channel"]
    if calibration.valid_from is not None or calibration.valid_until is not None:
        if event_time_ns is None:
            return None, None, ["calibration applicability requires an event timestamp"]
        if calibration.valid_from is not None and event_time_ns < parse_ns(calibration.valid_from):
            return None, None, ["event timestamp precedes calibration validity"]
        if calibration.valid_until is not None and event_time_ns >= parse_ns(calibration.valid_until):
            return None, None, ["event timestamp is outside calibration validity"]
    if value is None:
        return None, calibration.revision, []

    def transform(item: Any) -> Any:
        return calibrate_scalar(item, calibration.method, calibration.coefficients)

    try:
        result = [transform(item) for item in value] if isinstance(value, (list, tuple)) else transform(value)
    except (ValueError, OverflowError) as exc:
        return None, None, [str(exc)]
    return result, calibration.revision, []


apply_calibration = apply
