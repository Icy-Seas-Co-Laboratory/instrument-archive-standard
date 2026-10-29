"""Identity and path helpers shared by archive writers and validators."""
from __future__ import annotations

from .config import Config


def check_identity_history(current: Config, previous: Config) -> None:
    """An existing device or installation UUID must never change its identity."""
    devices = {str(i.device_uuid): i for i in previous.instruments}
    installations = {str(i.installation_uuid): str(i.device_uuid) for i in previous.instruments}
    for instrument in current.instruments:
        device = str(instrument.device_uuid)
        if device in devices:
            old = devices[device]
            for field in ("serial_number", "manufacturer", "model"):
                if getattr(old, field) is not None and getattr(old, field) != getattr(instrument, field):
                    raise ValueError(f"Device {device} changed {field}; assign a new device and installation UUID")
        installation = str(instrument.installation_uuid)
        if installation in installations and installations[installation] != device:
            raise ValueError("An installation UUID cannot be reassigned to another device")
    if str(current.archive.deployment_uuid) != str(previous.archive.deployment_uuid):
        raise ValueError("Deployment UUID cannot change within an archive")
