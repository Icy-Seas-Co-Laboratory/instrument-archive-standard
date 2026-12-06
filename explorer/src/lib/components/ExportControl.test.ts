import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ExportControl from './ExportControl.svelte';
import { api } from '$lib/api';
import { isDesktop, saveDesktopExport } from '$lib/desktop';

vi.mock('$lib/api', () => ({
  api: {
    startExport: vi.fn(),
    exportStatus: vi.fn(),
    cancelExport: vi.fn(),
    exportDownloadUrl: vi.fn()
  },
  waitForPoll: vi.fn()
}));
vi.mock('$lib/desktop', () => ({ isDesktop: vi.fn(), saveDesktopExport: vi.fn() }));

const query = { channels: ['ctd.01.temperature'], mode: 'native' as const, max_points: 12 };
const ready = {
  job_id: 'job',
  status: 'complete' as const,
  phase: 'ready',
  processed_points: 20001
};

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(api.startExport).mockResolvedValue(ready);
  vi.mocked(api.exportDownloadUrl).mockReturnValue(
    '/api/ias/archives/archive/exports/job/download'
  );
  vi.mocked(isDesktop).mockReturnValue(true);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('CSV delivery', () => {
  it('saves a prepared export through the native shell without loading a browser blob', async () => {
    vi.mocked(saveDesktopExport).mockResolvedValue('/Volumes/Cruise analysis/results.csv');
    const anchor = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    render(ExportControl, { archiveId: 'archive', query });
    await fireEvent.click(screen.getByRole('button', { name: /Export CSV/ }));
    expect(
      await screen.findByText('Saved CSV to /Volumes/Cruise analysis/results.csv')
    ).toBeVisible();
    expect(saveDesktopExport).toHaveBeenCalledWith('archive', 'job');
    expect(anchor).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Save CSV again' })).toBeEnabled();
    expect(vi.mocked(api.startExport).mock.calls[0][1]).toEqual(query);
  });

  it('keeps the prepared result available when a native save is cancelled', async () => {
    vi.mocked(saveDesktopExport).mockResolvedValue(null);
    render(ExportControl, { archiveId: 'archive', query });
    await fireEvent.click(screen.getByRole('button', { name: /Export CSV/ }));
    expect(
      await screen.findByText('Save cancelled. The prepared export is still available.')
    ).toBeVisible();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    vi.mocked(saveDesktopExport).mockResolvedValue('/tmp/retried.csv');
    await fireEvent.click(screen.getByRole('button', { name: 'Save CSV again' }));
    expect(await screen.findByText('Saved CSV to /tmp/retried.csv')).toBeVisible();
    expect(api.startExport).toHaveBeenCalledOnce();
  });

  it('shows native write failures and lets the user save the same prepared export again', async () => {
    vi.mocked(saveDesktopExport).mockRejectedValueOnce(new Error('Destination disk is full'));
    render(ExportControl, { archiveId: 'archive', query });
    await fireEvent.click(screen.getByRole('button', { name: /Export CSV/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Destination disk is full');
    expect(screen.getByRole('button', { name: 'Save CSV again' })).toBeEnabled();
    expect(screen.queryByText(/^Saved CSV to/)).not.toBeInTheDocument();
  });

  it('uses the ordinary download link for browser installations', async () => {
    vi.mocked(isDesktop).mockReturnValue(false);
    const anchor = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    render(ExportControl, { archiveId: 'archive', query });
    await fireEvent.click(screen.getByRole('button', { name: /Export CSV/ }));
    await waitFor(() => expect(anchor).toHaveBeenCalledOnce());
    expect(saveDesktopExport).not.toHaveBeenCalled();
    expect(screen.getByRole('link', { name: 'Download CSV again' })).toHaveAttribute(
      'href',
      '/api/ias/archives/archive/exports/job/download'
    );
  });
});

it('saves the companion processing manifest through native Save As', async () => {
  vi.mocked(api.startExport).mockResolvedValue({
    ...ready,
    manifest_url: '/api/ias/archives/archive/exports/job/manifest'
  });
  vi.mocked(saveDesktopExport)
    .mockResolvedValueOnce('/tmp/results.csv')
    .mockResolvedValueOnce('/tmp/processing.json');
  render(ExportControl, {
    archiveId: 'archive',
    query: {
      ...query,
      analysis: { schema_version: 1, name: 'Review', description: '', channels: {} }
    }
  });
  await fireEvent.click(screen.getByRole('button', { name: /Export CSV/ }));
  await fireEvent.click(await screen.findByRole('button', { name: 'Save processing manifest' }));
  expect(
    await screen.findByText('Saved processing manifest to /tmp/processing.json')
  ).toBeVisible();
  expect(saveDesktopExport).toHaveBeenLastCalledWith('archive', 'job', true);
  expect(vi.mocked(api.startExport).mock.calls[0][1].analysis?.name).toBe('Review');
});
