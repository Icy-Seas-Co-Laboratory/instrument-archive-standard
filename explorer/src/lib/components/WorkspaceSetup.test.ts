import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest';
import WorkspaceSetup from './WorkspaceSetup.svelte';
import { api } from '$lib/api';
import type { ArchiveSummary, Workspace } from '$lib/types';

vi.mock('$lib/api', () => ({
  api: {
    workspace: vi.fn(),
    createDemo: vi.fn(),
    chooseWorkspaceFolder: vi.fn()
  }
}));

const workspace: Workspace = {
  archive_root: '/Users/operator/IAS/archives',
  import_root: '/Users/operator/Desktop/Data Logs',
  state_root: '/Users/operator/IAS/state',
  local_launcher: true,
  can_choose_folders: true,
  can_change_roots: true
};

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(api.workspace).mockResolvedValue(workspace);
});
afterEach(cleanup);

describe('local workspace setup', () => {
  it('shows only the archives location and refreshes the catalog after an archive-folder change', async () => {
    const onrefresh = vi.fn();
    vi.mocked(api.chooseWorkspaceFolder).mockResolvedValue({
      ...workspace,
      archive_root: '/Volumes/IAS Archives'
    });
    render(WorkspaceSetup, { onrefresh, oncreated: vi.fn() });
    expect(await screen.findByText(workspace.archive_root)).toBeVisible();
    expect(screen.queryByText(workspace.import_root)).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: /Choose source logs folder/ })
    ).not.toBeInTheDocument();
    await fireEvent.click(screen.getByRole('button', { name: 'Choose archives folder' }));
    expect(api.chooseWorkspaceFolder).toHaveBeenCalledWith('archives');
    await waitFor(() => expect(onrefresh).toHaveBeenCalledOnce());
    expect(screen.getByText('/Volumes/IAS Archives')).toBeVisible();
  });

  it('opens the sample returned by the backend and surfaces a failed sample build', async () => {
    const archive = { id: 'sample' } as ArchiveSummary;
    const oncreated = vi.fn();
    vi.mocked(api.createDemo)
      .mockResolvedValueOnce(archive)
      .mockRejectedValueOnce(new Error('Disk is full'));
    render(WorkspaceSetup, { onrefresh: vi.fn(), oncreated });
    const button = await screen.findByRole('button', { name: 'Try sample data' });
    await fireEvent.click(button);
    await waitFor(() => expect(oncreated).toHaveBeenCalledWith(archive));
    await fireEvent.click(button);
    expect(await screen.findByRole('alert')).toHaveTextContent('Disk is full');
  });

  it('disables folder changes during imports and omits native controls for API-only services', async () => {
    vi.mocked(api.workspace).mockResolvedValueOnce({ ...workspace, can_change_roots: false });
    render(WorkspaceSetup, { onrefresh: vi.fn(), oncreated: vi.fn() });
    expect(await screen.findByRole('button', { name: 'Choose archives folder' })).toBeDisabled();
    expect(screen.getByRole('status')).toHaveTextContent('while an import is active');
    cleanup();
    vi.mocked(api.workspace).mockResolvedValueOnce({
      ...workspace,
      local_launcher: false,
      can_choose_folders: false
    });
    render(WorkspaceSetup, { onrefresh: vi.fn(), oncreated: vi.fn() });
    await screen.findByRole('button', { name: 'Try sample data' });
    expect(
      screen.queryByRole('button', { name: 'Choose archives folder' })
    ).not.toBeInTheDocument();
  });

  it('keeps the basic getting-started links available when workspace controls are unavailable', async () => {
    vi.mocked(api.workspace).mockRejectedValueOnce(new Error('Older API'));
    render(WorkspaceSetup, { onrefresh: vi.fn(), oncreated: vi.fn() });
    await waitFor(() => expect(api.workspace).toHaveBeenCalledOnce());
    expect(screen.getByRole('link', { name: 'Open an existing archive' })).toHaveAttribute(
      'href',
      '#existing-archive'
    );
    expect(screen.getByRole('link', { name: 'Build from source logs' })).toBeVisible();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
