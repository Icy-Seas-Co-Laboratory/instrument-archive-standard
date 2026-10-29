import type { Candidate } from './types';
export interface SourceFolder {
  path: string;
  name: string;
  folders: SourceFolder[];
  files: Candidate[];
  descendants: string[];
}
export function sourceTree(sources: Candidate[]): SourceFolder {
  const root: SourceFolder = {
    path: '',
    name: 'Import root',
    folders: [],
    files: [],
    descendants: []
  };
  const folders = new Map<string, SourceFolder>([['', root]]);
  for (const file of sources) {
    const parts = file.path.split('/');
    let parent = root;
    parent.descendants.push(file.path);
    for (let index = 0; index < parts.length - 1; index++) {
      const path = parts.slice(0, index + 1).join('/');
      let folder = folders.get(path);
      if (!folder) {
        folder = { path, name: parts[index], folders: [], files: [], descendants: [] };
        folders.set(path, folder);
        parent.folders.push(folder);
      }
      folder.descendants.push(file.path);
      parent = folder;
    }
    parent.files.push(file);
  }
  function sort(folder: SourceFolder) {
    folder.folders.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
    folder.files.sort((a, b) => a.path.localeCompare(b.path, undefined, { numeric: true }));
    folder.folders.forEach(sort);
  }
  sort(root);
  return root;
}
export function toggleSources(selected: string[], paths: string[], checked: boolean): string[] {
  const next = new Set(selected);
  for (const path of paths) {
    if (checked) next.add(path);
    else next.delete(path);
  }
  return [...next].sort();
}
export function selectionState(paths: string[], selected: Set<string>) {
  const count = paths.reduce((n, path) => n + Number(selected.has(path)), 0);
  return {
    count,
    checked: paths.length > 0 && count === paths.length,
    partial: count > 0 && count < paths.length
  };
}
export function automaticSources(sources: Candidate[]): string[] {
  const usable = sources.filter((file) => /\.(csv|tsv|jsonl|ndjson)$/i.test(file.path));
  const top = new Set(
    usable.map((file) => (file.path.includes('/') ? file.path.split('/')[0] : ''))
  );
  return top.size === 1 && !top.has('') ? usable.map((file) => file.path).sort() : [];
}
