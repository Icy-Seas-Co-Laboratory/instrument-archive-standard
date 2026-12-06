import { expect, test } from '@playwright/test';

test('chooses a source folder from ingestion, preserves cancellation, and resets old mappings on change', async ({
  page,
  request
}) => {
  const workspace = await (await request.get('/api/ias/workspace')).json();
  const original = await (await request.get('/api/ias/candidates')).json();
  const nextRoot = '/Volumes/Science Data/Cruise archive/Publisher logs';
  let choices = 0,
    changed = false;
  await page.route('**/api/ias/workspace', (route) =>
    route.fulfill({ json: { ...workspace, can_choose_folders: true, can_change_roots: true } })
  );
  await page.route('**/api/ias/workspace/choose-folder', async (route) => {
    expect(route.request().postDataJSON()).toEqual({ kind: 'imports' });
    choices += 1;
    changed = choices >= 3;
    await route.fulfill({
      json: {
        ...workspace,
        can_choose_folders: true,
        can_change_roots: true,
        import_root: changed ? nextRoot : workspace.import_root,
        cancelled: choices === 1
      }
    });
  });
  await page.route('**/api/ias/candidates', (route) =>
    route.fulfill({
      json: changed
        ? {
            ...original,
            configs: [
              { ...original.configs[0], path: 'other-config.toml', label: 'other-config.toml' }
            ],
            sources: [{ path: 'new-root-only.csv', label: 'new-root-only.csv', size_bytes: 20 }],
            truncated: false
          }
        : original
    })
  );
  await page.goto('/ingestion');
  const location = page.getByRole('region', { name: 'Source logs location', exact: true });
  await expect(location).toContainText(workspace.import_root);
  await page.getByRole('combobox', { name: 'Instrument configuration', exact: true }).selectOption('instruments.toml');
  const inputs = page.getByRole('region', { name: 'Import source files', exact: true });
  await inputs.getByRole('checkbox', { name: 'ctd.csv', exact: true }).check();
  await page.getByLabel('Record stream 1').selectOption('ctd.01.csv');
  await page.getByLabel('Archive name', { exact: true }).fill('Keep-this-name');
  await page.getByRole('button', { name: 'Create configuration', exact: true }).click();
  const setup = page.getByRole('region', { name: 'Configuration setup', exact: true });
  await setup.getByRole('checkbox', { name: 'ctd.csv', exact: true }).check();
  await setup.getByLabel('Deployment name', { exact: true }).fill('Keep setup on cancel');
  await location.getByRole('button', { name: 'Choose source logs folder…', exact: true }).click();
  await expect(setup.getByLabel('Deployment name', { exact: true })).toHaveValue(
    'Keep setup on cancel'
  );
  await expect(page.getByLabel('Record stream 1')).toHaveValue('ctd.01.csv');
  await location.getByRole('button', { name: 'Choose source logs folder…', exact: true }).click();
  await expect(setup.getByLabel('Deployment name', { exact: true })).toHaveValue(
    'Keep setup on cancel'
  );
  await location.getByRole('button', { name: 'Choose source logs folder…', exact: true }).click();
  await expect(location).toContainText(nextRoot);
  await expect(setup.getByLabel('Deployment name')).toHaveCount(0);
  await expect(
    inputs.getByRole('checkbox', { name: 'new-root-only.csv', exact: true })
  ).not.toBeChecked();
  await expect(inputs.getByRole('checkbox', { name: 'ctd.csv', exact: true })).toHaveCount(0);
  await expect(page.getByLabel('Archive name', { exact: true })).toHaveValue('Keep-this-name');
  await expect(
    page.getByRole('combobox', { name: 'Instrument configuration', exact: true })
  ).toHaveValue('other-config.toml');
  await expect(page.getByRole('button', { name: 'Start import job', exact: true })).toBeDisabled();
  await expect(
    page.getByText(/Previous file selections, stream mappings, and preflight were cleared/)
  ).toBeVisible();
  await page.screenshot({ path: 'test-results/source-folder-desktop.png', fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({ path: 'test-results/source-folder-mobile.png', fullPage: true });
});
