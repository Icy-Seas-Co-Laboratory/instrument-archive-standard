import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, describe, it, expect, vi } from 'vitest';
import SourceBrowser from './SourceBrowser.svelte';
afterEach(cleanup);
const files = ['deployment/a/one.csv', 'deployment/a/nested/two.csv', 'deployment/b/one.csv'].map(
  (path) => ({ path, label: path, size_bytes: 5 })
);
describe('source folder browser', () => {
  it('selects recursively without opening folders, with partial ancestor states', async () => {
    const onchange = vi.fn();
    render(SourceBrowser, { sources: files, onchange });
    const folder = screen.getByRole('checkbox', {
      name: 'Select folder deployment/a'
    });
    await fireEvent.click(folder);
    expect(onchange).toHaveBeenLastCalledWith([
      'deployment/a/nested/two.csv',
      'deployment/a/one.csv'
    ]);
    expect(screen.getByRole('checkbox', { name: 'Select all files' })).toBePartiallyChecked();
    await fireEvent.click(screen.getByRole('button', { name: 'Expand folder deployment/a' }));
    await fireEvent.click(screen.getByRole('checkbox', { name: 'deployment/a/one.csv' }));
    expect(folder).toBePartiallyChecked();
    expect(onchange).toHaveBeenLastCalledWith(['deployment/a/nested/two.csv']);
  });
  it('selects all files even when a filter hides some, then clears all selection', async () => {
    const onchange = vi.fn();
    render(SourceBrowser, { sources: files, onchange });
    await fireEvent.input(screen.getByRole('textbox', { name: 'Filter source files' }), {
      target: { value: 'nested' }
    });
    await fireEvent.click(screen.getByRole('checkbox', { name: 'Select all files' }));
    expect(onchange).toHaveBeenLastCalledWith(files.map((file) => file.path).sort());
    await fireEvent.click(screen.getByRole('button', { name: 'Clear selection' }));
    expect(onchange).toHaveBeenLastCalledWith([]);
  });
});
