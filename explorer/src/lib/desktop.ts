import type { Workspace } from './types';

/** Native operations stay behind the desktop shell; browser use needs no Tauri runtime. */
export function isDesktop(): boolean {
  return typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window;
}

async function nativeCommand<T>(command: string, args: Record<string, unknown>): Promise<T> {
  if (!isDesktop()) throw new Error('This action is available in the IAS Explorer desktop app.');
  const { invoke } = await import('@tauri-apps/api/core');
  return invoke<T>(command, args);
}

export function chooseDesktopFolder(kind: 'archives' | 'imports'): Promise<Workspace> {
  return nativeCommand('desktop_choose_folder', { kind });
}

export function saveDesktopExport(
  archiveId: string,
  jobId: string,
  manifest = false
): Promise<string | null> {
  return nativeCommand('desktop_save_export', {
    archiveId,
    jobId,
    ...(manifest ? { manifest: true } : {})
  });
}
