import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { createRawSnippet } from 'svelte';
import { afterEach, expect, it } from 'vitest';
import LogTypeTabs from './LogTypeTabs.svelte';
afterEach(cleanup);
it('supports keyboard navigation and direct jumps across many log types with one associated panel', async () => {
  const items = Array.from({ length: 12 }, (_, index) => ({
    id: `type-${index}`,
    label: `Sensor ${index}`
  }));
  render(LogTypeTabs, {
    id: 'many-types',
    label: 'Instrument log types',
    items,
    value: items[0].id,
    children: createRawSnippet(() => ({ render: () => '<p>Shared editor</p>' }))
  });
  await fireEvent.change(screen.getByLabelText('Jump to instrument log types'), {
    target: { value: 'type-10' }
  });
  expect(screen.getByRole('tab', { name: 'Sensor 10' })).toHaveAttribute('aria-selected', 'true');
  expect(screen.getAllByRole('tabpanel')).toHaveLength(1);
  expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', 'many-types-tab-10');
  await fireEvent.keyDown(screen.getByRole('tab', { name: 'Sensor 10' }), { key: 'End' });
  expect(screen.getByRole('tab', { name: 'Sensor 11' })).toHaveFocus();
  await fireEvent.keyDown(screen.getByRole('tab', { name: 'Sensor 11' }), { key: 'ArrowRight' });
  expect(screen.getByRole('tab', { name: 'Sensor 0' })).toHaveAttribute('aria-selected', 'true');
});
