import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest';
import ObservationBrowser from './ObservationBrowser.svelte';
import { api } from '$lib/api';
import type { Observation, ObservationPage, QueryRequest } from '$lib/types';

vi.mock('$lib/api', () => ({ api: { observationPage: vi.fn() } }));
const query: QueryRequest = {
  channels: ['temperature', 'pressure'],
  mode: 'native',
  start: '1767312000000000001',
  end: '1767312001000000001'
};
const row = (time: string, value: number): Observation => ({
  timestamp_ns: time,
  event_time_ns: time,
  value,
  native_value: value,
  qc: 2,
  units: 'C',
  record_id: value,
  segment_uuid: 'segment'
});
const result = (rows: Observation[], next: string | null = null): ObservationPage => ({
  channel: 'temperature',
  rows,
  next_cursor: next,
  has_more: next !== null,
  page_size: 100
});
beforeEach(() => vi.resetAllMocks());
afterEach(cleanup);

describe('full-resolution observation pages', () => {
  it('browses original rows beyond plotted points and keeps exact source identity for inspection', async () => {
    const initial = row('1767312000000000001', 1);
    const later = row('1767312000000000002', 10001);
    vi.mocked(api.observationPage)
      .mockResolvedValueOnce(result([initial], 'opaque'))
      .mockResolvedValueOnce(result([later]))
      .mockResolvedValueOnce(result([initial], 'opaque'));
    const inspect = vi.fn();
    render(ObservationBrowser, { archiveId: 'archive', query, oninspect: inspect });
    expect(await screen.findByText('2026-01-02T00:00:00.000000001Z')).toBeVisible();
    await fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
    expect(await screen.findByText('10001 C')).toBeVisible();
    expect(api.observationPage).toHaveBeenNthCalledWith(
      2,
      'archive',
      expect.objectContaining({ channels: ['temperature'] }),
      100,
      'opaque',
      'all',
      expect.any(AbortSignal)
    );
    await fireEvent.click(screen.getByRole('button', { name: /Inspect observation/ }));
    expect(inspect).toHaveBeenCalledWith(later, 'temperature');
    await fireEvent.click(screen.getByRole('button', { name: 'Previous page' }));
    await waitFor(() => expect(api.observationPage).toHaveBeenCalledTimes(3));
    expect(api.observationPage).toHaveBeenNthCalledWith(
      3,
      'archive',
      expect.anything(),
      100,
      undefined,
      'all',
      expect.any(AbortSignal)
    );
  });

  it('resets pagination for another channel and reports page errors with retry', async () => {
    vi.mocked(api.observationPage)
      .mockResolvedValueOnce(result([row('1767312000000000001', 1)], 'cursor'))
      .mockRejectedValueOnce(new Error('Archive changed; reload the range'))
      .mockResolvedValueOnce({ ...result([]), channel: 'pressure' });
    render(ObservationBrowser, { archiveId: 'archive', query, oninspect: vi.fn() });
    await screen.findByText('1 C');
    await fireEvent.change(screen.getByLabelText('Browse channel'), {
      target: { value: 'pressure' }
    });
    expect(await screen.findByRole('alert')).toHaveTextContent('Archive changed');
    await fireEvent.click(screen.getByRole('button', { name: 'Retry page' }));
    await waitFor(() => expect(api.observationPage).toHaveBeenCalledTimes(3));
    expect(api.observationPage).toHaveBeenLastCalledWith(
      'archive',
      expect.objectContaining({ channels: ['pressure'] }),
      100,
      undefined,
      'all',
      expect.any(AbortSignal)
    );
    expect(screen.getByRole('button', { name: 'Previous page' })).toBeDisabled();
  });
  it('recovers from an expired cursor by restarting from the first page', async () => {
    const original = result([row('1767312000000000001', 1)], 'old-cursor');
    vi.mocked(api.observationPage)
      .mockResolvedValueOnce(original)
      .mockRejectedValueOnce(new Error('Archive changed; cursor expired'))
      .mockResolvedValueOnce(original);
    render(ObservationBrowser, { archiveId: 'archive', query, oninspect: vi.fn() });
    await screen.findByText('1 C');
    await fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('cursor expired');
    await fireEvent.click(screen.getByRole('button', { name: 'First page' }));
    await waitFor(() => expect(api.observationPage).toHaveBeenCalledTimes(3));
    expect(api.observationPage).toHaveBeenLastCalledWith(
      'archive',
      expect.anything(),
      100,
      undefined,
      'all',
      expect.any(AbortSignal)
    );
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
  });
});
