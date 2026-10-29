import { render, screen, cleanup } from '@testing-library/svelte';
import { afterEach, describe, it, expect, vi } from 'vitest';
import ObservationInspector from './ObservationInspector.svelte';
import type { Channel, Observation } from '$lib/types';
afterEach(cleanup);
const channel: Channel = {
  key: 'temperature',
  units: '°C',
  instrument_key: 'ctd',
  stream_key: 'ctd.csv',
  value_type: 'float64',
  calibration: null,
  qc: { range: { fail_min: 0 } },
  interpolation: { method: 'linear' }
};
const row: Observation = {
  timestamp_ns: '1767312000000000001',
  value: 2,
  units: '°C',
  qc: 3,
  qc_results: { range: 3 },
  status: 'interpolated',
  method: 'linear',
  processing_policy: {
    config_digest: 'frozen',
    calibration: null,
    qc: { range: { fail_min: 0 } },
    interpolation: { method: 'linear' },
    qc_source: 'dynamic'
  },
  source_timestamps_ns: ['1767312000000000000', '1767312000100000000']
};
describe('scientific observation details', () => {
  it('labels estimates, quality, unavailable native values and supporting source times', () => {
    render(ObservationInspector, { row, channel, archiveId: 'a', onclose: vi.fn() });
    expect(screen.getByText('Interpolated estimate')).toBeInTheDocument();
    expect(screen.getByText('3 · Suspect')).toBeInTheDocument();
    expect(screen.getByText('2026-01-02T00:00:00.000000000Z')).toBeInTheDocument();
    expect(screen.getByText('Unavailable')).toBeInTheDocument();
    expect(screen.getByText(/Unconfigured/)).toBeInTheDocument();
  });
});
