import { expect, test, type Locator, type Page } from '@playwright/test';

const systemTime = '2022-07-12T05:01:44.664751050Z';
const systemTimeNs = '1657602104664751050';
const nativeTime = '3740446904.66475105';

async function openPublisherImport(page: Page) {
  await page.goto('/ingestion');
  await page.getByText('Import publisher logs', { exact: true }).click();
  const form = page.locator('details.publisher-import');
  await expect(form.getByLabel('Recorded clock interpretation')).toHaveValue('unresolved');
  await expect(form).toContainText('No GPS correction will be applied');
  return form;
}

async function verifyPanelViewports(page: Page, panel: Locator, state: string) {
  for (const viewport of [
    { name: 'desktop', width: 1280, height: 720 },
    { name: 'mobile', width: 390, height: 844 }
  ]) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await expect
      .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
      .toBeLessThanOrEqual(viewport.width);
    await panel.screenshot({
      path: `test-results/publisher-panel-${state}-${viewport.name}.png`,
      animations: 'disabled'
    });
  }
  await page.setViewportSize({ width: 1280, height: 720 });
}

test('preflights and builds real publisher logs with exact system time and complete reconciliation', async ({
  page,
  request
}) => {
  const form = await openPublisherImport(page);
  await form.getByLabel('Publisher directory', { exact: true }).fill('publisher-ready/publishers');
  await form.getByLabel('Recorded clock interpretation').selectOption('labview-system');
  const checked = page.waitForResponse(
    (response) =>
      response.url().endsWith('/publishers/preflight') && response.request().method() === 'POST'
  );
  await form.getByRole('button', { name: 'Preflight publisher directory', exact: true }).click();
  const checkedResponse = await checked;
  expect(checkedResponse.ok(), await checkedResponse.text()).toBeTruthy();
  const report = await checkedResponse.json();
  expect(report.ready).toBe(true);
  expect(report.totals.files).toBe(4);
  expect(report.totals.records).toBe(3);
  expect(report.totals.parsed_records).toBe(3);
  expect(report.totals.untimed_records).toBe(0);
  expect(report.totals.ancillary_files).toBe(1);
  expect(report.clock.gps_correction_applied).toBe(false);
  expect(
    report.files.some(
      (item: { profile_id?: string }) => item.profile_id === 'dpi.inclinometer.01.positional10.v1'
    )
  ).toBe(true);
  await expect(form.getByText('Preflight ready', { exact: true })).toBeVisible();
  await expect(form).toContainText('3 acquisition records');
  await expect(form).toContainText('1 ancillary files retained');
  const publisherTabs = form.getByRole('tablist', { name: 'Publisher log types' });
  await publisherTabs.getByRole('tab', { name: /CTD 1 Publisher/ }).click();
  await expect(form.getByRole('heading', { name: 'CTD 1 Publisher', exact: true })).toBeVisible();
  await form.locator('.publisher-file summary').first().click();
  await expect(form.locator('.publisher-file').first().getByText(/Parser profile:/)).toBeVisible();
  await verifyPanelViewports(page, form, 'ready');
  await publisherTabs.getByRole('tab', { name: /Inclinometer Publisher/ }).click();
  await expect(form.getByRole('heading', { name: 'Inclinometer Publisher', exact: true })).toBeVisible();
  await form.getByLabel('Publisher archive name', { exact: true }).fill('browser-publisher-import');
  await form.getByRole('button', { name: 'Build verified publisher archive', exact: true }).click();
  const job = page.locator('.job-card').filter({
    has: page.getByRole('heading', { name: 'browser-publisher-import', exact: true })
  });
  await expect(job.getByText('completed', { exact: true })).toBeVisible();
  await expect(job).toContainText('3 records committed');
  await expect(job).toContainText('✓ Full source reconciliation passed');
  await expect(job).toContainText('✓ Archive validation passed');
  const jobsResponse = await request.get('/api/tas/jobs');
  expect(jobsResponse.ok(), await jobsResponse.text()).toBeTruthy();
  const persisted = (await jobsResponse.json()).find(
    (item: { name: string }) => item.name === 'browser-publisher-import'
  );
  expect(persisted.kind).toBe('publishers');
  expect(persisted.reconciliation.source_files_verified).toBe(4);
  expect(persisted.reconciliation.ancillary_files_verified).toBe(1);
  expect(persisted.reconciliation.gps_correction_applied).toBe(false);
  await page.reload();
  await expect(job.getByText('completed', { exact: true })).toBeVisible();
  await job.getByRole('link', { name: 'Open explorer' }).click();
  await expect(page.locator('.observation-table tbody tr').first()).toContainText(systemTime);
  await page
    .getByRole('button', { name: /^Inspect observation ctd\.01\.temperature / })
    .first()
    .click();
  const inspector = page.getByRole('complementary', { name: 'Observation inspector' });
  await expect(inspector).toContainText(systemTime);
  await inspector
    .getByRole('button', { name: 'Inspect raw / decoded record', exact: true })
    .click();
  await expect(inspector.getByRole('heading', { name: 'Original payload preview' })).toBeVisible();
  await expect(inspector).toContainText(nativeTime);
  await expect(inspector).toContainText(systemTimeNs);
  await expect(inspector).toContainText('CTD 1 Publisher/001.csv');
  // The separate provisional stream keeps leading-zero positional text visible
  // without shifting it into the established inclinometer measurement schema.
  await page
    .locator('.channel-sidebar')
    .getByRole('checkbox', {
      name: 'inclinometer.01.positional10.field_2',
      exact: true
    })
    .check();
  await page
    .getByLabel('Browse channel', { exact: true })
    .selectOption('inclinometer.01.positional10.field_2');
  const positional = page.locator('.observation-table tbody tr').filter({
    hasText: 'inclinometer.01.positional10.field_2'
  });
  await expect(positional).toHaveCount(1);
  await expect(positional).toContainText('001');
  await expect(positional).toContainText(systemTime);
});

test('shows unresolved publisher preflight blockers and prevents archive construction', async ({
  page
}) => {
  const form = await openPublisherImport(page);
  await form
    .getByLabel('Publisher directory', { exact: true })
    .fill('publisher-blocked/publishers');
  await form.getByLabel('Recorded clock interpretation').selectOption('labview-system');
  const checked = page.waitForResponse(
    (response) =>
      response.url().endsWith('/publishers/preflight') && response.request().method() === 'POST'
  );
  await form.getByRole('button', { name: 'Preflight publisher directory', exact: true }).click();
  const report = await (await checked).json();
  expect(report.ready).toBe(false);
  expect(report.totals.unresolved_files).toBe(1);
  await expect(form.getByText('Preflight blocked', { exact: true })).toBeVisible();
  await expect(form).toContainText('Unreviewed Publisher/unreviewed.csv');
  await expect(
    form.getByRole('button', { name: 'Build verified publisher archive', exact: true })
  ).toHaveCount(0);
  await verifyPanelViewports(page, form, 'blocked');
  // Reinterpreting the clock invalidates the reviewed report; stale ready or
  // blocked reports cannot be used after changing import choices.
  await form.getByLabel('Recorded clock interpretation').selectOption('unresolved');
  await expect(form.getByText('Preflight blocked', { exact: true })).toHaveCount(0);
  await expect(
    form.getByRole('button', { name: 'Preflight publisher directory', exact: true })
  ).toBeEnabled();
});
