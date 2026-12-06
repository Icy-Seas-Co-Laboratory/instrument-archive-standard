import type { AnalysisProfile, QueryMode } from './types';

export interface AppliedAnalysis {
  schema_version: 1;
  profile: AnalysisProfile | null;
  saved_id?: string;
  saved_revision?: string;
  requires_run: boolean;
}
export interface ExplorerPreferences {
  selected: string[];
  start?: string;
  end?: string;
  mode?: QueryMode;
  step_seconds?: number;
  timestamp?: string;
}
type Store = Pick<Storage, 'getItem' | 'setItem'>;
const modes: QueryMode[] = ['native', 'series', 'at', 'latest'];
const copy = <T>(value: T): T => JSON.parse(JSON.stringify(value));

export function readAppliedAnalysis(
  archiveId: string,
  store: Store = localStorage
): AppliedAnalysis | null {
  try {
    const value = JSON.parse(
      store.getItem(`ias:analysis:${archiveId}`) ??
        store.getItem(`tas:analysis:${archiveId}`) ??
        'null'
    );
    if (
      value?.schema_version !== 1 ||
      (value.profile !== null &&
        (value.profile?.schema_version !== 1 ||
          typeof value.profile.name !== 'string' ||
          !value.profile.channels ||
          typeof value.profile.channels !== 'object' ||
          Array.isArray(value.profile.channels)))
    )
      return null;
    return copy({
      schema_version: 1,
      profile: value.profile,
      requires_run: !!value.requires_run,
      ...(typeof value.saved_id === 'string' && typeof value.saved_revision === 'string'
        ? { saved_id: value.saved_id, saved_revision: value.saved_revision }
        : {})
    });
  } catch {
    return null;
  }
}
/** Persist only an explicit Apply action; mutable form drafts use another key. */
export function writeAppliedAnalysis(
  archiveId: string,
  value: AppliedAnalysis,
  store: Store = localStorage
): void {
  store.setItem(`ias:analysis:${archiveId}`, JSON.stringify(copy(value)));
}
export function readExplorerPreferences(
  archiveId: string,
  store: Store = localStorage
): ExplorerPreferences | null {
  try {
    const value = JSON.parse(
      store.getItem(`ias:${archiveId}`) ?? store.getItem(`tas:${archiveId}`) ?? 'null'
    );
    if (
      !Array.isArray(value?.selected) ||
      value.selected.some((key: unknown) => typeof key !== 'string')
    )
      return null;
    return {
      selected: [...value.selected],
      ...(typeof value.start === 'string' ? { start: value.start } : {}),
      ...(typeof value.end === 'string' ? { end: value.end } : {}),
      ...(modes.includes(value.mode) ? { mode: value.mode } : {}),
      ...(Number.isFinite(value.step_seconds) && value.step_seconds > 0
        ? { step_seconds: value.step_seconds }
        : {}),
      ...(typeof value.timestamp === 'string' ? { timestamp: value.timestamp } : {})
    };
  } catch {
    return null;
  }
}
export function writeExplorerPreferences(
  archiveId: string,
  value: ExplorerPreferences,
  store: Store = localStorage
): void {
  store.setItem(`ias:${archiveId}`, JSON.stringify(copy(value)));
}
