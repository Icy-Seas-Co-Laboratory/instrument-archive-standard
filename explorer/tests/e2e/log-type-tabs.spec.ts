import { expect, test } from '@playwright/test';

test('builds all log types from independent tabs and keeps hidden clock choices blocking', async ({
  page
}) => {
  await page.goto('/ingestion');
  await page.getByRole('button', { name: 'Create configuration', exact: true }).click();
  const setup = page.getByRole('region', { name: 'Configuration setup', exact: true });
  const expand = setup.getByRole('button', { name: 'Expand folder unconfigured', exact: true });
  if (await expand.count()) await expand.click();
  await setup.getByRole('checkbox', { name: 'unconfigured/sensor.csv', exact: true }).check();
  await setup.getByRole('checkbox', { name: 'unconfigured/numeric.csv', exact: true }).check();
  const tabs = setup.getByRole('tablist', { name: 'Source log types' });
  await expect(tabs.getByRole('tab')).toHaveCount(3);
  await setup.getByLabel('Deployment name', { exact: true }).fill('Tabbed instrument deployment');
  await expect(setup.getByRole('button', { name: 'Create & use configuration' })).toBeDisabled();
  await tabs.getByRole('tab', { name: /sensor.csv/ }).click();
  await setup.getByLabel(/^Units temp_count/).fill('count');
  await tabs.getByRole('tab', { name: /numeric.csv/ }).click();
  await setup.getByLabel(/^Units value /).fill('V');
  await setup.getByLabel(/^Timestamp interpretation /).selectOption('unix');
  await setup.getByLabel(/^Unix time unit /).selectOption('ns');
  await tabs.getByRole('tab', { name: /sensor.csv/ }).click();
  await expect(setup.getByLabel(/^Units temp_count/)).toHaveValue('count');
  await expect(setup.getByLabel(/^Units value /)).toHaveCount(0);
  await expect(setup.getByRole('button', { name: 'Create & use configuration' })).toBeEnabled();
  await page.screenshot({ path: 'test-results/log-types-build-desktop.png', fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(tabs.getByRole('tab', { name: /sensor.csv/ })).toHaveAttribute(
    'aria-selected',
    'true'
  );
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({ path: 'test-results/log-types-build-mobile.png', fullPage: true });
  await page.setViewportSize({ width: 1280, height: 720 });
  await tabs.getByRole('tab', { name: /Deployment/ }).click();
  await expect(setup.getByLabel('Deployment name')).toHaveValue('Tabbed instrument deployment');
  const saved = page.waitForResponse(
    (response) =>
      response.url().endsWith('/configurations') && response.request().method() === 'POST'
  );
  await setup.getByRole('button', { name: 'Create & use configuration' }).click();
  const configuration = await (await saved).json();
  expect(configuration.streams).toHaveLength(2);
  await expect(page.getByRole('combobox', { name: 'Source file 1', exact: true })).toHaveValue(
    'unconfigured/numeric.csv'
  );
  await expect(page.getByRole('combobox', { name: 'Source file 2', exact: true })).toHaveValue(
    'unconfigured/sensor.csv'
  );
});

test('edits source policies and child flagging through the hierarchy with a scoped copy dialog', async ({
  page,
  request
}) => {
  const registered = await request.post('/api/ias/archives', { data: { path: 'demo' } });
  const archive = await registered.json();
  const initial = {
    selected: ['ctd.01.temperature'],
    mode: 'native',
    start: '2026-01-02T00:00:00.000000001Z',
    end: '2026-01-02T00:00:12.000000001Z',
    step_seconds: 1
  };
  await page.addInitScript(
    ({ id, prefs }) => {
      if (!localStorage.getItem(`ias:${id}`))
        localStorage.setItem(`ias:${id}`, JSON.stringify(prefs));
    },
    { id: archive.id, prefs: initial }
  );
  const science: string[] = [];
  page.on('request', (item) => {
    if (item.method() === 'POST' && /\/(query\/start|observations)$/.test(item.url()))
      science.push(item.url());
  });
  await page.goto(`/archives/${archive.id}/settings`);
  const tree = page.getByRole('navigation', { name: 'Archive sources and channels' });
  await expect(tree.getByRole('checkbox')).toHaveCount(0);
  await expect(page.getByLabel('Return query mode')).toHaveCount(0);
  await tree.getByRole('button', { name: 'Edit source ctd.01.csv', exact: true }).click();
  await page.getByRole('combobox', { name: 'Filter method', exact: true }).selectOption('mean');
  await page.getByLabel('Window duration (seconds)', { exact: true }).fill('5');
  await page
    .getByRole('combobox', { name: 'Interpolation method', exact: true })
    .selectOption('nearest');
  await page.getByLabel('Maximum distance (seconds)', { exact: true }).fill('2');
  await page.getByLabel('Profile name').fill('Shared CTD source policy');
  await page.screenshot({ path: 'test-results/hierarchy-source-desktop.png', fullPage: true });
  await tree.getByRole('button', { name: 'Edit ctd.01.temperature', exact: true }).click();
  await page.getByLabel('Display name', { exact: true }).fill('Temperature1 reviewed');
  await page.getByRole('checkbox', { name: 'Flag values outside an acceptable range' }).check();
  await page.getByLabel('Minimum (output units)', { exact: true }).fill('-1');
  await page.getByLabel('Maximum (output units)', { exact: true }).fill('40');
  await page
    .getByRole('button', { name: 'Copy settings to specific channels…', exact: true })
    .click();
  let dialog = page.getByRole('dialog', {
    name: 'Copy settings to specific channels',
    exact: true
  });
  await dialog.getByRole('checkbox', { name: 'Copy to ctd.02.pressure', exact: true }).check();
  await expect(
    dialog.getByRole('checkbox', { name: 'Output flagging', exact: true })
  ).not.toBeChecked();
  await page.screenshot({ path: 'test-results/hierarchy-copy-desktop.png', fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({ path: 'test-results/hierarchy-copy-mobile.png', fullPage: true });
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await page.setViewportSize({ width: 1280, height: 720 });
  await tree.getByRole('button', { name: 'Edit source ctd.02.csv', exact: true }).click();
  await tree.getByRole('button', { name: 'Edit ctd.02.pressure', exact: true }).click();
  await expect(page.getByRole('combobox', { name: 'Filter method', exact: true })).toHaveValue(
    'none'
  );
  await tree.getByRole('button', { name: 'Edit ctd.01.temperature', exact: true }).click();
  await page
    .getByRole('button', { name: 'Copy settings to specific channels…', exact: true })
    .click();
  dialog = page.getByRole('dialog', { name: 'Copy settings to specific channels', exact: true });
  await dialog.getByRole('checkbox', { name: 'Copy to ctd.02.pressure', exact: true }).check();
  await dialog.getByRole('button', { name: 'Review settings copy', exact: true }).click();
  await dialog.screenshot({ path: 'test-results/hierarchy-copy-review.png' });
  await dialog.getByRole('button', { name: 'Copy settings to 1 channel', exact: true }).click();
  await tree.getByRole('button', { name: 'Edit ctd.02.pressure', exact: true }).click();
  await expect(page.getByRole('combobox', { name: 'Filter method', exact: true })).toHaveValue(
    'mean'
  );
  await expect(page.getByLabel('Display name', { exact: true })).toHaveValue('');
  await expect(
    page.getByRole('checkbox', { name: 'Flag values outside an acceptable range' })
  ).not.toBeChecked();
  await page.reload();
  await page.getByRole('button', { name: 'Edit source ctd.02.csv', exact: true }).click();
  await page.getByRole('button', { name: 'Edit ctd.02.pressure', exact: true }).click();
  await expect(page.getByLabel('Window duration (seconds)', { exact: true })).toHaveValue('5');
  expect(science).toHaveLength(0);
  const saving = page.waitForResponse(
    (response) =>
      response.url().endsWith('/analysis-profiles') && response.request().method() === 'POST'
  );
  await page.getByRole('button', { name: 'Save and use in Explorer', exact: true }).click();
  const response = await saving;
  expect(response.ok(), await response.text()).toBeTruthy();
  const saved = await response.json();
  for (const key of [
    'ctd.01.temperature',
    'ctd.01.salinity',
    'ctd.01.pressure',
    'ctd.02.pressure'
  ]) {
    expect(saved.profile.channels[key].smoothing.window_seconds).toBe(5);
    expect(saved.profile.channels[key].interpolation.max_distance_seconds).toBe(2);
  }
  expect(saved.profile.channels['ctd.01.temperature'].flags.gross_range.fail).toEqual([-1, 40]);
  expect(saved.profile.channels['ctd.01.pressure'].flags).toBeNull();
  expect(saved.profile.channels['ctd.02.pressure'].flags).toBeNull();
  await expect(page.getByRole('heading', { name: 'Signal explorer', exact: true })).toBeVisible();
  await expect(page.getByLabel('Query mode')).toHaveValue('native');
  await expect(page.getByLabel('Start (UTC)')).toHaveValue(initial.start);
  await expect(page.locator('.channel-sidebar input:checked')).toHaveCount(1);
  await expect(page.locator('.uplot')).toHaveCount(0);
  expect(science).toHaveLength(0);
  await page.getByLabel('Query mode').selectOption('series');
  const completed = page.waitForResponse(async (response) => {
    if (!/\/query\/jobs\/[^/]+$/.test(response.url()) || !response.ok()) return false;
    const job = await response.json();
    return job.status === 'completed' || job.status === 'failed';
  });
  await page.getByRole('button', { name: 'Run query', exact: true }).click();
  const job = await (await completed).json();
  expect(job.status).toBe('completed');
  expect(job.result.analysis_profile_digest).toBe(saved.revision);
});
