import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ConfigurationBuilder from './ConfigurationBuilder.svelte';
import { api } from '$lib/api';
import type { ConfigurationProbe, ConfigurationPreview } from '$lib/types';
const probe: ConfigurationProbe = {
  suggested_filename: 'instruments.toml',
  warnings: [],
  streams: [
    {
      source: 'sensor.csv',
      instrument_key: 'instrument_1',
      stream_key: 'instrument_1.records',
      parser_type: 'csv',
      delimiter: ',',
      has_header: true,
      missing_values: ['', 'NA', 'NaN'],
      fields: [
        {
          name: 'reading',
          value_type: 'int64',
          units: null,
          included: true,
          examples: ['1000'],
          evidence: 'Sampled integer values'
        }
      ],
      timestamp_field: null,
      timestamp_format: 'none',
      timestamp_unit: null,
      timestamp_basis: 'unknown',
      sample_count: 1,
      warnings: []
    }
  ]
};
const preview: ConfigurationPreview = {
  toml: '[archive]\nversion = "0.2.0"',
  digest: 'exact-preview-digest',
  mappings: [{ path: 'sensor.csv', stream: 'instrument_1.records' }],
  warnings: [],
  validation: { valid: true, errors: [], warnings: [] }
};
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});
async function inspect() {
  await fireEvent.click(screen.getByRole('checkbox', { name: 'sensor.csv' }));
  await screen.findByLabelText('Deployment name');
}
describe('configuration setup', () => {
  it('offers creation when a configuration is absent and explains unknown timing', async () => {
    vi.spyOn(api, 'probeConfiguration').mockResolvedValue(structuredClone(probe));
    vi.spyOn(api, 'previewConfiguration').mockResolvedValue(preview);
    render(ConfigurationBuilder, {
      sources: [{ path: 'sensor.csv', label: 'sensor.csv' }],
      missing: true,
      oncreated: vi.fn()
    });
    expect(screen.getByText('No instrument configuration found.')).toBeInTheDocument();
    await inspect();
    expect(screen.getByLabelText('Platform name')).toHaveValue('Unknown platform');
    expect(screen.getByLabelText('Units reading 1')).toHaveValue('');
    expect(screen.getByText(/Event time remains unknown/)).toBeInTheDocument();
    expect(screen.getByText(/Calibration, scientific QC thresholds/)).toBeInTheDocument();
  });
  it('saves the validated preview bytes and prevents saving stale definitions', async () => {
    vi.spyOn(api, 'probeConfiguration').mockResolvedValue(structuredClone(probe));
    vi.spyOn(api, 'previewConfiguration').mockResolvedValue(preview);
    const save = vi.spyOn(api, 'saveConfiguration').mockResolvedValue({
      path: 'instruments.toml',
      label: 'instruments.toml',
      streams: [{ key: 'instrument_1.records', label: 'instrument_1.records' }]
    });
    const oncreated = vi.fn().mockResolvedValue(undefined);
    render(ConfigurationBuilder, {
      sources: [{ path: 'sensor.csv', label: 'sensor.csv' }],
      missing: true,
      oncreated
    });
    await inspect();
    const button = await screen.findByRole('button', { name: 'Create & use configuration' });
    await waitFor(() => expect(button).toBeEnabled(), { timeout: 2500 });
    await fireEvent.input(screen.getByLabelText('Deployment name'), {
      target: { value: 'Changed deployment' }
    });
    expect(button).toBeDisabled();
    await waitFor(() => expect(button).toBeEnabled(), { timeout: 2500 });
    await fireEvent.click(button);
    await waitFor(() => expect(oncreated).toHaveBeenCalled());
    expect(save).toHaveBeenCalledWith({
      filename: 'instruments.toml',
      toml: preview.toml,
      digest: preview.digest,
      sources: preview.mappings
    });
    expect(screen.getByRole('status')).toHaveTextContent('Created instruments.toml');
  });
  it('lets operators correct framing and text-code missing tokens without losing field input focus', async () => {
    vi.spyOn(api, 'probeConfiguration').mockResolvedValue(structuredClone(probe));
    const validate = vi.spyOn(api, 'previewConfiguration').mockResolvedValue(preview);
    render(ConfigurationBuilder, {
      sources: [{ path: 'sensor.csv', label: 'sensor.csv' }],
      missing: true,
      oncreated: vi.fn()
    });
    await inspect();
    await fireEvent.click(screen.getByRole('checkbox', { name: 'Source has a header 1' }));
    await fireEvent.click(screen.getByRole('checkbox', { name: 'Treat NA as missing 1' }));
    const name = screen.getByLabelText('Source field name reading 1');
    name.focus();
    await fireEvent.input(name, { target: { value: 'operator' } });
    expect(document.activeElement).toBe(name);
    await fireEvent.input(name, { target: { value: 'operator_name' } });
    expect(document.activeElement).toBe(name);
    await waitFor(() => expect(validate).toHaveBeenCalled(), { timeout: 2500 });
    const stream = validate.mock.calls[0][0].streams[0];
    expect(stream.has_header).toBe(false);
    expect(stream.missing_values).toEqual(['', 'NaN']);
    expect(stream.fields[0].name).toBe('operator_name');
  });
  it('updates generated deployment names when selection changes while preserving operator edits', async () => {
    const inspected = vi
      .spyOn(api, 'probeConfiguration')
      .mockResolvedValueOnce({ ...structuredClone(probe), suggested_deployment_name: 'Survey A' })
      .mockResolvedValueOnce({ ...structuredClone(probe), suggested_deployment_name: 'Survey B' })
      .mockResolvedValueOnce({ ...structuredClone(probe), suggested_deployment_name: 'Survey C' });
    vi.spyOn(api, 'previewConfiguration').mockResolvedValue(preview);
    render(ConfigurationBuilder, {
      sources: [
        { path: 'sensor.csv', label: 'sensor.csv' },
        { path: 'second.csv', label: 'second.csv' }
      ],
      missing: true,
      oncreated: vi.fn()
    });
    await inspect();
    expect(screen.getByLabelText('Deployment name')).toHaveValue('Survey A');
    await fireEvent.click(screen.getByRole('checkbox', { name: 'second.csv' }));
    await waitFor(() => expect(screen.getByLabelText('Deployment name')).toHaveValue('Survey B'), {
      timeout: 2500
    });
    await fireEvent.input(screen.getByLabelText('Deployment name'), {
      target: { value: 'Operator deployment' }
    });
    await fireEvent.click(screen.getByRole('checkbox', { name: 'second.csv' }));
    await waitFor(() => expect(inspected).toHaveBeenCalledTimes(3), { timeout: 2500 });
    expect(screen.getByLabelText('Deployment name')).toHaveValue('Operator deployment');
  });
});
