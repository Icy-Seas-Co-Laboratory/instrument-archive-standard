import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, expect, it, vi } from 'vitest';
import PublisherImport from './PublisherImport.svelte';
import { api } from '$lib/api';
vi.mock('$lib/api', () => ({ api: { publisherPreflight: vi.fn(), importPublishers: vi.fn() } }));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});
it('pages source evidence by publisher while submitting the complete preflight', async () => {
  vi.mocked(api.publisherPreflight).mockResolvedValue({
    id: 'complete-preflight',
    path: 'cruise',
    ready: true,
    totals: { files: 52, records: 52, parsed_records: 52 },
    clock: {},
    errors: [],
    warnings: [],
    files: Array.from({ length: 52 }, (_, index) => ({
      path: `file-${index}.csv`,
      publisher_name: index === 51 ? 'CTD2' : 'ADC',
      classification: 'telemetry',
      profile_id: 'reviewed-parser',
      counts: { records: 1 }
    }))
  });
  vi.mocked(api.importPublishers).mockResolvedValue(
    {} as Awaited<ReturnType<typeof api.importPublishers>>
  );
  render(PublisherImport, { sources: [], onstarted: vi.fn().mockResolvedValue(undefined) });
  await fireEvent.click(screen.getByText('Import publisher logs'));
  await fireEvent.input(screen.getByLabelText('Publisher directory'), {
    target: { value: 'cruise' }
  });
  await fireEvent.click(screen.getByRole('button', { name: 'Preflight publisher directory' }));
  await screen.findByRole('tab', { name: /ADC/ });
  await fireEvent.click(screen.getByRole('tab', { name: /ADC/ }));
  expect(screen.getByText('file-0.csv')).toBeInTheDocument();
  expect(screen.queryByText('file-50.csv')).not.toBeInTheDocument();
  await fireEvent.click(screen.getByRole('button', { name: 'Next files' }));
  expect(screen.getByText('file-50.csv')).toBeInTheDocument();
  await fireEvent.click(screen.getByRole('tab', { name: /CTD2/ }));
  expect(screen.getByText('file-51.csv')).toBeInTheDocument();
  await fireEvent.click(screen.getByRole('tab', { name: /ADC/ }));
  expect(screen.getByText('file-0.csv')).toBeInTheDocument();
  await fireEvent.input(screen.getByLabelText('Publisher archive name'), {
    target: { value: 'all-log-types' }
  });
  await fireEvent.click(screen.getByRole('button', { name: 'Build verified publisher archive' }));
  expect(api.importPublishers).toHaveBeenCalledWith('all-log-types', 'complete-preflight');
});

it('scans the selected source folder when the optional publisher subfolder is blank', async () => {
  vi.mocked(api.publisherPreflight).mockResolvedValue({
    id: 'selected-folder',
    path: '.',
    ready: false,
    totals: {},
    clock: {},
    files: [],
    errors: ['Choose a clock'],
    warnings: []
  });
  render(PublisherImport, {
    sources: [],
    sourceRoot: '/Volumes/Cruise/publishers',
    onstarted: vi.fn()
  });
  await fireEvent.click(screen.getByText('Import publisher logs'));
  await fireEvent.click(screen.getByRole('button', { name: 'Preflight publisher directory' }));
  expect(api.publisherPreflight).toHaveBeenCalledWith('.', 'unresolved');
  expect(screen.getByText(/Leave Publisher directory blank/)).toHaveTextContent(
    '/Volumes/Cruise/publishers'
  );
});
