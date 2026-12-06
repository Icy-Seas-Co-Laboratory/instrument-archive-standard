import { afterEach, describe, expect, it, vi } from 'vitest';
import { chooseDesktopFolder, isDesktop, saveDesktopExport } from './desktop';

vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }));

afterEach(() => {
  Reflect.deleteProperty(window, '__TAURI_INTERNALS__');
  vi.clearAllMocks();
});

describe('desktop operations', () => {
  it('does not require or invoke a desktop runtime in a browser', async () => {
    const { invoke } = await import('@tauri-apps/api/core');
    expect(isDesktop()).toBe(false);
    await expect(chooseDesktopFolder('imports')).rejects.toThrow('desktop app');
    expect(invoke).not.toHaveBeenCalled();
  });

  it('passes folder choices and export identities to the native shell', async () => {
    Object.defineProperty(window, '__TAURI_INTERNALS__', { value: {}, configurable: true });
    const { invoke } = await import('@tauri-apps/api/core');
    vi.mocked(invoke).mockResolvedValueOnce({ import_root: '/Volumes/Cruise data' });
    expect(isDesktop()).toBe(true);
    expect(await chooseDesktopFolder('imports')).toEqual({ import_root: '/Volumes/Cruise data' });
    expect(invoke).toHaveBeenCalledWith('desktop_choose_folder', { kind: 'imports' });
    vi.mocked(invoke).mockResolvedValueOnce('/Volumes/Analysis/export.csv');
    expect(await saveDesktopExport('archive', 'job')).toBe('/Volumes/Analysis/export.csv');
    expect(invoke).toHaveBeenCalledWith('desktop_save_export', { archiveId: 'archive', jobId: 'job' });
  });

  it('preserves native dialog cancellation without inventing a saved file', async () => {
    Object.defineProperty(window, '__TAURI_INTERNALS__', { value: {}, configurable: true });
    const { invoke } = await import('@tauri-apps/api/core');
    vi.mocked(invoke).mockResolvedValueOnce(null);
    expect(await saveDesktopExport('archive', 'job')).toBeNull();
  });
});
