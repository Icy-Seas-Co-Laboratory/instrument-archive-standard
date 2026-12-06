"""Declarative mappings for the verified DPI publisher CSV exports.

These are publisher identities, not claims about the identity of physical sensors.
Unknown units and calibration stay unknown. This module performs no source I/O.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from uuid import NAMESPACE_URL, uuid5
from typing import Iterable


@dataclass(frozen=True)
class NativeField:
    name: str
    source_name: str
    value_type: str = "float64"
    units: str | None = None
    physical: bool = False
    quantity_kind: str = "reported_quantity"
    note: str = "Source-reported value; units and calibration undocumented."


@dataclass(frozen=True)
class Publisher:
    directory: str
    key: str
    role: str
    timestamp_header: str
    fields: tuple[NativeField, ...]

    @property
    def stream_key(self) -> str:
        return self.key + ".samples"

    @property
    def fieldnames(self) -> tuple[str, ...]:
        return ("labview_timestamp", *(field.name for field in self.fields))

    @property
    def header(self) -> str:
        return ",".join((self.timestamp_header, *(field.source_name for field in self.fields)))

    @property
    def headers(self) -> tuple[str, ...]:
        return (self.header,)

    @property
    def types(self) -> dict[str, str]:
        return {"labview_timestamp": "text", **{field.name: field.value_type for field in self.fields}}


def _reported(name: str, source_name: str, value_type: str = "float64") -> NativeField:
    return NativeField(name, source_name, value_type)


def _engineering(name: str, source_name: str, units: str) -> NativeField:
    return NativeField(name, source_name, units=units, physical=True,
                       quantity_kind="engineering_quantity",
                       note="Units explicitly documented in source header; calibration undocumented.")


def _text(name: str, source_name: str, *, diagnostic: bool = False) -> NativeField:
    return NativeField(name, source_name, "text", quantity_kind=("integrity_diagnostic" if diagnostic else "reported_attribute"),
                       note="Preserved as text, including leading zeroes and original formatting.")


_CTD_FIELDS = tuple(_reported(name, header) for name, header in (
    ("temperature", "Temperature"), ("conductivity", "Conductivity"),
    ("pressure", "Pressure"), ("depth", "Depth"), ("salinity", "Salinity"),
    ("sound_velocity", "Sound Velocity")))
_CHECKSUM_FIELDS = (_text("received_checksum", "Received Checksum", diagnostic=True),
                    _text("computed_checksum", "Computed Checksum", diagnostic=True))

_PUBLISHERS = (
    Publisher("AD1216 Publisher", "ad1216.01", "analogue_voltage_publisher", "Time", (
        *(_engineering(name, header, "V") for name, header in (
            ("oxygen_voltage", "Raw Oxygen [V]"), ("par_voltage", "Raw PAR [V]"),
            ("ph_voltage", "Raw pH [V]"), ("redox_voltage", "Raw Redox [V]"))),
        *_CHECKSUM_FIELDS)),
    Publisher("Altimeter Publisher", "altimeter.01", "altimeter_publisher", "Timestamp", (
        _reported("altitude", "Altitude"),)),
    Publisher("CTD 1 Publisher", "ctd.01", "ctd_publisher", "Time", _CTD_FIELDS),
    Publisher("CTD 2 Publisher", "ctd.02", "ctd_publisher", "Time", _CTD_FIELDS),
    Publisher("Flowmeter Publisher", "flowmeter.01", "flowmeter_publisher", "Timestamp", (
        _reported("horizontal_speed", "Horizontal Speed", "int64"),
        _reported("vertical_speed", "Vertical Speed", "int64"))),
    Publisher("Fluorometer 1 Publisher", "fluorometer.01", "fluorometer_publisher", "Time", (
        _reported("chlorophyll_wavelength", "Chlorophyll Wavelength", "int64"),
        _reported("chlorophyll_signal", "Chlorophyll", "int64"),
        _reported("fdom_wavelength", "FDOM Wavelenfth", "int64"),
        _reported("fdom_signal", "FDOM", "int64"),
        _reported("phycocyanin_wavelength", "Phycocyanin Wavelength", "int64"),
        _reported("phycocyanin_signal", "Phycocyanin", "int64"))),
    Publisher("Fluorometer 2 Publisher", "fluorometer.02", "scattering_publisher", "Time", (
        NativeField("wavelength_470", "470nm", "int64", "nm", True, "reported_attribute",
                    "Source header states nm; wavelength attribute, not a calibrated scattering measurement."),
        _reported("scattering_470", "470 Scattering", "int64"),
        NativeField("wavelength_532", "532nm", "int64", "nm", True, "reported_attribute",
                    "Source header states nm; wavelength attribute, not a calibrated scattering measurement."),
        _reported("scattering_532", "532 Scattering", "int64"),
        NativeField("wavelength_650", "650nm", "int64", "nm", True, "reported_attribute",
                    "Source header states nm; wavelength attribute, not a calibrated scattering measurement."),
        _reported("scattering_650", "650 Scattering", "int64"))),
    Publisher("GPS Publisher", "gps.01", "navigation_publisher", "Time", (
        _text("message_type", "Message Type"), _text("utc_time_of_day", "UTC DateTime"),
        NativeField("latitude_native", "Latitude", note="Native GPGGA-like coordinate notation; no conversion to decimal degrees applied."),
        _text("latitude_hemisphere", "Latitude Hemisphere"),
        NativeField("longitude_native", "Longitude", note="Native GPGGA-like coordinate notation; no conversion to decimal degrees applied."),
        _text("longitude_hemisphere", "Longitude Hemisphere"),
        _reported("quality", "Quality", "int64"),
        _reported("satellites", "Number of Satellites", "int64"),
        _reported("hdop", "Horizontal Dilution Precision"),
        _reported("antenna_altitude", "Antenna Altitude"),
        _text("antenna_altitude_unit", "Antenna Altitude Unit"),
        _reported("undulation", "Undulation"), _text("undulation_unit", "Undulation Unit"),
        _reported("age", "Age"), _text("age_unit", "Age Unit"),
        _text("station_id", "Station ID"), _text("checksum", "Checksum", diagnostic=True))),
    Publisher("Inclinometer Publisher", "inclinometer.01", "attitude_publisher", "Timestamp", (
        *(_engineering(name, header, units) for name, header, units in (
            ("acceleration_x", "AccelrationX [milliG]", "milliG"),
            ("acceleration_y", "AccelerationY [milliG]", "milliG"),
            ("acceleration_z", "AccelerationZ [milliG]", "milliG"),
            ("roll", "Roll [deg]", "deg"), ("pitch", "Pitch [deg]", "deg"),
            ("temperature", "Temperature [deg C]", "deg C"))),
        *_CHECKSUM_FIELDS)),
)
PUBLISHERS: dict[str, Publisher] = {publisher.directory: publisher for publisher in _PUBLISHERS}


def _literal(value: object) -> str:
    """JSON scalar/list notation is valid TOML for the values used here."""
    return json.dumps(value, ensure_ascii=False)


def build_configuration(deployment_name: str = "SKQ202210S-Transect8", *,
                        labview_utc_offset_seconds: int | None = None,
                        publisher_directories: Iterable[str] | None = None) -> str:
    """Generate a portable registry without inventing device metadata or UTC.

    An explicit reviewed offset may establish UTC event times: UTC = native
    LabVIEW epoch conversion - offset. None preserves native time only.
    """
    def identity(kind: str, key: str = "") -> str:
        return str(uuid5(NAMESPACE_URL, f"urn:icyseas:dpi:{deployment_name}:{kind}:{key}"))

    lines = [
        "# Generated from verified DPI CSV publisher schemas. Unknown fields are omitted.",
        "# UUIDs identify deployment/publisher placeholders, not verified physical devices.",
        "# Identity materialization copies recorded quantities; no scientific calibration is asserted.",
        "[archive]", 'format = "icyseas-tas"', 'version = "0.1.0"',
        f"deployment_uuid = {_literal(identity('deployment'))}",
        f"deployment_name = {_literal(deployment_name)}", 'platform_name = "ISIIS-DPI"',
        'time_reference = "UTC"',
        '[archive.metadata]', 'source_format = "DPI publisher CSV"',
        'native_time_format = "LabVIEW decimal seconds since 1904-01-01"',
        'utc_status = ' + _literal("unresolved" if labview_utc_offset_seconds is None else "operator_supplied_offset"),
        'physical_device_identity_status = "unverified_publisher_placeholders"',
        'source_timezone = "unknown"',
        'interpretation_status = ' + _literal(
            "LabVIEW family user identified; UTC epoch interpretation corroborated by GPS time of day; clock discipline and accuracy unverified"
            if labview_utc_offset_seconds is not None else
            "Native LabVIEW timestamp retained; UTC event time not asserted"),
    ]
    selected = set(PUBLISHERS if publisher_directories is None else publisher_directories)
    if not selected or selected - set(PUBLISHERS):
        raise ValueError("Select one or more known DPI publisher directories")
    for directory, publisher in PUBLISHERS.items():
        if directory not in selected:
            continue
        lines += ["", "[[instruments]]", f"key = {_literal(publisher.key)}",
                  f"device_uuid = {_literal(identity('publisher', publisher.key))}",
                  f"installation_uuid = {_literal(identity('installation', publisher.key))}",
                  f"role = {_literal(publisher.role)}", "[instruments.metadata]",
                  f"source_publisher = {_literal(publisher.directory)}",
                  'identity_status = "publisher_placeholder_not_verified_physical_device"',
                  'manufacturer_status = "unknown"', 'model_status = "unknown"',
                  'serial_number_status = "unknown"', "", "[[instruments.streams]]",
                  f"key = {_literal(publisher.stream_key)}",
                  f"uuid = {_literal(identity('stream', publisher.stream_key))}",
                  'clock_id = "labview_acquisition_clock_unverified"', 'timestamp_basis = "acquisition"',
                  "[instruments.streams.metadata]",
                  f"original_header = {_literal(publisher.header)}",
                  'header_scope = "publisher; rollover files can begin with blank line"',
                  'timestamp_status = ' + _literal("native_only_utc_unresolved" if labview_utc_offset_seconds is None else "operator_supplied_offset"),
                  'nominal_rate_status = "unknown_observed_intervals_in_timing_report"',
                  "[instruments.streams.parser]", 'type = "csv"', 'delimiter = ","',
                  "has_header = false", f"fieldnames = {_literal(publisher.fieldnames)}",
                  'timestamp_field = "labview_timestamp"', 'timestamp_format = "labview"']
        if labview_utc_offset_seconds is not None:
            lines += [f"timestamp_utc_offset_seconds = {labview_utc_offset_seconds}"]
        if "received_checksum" in publisher.fieldnames:
            lines += ['integrity_equal_fields = ["received_checksum", "computed_checksum"]']
        lines += ["[instruments.streams.parser.types]"]
        lines += [f"{name} = {_literal(value_type)}" for name, value_type in publisher.types.items()]
        for field in publisher.fields:
            lines += ["", "[[instruments.streams.channels]]",
                      f"key = {_literal(publisher.key + '.' + field.name)}",
                      f"input_field = {_literal(field.name)}", f"value_type = {_literal(field.value_type)}",
                      f"physical = {_literal(field.physical)}", f"description = {_literal(field.note)}"]
            if field.units is not None:
                lines += [f"units = {_literal(field.units)}"]
            lines += ["[instruments.streams.channels.metadata]",
                      f"source_column = {_literal(field.source_name)}",
                      f"quantity_kind = {_literal(field.quantity_kind)}",
                      'units_status = ' + _literal("header_documented" if field.units is not None else "unknown_or_separate_source_attribute"),
                      'calibration_status = "undocumented_no_transformation_applied"',
                      'scientific_qc_status = "not_configured_missing_test_only"',
                      'interpolation_review = "none_until_clock_units_and_scientific_limits_reviewed"',
                      "[instruments.streams.channels.qc]", 'status = "not_evaluated"',
                      "[instruments.streams.channels.interpolation]", 'method = "none"',
                      "allowed_qc_flags = [1, 2]"]
    return "\n".join(lines) + "\n"
