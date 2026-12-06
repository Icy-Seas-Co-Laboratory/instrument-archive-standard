"""Versioned DPI publisher layouts; profile selection never establishes clock accuracy.

The positional inclinometer profile is an evidence-backed carrier for the
observed ten-field export, not an interpretation of its nine measurement fields.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from uuid import NAMESPACE_URL, uuid5

from .dpi_registry import NativeField, Publisher, PUBLISHERS


@dataclass(frozen=True)
class PublisherProfile:
    id: str
    publisher: Publisher
    source_publisher_name: str
    expected_header: tuple[str, ...]
    semantic_status: str = "source_reported_unvalidated"
    missing_values: tuple[str, ...] = ("", "NA", "NaN")

    @property
    def stream_key(self) -> str:
        return self.publisher.stream_key

    @property
    def fieldnames(self) -> tuple[str, ...]:
        return self.publisher.fieldnames

    @property
    def types(self) -> dict[str, str]:
        return self.publisher.types

    @property
    def instrument_key(self) -> str:
        return PUBLISHERS[self.source_publisher_name].key


PROFILES = {
    f"dpi.{publisher.key}.v1": PublisherProfile(
        f"dpi.{publisher.key}.v1", publisher, directory,
        tuple(publisher.header.split(",")),
    )
    for directory, publisher in PUBLISHERS.items()
}

_incl = PUBLISHERS["Inclinometer Publisher"]
POSITIONAL_INCLINOMETER = PublisherProfile(
    "dpi.inclinometer.01.positional10.v1",
    Publisher(
        _incl.directory, "inclinometer.01.positional10", _incl.role,
        _incl.timestamp_header,
        tuple(NativeField(
            f"field_{index}", f"Source position {index}", "text",
            quantity_kind="unresolved_source_field",
            note="Exact source text at this position; meaning, units and integrity role unresolved.",
        ) for index in range(2, 11)),
    ),
    _incl.directory,
    tuple(_incl.header.split(",")),
    "positional_fields_unresolved",
    (),
)
PROFILES[POSITIONAL_INCLINOMETER.id] = POSITIONAL_INCLINOMETER

# Some SKQS22 Fluorometer 2 files carry the exact Fluorometer 1 heading.
# The folder and width do not establish scattering semantics for those rows.
_fluoro2 = PUBLISHERS["Fluorometer 2 Publisher"]
POSITIONAL_FLUOROMETER_HEADER = PublisherProfile(
    "dpi.fluorometer.02.header_variant7.v1",
    Publisher(_fluoro2.directory, "fluorometer.02.header_variant7", _fluoro2.role,
              _fluoro2.timestamp_header, tuple(NativeField(
                  f"field_{index}", f"Source position {index}", "text",
                  quantity_kind="unresolved_source_field",
                  note="Exact source position under a conflicting publisher heading; identity and meaning unresolved.",
              ) for index in range(2, 8))),
    _fluoro2.directory,
    tuple(PUBLISHERS["Fluorometer 1 Publisher"].header.split(",")),
    "positional_fields_unresolved", (),
)
PROFILES[POSITIONAL_FLUOROMETER_HEADER.id] = POSITIONAL_FLUOROMETER_HEADER

_flow = PUBLISHERS["Flowmeter Publisher"]
DECIMAL_FLOWMETER = PublisherProfile(
    "dpi.flowmeter.01.decimal_export.v1",
    Publisher(_flow.directory, "flowmeter.01.decimal_export", _flow.role,
              _flow.timestamp_header, tuple(NativeField(
                  field.name, field.source_name, "float64", field.units, field.physical,
                  field.quantity_kind,
                  "Source-reported decimal export; units and calibration remain undocumented.",
              ) for field in _flow.fields)),
    _flow.directory, tuple(_flow.header.split(",")),
)
PROFILES[DECIMAL_FLOWMETER.id] = DECIMAL_FLOWMETER


def get_profile(profile_id: str) -> PublisherProfile:
    try:
        return PROFILES[profile_id]
    except KeyError as exc:
        raise ValueError(f"Unknown publisher profile: {profile_id}") from exc


def profile_for_width(publisher_name: str, width: int) -> PublisherProfile | None:
    if publisher_name not in PUBLISHERS:
        return None
    publisher = PUBLISHERS[publisher_name]
    if width == len(publisher.fieldnames):
        return PROFILES[f"dpi.{publisher.key}.v1"]
    if publisher_name == _incl.directory and width == 10:
        return POSITIONAL_INCLINOMETER
    return None


def profile_for_header(publisher_name: str, width: int,
                       headers: tuple[tuple[str, ...], ...]) -> PublisherProfile | None:
    """Recognize an explicit conflicting heading without inferring quantities."""
    if publisher_name == _fluoro2.directory and width == 7:
        if headers == (POSITIONAL_FLUOROMETER_HEADER.expected_header,):
            return POSITIONAL_FLUOROMETER_HEADER
        if headers != (tuple(_fluoro2.header.split(",")),):
            # These same-width layouts have different meanings. Empty,
            # conflicting, or unreviewed headings cannot default to scattering.
            return None
    return profile_for_width(publisher_name, width)


def build_configuration(report: dict, *, deployment_name: str | None = None) -> str:
    """Materialize a deterministic v0.2 registry from selected preflight profiles.

    Multiple layouts of the same publisher share the instrument placeholder but
    have distinct streams/channels. No physical instrument identity is inferred.
    """
    selected = sorted({item["profile_id"] for item in report["files"]
                       if item.get("profile_id") and item["classification"] == "telemetry"})
    if not selected:
        raise ValueError("No supported telemetry profiles selected")
    deployment = deployment_name or report["deployment_name"]
    time_reference = report["time_reference"]
    if time_reference not in {"unresolved", "labview-system", "labview-utc"}:
        raise ValueError("Unknown publisher time representation")
    normalized = time_reference != "unresolved"
    q = lambda value: json.dumps(value, ensure_ascii=False, allow_nan=False)
    def identity(kind: str, key: str = "") -> str:
        return str(uuid5(NAMESPACE_URL, f"urn:icyseas:dpi:{deployment}:{kind}:{key}"))
    lines = [
        "# Versioned publisher profiles. Native bytes and clock uncertainty remain authoritative.",
        "[archive]", 'format = "icyseas-tas"', 'version = "0.2.0"',
        f"deployment_uuid = {q(identity('deployment'))}",
        f"deployment_name = {q(deployment)}", 'platform_name = "ISIIS-DPI"',
        'time_reference = "UTC"', "[archive.metadata]",
        'source_format = "DPI publisher CSV"',
        f"time_interpretation = {q(time_reference)}",
        'native_time_format = "LabVIEW decimal seconds since 1904-01-01"',
        'clock_domain = "publisher_computer_system_clock"',
        'synchronization_status = "unverified_not_GPS_corrected"',
        'gps_correction_applied = false',
        'physical_device_identity_status = "unverified_publisher_placeholders"',
        f"normalized_time_status = {q('system_UTC_representation_unsynchronized' if normalized else 'native_only_representation_unresolved')}",
    ]
    groups: dict[str, list[PublisherProfile]] = {}
    for profile_id in selected:
        profile = get_profile(profile_id)
        groups.setdefault(profile.instrument_key, []).append(profile)
    for instrument_key, profiles in sorted(groups.items()):
        source = PUBLISHERS[profiles[0].source_publisher_name]
        lines += ["", "[[instruments]]", f"key = {q(instrument_key)}",
                  f"device_uuid = {q(identity('publisher', instrument_key))}",
                  f"installation_uuid = {q(identity('installation', instrument_key))}",
                  f"role = {q(source.role)}", "[instruments.metadata]",
                  f"source_publisher = {q(source.directory)}",
                  'identity_status = "publisher_placeholder_not_verified_physical_device"']
        for profile in profiles:
            publisher = profile.publisher
            lines += ["", "[[instruments.streams]]", f"key = {q(profile.stream_key)}",
                      f"uuid = {q(identity('stream', profile.stream_key))}",
                      'clock_id = "labview_acquisition_clock_unverified"',
                      'timestamp_basis = "acquisition"', "[instruments.streams.metadata]",
                      f"profile_id = {q(profile.id)}",
                      f"semantic_status = {q(profile.semantic_status)}",
                      f"original_header = {q(list(profile.expected_header))}",
                      'synchronization_status = "unverified_not_GPS_corrected"',
                      'gps_correction_applied = false',
                      "[instruments.streams.parser]", 'type = "csv"', 'delimiter = ","',
                      'has_header = false', f"fieldnames = {q(profile.fieldnames)}",
                      f"missing_values = {q(profile.missing_values)}",
                      'timestamp_field = "labview_timestamp"', 'timestamp_format = "labview"']
            if normalized:
                lines.append("timestamp_utc_offset_seconds = 0")
            if "received_checksum" in profile.fieldnames:
                lines.append('integrity_equal_fields = ["received_checksum", "computed_checksum"]')
            lines.append("[instruments.streams.parser.types]")
            lines += [f"{name} = {q(kind)}" for name, kind in profile.types.items()]
            for field in publisher.fields:
                lines += ["", "[[instruments.streams.channels]]",
                          f"key = {q(publisher.key + '.' + field.name)}",
                          f"input_field = {q(field.name)}", f"value_type = {q(field.value_type)}",
                          f"physical = {q(field.physical)}", f"description = {q(field.note)}"]
                if field.units is not None:
                    lines.append(f"units = {q(field.units)}")
                lines += ["[instruments.streams.channels.metadata]",
                          f"profile_id = {q(profile.id)}", f"source_column = {q(field.source_name)}",
                          f"semantic_status = {q(profile.semantic_status)}",
                          'calibration_status = "undocumented_no_transformation_applied"',
                          "[instruments.streams.channels.qc]", 'status = "not_evaluated"',
                          "[instruments.streams.channels.interpolation]", 'method = "none"',
                          "allowed_qc_flags = [1, 2]"]
    return "\n".join(lines) + "\n"
