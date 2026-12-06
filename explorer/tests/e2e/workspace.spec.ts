import { expect, test } from '@playwright/test';
import { mkdir } from 'node:fs/promises';

test('shows only the global archives location, keeps source selection in ingestion, and opens a sample', async ({
  page
}) => {
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Start here', exact: true })).toBeVisible();
  const workspace = await (await page.request.get('/api/ias/workspace')).json();
  const location = page.getByRole('region', { name: 'Archives location', exact: true });
  await expect(location).toContainText(workspace.archive_root);
  await expect(page.getByText(workspace.import_root, { exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: /Choose source logs folder/ })).toHaveCount(0);
  await page.getByRole('link', { name: 'Build from source logs', exact: true }).click();
  await expect(
    page.getByRole('region', { name: 'Source logs location', exact: true })
  ).toContainText(workspace.import_root);
  await page.goto('/');
  await mkdir('test-results', { recursive: true });
  await page.screenshot({ path: 'test-results/launcher-home.png', fullPage: true });
  await page.getByRole('button', { name: 'Try sample data', exact: true }).click();
  await expect(page).toHaveURL(/\/archives\//);
  await expect(page.locator('.channel-sidebar')).toBeVisible();
  await expect(page.locator('.uplot')).toHaveCount(2);
  await page.getByRole('link', { name: 'Help', exact: true }).click();
  await expect(
    page.getByRole('heading', { name: 'Launch and keep Explorer running' })
  ).toBeVisible();
  await expect(page.getByText('It is not a promise', { exact: false })).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByRole('heading', { name: 'From logs to observations.' })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({ path: 'test-results/launcher-help-mobile.png', fullPage: true });
});

test('keeps the legacy TAS API route compatible with IAS', async ({ request }) => {
  const current = await request.get('/api/ias/workspace');
  const legacy = await request.get('/api/tas/workspace');
  expect(current.ok()).toBeTruthy();
  expect(legacy.ok()).toBeTruthy();
  expect(await legacy.json()).toEqual(await current.json());
  expect([400, 404]).toContain((await request.get('/api/tas/unknown')).status());
});
