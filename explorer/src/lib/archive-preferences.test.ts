import { describe, expect, it } from 'vitest';
import {
  readAppliedAnalysis,
  readExplorerPreferences,
  writeAppliedAnalysis,
  writeExplorerPreferences
} from './archive-preferences';
const memory = () => {
  const values = new Map<string, string>();
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => {
      values.set(key, value);
    }
  };
};
describe('archive analysis handoff', () => {
  it('reads existing TAS preferences but writes IAS keys with precedence', () => {
    const store = memory();
    store.setItem('tas:one', JSON.stringify({ selected: ['legacy'], mode: 'native' }));
    store.setItem(
      'tas:analysis:one',
      JSON.stringify({ schema_version: 1, profile: null, requires_run: true })
    );
    expect(readExplorerPreferences('one', store)?.selected).toEqual(['legacy']);
    expect(readAppliedAnalysis('one', store)?.requires_run).toBe(true);
    writeExplorerPreferences('one', { selected: ['current'] }, store);
    writeAppliedAnalysis('one', { schema_version: 1, profile: null, requires_run: false }, store);
    expect(readExplorerPreferences('one', store)?.selected).toEqual(['current']);
    expect(readAppliedAnalysis('one', store)?.requires_run).toBe(false);
    expect(JSON.parse(store.getItem('tas:one')!).selected).toEqual(['legacy']);
  });

  it('stores immutable per-archive snapshots and requires an explicit query after applying', () => {
    const store = memory();
    const profile = {
      schema_version: 1 as const,
      name: 'Cruise',
      description: '',
      channels: {
        'ctd.temperature': {
          interpolation: { method: 'nearest' as const, max_distance_seconds: 30 }
        }
      }
    };
    writeAppliedAnalysis(
      'one',
      { schema_version: 1, profile, saved_id: 'id', saved_revision: 'hash', requires_run: true },
      store
    );
    profile.channels['ctd.temperature'].interpolation.max_distance_seconds = 999;
    expect(readAppliedAnalysis('one', store)).toMatchObject({
      requires_run: true,
      saved_revision: 'hash',
      profile: { channels: { 'ctd.temperature': { interpolation: { max_distance_seconds: 30 } } } }
    });
    expect(readAppliedAnalysis('two', store)).toBeNull();
    writeAppliedAnalysis('one', { schema_version: 1, profile: null, requires_run: true }, store);
    expect(readAppliedAnalysis('one', store)?.profile).toBeNull();
  });
  it('preserves query controls without turning malformed or legacy preferences into automatic queries', () => {
    const store = memory();
    writeExplorerPreferences(
      'archive',
      { selected: ['a'], mode: 'series', step_seconds: 3600, start: 'left', end: 'right' },
      store
    );
    expect(readExplorerPreferences('archive', store)).toMatchObject({
      selected: ['a'],
      mode: 'series',
      step_seconds: 3600
    });
    store.setItem(
      'ias:archive',
      JSON.stringify({ selected: ['a'], mode: 'invalid', step_seconds: -1 })
    );
    expect(readExplorerPreferences('archive', store)).toEqual({ selected: ['a'] });
    store.setItem('ias:analysis:archive', '{broken');
    expect(readAppliedAnalysis('archive', store)).toBeNull();
    store.setItem('ias:archive', JSON.stringify({ selected: [7] }));
    expect(readExplorerPreferences('archive', store)).toBeNull();
  });
});
