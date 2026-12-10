"""Reviewed scalar formulas for IAS record-local scientific processing."""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
import hashlib
import inspect
import json
import math
from numbers import Real
from types import MappingProxyType
from typing import Mapping
from uuid import NAMESPACE_URL, uuid5

GSW_VERSION = "3.6.23"
GSW_DOCS = "https://www.teos-10.org/pubs/gsw/html/gsw_"


def _finite(value):
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


def calibrate_scalar(item, method, coefficients):
    """Apply one validated archive calibration to a scalar observation."""
    if item is None:
        return None
    if not isinstance(item, Real) or isinstance(item, bool) or not math.isfinite(item):
        raise ValueError("calibration input is not a finite numeric value")
    if method == "identity":
        return item
    if method == "affine":
        a, b = coefficients
        result = a * item + b
    else:
        # Horner's method; configured coefficients run constant term first.
        result = 0.0
        for coefficient in reversed(coefficients):
            result = result * item + coefficient
    if not math.isfinite(result):
        raise ValueError("calibration result is not finite")
    return result


def _sbe_temperature(values, parameters):
    frequency, = values
    if frequency <= 0:
        raise ValueError("sensor frequency must be positive")
    x = math.log(parameters["f0"] / frequency)
    g, h, i, j = (parameters[k] for k in ("g", "h", "i", "j"))
    reciprocal = g + x * (h + x * (i + x * j))
    if reciprocal <= 0:
        raise ValueError("temperature calibration requires positive reciprocal kelvin")
    return 1 / reciprocal - 273.15


def _sbe4_conductivity(values, parameters):
    frequency, temperature, pressure = values
    divisor = 10 * (1 + parameters["ctcor"] * temperature + parameters["cpcor"] * pressure)
    if frequency <= 0 or divisor <= 0:
        raise ValueError("conductivity calibration requires positive frequency and correction factor")
    g, h, i, j = (parameters[k] for k in ("g", "h", "i", "j"))
    return (g + frequency ** 2 * (h + frequency * (i + frequency * j))) / divisor


def _sbe43_static(values, parameters):
    voltage, temperature, salinity, pressure = values
    kelvin = temperature + 273.15
    if kelvin <= 0 or temperature >= 298.15:
        raise ValueError("temperature outside the oxygen solubility equation domain")
    # Volume-specific Garcia & Gordon fit as published in Sea-Bird AN64.
    ts = math.log((298.15 - temperature) / kelvin)
    a = 2.00907 + ts * (3.22014 + ts * (4.0501 + ts * (4.94457 + ts * (-0.256847 + ts * 3.88767))))
    b = -0.00624523 + ts * (-0.00737614 + ts * (-0.010341 - ts * 0.00817083))
    oxsol = math.exp(a + salinity * (b - 0.000000488682 * salinity))
    correction = 1 + temperature * (parameters["a"] + temperature * (parameters["b"] + temperature * parameters["c"]))
    return (parameters["soc"] * (voltage + parameters["voffset"]) * oxsol * correction
            * math.exp(parameters["e"] * pressure / kelvin))


def _sbe18_ph(values, parameters):
    voltage, temperature = values
    kelvin = temperature + 273.15
    if kelvin <= 0:
        raise ValueError("pH calibration requires a positive temperature in kelvin")
    return 7 + (voltage - parameters["offset"]) / (0.000198416 * kelvin * parameters["slope"])


def _eco(values, parameters):
    return (values[0] - parameters["dark_output"]) * parameters["scale_factor"]


def _conductivity_scale(values, parameters):
    return 10 * values[0]


def _par_log(values, parameters):
    return parameters["im"] * 10.0 ** ((values[0] - parameters["a0"]) / parameters["a1"])


def _par_linear(values, parameters):
    return parameters["im"] * parameters["a1"] * (values[0] - parameters["a0"])


def _cstar_transmittance(values, parameters):
    return (values[0] - parameters["dark"]) / (parameters["reference"] - parameters["dark"])


def _attenuation(values, parameters):
    if values[0] <= 0:
        raise ValueError("beam transmittance must be positive")
    return -math.log(values[0]) / parameters["path_length_m"]


def _oxygen_mass_concentration(values, parameters):
    oxygen, sigma0 = values
    if 1000 + sigma0 <= 0:
        raise ValueError("potential density must be positive")
    return oxygen * 44660 / (1000 + sigma0)


def _saturation(values, parameters):
    measured, solubility = values
    if solubility <= 0:
        raise ValueError("oxygen solubility must be positive")
    return 100 * measured / solubility


def _aou(values, parameters):
    measured, solubility = values
    return solubility - measured


_LOCAL = {
    "satlantic_par_log": _par_log, "satlantic_surface_par_linear": _par_linear,
    "cstar_transmittance": _cstar_transmittance,
    "sbe_temperature": _sbe_temperature, "sbe4_conductivity": _sbe4_conductivity,
    "sbe43_oxygen_static": _sbe43_static, "sbe18_ph": _sbe18_ph, "beam_attenuation": _attenuation,
    "oxygen_saturation": _saturation, "apparent_oxygen_utilization": _aou,
    "oxygen_ml_l_to_umol_kg": _oxygen_mass_concentration, "conductivity_s_m_to_ms_cm": _conductivity_scale,
}


def _gsw_scalar(operation, values):
    import gsw
    if gsw.__version__ != GSW_VERSION:
        raise ValueError(f"Scientific formula requires gsw=={GSW_VERSION}, found {gsw.__version__}")
    result = float(getattr(gsw, operation.removeprefix("gsw."))(*values))
    return -result if operation == "gsw.z_from_p" else result


# Quantity identities distinguish signals that share a unit. Keep this binding
# contract separate from formula digests so existing numerical identities survive.
INPUT_QUANTITIES = {
    "temperature": "sea_water_temperature",
    "potential_temperature": "sea_water_potential_temperature",
    "conservative_temperature": "sea_water_conservative_temperature",
    "conductivity": "sea_water_electrical_conductivity",
    "pressure": "sea_water_pressure",
    "practical_salinity": "sea_water_practical_salinity",
    "absolute_salinity": "sea_water_absolute_salinity",
    "latitude": "latitude", "longitude": "longitude",
    "oxygen": "moles_of_oxygen_per_unit_mass_in_sea_water",
    "solubility": "oxygen_solubility",
    "sigma0": "sea_water_sigma_theta",
    "transmittance": "beam_transmittance",
}
OUTPUT_QUANTITIES = {
    **{name: INPUT_QUANTITIES[name] for name in (
        "practical_salinity", "absolute_salinity", "conservative_temperature",
        "potential_temperature", "sigma0")},
    "reference_salinity": "sea_water_reference_salinity",
    "sbe_temperature": "sea_water_temperature",
    "sbe4_conductivity": "sea_water_electrical_conductivity",
    "conductivity_s_m_to_ms_cm": "sea_water_electrical_conductivity",
    "depth": "depth", "density": "sea_water_density", "sound_speed": "speed_of_sound_in_sea_water",
    "cstar_transmittance": "beam_transmittance",
    "oxygen_solubility": "oxygen_solubility",
    "sbe43_oxygen_static": "oxygen_volume_concentration",
    "oxygen_ml_l_to_umol_kg": "moles_of_oxygen_per_unit_mass_in_sea_water",
}
INPUT_QUANTITY_OVERRIDES = {
    ("oxygen_ml_l_to_umol_kg", "oxygen"): "oxygen_volume_concentration",
}


@dataclass(frozen=True)
class Formula:
    id: str
    name: str
    inputs: Mapping[str, str]
    output_units: str
    operation: str
    stage: str
    version: int = 1
    parameters: tuple[str, ...] = ()
    description: str = ""
    reference: str | None = None

    @cached_property
    def uuid(self):
        return str(uuid5(NAMESPACE_URL, "urn:icyseas:ias:formula:" + self.id))

    @cached_property
    def kernel(self):
        if self.operation.startswith("gsw."):
            return _gsw_scalar
        if self.id in {"identity", "affine", "polynomial"}:
            return calibrate_scalar
        if self.id.startswith("eco_"):
            return _eco
        return _LOCAL[self.id]

    @cached_property
    def kernel_digest(self):
        source = inspect.getsource(self.kernel)
        return hashlib.sha256(source.encode("utf-8")).hexdigest()

    def _definition(self):
        scientific = self.operation.startswith("gsw.")
        function = self.operation.removeprefix("gsw.")
        return {
            "id": self.id, "uuid": self.uuid, "name": self.name, "version": self.version,
            "inputs": dict(self.inputs), "output_units": self.output_units, "stage": self.stage,
            "operation": self.operation, "input_order": list(self.inputs), "dtype": "float64",
            "scope": "record", "kernel_sha256": self.kernel_digest,
            "implementation": f"gsw=={GSW_VERSION}" if scientific else "ias-scalar-v1",
            "runtime": f"gsw=={GSW_VERSION}" if scientific else "ias-scalar-v1",
            "description": self.description or self.name,
            "reference": GSW_DOCS + function + ".html" if scientific else self.reference,
            "parameters": list(self.parameters),
        }

    @cached_property
    def digest(self):
        content = json.dumps(self._definition(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(content.encode()).hexdigest()

    @property
    def input_quantities(self):
        return {port: INPUT_QUANTITY_OVERRIDES.get((self.id, port), INPUT_QUANTITIES[port])
                for port in self.inputs if port in INPUT_QUANTITIES}

    @property
    def output_quantity(self):
        return OUTPUT_QUANTITIES.get(self.id)

    def metadata(self):
        return {**self._definition(), "input_quantities": self.input_quantities,
                "output_quantity": self.output_quantity, "digest": self.digest}

    def validate_parameters(self, parameters):
        if not isinstance(parameters, Mapping):
            raise ValueError("Formula parameters must be a mapping")
        if self.id in {"affine", "polynomial"}:
            coefficients = parameters.get("coefficients")
            if (set(parameters) != {"coefficients"} or not isinstance(coefficients, (tuple, list))
                    or not coefficients or not all(_finite(v) for v in coefficients)):
                raise ValueError(f"{self.id} requires finite calibration coefficients")
            if self.id == "affine" and len(coefficients) != 2:
                raise ValueError("affine requires [slope, intercept]")
        elif set(parameters) != set(self.parameters) or not all(_finite(v) for v in parameters.values()):
            raise ValueError(f"{self.id} expects finite parameters {', '.join(self.parameters) or '(none)'}")
        if self.id == "sbe_temperature" and parameters["f0"] <= 0:
            raise ValueError("f0 must be a positive frequency in Hz")
        if self.id in {"satlantic_par_log", "satlantic_surface_par_linear"}:
            if parameters["a1"] <= 0 or parameters["im"] <= 0:
                raise ValueError("Satlantic PAR calibration requires positive a1 and im")
        if self.id == "cstar_transmittance" and parameters["reference"] <= parameters["dark"]:
            raise ValueError("clean-water reference must exceed the blocked-beam voltage")
        if self.id == "sbe18_ph" and parameters["slope"] == 0:
            raise ValueError("pH sensor slope must be nonzero")
        if self.id == "beam_attenuation" and parameters["path_length_m"] <= 0:
            raise ValueError("optical path length must be positive")

    def evaluate(self, inputs, parameters):
        """Return a scalar, propagate missing data, and reject invalid scientific inputs."""
        self.validate_parameters(parameters)
        if inputs.keys() != self.inputs.keys():
            raise ValueError(f"{self.id} requires inputs {', '.join(self.inputs)}")
        values = [inputs[key] for key in self.inputs]
        if any(v is None for v in values):
            return None
        if not all(_finite(v) for v in values):
            raise ValueError("calibration input is not a finite numeric value")
        for key in ("conductivity", "practical_salinity", "absolute_salinity"):
            if key in inputs and inputs[key] < 0:
                raise ValueError(f"{key} must be nonnegative")
        if "latitude" in inputs and abs(inputs["latitude"]) > 90:
            raise ValueError("latitude must be between -90 and 90 degrees")
        if "longitude" in inputs and not -180 <= inputs["longitude"] <= 360:
            raise ValueError("longitude must be between -180 and 360 degrees")
        if self.id in {"identity", "affine", "polynomial"}:
            return calibrate_scalar(values[0], self.id, parameters.get("coefficients", ()))
        if self.operation.startswith("gsw."):
            result = _gsw_scalar(self.operation, values)
        else:
            result = self.kernel(values, parameters)
        if not math.isfinite(result):
            raise ValueError("calibration result is not finite")
        return result


def _formula(id, name, inputs, unit, operation, stage="derived", **options):
    return Formula(id, name, MappingProxyType(dict(inputs)), unit, operation, stage, **options)


C = ("conductivity", "mS/cm")
T = ("temperature", "degC")
P = ("pressure", "dbar")
SP = ("practical_salinity", "1")
SA = ("absolute_salinity", "g/kg")
CT = ("conservative_temperature", "degC")
LAT = ("latitude", "degrees_north")
LON = ("longitude", "degrees_east")

_FORMULAS = (
    _formula("identity", "Identity", [("value", "*")], "*", "identity", "transform"),
    _formula("affine", "Affine calibration", [("value", "*")], "*", "slope*x+intercept", "transform",
             parameters=("coefficients",), description="Coefficients are slope, then intercept."),
    _formula("polynomial", "Polynomial calibration", [("value", "*")], "*", "horner-constant-first", "transform",
             parameters=("coefficients",), description="Enter polynomial coefficients in constant-term-first order."),
    _formula("sbe_temperature", "Sea-Bird frequency temperature", [("frequency", "Hz")], "degC",
             "1/(g+h*x+i*x^2+j*x^3)-273.15; x=ln(f0/frequency)", "transform",
             parameters=("f0", "g", "h", "i", "j"),
             description="Use an ITS-90 calibration sheet with the log-frequency equation and f0 in Hz.",
             reference="https://www.seabird.com/cms-portals/seabird_com/cms/documents/discontinued-products/manual-sbe31.pdf"),
    _formula("sbe4_conductivity", "Sea-Bird SBE 4 conductivity", [("frequency", "kHz"), T, P], "S/m",
             "(g+h*f^2+i*f^3+j*f^4)/(10*(1+ctcor*t+cpcor*p))", "transform",
             parameters=("g", "h", "i", "j", "ctcor", "cpcor"),
             description="Use the instrument certificate coefficients, frequency in kHz and sea pressure in dbar.",
             reference="https://www.seabird.com/hubfs/Product%20Assets/SBE%204/Datasheets/SBE_4DS53May25.pdf"),
    _formula("conductivity_s_m_to_ms_cm", "Conductivity from S/m to mS/cm", [("conductivity", "S/m")],
             "mS/cm", "10*conductivity", "transform"),
    *(_formula("eco_" + quantity + "_" + mode, f"WET Labs ECO {label} ({mode})", [("signal", unit)], output,
               "(signal-dark_output)*scale_factor", "transform", parameters=("dark_output", "scale_factor"),
               description="Use calibration sheet values corresponding to this sensor and output mode.",
               reference="https://www.seabird.com/hubfs/Resources/Application%20Notes/AN62-ECOCalCoefs.pdf")
      for quantity, label, output in (("chlorophyll", "chlorophyll a", "ug/L"),
                                      ("turbidity", "turbidity", "NTU"),
                                      ("volume_scattering", "volume scattering", "m-1 sr-1"))
      for mode, unit in (("analog", "V"), ("digital", "counts"))),
    _formula("sbe43_oxygen_static", "Sea-Bird SBE 43 oxygen (static)", [("voltage", "V"), T, SP, P], "mL/L",
             "soc*(V+voffset)*Oxsol(T,SP)*(1+a*T+b*T^2+c*T^3)*exp(e*p/K)", "transform",
             parameters=("soc", "voffset", "a", "b", "c", "e"),
             description="Voltage calibration with derivative and hysteresis corrections disabled. Use AN64-2 coefficients.",
             reference="https://www.seabird.com/hubfs/Resources/Application%20Notes/AN64-2-SBE43CalibrationDataCorrections.pdf"),
    _formula("sbe18_ph", "Sea-Bird SBE 18 electrode pH", [("voltage", "V"), T], "1",
             "7+(V-offset)/(0.000198416*K*slope)", "transform", parameters=("offset", "slope"),
             description="Electrode pH on the calibration buffer scale. Use PHFIT slope and offset.",
             reference="https://www.seabird.com/hubfs/Resources/Application%20Notes/AN18-1-pHCalPHFIT.pdf"),
    _formula("satlantic_par_log", "Satlantic logarithmic PAR", [("voltage", "V")], "umol photons m-2 s-1",
             "im*10^((V-a0)/a1)", "transform", parameters=("a0", "a1", "im"),
             description="Logarithmic analog underwater or surface sensor. Use calibration sheet a0, a1 and Im.",
             reference="https://www.seabird.com/hubfs/Resources/Application%20Notes/AN96-SATPAR.pdf"),
    _formula("satlantic_surface_par_linear", "Satlantic linear surface PAR", [("voltage", "V")],
             "umol photons m-2 s-1", "im*a1*(V-a0)", "transform", parameters=("a0", "a1", "im"),
             description="Linear analog surface sensor. Use calibration sheet a0, a1 and Im.",
             reference="https://www.seabird.com/hubfs/Resources/Application%20Notes/AN96-SATPAR.pdf"),
    _formula("cstar_transmittance", "WET Labs C-Star fractional beam transmittance",
             [("voltage", "V")], "1", "(V-dark)/(reference-dark)", "transform", parameters=("dark", "reference"),
             description="Use the blocked-beam and clean-water reference voltages from the calibration certificate.",
             reference="https://ftp.soest.hawaii.edu/pibhmc/Calibration_Docs/Calibration_Docs/Wetlabs/CST1432DR_7Aug12.pdf"),
    _formula("beam_attenuation", "Beam attenuation from fractional transmittance", [("transmittance", "1")], "m-1",
             "-ln(transmittance)/path_length_m", parameters=("path_length_m",),
             description="Use fractional beam transmittance and the optical path length in metres.",
             reference="https://ftp.soest.hawaii.edu/pibhmc/Calibration_Docs/Calibration_Docs/Wetlabs/CST1432DR_7Aug12.pdf"),
    _formula("oxygen_ml_l_to_umol_kg", "Oxygen volume to amount per mass (Sea-Bird convention)",
             [("oxygen", "mL/L"), ("sigma0", "kg/m3")], "umol/kg", "oxygen*44660/(1000+sigma0)",
             reference="https://www.seabird.com/hubfs/Resources/Application%20Notes/AN64-SBE43BackgroundInfoDeploymentMaintenance.pdf"),
    _formula("oxygen_solubility", "Oxygen solubility at atmospheric equilibrium", [SP, ("potential_temperature", "degC")],
             "umol/kg", "gsw.O2sol_SP_pt",
             description="Garcia–Gordon oxygen equilibrium at one atmosphere, using potential temperature at 0 dbar."),
    _formula("oxygen_saturation", "Dissolved oxygen saturation", [("oxygen", "umol/kg"), ("solubility", "umol/kg")],
             "%", "100*oxygen/solubility"),
    _formula("apparent_oxygen_utilization", "Apparent oxygen utilization",
             [("oxygen", "umol/kg"), ("solubility", "umol/kg")], "umol/kg", "solubility-oxygen"),
    _formula("practical_salinity", "Practical Salinity (PSS-78)", [C, T, P], "1", "gsw.SP_from_C"),
    _formula("reference_salinity", "Reference Salinity", [SP], "g/kg", "gsw.SR_from_SP"),
    _formula("absolute_salinity", "Absolute Salinity", [SP, P, LON, LAT], "g/kg", "gsw.SA_from_SP"),
    _formula("conservative_temperature", "Conservative Temperature", [SA, T, P], "degC", "gsw.CT_from_t"),
    _formula("potential_temperature", "Potential temperature at 0 dbar", [SA, T, P], "degC", "gsw.pt0_from_t"),
    _formula("depth", "Depth below sea surface", [P, LAT], "m", "gsw.z_from_p"),
    _formula("density", "In-situ density", [SA, CT, P], "kg/m3", "gsw.rho"),
    _formula("sigma0", "Potential density anomaly at 0 dbar", [SA, CT], "kg/m3", "gsw.sigma0"),
    _formula("sound_speed", "Sound speed", [SA, CT, P], "m/s", "gsw.sound_speed"),
)
FORMULAS = {(formula.id, formula.version): formula for formula in _FORMULAS}


def catalog():
    """Portable definitions in display order, including pinned kernel digests."""
    return [formula.metadata() for formula in FORMULAS.values()]
