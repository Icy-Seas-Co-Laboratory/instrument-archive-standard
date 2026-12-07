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
    expect(screen.getByText(/Calibration, scientific QC thresholds/)).toBeInTheDocument();
    await fireEvent.click(screen.getByRole('tab', { name: /Instrument 1/ }));
    expect(screen.getByLabelText('Units reading 1')).toHaveValue('');
    expect(screen.getByText(/Event time remains unknown/)).toBeInTheDocument();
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
    await fireEvent.click(screen.getByRole('tab', { name: /Instrument 1/ }));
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
  it('lets an empty channel selection skip a file with an unresolved clock', async () => {
    const first = structuredClone(probe.streams[0]);
    const abnormal = {
      ...structuredClone(first),
      source: 'abnormal.csv',
      stream_key: 'abnormal.records',
      group_label: 'Abnormal',
      timestamp_field: 'reading'
    };
    vi.spyOn(api, 'probeConfiguration').mockResolvedValue({
      ...structuredClone(probe),
      streams: [first, abnormal]
    });
    const validate = vi.spyOn(api, 'previewConfiguration').mockResolvedValue(preview);
    render(ConfigurationBuilder, {
      sources: ['sensor.csv', 'abnormal.csv'].map((path) => ({ path, label: path })),
      missing: true,
      oncreated: vi.fn()
    });
    await fireEvent.click(screen.getByRole('checkbox', { name: 'Select all files' }));
    await fireEvent.click(await screen.findByRole('tab', { name: /Abnormal.*Clock choice needed/ }));
    const create = screen.getByRole('button', { name: 'Create & use configuration' });
    expect(create).toBeDisabled();
    await fireEvent.click(screen.getByRole('checkbox', { name: 'Include reading 2' }));
    expect(screen.getByRole('tab', { name: /Abnormal.*Skipped/ })).toBeInTheDocument();
    await waitFor(() => expect(create).toBeEnabled());
    expect(validate.mock.calls.at(-1)![0].streams[1].fields[0].included).toBe(false);

    await fireEvent.click(screen.getByRole('checkbox', { name: 'Include reading 2' }));
    expect(create).toBeDisabled();
    expect(screen.getByRole('tab', { name: /Abnormal.*Clock choice needed/ })).toBeInTheDocument();
  });
  it('can skip an individual file while keeping its log type selected', async () => {
    const grouped = structuredClone(probe);
    grouped.streams[0].sources = ['sensor.csv', 'abnormal.csv'];
    const inspectFiles = vi.spyOn(api, 'probeConfiguration')
      .mockResolvedValueOnce(grouped)
      .mockResolvedValueOnce(structuredClone(probe));
    vi.spyOn(api, 'previewConfiguration').mockResolvedValue(preview);
    render(ConfigurationBuilder, {
      sources: ['sensor.csv', 'abnormal.csv'].map((path) => ({ path, label: path })),
      missing: true,
      oncreated: vi.fn()
    });
    await fireEvent.click(screen.getByRole('checkbox', { name: 'Select all files' }));
    await fireEvent.click(await screen.findByRole('tab', { name: /Instrument 1/ }));
    await fireEvent.click(screen.getByText('Source evidence, warnings and files'));
    await fireEvent.click(screen.getByRole('button', { name: 'Skip abnormal.csv' }));
    expect(screen.getByRole('checkbox', { name: 'sensor.csv' })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'abnormal.csv' })).not.toBeChecked();
    await waitFor(() => expect(inspectFiles).toHaveBeenLastCalledWith(['sensor.csv'], expect.any(AbortSignal)));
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

it('keeps independent log-type drafts and validates unresolved clocks in unopened tabs', async () => {
  const first = { ...structuredClone(probe.streams[0]), group_label: 'ADC' };
  const second = {
    ...structuredClone(first),
    source: 'ctd.csv',
    stream_key: 'ctd.records',
    instrument_key: 'ctd',
    group_label: 'CTD1',
    timestamp_field: 'reading'
  };
  vi.spyOn(api, 'probeConfiguration').mockResolvedValue({
    ...structuredClone(probe),
    streams: [first, second]
  });
  const validate = vi.spyOn(api, 'previewConfiguration').mockResolvedValue(preview);
  render(ConfigurationBuilder, {
    sources: [{ path: 'sensor.csv', label: 'sensor.csv' }],
    missing: true,
    oncreated: vi.fn()
  });
  await inspect();
  expect(screen.getByRole('tab', { name: /CTD1.*Clock choice needed/ })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Create & use configuration' })).toBeDisabled();
  expect(validate).not.toHaveBeenCalled();
  await fireEvent.click(screen.getByRole('tab', { name: /^ADC / }));
  await fireEvent.input(screen.getByLabelText('Units reading 1'), { target: { value: 'V' } });
  expect(screen.queryByLabelText('Units reading 2')).not.toBeInTheDocument();
  await fireEvent.click(screen.getByRole('tab', { name: /^CTD1 / }));
  await fireEvent.input(screen.getByLabelText('Units reading 2'), {
    target: { value: 'degree_Celsius' }
  });
  await fireEvent.change(screen.getByLabelText('Timestamp interpretation 2'), {
    target: { value: 'unix' }
  });
  await fireEvent.change(screen.getByLabelText('Unix time unit 2'), { target: { value: 'ns' } });
  await fireEvent.click(screen.getByRole('tab', { name: /^ADC / }));
  expect(screen.getByLabelText('Units reading 1')).toHaveValue('V');
  await waitFor(
    () => expect(screen.getByRole('button', { name: 'Create & use configuration' })).toBeEnabled(),
    { timeout: 2500 }
  );
  const submitted = validate.mock.calls.at(-1)![0];
  expect(submitted.streams.map((stream) => stream.fields[0].units)).toEqual([
    'V',
    'degree_Celsius'
  ]);
  expect(submitted.streams[1].timestamp_unit).toBe('ns');
  const tab = screen.getByRole('tab', { name: /^ADC / });
  await fireEvent.keyDown(tab, { key: 'End' });
  expect(screen.getByRole('tab', { name: /^CTD1 / })).toHaveAttribute('aria-selected', 'true');
  expect(screen.getByLabelText('Units reading 2')).toHaveValue('degree_Celsius');
  await fireEvent.keyDown(screen.getByRole('tab', { name: /^CTD1 / }), { key: 'Home' });
  expect(screen.getByLabelText('Deployment name')).toBeInTheDocument();
});
