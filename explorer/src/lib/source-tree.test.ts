import { describe, it, expect } from 'vitest';
import { sourceTree, selectionState, toggleSources, automaticSources } from './source-tree';
const sources = [
  'deployment/ctd/a.csv',
  'deployment/ctd/nested/b.csv',
  'deployment/gps/a.csv',
  'other.csv'
].map((path) => ({ path, label: path }));
describe('folder-aware selection', () => {
  it('keeps same-named files distinct and includes every recursive descendant', () => {
    const tree = sourceTree(sources);
    expect(tree.folders[0].descendants).toEqual(sources.slice(0, 3).map((file) => file.path));
    expect(tree.folders[0].folders[0].descendants).toHaveLength(2);
  });
  it('supports recursive select, partial state, deselect, and deduplication', () => {
    const paths = sources.slice(0, 3).map((file) => file.path);
    let selected = toggleSources([], paths, true);
    selected = toggleSources(selected, [paths[0]], true);
    expect(selected).toHaveLength(3);
    selected = toggleSources(selected, [paths[1]], false);
    expect(selectionState(paths, new Set(selected))).toEqual({
      count: 2,
      checked: false,
      partial: true
    });
    expect(toggleSources(selected, paths, false)).toEqual([]);
  });
  it('suggests all supported files only when there is one clear deployment folder', () => {
    expect(automaticSources(sources)).toEqual([]);
    expect(automaticSources(sources.slice(0, 3))).toHaveLength(3);
    expect(
      automaticSources([{ path: 'deployment/readme.txt', label: 'readme' }, ...sources.slice(0, 3)])
    ).toHaveLength(3);
  });
});
