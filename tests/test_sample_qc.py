"""Retrieval QC is stateless; data absence is distinct from failed range QC."""
from pathlib import Path

from icyseas_telemetry.config import load_config
from icyseas_telemetry.interpolation import evaluate
from icyseas_telemetry.qc import evaluate_sample
import pytest


def temperature():
    path = Path(__file__).resolve().parents[1] / 'examples/isiis_dpi/instruments.toml'
    return load_config(path).channels()['ctd.01.temperature']


def test_sample_checks_have_no_temporal_state_or_results():
    channel = temperature()
    first = evaluate_sample(channel, 15)
    for _ in range(20):
        assert evaluate_sample(channel, 15) == first
    assert first[0] == 1
    assert set(first[1]) == {'missing', 'gross_range'}
    assert evaluate_sample(channel, None)[0] == 9
    assert evaluate_sample(channel, 1e6)[0] == 4
    assert evaluate_sample(channel, 15) == first


def test_gap_is_reported_without_fabricating_an_observation():
    def row(time):
        return {'event_time_ns': time, 'value': 10, 'qc': 1, 'config_digest': 'same'}
    left, right = row(0), row(20_000_000_000)
    result = evaluate('x', 10_000_000_000, {'method': 'linear', 'max_gap_seconds': 2}, left, right, units=None)
    assert result['data_gap'] and result['qc'] == 9
    assert result['value'] is None and not result['usable']
    assert result['source_timestamps_ns'] == [0, 20_000_000_000]
    # An off-grid exact-only request is not evidence of a true acquisition gap.
    exact = evaluate('x', 1, {'method': 'none'}, left, right, units=None)
    assert not exact['data_gap'] and exact['reason'] == 'no_exact_observation'


def test_absent_channel_coverage_is_missing_and_range_failure_is_present():
    missing = evaluate('x', 10, {'method': 'none'}, None, None, units=None)
    assert missing['data_gap'] and missing['qc'] == 9
    sample = {'event_time_ns': 10, 'value': 1e6, 'qc': 4}
    bad = evaluate('x', 10, {'method': 'none'}, sample, None, units=None)
    assert not bad['data_gap'] and bad['qc'] == 4
    assert bad['value'] == 1e6 and not bad['usable']


def test_new_registry_does_not_silently_accept_legacy_temporal_qc():
    from icyseas_telemetry.config import parse_config
    path = Path(__file__).resolve().parents[1] / 'examples/isiis_dpi/instruments.toml'
    data = path.read_bytes().replace(b'version = "0.1.0"', b'version = "0.2.0"')
    with pytest.raises(ValueError, match='sample-local'):
        parse_config(data)


def test_legacy_registry_without_version_keeps_its_original_interpretation():
    from icyseas_telemetry.config import parse_config
    path = Path(__file__).resolve().parents[1] / 'examples/isiis_dpi/instruments.toml'
    data = path.read_bytes().replace(b'version = "0.1.0"', b'')
    config = parse_config(data)
    assert config.archive.version == '0.1.0'
    assert config.channels()['ctd.01.temperature'].qc.rate_of_change is not None
