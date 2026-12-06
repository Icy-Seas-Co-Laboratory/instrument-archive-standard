import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from './api';
import { chooseDesktopFolder, isDesktop } from './desktop';

vi.mock('./desktop', () => ({ isDesktop: vi.fn(), chooseDesktopFolder: vi.fn() }));
afterEach(() => {
  vi.resetAllMocks();
  vi.unstubAllGlobals();
});

describe('workspace folder transport', () => {
  it('uses the desktop dialog command when running in the native application', async () => {
    vi.mocked(isDesktop).mockReturnValue(true);
    vi.mocked(chooseDesktopFolder).mockResolvedValue({
      archive_root: '/Volumes/Archives', import_root: '/Volumes/Source logs', state_root: '/state',
      local_launcher: true, can_choose_folders: true, can_change_roots: true
    });
    const fetcher = vi.fn();
    vi.stubGlobal('fetch', fetcher);
    expect((await api.chooseWorkspaceFolder('imports')).import_root).toBe('/Volumes/Source logs');
    expect(chooseDesktopFolder).toHaveBeenCalledWith('imports');
    expect(fetcher).not.toHaveBeenCalled();
  });

  it('keeps the existing authenticated same-origin API for browser installations', async () => {
    vi.mocked(isDesktop).mockReturnValue(false);
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ import_root: '/new' })));
    vi.stubGlobal('fetch', fetcher);
    expect(await api.chooseWorkspaceFolder('archives')).toEqual({ import_root: '/new' });
    expect(fetcher).toHaveBeenCalledWith('/api/tas/workspace/choose-folder', expect.objectContaining({
      method: 'POST', body: JSON.stringify({ kind: 'archives' })
    }));
    expect(chooseDesktopFolder).not.toHaveBeenCalled();
  });
});
