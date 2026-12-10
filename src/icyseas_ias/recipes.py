"""Validated, ordered, record-local transformation plans."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

from .config import Channel, NUMERIC_TYPES
from .transformations import FORMULAS

RECIPE_ENGINE = "ias-record-transform-1"
STAGES = ["raw", "transform", "filter", "smooth", "derived", "interpolate_or_aggregate", "output_flags"]


class InputDeclaration(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    quantity: str = Field(min_length=1, max_length=128)
    units: str | None = Field(default=None, min_length=1, max_length=128)
    evidence: str = Field(min_length=1, max_length=500)


class TransformationStep(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    formula: str = Field(max_length=100)
    version: int = Field(ge=1)
    stage: Literal["transform", "derived"]
    stream: str = Field(min_length=1, max_length=200)
    inputs: dict[str, str] = Field(default_factory=dict, max_length=20)
    constants: dict[str, float] = Field(default_factory=dict, max_length=20)
    output: str = Field(max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    output_units: str | None = Field(default=None, min_length=1, max_length=128)
    parameters: dict[str, float | str | list[float]] = Field(default_factory=dict, max_length=20)
    filter_range: tuple[float, float] | None = None
    input_declarations: dict[str, InputDeclaration] = Field(default_factory=dict, max_length=20)
    output_quantity: str | None = Field(default=None, min_length=1, max_length=128)

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        if not self.input_declarations:
            data.pop("input_declarations", None)
        if self.output_quantity is None:
            data.pop("output_quantity", None)
        return data

    @model_validator(mode="after")
    def validate_definition(self):
        if ".." in self.output:
            raise ValueError("Output keys cannot contain consecutive dots")
        if self.filter_range is not None and (self.stage != "transform" or self.filter_range[0] > self.filter_range[1]):
            raise ValueError("Filter ranges require a transform stage and ordered bounds")
        return self

    @property
    def implementation(self):
        try:
            return FORMULAS[self.formula, self.version]
        except KeyError:
            raise ValueError(f"Unavailable transformation {self.formula} version {self.version}") from None

    @property
    def quantity(self):
        return self.implementation.output_quantity or self.output_quantity

    @property
    def units(self):
        return self.output_units or self.implementation.output_units


def compatible_units(actual, expected, *, port=None):
    if expected == "*":
        return True
    if port == "practical_salinity" and expected == "1" and actual in {"1e-3", "0.001", "psu", "PSU"}:
        return True
    # Normalize only spelling aliases. Physical scale changes are explicit steps.
    aliases = {
        "deg c": "degC", "degrees celsius": "degC", "degree_celsius": "degC", "degrees_celsius": "degC", "°C": "degC", "degC": "degC", "degc": "degC",
        "degrees_east": "degree_east", "degrees_north": "degree_north",
        "db": "dbar", "decibar": "dbar", "decibars": "dbar",
        "count": "counts", "degree_Celsius": "degC", "degrees_Celsius": "degC", "deg C": "degC",
        "ml/L": "mL/L",
        "kg m-3": "kg/m3", "g kg-1": "g/kg", "µmol/kg": "umol/kg",
        "umol kg-1": "umol/kg", "m s-1": "m/s",
    }
    def normalize(unit):
        unit = unit.strip()
        if unit in {"mS/cm", "mS cm-1", "mS cm^-1"}:
            return "mS/cm"
        return aliases.get(unit, unit)
    return actual is not None and normalize(actual) == normalize(expected)


QUANTITY_ALIASES = {
    "sea_water_conductivity": "sea_water_electrical_conductivity",
}


def checked_input(step, port, quantity, units):
    """Apply documented declarations to unclassified inputs."""
    expected = step.implementation.input_quantities.get(port)
    declaration = step.input_declarations.get(port)
    if declaration:
        if quantity and QUANTITY_ALIASES.get(quantity, quantity) != declaration.quantity:
            raise ValueError(f"{step.output}: {port} is already identified as {quantity}")
        if declaration.units and units and not compatible_units(units, declaration.units, port=port):
            raise ValueError(f"{step.output}: {port} already has units {units}; add an explicit conversion")
        quantity = declaration.quantity
        units = units or declaration.units
    if expected and QUANTITY_ALIASES.get(quantity, quantity) != expected:
        raise ValueError(f"{step.output}: {port} requires quantity {expected}, got {quantity or 'unknown quantity'}; review the field metadata")
    required_units = step.implementation.inputs[port]
    if not compatible_units(units, required_units, port=port):
        raise ValueError(f"{step.output}: {port} requires {required_units}, got {units or 'unknown units'}")
    return units


def resolve(archive, profile):
    """Validate units, input order and same-record applicability."""
    stored = {item["key"]: item for item in archive.channels()}
    steps, anchors = {}, {}
    for step in profile.transformations:
        formula = step.implementation
        if step.output in stored or step.output in steps:
            raise ValueError(f"Duplicate or stored transformation output: {step.output}")
        if (set(step.inputs) & set(step.constants) or
                set(step.inputs) | set(step.constants) != set(formula.inputs) or not step.inputs):
            raise ValueError(f"{step.output}: bind every input exactly once, including at least one record field")
        if set(step.input_declarations) - step.inputs.keys():
            raise ValueError(f"{step.output}: declarations require bound record fields")
        if step.output_quantity and formula.output_quantity and step.output_quantity != formula.output_quantity:
            raise ValueError(f"{step.output}: the formula fixes the output quantity")
        formula.validate_parameters(step.parameters)
        if formula.output_units == "*" and not step.output_units:
            raise ValueError(f"{step.output}: explicit output units are required")
        if formula.output_units != "*" and step.output_units and step.output_units != formula.output_units:
            raise ValueError(f"{step.output}: use a separate conversion to change the formula output units")
        for port, key in step.inputs.items():
            prior = steps.get(key)
            physical = stored.get(key)
            if prior is not None:
                if prior.stream != step.stream or (prior.stage == "derived" and step.stage == "transform"):
                    raise ValueError(f"{step.output}: {key} must be an earlier output in the same record and stage order")
                units, quantity = prior.units, prior.quantity
            elif physical is not None and physical["stream_key"] == step.stream and physical["value_type"] in NUMERIC_TYPES:
                calibration = physical.get("calibration")
                native = calibration and (step.stage == "transform" or key in profile.raw_channels)
                units = calibration["input_units"] if native else physical["units"]
                quantity = None if native else physical.get("standard_name")
            else:
                raise ValueError(f"{step.output}: {key} must be a numeric field or an earlier output of {step.stream}")
            setting = profile.channels.get(key)
            if step.stage == "derived" and setting and setting.output_units:
                units = setting.output_units
            checked_input(step, port, quantity, units)
        # Port order is part of the built-in formula, independent of JSON key ordering.
        anchor = next(step.inputs[port] for port in formula.inputs if port in step.inputs)
        anchors[step.output] = anchors.get(anchor, anchor)
        steps[step.output] = step
    return steps, anchors


def definition(archive, profile, key):
    step = next((step for step in profile.transformations if step.output == key), None) if profile else None
    if step is None:
        return archive._channel(key)
    return Channel(key=key, input_field=key, value_type="float64", units=step.units, standard_name=step.quantity, physical=True)


def channel_keys(archive, profile, channels):
    if not profile or not profile.transformations:
        return archive._channel_keys(channels)
    keys = list(channels) if channels is not None else [step.output for step in profile.transformations]
    if len(keys) != len(set(keys)):
        raise ValueError("channels must not contain duplicates")
    if not keys:
        raise ValueError("At least one channel is required")
    for key in keys:
        definition(archive, profile, key)
    return keys


def provenance(profile):
    if not profile or not profile.transformations:
        return {}
    return {"recipe_engine": RECIPE_ENGINE, "stages": STAGES,
            "formulas": [{"output": step.output, "id": step.formula, "version": step.version,
                          "digest": step.implementation.digest, "units": step.units,
                          "implementation": step.implementation.metadata()["implementation"]}
                         for step in profile.transformations]}
