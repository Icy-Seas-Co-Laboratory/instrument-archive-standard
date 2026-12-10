import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import AnalysisSettings from './AnalysisSettings.svelte';
import { api } from '$lib/api';
import type { Channel } from '$lib/types';
vi.mock('$lib/api', () => ({
  api: {
    analysisProfiles: vi.fn(),
    saveAnalysisProfile: vi.fn(),
    transformations: vi.fn(),
    validateTransformations: vi.fn()
  }
}));
vi.mock('$lib/desktop', () => ({ isDesktop: () => true }));
const channel = {
  key: 'ctd.temperature',
  value_type: 'float64',
  units: 'degree_Celsius',
  instrument_key: 'ctd',
  stream_key: 'ctd.data'
} as Channel;
beforeEach(() => {
  vi.resetAllMocks();
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', {
    configurable: true,
    value: function (this: HTMLDialogElement) {
      this.open = true;
    }
  });
  Object.defineProperty(HTMLDialogElement.prototype, 'close', {
    configurable: true,
    value: function (this: HTMLDialogElement) {
      this.open = false;
      this.dispatchEvent(new Event('close'));
    }
  });
  vi.mocked(api.analysisProfiles).mockResolvedValue({ profiles: [] });
});
afterEach(cleanup);
const props = () => ({
  archiveId: 'archive',
  channel,
  channels: [channel],
  applied: null,
  onapply: vi.fn()
});
describe('analysis profile editing', () => {
  it('applies a complete draft only after an explicit action and keeps profile saving separate', async () => {
    const p = props();
    render(AnalysisSettings, p);
    await fireEvent.click(screen.getByText('Analysis and channel settings'));
    await fireEvent.change(screen.getByLabelText('Interpolation method'), {
      target: { value: 'nearest' }
    });
    await fireEvent.input(screen.getByLabelText('Maximum distance (seconds)'), {
      target: { value: '30' }
    });
    expect(p.onapply).not.toHaveBeenCalled();
    expect(api.saveAnalysisProfile).not.toHaveBeenCalled();
    await fireEvent.click(screen.getByRole('button', { name: 'Preview without saving' }));
    expect(p.onapply).toHaveBeenCalledWith(
      expect.objectContaining({
        schema_version: 1,
        channels: {
          [channel.key]: expect.objectContaining({
            interpolation: { method: 'nearest', allowed_qc_flags: [1, 2], max_distance_seconds: 30 }
          })
        }
      })
    );
    await fireEvent.click(screen.getByRole('button', { name: 'Use original archive policies' }));
    expect(p.onapply).toHaveBeenLastCalledWith(null);
  });
  it('loads a saved revision and submits its expected revision to prevent lost edits', async () => {
    const profile = {
      schema_version: 1 as const,
      name: 'Cruise review',
      description: '',
      channels: {}
    };
    vi.mocked(api.analysisProfiles).mockResolvedValue({
      profiles: [{ id: 'profile-id', revision: 'old-digest', created_at: '2026-12-03', profile }]
    });
    vi.mocked(api.saveAnalysisProfile).mockResolvedValue({
      id: 'profile-id',
      revision: 'new-digest',
      created_at: '2026-12-03',
      profile
    });
    render(AnalysisSettings, props());
    await fireEvent.click(screen.getByText('Analysis and channel settings'));
    await waitFor(() =>
      expect(screen.getByRole('option', { name: /Cruise review/ })).toBeInTheDocument()
    );
    await fireEvent.change(screen.getByLabelText('Saved profile'), {
      target: { value: 'profile-id' }
    });
    expect(screen.getByLabelText('Profile name')).toHaveValue('Cruise review');
    await fireEvent.click(screen.getByRole('button', { name: 'Save and use in Explorer' }));
    await waitFor(() =>
      expect(api.saveAnalysisProfile).toHaveBeenCalledWith(
        'archive',
        expect.objectContaining({ name: 'Cruise review' }),
        'profile-id',
        'old-digest'
      )
    );
  });
});

it('restores a local editing draft without applying it or overwriting its saved revision basis', async () => {
  const draftStorageKey = 'ias:test-editor-draft';
  localStorage.setItem(
    draftStorageKey,
    JSON.stringify({
      profile: { schema_version: 1, name: 'Unapplied local draft', description: '', channels: {} },
      forms: {},
      selected: '',
      baseRevision: null
    })
  );
  const p = props();
  render(AnalysisSettings, { ...p, draftStorageKey, expanded: true });
  await waitFor(() =>
    expect(screen.getByLabelText('Profile name')).toHaveValue('Unapplied local draft')
  );
  expect(p.onapply).not.toHaveBeenCalled();
  expect(api.saveAnalysisProfile).not.toHaveBeenCalled();
  expect(screen.getByText(/Local draft restored/)).toBeVisible();
  localStorage.removeItem(draftStorageKey);
});

it('preserves per-channel drafts across log types and reviews temporal-only copying', async () => {
  const first = { ...channel, instrument_key: 'ctd1' };
  const second = { ...channel, key: 'adc.voltage', instrument_key: 'adc', units: 'V' };
  const p = {
    ...props(),
    channel: first,
    channels: [first, second],
    expanded: true
  };
  const component = render(AnalysisSettings, p);
  await fireEvent.input(screen.getByLabelText('Output units'), { target: { value: 'review_C' } });
  await fireEvent.change(screen.getByLabelText('Filter method'), { target: { value: 'lowpass' } });
  await fireEvent.input(screen.getByLabelText('Time constant (seconds)'), {
    target: { value: '7' }
  });
  await component.rerender({ ...p, channel: second });
  await fireEvent.input(screen.getByLabelText('Output units'), { target: { value: 'review_V' } });
  await component.rerender(p);
  expect(screen.getByLabelText('Output units')).toHaveValue('review_C');
  expect(screen.getByLabelText('Time constant (seconds)')).toHaveValue(7);
  await fireEvent.click(
    screen.getByRole('button', { name: 'Copy settings to specific channels…' })
  );
  const dialog = screen.getByRole('dialog', { name: 'Copy settings to specific channels' });
  await fireEvent.click(screen.getByRole('checkbox', { name: `Copy to ${second.key}` }));
  expect(p.onapply).not.toHaveBeenCalled();
  await fireEvent.click(screen.getByRole('button', { name: 'Review settings copy' }));
  expect(dialog).toHaveTextContent(second.key);
  await fireEvent.click(screen.getByRole('button', { name: 'Copy settings to 1 channel' }));
  await component.rerender({ ...p, channel: second });
  expect(screen.getByLabelText('Output units')).toHaveValue('review_V');
  expect(screen.getByLabelText('Time constant (seconds)')).toHaveValue(7);
  await fireEvent.click(screen.getByRole('button', { name: 'Preview without saving' }));
  expect(p.onapply).toHaveBeenCalledWith(
    expect.objectContaining({
      channels: expect.objectContaining({
        [first.key]: expect.objectContaining({
          output_units: 'review_C',
          smoothing: expect.objectContaining({ time_constant_seconds: 7 })
        }),
        [second.key]: expect.objectContaining({
          output_units: 'review_V',
          smoothing: expect.objectContaining({ time_constant_seconds: 7 })
        })
      })
    })
  );
});

it('updates a source policy across its numeric children while retaining channel flagging and units', async () => {
  const other = { ...channel, key: 'ctd.pressure', units: 'dbar' };
  const text = { ...channel, key: 'ctd.status', value_type: 'text', units: null } as Channel;
  const applied = {
    schema_version: 1 as const,
    name: 'Reviewed source',
    description: '',
    channels: {
      [channel.key]: {
        output_units: 'review_C',
        flags: { status: 'configured' as const, gross_range: { fail: [-2, 2] as [number, number] } }
      },
      [other.key]: { output_units: 'review_dbar' }
    }
  };
  const p = {
    ...props(),
    channel: null,
    source: { key: 'ctd.data', label: 'CTD1', channels: [channel, other, text] },
    channels: [channel, other, text],
    applied,
    expanded: true
  };
  const component = render(AnalysisSettings, p);
  await screen.findByLabelText('Filter method');
  await fireEvent.change(screen.getByLabelText('Filter method'), { target: { value: 'mean' } });
  await fireEvent.input(screen.getByLabelText('Window duration (seconds)'), {
    target: { value: '9' }
  });
  expect(screen.getByText(/1 non-numeric or array channels/)).toBeVisible();
  await component.rerender({ ...p, channel });
  expect(screen.getByLabelText('Output units')).toHaveValue('review_C');
  expect(screen.getByLabelText('Window duration (seconds)')).toHaveValue(9);
  await fireEvent.input(screen.getByLabelText('Maximum (output units)'), {
    target: { value: '11' }
  });
  await fireEvent.click(screen.getByRole('button', { name: 'Preview without saving' }));
  const profile = p.onapply.mock.calls[0][0];
  expect(profile.channels[channel.key].smoothing.window_seconds).toBe(9);
  expect(profile.channels[other.key].smoothing.window_seconds).toBe(9);
  expect(profile.channels[channel.key].flags.gross_range.fail).toEqual([-2, 11]);
  expect(profile.channels[other.key].flags).toBeNull();
  expect(profile.channels[other.key].output_units).toBe('review_dbar');
  expect(profile.channels[text.key]).toBeUndefined();
  expect(api.saveAnalysisProfile).not.toHaveBeenCalled();
});

it('saves a revision before using it and keeps unsaved edits after a failed save', async () => {
  const p = { ...props(), expanded: true };
  vi.mocked(api.saveAnalysisProfile).mockRejectedValueOnce(new Error('Revision conflict'));
  vi.mocked(api.saveAnalysisProfile).mockImplementationOnce(async (_id, profile) => ({
    id: 'saved',
    revision: 'current',
    created_at: 'now',
    profile
  }));
  render(AnalysisSettings, p);
  await fireEvent.input(screen.getByLabelText('Output units'), { target: { value: 'review_C' } });
  await fireEvent.click(screen.getByRole('button', { name: 'Save and use in Explorer' }));
  await screen.findByText('Revision conflict');
  expect(p.onapply).not.toHaveBeenCalled();
  expect(screen.getByLabelText('Output units')).toHaveValue('review_C');
  await fireEvent.click(screen.getByRole('button', { name: 'Save and use in Explorer' }));
  await waitFor(() =>
    expect(p.onapply).toHaveBeenCalledWith(
      expect.objectContaining({
        channels: expect.objectContaining({
          [channel.key]: expect.objectContaining({ output_units: 'review_C' })
        })
      }),
      expect.objectContaining({ id: 'saved', revision: 'current' })
    )
  );
});

it('copies flagging and conversions only when explicitly selected in the target dialog', async () => {
  const other = { ...channel, key: 'ctd.pressure', units: 'dbar' };
  const p = { ...props(), channels: [channel, other], expanded: true };
  const component = render(AnalysisSettings, p);
  await fireEvent.input(screen.getByLabelText('Output units'), { target: { value: 'converted' } });
  await fireEvent.input(screen.getByLabelText('Scale'), { target: { value: '2' } });
  await fireEvent.click(
    screen.getByRole('checkbox', { name: 'Flag values outside an acceptable range' })
  );
  await fireEvent.input(screen.getByLabelText('Maximum (output units)'), {
    target: { value: '40' }
  });
  await fireEvent.click(
    screen.getByRole('button', { name: 'Copy settings to specific channels…' })
  );
  await fireEvent.click(screen.getByRole('checkbox', { name: `Copy to ${other.key}` }));
  await fireEvent.click(
    screen.getByRole('checkbox', { name: 'Input eligibility, filtering and interpolation' })
  );
  await fireEvent.click(screen.getByRole('checkbox', { name: 'Output flagging' }));
  await fireEvent.click(
    screen.getByRole('checkbox', { name: 'Output units and numeric conversion' })
  );
  await fireEvent.click(screen.getByRole('button', { name: 'Review settings copy' }));
  await fireEvent.click(screen.getByRole('button', { name: 'Copy settings to 1 channel' }));
  await component.rerender({ ...p, channel: other });
  expect(screen.getByLabelText('Output units')).toHaveValue('converted');
  expect(screen.getByLabelText('Scale')).toHaveValue(2);
  expect(screen.getByLabelText('Maximum (output units)')).toHaveValue(40);
  expect(screen.getByLabelText('Display name')).toHaveValue('');
});

it('retains newer edits instead of navigating with a superseded save snapshot', async () => {
  let finish: (value: Awaited<ReturnType<typeof api.saveAnalysisProfile>>) => void = () => {};
  vi.mocked(api.saveAnalysisProfile).mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      })
  );
  const p = { ...props(), expanded: true };
  render(AnalysisSettings, p);
  await fireEvent.input(screen.getByLabelText('Output units'), {
    target: { value: 'submitted_units' }
  });
  await fireEvent.click(screen.getByRole('button', { name: 'Save and use in Explorer' }));
  await fireEvent.input(screen.getByLabelText('Output units'), {
    target: { value: 'newer_units' }
  });
  finish({
    id: 'saved',
    revision: 'new-revision',
    created_at: 'now',
    profile: vi.mocked(api.saveAnalysisProfile).mock.calls[0][1]
  });
  await screen.findByText(/Your newer edits are still an unsaved draft/);
  expect(screen.getByLabelText('Output units')).toHaveValue('newer_units');
  expect(p.onapply).not.toHaveBeenCalled();
});

it('reports local handoff failures without discarding the current draft', async () => {
  const p = {
    ...props(),
    expanded: true,
    onapply: vi.fn().mockRejectedValue(new Error('Local storage unavailable'))
  };
  render(AnalysisSettings, p);
  await fireEvent.input(screen.getByLabelText('Output units'), {
    target: { value: 'keep_this_draft' }
  });
  await fireEvent.click(screen.getByRole('button', { name: 'Use original archive policies' }));
  await screen.findByRole('alert');
  expect(screen.getByRole('alert')).toHaveTextContent('Local storage unavailable');
  expect(screen.getByLabelText('Output units')).toHaveValue('keep_this_draft');
});
