import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api, ApiError } from '$lib/api';
import ManualFlagEditor from './ManualFlagEditor.svelte';
import type { Channel, ManualFlagRecord } from '$lib/types';
vi.mock('$lib/api', async () => {
  const actual = await vi.importActual<typeof import('$lib/api')>('$lib/api');
  return {
    ...actual,
    api: {
      manualFlags: vi.fn(),
      saveManualFlag: vi.fn(),
      retractManualFlag: vi.fn(),
      manualFlagHistory: vi.fn()
    }
  };
});
const source = 'ctd.temperature',
  hidden = 'ctd.pressure';
const start = '2022-07-22T03:27:14.106000001Z',
  end = '2022-07-22T03:28:14.106000002Z';
const record: ManualFlagRecord = {
  id: 'flag-1',
  start_ns: '1658460434106000001',
  end_ns: '1658460494106000002',
  channels: [source, hidden],
  flag: 4,
  reason: 'Fouled',
  reviewer: null,
  active: true,
  created_at: '2026-12-03',
  updated_at: '2026-12-03'
};
const props = () => ({
  archiveId: 'archive',
  channels: [source, hidden].map((key) => ({
    key,
    instrument_key: 'ctd',
    units: 'V'
  })) as Channel[],
  displayed: [source],
  selection: { start, end, channel: source },
  onchange: vi.fn(),
  ondraft: vi.fn(),
  onclose: vi.fn()
});
beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
  vi.resetAllMocks();
  vi.mocked(api.manualFlags).mockResolvedValue({ revision: 'first', flags: [] });
  vi.mocked(api.saveManualFlag).mockResolvedValue({
    revision: 'second',
    flags: [record],
    flag: record
  });
});
afterEach(cleanup);
describe('manual interval review', () => {
  it('requires reason and explicit review, keeps hidden targets independent, and submits exact timestamps', async () => {
    const p = props();
    render(ManualFlagEditor, p);
    await screen.findByText('New interval', { selector: 'span' });
    await fireEvent.click(screen.getByRole('button', { name: 'Review period flag' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('reason');
    await fireEvent.click(screen.getByRole('checkbox', { name: `Flag ${hidden}` }));
    expect(screen.getByText('1 not displayed', { selector: '.hidden-badge' })).toBeInTheDocument();
    expect(p.displayed).toEqual([source]);
    await fireEvent.input(screen.getByLabelText('Flag reason'), { target: { value: 'Fouled' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Review period flag' }));
    expect(api.saveManualFlag).not.toHaveBeenCalled();
    await fireEvent.click(screen.getByRole('button', { name: 'Save period flag' }));
    await waitFor(() =>
      expect(api.saveManualFlag).toHaveBeenCalledWith(
        'archive',
        expect.objectContaining({
          start,
          end,
          channels: [source, hidden],
          flag: 4,
          reason: 'Fouled',
          expected_revision: 'first'
        }),
        undefined
      )
    );
    expect(p.onchange).toHaveBeenCalledWith(expect.objectContaining({ revision: 'second' }));
    await waitFor(() =>
      expect(p.ondraft).toHaveBeenLastCalledWith(expect.objectContaining({ channels: [] }))
    );
    await fireEvent.change(screen.getByLabelText('Manual flag severity'), {
      target: { value: '3' }
    });
    await waitFor(() =>
      expect(p.ondraft).toHaveBeenLastCalledWith(
        expect.objectContaining({ channels: [source, hidden] })
      )
    );
  });
  it('preserves the draft on CAS conflict and requires a new review against the reloaded revision', async () => {
    vi.mocked(api.saveManualFlag).mockRejectedValueOnce(new ApiError('Conflict', 409));
    render(ManualFlagEditor, props());
    await screen.findByText('New interval', { selector: 'span' });
    await fireEvent.input(screen.getByLabelText('Flag reason'), { target: { value: 'Fouled' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Review period flag' }));
    await fireEvent.click(screen.getByRole('button', { name: 'Save period flag' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('another session');
    expect(screen.getByLabelText('Flag reason')).toHaveValue('Fouled');
    vi.mocked(api.manualFlags).mockResolvedValueOnce({ revision: 'external', flags: [] });
    await fireEvent.click(screen.getByRole('button', { name: 'Reload flag revision' }));
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Review period flag' })).toBeEnabled()
    );
    await fireEvent.click(screen.getByRole('button', { name: 'Review period flag' }));
    await fireEvent.click(screen.getByRole('button', { name: 'Save period flag' }));
    await waitFor(() =>
      expect(api.saveManualFlag).toHaveBeenLastCalledWith(
        'archive',
        expect.objectContaining({ expected_revision: 'external', reason: 'Fouled' }),
        undefined
      )
    );
  });
  it('requires a retraction reason and retains separate audit evidence', async () => {
    vi.mocked(api.manualFlags).mockResolvedValue({ revision: 'first', flags: [record] });
    vi.mocked(api.retractManualFlag).mockResolvedValue({
      revision: 'third',
      flags: [{ ...record, active: false }],
      flag: { ...record, active: false }
    });
    render(ManualFlagEditor, props());
    await fireEvent.click(await screen.findByRole('button', { name: 'Retract interval' }));
    expect(screen.getByRole('button', { name: 'Confirm retraction' })).toBeDisabled();
    await fireEvent.input(screen.getByLabelText('Retraction reason'), {
      target: { value: 'Logbook correction' }
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Confirm retraction' }));
    await waitFor(() =>
      expect(api.retractManualFlag).toHaveBeenCalledWith('archive', 'flag-1', {
        expected_revision: 'first',
        reason: 'Logbook correction',
        reviewer: null
      })
    );
  });
});
