import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, expect, it, vi } from 'vitest';
import SourceFolderChooser from './SourceFolderChooser.svelte';
import type { Workspace } from '$lib/types';
afterEach(cleanup);
const workspace: Workspace = {
  archive_root: '/Archives',
  import_root: '/Volumes/Cruise Data/Publisher Logs',
  state_root: '/State',
  local_launcher: true,
  can_choose_folders: true,
  can_change_roots: true
};
it('shows the current source location and starts an explicit native folder choice', async () => {
  const onchoose = vi.fn();
  render(SourceFolderChooser, { workspace, onchoose });
  expect(screen.getByText(workspace.import_root)).toBeVisible();
  await fireEvent.click(screen.getByRole('button', { name: 'Choose source logs folder…' }));
  expect(onchoose).toHaveBeenCalledOnce();
});
it('keeps choosing unavailable during import and explains fixed-root browser connections', () => {
  render(SourceFolderChooser, {
    workspace: { ...workspace, can_change_roots: false },
    onchoose: vi.fn()
  });
  expect(screen.getByRole('button', { name: 'Choose source logs folder…' })).toBeDisabled();
  expect(screen.getByRole('status')).toHaveTextContent('Finish the active import');
  cleanup();
  render(SourceFolderChooser, {
    workspace: { ...workspace, local_launcher: false, can_choose_folders: false },
    onchoose: vi.fn()
  });
  expect(screen.queryByRole('button')).not.toBeInTheDocument();
  expect(screen.getByText(/This connection uses a fixed source folder/)).toBeVisible();
});
