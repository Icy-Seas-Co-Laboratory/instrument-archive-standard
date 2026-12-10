import json
import math

import pytest

from icyseas_ias.transformations import FORMULAS


# GSW reference check cast 1, bottle 6 from gsw_cv_v3_0 (upstream GSW toolbox).
CAST = dict(conductivity=55.12088561320086, temperature=27.774, pressure=50.0,
            practical_salinity=34.37519800139167, latitude=11, longitude=142,
            absolute_salinity=34.537494144119954, conservative_temperature=27.79331941550892)


@pytest.mark.parametrize(("name", "expected"), [
    ("practical_salinity", 34.375198001391674), ("reference_salinity", 34.53729179219596),
    ("absolute_salinity", 34.537494144119954), ("conservative_temperature", 27.79331941550892),
    ("potential_temperature", 27.76230252755156), ("depth", 49.709810925889556),
    ("density", 1022.2138568653844), ("sigma0", 22.003119491623465),
    ("sound_speed", 1540.7607351823192),
])
def test_teos_reference_cast(name, expected):
    formula = FORMULAS[name, 1]
    assert formula.evaluate({key: CAST[key] for key in formula.inputs}, {}) == pytest.approx(expected, abs=1e-8, rel=0)


def test_seabird_factory_calibration_examples():
    # SBE 4 datasheet, serial 2020. Published frequency and result are rounded.
    formula = FORMULAS["sbe4_conductivity", 1]
    result = formula.evaluate(dict(frequency=6.17207, temperature=15.2226, pressure=0),
                              dict(g=-10.5697877, h=1.42707291, i=-.00432023820, j=.000453455585,
                                   ctcor=3.25e-6, cpcor=-9.57e-8))
    assert result == pytest.approx(4.34338, abs=2e-5)
    # Sea-Bird application note 62, worked analog ECO fluorescence example.
    result = FORMULAS["eco_chlorophyll_analog", 1].evaluate({"signal": 4.65}, dict(dark_output=.05, scale_factor=12.35))
    assert round(result, 1) == 56.8


def test_calibration_and_invalid_data():
    assert FORMULAS["affine", 1].evaluate({"value": 5}, {"coefficients": [2, 3]}) == 13
    assert FORMULAS["polynomial", 1].evaluate({"value": 5}, {"coefficients": [1, 2, 3]}) == 86
    formula = FORMULAS["depth", 1]
    assert formula.evaluate(dict(latitude=5, pressure=None), {}) is None
    for latitude in (True, math.nan, math.inf, 91):
        with pytest.raises(ValueError):
            formula.evaluate(dict(latitude=latitude, pressure=50), {})
    with pytest.raises(ValueError):
        formula.validate_parameters({"offset": 10})
    with pytest.raises(ValueError):
        FORMULAS["affine", 1].validate_parameters({"coefficients": [1]})


def test_registry_has_distinct_portable_definitions():
    assert len({f.digest for f in FORMULAS.values()}) == len(FORMULAS)
    assert len({f.uuid for f in FORMULAS.values()}) == len(FORMULAS)
    for f in FORMULAS.values():
        assert len(f.digest) == 64
        assert json.loads(json.dumps(f.metadata()))["digest"] == f.digest


def test_static_oxygen_reference_and_context():
    # AN64 Appendix A gives 10.23 mL/L at 0 degC and zero salinity.
    calibrated = FORMULAS["sbe43_oxygen_static", 1]
    values = dict(voltage=1, temperature=0, practical_salinity=0, pressure=0)
    parameters = dict(soc=1, voffset=0, a=0, b=0, c=0, e=0)
    assert calibrated.evaluate(values, parameters) == pytest.approx(10.23, abs=.005)
    # Isolate the exponential pressure correction and additive voltage offset.
    expected = 10.231425834 * 1.1 * math.exp(.036 * 1000 / 273.15)
    assert calibrated.evaluate(dict(values, pressure=1000), dict(parameters, voffset=.1, e=.036)) == pytest.approx(expected)
    with pytest.raises(ValueError):
        calibrated.validate_parameters(dict(parameters, tau20=2))
    # TEOS-10 O2sol_SP_pt online example, first bottle.
    equilibrium = FORMULAS["oxygen_solubility", 1].evaluate(dict(practical_salinity=34.7118, potential_temperature=28.8099), {})
    assert equilibrium == pytest.approx(194.682543169294, abs=1e-8)
    oxygen = dict(oxygen=200, solubility=250)
    assert FORMULAS["oxygen_saturation", 1].evaluate(oxygen, {}) == 80
    assert FORMULAS["apparent_oxygen_utilization", 1].evaluate(oxygen, {}) == 50
    assert FORMULAS["oxygen_ml_l_to_umol_kg", 1].evaluate(dict(oxygen=5, sigma0=25), {}) == pytest.approx(217.85365854)


def test_ph_and_beam_optics():
    ph = FORMULAS["sbe18_ph", 1]
    assert ph.evaluate(dict(voltage=2.5, temperature=20), dict(offset=2.5, slope=1)) == 7
    # Sea-Bird AN18-1 Nernst slope at 25 degC, approximately 59.16 mV per pH unit.
    assert ph.evaluate(dict(voltage=2.55916, temperature=25), dict(offset=2.5, slope=1)) == pytest.approx(8, abs=.0001)
    attenuation = FORMULAS["beam_attenuation", 1]
    assert attenuation.evaluate(dict(transmittance=.5), dict(path_length_m=.25)) == pytest.approx(2.772588722)
    with pytest.raises(ValueError):
        attenuation.evaluate(dict(transmittance=0), dict(path_length_m=.1))


def test_par_and_transmittance():
    # Sea-Bird AN96 gain, offset and immersion-factor convention (unity unit conversion).
    calibration = dict(a0=.25, a1=.75, im=1.1)
    assert FORMULAS["satlantic_par_log", 1].evaluate(dict(voltage=1.75), calibration) == pytest.approx(110)
    assert FORMULAS["satlantic_surface_par_linear", 1].evaluate(dict(voltage=1.75), calibration) == pytest.approx(1.2375)
    with pytest.raises(ValueError):
        FORMULAS["satlantic_par_log", 1].validate_parameters(dict(calibration, a1=0))
    # C-Star certificate CST-1432DR, 2012-08-07 (25 cm path).
    transmittance = FORMULAS["cstar_transmittance", 1]
    calibration = dict(dark=.003, reference=4.702)
    assert transmittance.evaluate(dict(voltage=.003), calibration) == 0
    assert transmittance.evaluate(dict(voltage=4.702), calibration) == 1
    assert transmittance.evaluate(dict(voltage=4.813), calibration) == pytest.approx(1.02362205)
