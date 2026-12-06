import { expect, test, type APIRequestContext, type Page } from '@playwright/test';
import { mkdir, readFile, rename } from 'node:fs/promises';

function completedPlot(page: Page, channel = 'ctd.01.temperature') {
  return page
    .waitForResponse(async (response) => {
      if (
        !/\/query\/jobs\/[^/]+$/.test(response.url()) ||
        response.request().method() !== 'GET' ||
        !response.ok()
      )
        return false;
      const job = await response.json();
      return (
        job.status === 'completed' &&
        job.result?.series?.some((series: { channel: string }) => series.channel === channel)
      );
    })
    .then((response) => ({
      json: async () => (await response.json()).result,
      ok: () => response.ok()
    }));
}

interface RegisteredArchive {
  id: string;
  path: string;
  name: string;
}

test.beforeEach(async () => {
  // A forcibly timed-out worker may exit before the no-config test's finally
  // runs. Recover its isolated input before starting another browser scenario.
  try {
    await rename('.e2e/instruments.toml.hidden', '.e2e/imports/instruments.toml');
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error;
  }
});

async function registered(request: APIRequestContext, path = 'demo'): Promise<RegisteredArchive> {
  const registration = await request.post('/api/ias/archives', { data: { path } });
  expect(registration.ok(), await registration.text()).toBeTruthy();
  return registration.json() as Promise<RegisteredArchive>;
}

async function openDemo(page: Page, request: APIRequestContext) {
  const archive = await registered(request);
  await page.goto(`/archives/${archive.id}`);
  await expect(
    page
      .locator('.channel-sidebar')
      .getByRole('checkbox', { name: 'ctd.01.temperature', exact: true })
  ).toBeVisible();
  await expect(page.locator('.observation-table')).toBeVisible();
  await expect(page.locator('.uplot')).toHaveCount(2);
  await expect(page.getByRole('button', { name: 'Run query', exact: true })).toBeEnabled();
  return archive;
}

async function screenshot(page: Page, name: string) {
  await mkdir('docs/screenshots', { recursive: true });
  await page.screenshot({ path: `docs/screenshots/${name}.png`, fullPage: true });
}

async function expandFolder(page: Page, path: string) {
  const expand = page.getByRole('button', { name: `Expand folder ${path}`, exact: true });
  if (await expand.count()) await expand.click();
}

async function createConfiguration(
  page: Page
): Promise<{ path: string; streams: { key: string }[] }> {
  const action = page.getByRole('button', { name: 'Create & use configuration', exact: true });
  await expect(action).toBeEnabled();
  const response = page.waitForResponse(
    (r) => r.url().endsWith('/configurations') && r.request().method() === 'POST'
  );
  await action.click();
  const saved = await response;
  expect(saved.ok(), await saved.text()).toBeTruthy();
  return saved.json();
}

test('registers a validated real archive and surfaces an invalid archive diagnostic', async ({
  page
}) => {
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'No archives registered' })).toBeVisible();
  await page.getByLabel('Existing archive').selectOption('invalid');
  await page.getByRole('button', { name: 'Validate & register' }).click();
  await expect(page.getByRole('alert')).toBeVisible();
  await page.getByLabel('Existing archive').selectOption('demo');
  await page.getByRole('button', { name: 'Validate & register' }).click();
  const card = page.locator('article.archive-card').filter({ hasText: 'demo' });
  await expect(card.getByText('✓ Validated')).toBeVisible();
  await expect(card.getByText('7 instruments')).toBeVisible();
  await expect(card.getByRole('link', { name: 'Open explorer' })).toBeVisible();
  await screenshot(page, 'archive-catalog');
});

test('handles a disconnected service and offers a retry', async ({ page }) => {
  await page.route('**/api/ias/**', (route) =>
    route.fulfill({
      status: 503,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: 'The IAS service is unavailable. Start ias explorer and check IAS_API_URL.'
      })
    })
  );
  await page.goto('/');
  await expect(page.getByRole('alert')).toContainText('unavailable');
  await expect(page.getByRole('button', { name: 'Retry connection' })).toBeVisible();
});

test('discovers channels, plots separate units, filters QC, inspects source records, and exports native CSV', async ({
  page,
  request
}) => {
  await openDemo(page, request);
  await expect(
    page.getByRole('region', { name: 'Plot ctd.01.temperature', exact: true })
  ).toBeVisible();
  await expect(
    page.getByRole('region', { name: 'Plot ctd.01.pressure', exact: true })
  ).toBeVisible();
  await expect(page.locator('.uplot')).toHaveCount(2);
  const heading = page
    .locator('.channel-sidebar')
    .getByRole('checkbox', { name: 'flight.01.heading', exact: true });
  await heading.check();
  await expect(
    page.getByRole('region', { name: 'Plot flight.01.heading', exact: true })
  ).toBeVisible();
  await expect(page.locator('.uplot')).toHaveCount(3);
  await heading.uncheck();
  await expect(
    page.getByRole('region', { name: 'Plot flight.01.heading', exact: true })
  ).toHaveCount(0);
  await page.getByLabel('Start (UTC)').fill('2026-01-02T00:00:00.000000000Z');
  await page.getByLabel('End (UTC)').fill('2026-01-02T00:00:12.000000000Z');
  const response = completedPlot(page);
  await page.getByRole('button', { name: 'Run query', exact: true }).click();
  const result = await (await response).json();
  expect(result.mode).toBe('native');
  expect(result.series).toHaveLength(1);
  expect(result.series[0].rows.some((row: { value: unknown }) => row.value === null)).toBeTruthy();
  await page.getByLabel('QC display').selectOption('4');
  const rows = page.locator('.observation-table tbody tr');
  await expect(rows.first()).toContainText('4 · Fail');
  expect(await rows.count()).toBeGreaterThan(0);
  for (const row of await rows.all()) await expect(row).toContainText('4 · Fail');
  await page
    .getByRole('button', { name: /^Inspect observation ctd\.01\.temperature/ })
    .first()
    .click();
  const inspector = page.getByRole('complementary', { name: 'Observation inspector' });
  await expect(inspector).toContainText('Aggregate quality');
  await expect(inspector).toContainText('4 · Fail');
  await expect(inspector).toContainText('Individual QC test results');
  await expect(inspector).toContainText('Frozen configuration:');
  await expect(inspector.getByText('Frozen source QC policy')).toBeVisible();
  await inspector.getByRole('button', { name: 'Inspect raw / decoded record' }).click();
  await expect(inspector.getByRole('heading', { name: 'Original payload preview' })).toBeVisible();
  await expect(inspector).toContainText('9000');
  await page.getByLabel('QC display').selectOption('9');
  await expect(rows.first()).toContainText('9 · Missing');
  await page.getByLabel('QC display').selectOption('all');
  await page.getByLabel('Native values', { exact: true }).check();
  await screenshot(page, 'signal-explorer');
  const downloadEvent = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Export CSV' }).click();
  const download = await downloadEvent;
  const path = await download.path();
  expect(path).not.toBeNull();
  const csv = await readFile(path!, 'utf8');
  expect(csv).toContain('ctd.01.temperature');
  expect(csv).toContain('timestamp');
  expect(csv).toContain('qc');
  expect(csv.split('\n').length).toBeGreaterThan(400);
});

test('distinguishes interpolated evaluations, regular grids, and actual latest observations', async ({
  page,
  request
}) => {
  await openDemo(page, request);
  await page.getByLabel('Query mode').selectOption('at');
  await page.getByLabel('Timestamp (UTC)').fill('2026-01-02T00:00:00.025000000Z');
  let response = completedPlot(page);
  await page.getByRole('button', { name: 'Run query', exact: true }).click();
  let result = await (await response).json();
  expect(result.series[0].rows[0].status).toBe('interpolated');
  await page
    .getByRole('button', { name: /^Inspect observation ctd\.01\.temperature/ })
    .first()
    .click();
  await expect(page.getByRole('complementary', { name: 'Observation inspector' })).toContainText(
    'Interpolated estimate'
  );
  await expect(page.getByRole('complementary', { name: 'Observation inspector' })).toContainText(
    'Supporting archived observations'
  );
  await expect(page.getByRole('complementary', { name: 'Observation inspector' })).toContainText(
    'Frozen configuration:'
  );
  await screenshot(page, 'interpolated-inspector');
  await page.getByLabel('Query mode').selectOption('series');
  await page.getByLabel('Start (UTC)').fill('2026-01-02T00:00:00Z');
  await page.getByLabel('End (UTC)').fill('2026-01-02T00:00:01Z');
  await page.getByLabel('Step (seconds)').fill('0.2');
  response = completedPlot(page);
  await page.getByRole('button', { name: 'Run query', exact: true }).click();
  result = await (await response).json();
  expect(result.mode).toBe('series');
  expect(result.series[0].rows).toHaveLength(5);
  await page.getByLabel('Query mode').selectOption('latest');
  await page.getByLabel('Timestamp (UTC)').fill('');
  const latestTimestamps: string[] = [];
  page.on('request', (request) => {
    if (request.url().endsWith('/query/start') && request.method() === 'POST') {
      const query = request.postDataJSON();
      if (query.mode === 'latest') latestTimestamps.push(query.timestamp);
    }
  });
  response = completedPlot(page);
  await page.getByRole('button', { name: 'Run query', exact: true }).click();
  result = await (await response).json();
  expect(result.mode).toBe('latest');
  expect(result.series[0].rows).toHaveLength(1);
  expect(result.series[0].rows[0].status).not.toBe('interpolated');
  await expect(page.locator('.observation-table tbody tr')).toHaveCount(1);
  expect(latestTimestamps).toHaveLength(2);
  expect(latestTimestamps[0]).toBeTruthy();
  expect(new Set(latestTimestamps).size).toBe(1);
});

test('shows no observations for an empty archive', async ({ page, request }) => {
  const archive = await registered(request, 'empty');
  const started: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/query/start'))
      started.push(request.url());
  });
  await page.goto(`/archives/${archive.id}`);
  await expect(page.getByText(/No bounded time range is available/)).toBeVisible();
  expect(started).toHaveLength(0);
  await page.getByLabel('Start (UTC)').fill('2026-01-02T00:00:00Z');
  await page.getByLabel('End (UTC)').fill('2026-01-02T00:00:12Z');
  await page.getByRole('button', { name: 'Run query', exact: true }).click();
  await expect(
    page.getByText('No observations for ctd.01.temperature in this interval.')
  ).toBeVisible();
  await expect(page.locator('.observation-table tbody tr')).toHaveCount(0);
});

test('plots and exports more than ten thousand exact regular-grid evaluations', async ({
  page,
  request
}) => {
  await openDemo(page, request);
  await page
    .locator('.channel-sidebar')
    .getByRole('checkbox', { name: 'ctd.01.pressure', exact: true })
    .uncheck();
  await page.getByLabel('Query mode').selectOption('series');
  await page.getByLabel('Start (UTC)').fill('2026-01-02T00:00:00.000000001Z');
  await page.getByLabel('End (UTC)').fill('2026-01-02T00:00:02.000000001Z');
  await page.getByLabel('Step (seconds)').fill('0.0001');
  const prepared = completedPlot(page);
  await page.getByRole('button', { name: 'Run query', exact: true }).click();
  const result = await (await prepared).json();
  expect(result.series[0].total_points).toBe(20000);
  expect(result.series[0].rows.length).toBeLessThanOrEqual(3000);
  await expect(
    page.getByText('Exact requested grid: 0.0001 seconds.', { exact: false })
  ).toBeVisible();
  await expect(page.locator('.observation-table tbody tr')).toHaveCount(100);
  await page.getByRole('button', { name: 'Next page', exact: true }).click();
  await expect(page.locator('.observation-table tbody tr').first()).toContainText(
    '2026-01-02T00:00:00.010000001Z'
  );
  const downloaded = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Export CSV', exact: false }).click();
  const path = await (await downloaded).path();
  const lines = (await readFile(path!, 'utf8')).trim().split(/\r?\n/);
  expect(lines).toHaveLength(20001);
  expect(lines[1]).toContain('1767312000000000001');
  expect(lines.at(-1)).toContain('1767312001999900001');
});

test('cancels expensive work while retaining completed plots', async ({ page, request }) => {
  await openDemo(page, request);
  await page.getByLabel('Query mode').selectOption('series');
  await page.getByLabel('Start (UTC)').fill('2026-01-02T00:00:00Z');
  await page.getByLabel('End (UTC)').fill('2026-01-02T00:00:02Z');
  await page.getByLabel('Step (seconds)').fill('0.000000001');
  await page.getByRole('button', { name: 'Run query', exact: true }).click();
  await expect(page.locator('.uplot')).toHaveCount(2);
  await page.getByRole('button', { name: 'Cancel query', exact: true }).click();
  await expect(
    page.getByText('Query cancelled. Previous plots remain available', { exact: false })
  ).toBeVisible();
  await expect(page.locator('.uplot')).toHaveCount(2);
  const started = page.waitForResponse(
    (response) => /\/exports$/.test(response.url()) && response.request().method() === 'POST'
  );
  await page.getByRole('button', { name: 'Export CSV', exact: false }).click();
  const job = await (await started).json();
  await page.getByRole('button', { name: 'Cancel export', exact: true }).click();
  await expect(page.getByText('Export cancelled.', { exact: true })).toBeVisible();
  await expect
    .poll(
      async () =>
        (
          await (
            await request.get(
              `/api/ias/archives/${(await registered(request)).id}/exports/${job.job_id}`
            )
          ).json()
        ).status
    )
    .toBe('cancelled');
});

test('bounds a large real series on the server while native CSV remains full resolution', async ({
  page,
  request
}) => {
  const archive = await registered(request, 'large');
  await page.goto(`/archives/${archive.id}`);
  await expect(page.locator('.uplot')).toHaveCount(2);
  await page.getByRole('button', { name: 'Full coverage', exact: true }).click();
  const queryResponse = completedPlot(page);
  await page.getByRole('button', { name: 'Run query', exact: true }).click();
  const query = await (await queryResponse).json();
  expect(query.series[0].downsampled).toBe(true);
  expect(query.series[0].total_points).toBe(20000);
  expect(query.series[0].rows.length).toBeLessThanOrEqual(3000);
  await expect(page.getByText(/Overview of .* observations/).first()).toBeVisible();
  await expect(page.locator('.observation-table tbody tr')).toHaveCount(100);
  const nextPage = page.waitForResponse(
    (response) =>
      response.url().endsWith('/observations') && !!response.request().postDataJSON().cursor
  );
  await page.getByRole('button', { name: 'Next page', exact: true }).click();
  const fullRows = (await (await nextPage).json()).rows;
  expect(fullRows).toHaveLength(100);
  const plottedTimes = new Set(
    query.series[0].rows.map((row: { timestamp_ns: string }) => row.timestamp_ns)
  );
  const unplotted = fullRows.find(
    (row: { timestamp_ns: string }) => !plottedTimes.has(row.timestamp_ns)
  );
  expect(unplotted).toBeTruthy();
  await page
    .getByRole('button', {
      name: `Inspect observation ctd.01.temperature ${unplotted.timestamp_ns}`,
      exact: true
    })
    .click();
  await expect(page.getByRole('complementary', { name: 'Observation inspector' })).toContainText(
    `"record_id": ${unplotted.record_id}`
  );
  await screenshot(page, 'large-data-overview');
  const downloadEvent = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Export CSV' }).click();
  const path = await (await downloadEvent).path();
  expect((await readFile(path!, 'utf8')).split('\n').length).toBeGreaterThanOrEqual(40_001);
});

test('imports server-side sources in a persisted real job and preserves nanosecond timestamps', async ({
  page
}) => {
  await page.goto('/ingestion');
  await page.getByLabel('Archive name', { exact: true }).fill('browser-import');
  await page
    .getByRole('combobox', { name: /^Instrument configuration/ })
    .selectOption('instruments.toml');
  await page.getByLabel('Source file 1').selectOption('ctd.csv');
  await page.getByLabel('Record stream 1').selectOption('ctd.01.csv');
  await page.getByRole('button', { name: 'Start import job' }).click();
  const job = page
    .locator('.job-card')
    .filter({ has: page.getByRole('heading', { name: 'browser-import', exact: true }) });
  await expect(job.getByText('completed', { exact: true })).toBeVisible();
  await expect(job.getByText('2 records committed')).toBeVisible();
  await expect(job.getByText('✓ Archive validation passed')).toBeVisible();
  await expect(job.getByRole('progressbar')).toHaveAttribute('value', '1');
  await screenshot(page, 'ingestion-completed');
  await page.reload();
  await expect(job.getByText('completed', { exact: true })).toBeVisible();
  await job.getByRole('link', { name: 'Open explorer' }).click();
  await expect(page.locator('.observation-table tbody tr').first()).toContainText(
    '2026-01-02T00:00:00.000000001Z'
  );
});

test('shows persisted job errors and warnings without requiring an open import request', async ({
  page
}) => {
  // This controlled transport fixture exercises a persisted failure in the UI;
  // successful import, progress, persistence and querying use the actual backend.
  await page.route('**/api/ias/jobs', (route) =>
    route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify([
        {
          id: 'failed-fixture',
          name: 'Interrupted source import',
          status: 'failed',
          archive_id: null,
          completed_sources: 0,
          total_sources: 1,
          record_count: 0,
          warnings: ['Source could not be imported.'],
          errors: ['Source file disappeared before ingestion.'],
          validation: null,
          sources: [{ path: 'ctd.csv', stream: 'ctd.01.csv', status: 'failed', record_count: 0 }],
          created_at: '2026-01-02T00:00:00Z',
          updated_at: '2026-01-02T00:00:01Z'
        }
      ])
    })
  );
  await page.goto('/ingestion');
  const job = page.locator('.job-card').filter({ hasText: 'Interrupted source import' });
  await expect(job.getByText('failed', { exact: true })).toBeVisible();
  await expect(job.getByRole('alert')).toHaveText('Source file disappeared before ingestion.');
  await expect(job).toContainText('Source could not be imported.');
  await expect(job.getByRole('link', { name: 'Open explorer' })).toHaveCount(0);
});

test('queries a zoomed range from chart selection and pans through the archive', async ({
  page,
  request
}) => {
  await openDemo(page, request);
  const canvas = page.locator('.u-over').first();
  await expect(canvas).toBeVisible();
  await canvas.scrollIntoViewIfNeeded();
  const area = await canvas.boundingBox();
  expect(area).not.toBeNull();
  const zoomResponse = completedPlot(page);
  await page.mouse.move(area!.x + area!.width * 0.15, area!.y + area!.height / 2);
  await page.mouse.down();
  await page.mouse.move(area!.x + area!.width * 0.65, area!.y + area!.height / 2, { steps: 10 });
  await page.mouse.up();
  const zoom = await (await zoomResponse).json();
  expect(zoom.series[0].total_points).toBeGreaterThan(0);
  expect(zoom.series[0].total_points).toBeLessThan(210);
  const zoomStart = await page.getByLabel('Start (UTC)').inputValue();
  const panResponse = completedPlot(page);
  await page.getByRole('button', { name: 'Pan later' }).click();
  expect((await panResponse).ok()).toBeTruthy();
  await expect(page.getByLabel('Start (UTC)')).not.toHaveValue(zoomStart);
});

test('keeps the catalog and scientific explorer usable at a mobile viewport', async ({
  page,
  request
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Your observations, in context.' })).toBeVisible();
  await expect(page.getByLabel('Existing archive')).toBeEnabled();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await openDemo(page, request);
  await expect(page.locator('.uplot')).toHaveCount(2);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page
    .getByRole('button', { name: /^Inspect observation ctd\.01\.temperature/ })
    .first()
    .click();
  await expect(page.getByRole('complementary', { name: 'Observation inspector' })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await screenshot(page, 'mobile-explorer');
});

test('creates a validated instrument configuration from unconfigured CSV and imports native counts', async ({
  page,
  request
}) => {
  // Only isolated test input is renamed: exercise genuine discovery with no TOML
  // before returning the existing fixture to its original location.
  const original = '.e2e/imports/instruments.toml';
  const hidden = '.e2e/instruments.toml.hidden';
  await rename(original, hidden);
  try {
    const candidates = await (await request.get('/api/ias/candidates')).json();
    expect(candidates.configs).toHaveLength(0);
    await page.goto('/ingestion');
    await expect(page.getByText(/No instrument configuration.*found/i)).toBeVisible();
    const clear = page
      .getByRole('region', { name: 'Configuration setup', exact: true })
      .getByRole('button', { name: 'Clear selection', exact: true });
    if (await clear.isEnabled()) await clear.click();
    await expandFolder(page, 'unconfigured');
    await page.getByRole('checkbox', { name: 'unconfigured/sensor.csv', exact: true }).check();
    await expect(
      page.getByRole('button', { name: 'Create & use configuration', exact: true })
    ).toBeEnabled();
    await screenshot(page, 'configuration-wizard');
    await page.setViewportSize({ width: 390, height: 844 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
      390
    );
    await screenshot(page, 'configuration-wizard-mobile');
    await page.setViewportSize({ width: 1280, height: 720 });
    const created = await createConfiguration(page);
    await expect(page.getByRole('combobox', { name: /^Instrument configuration/ })).toHaveValue(
      created.path
    );
    await expect(page.getByLabel('Source file 1')).toHaveValue('unconfigured/sensor.csv');
    await expect(page.getByLabel('Record stream 1')).toHaveValue(created.streams[0].key);
    await page.getByLabel('Archive name', { exact: true }).fill('guided-sensor-import');
    await page.getByRole('button', { name: 'Start import job', exact: true }).click();
    const job = page
      .locator('.job-card')
      .filter({ has: page.getByRole('heading', { name: 'guided-sensor-import', exact: true }) });
    await expect(job.getByText('completed', { exact: true })).toBeVisible();
    await expect(job).toContainText('3 records committed');
    await job.getByRole('link', { name: 'Open explorer' }).click();
    await expect(page.locator('.observation-table tbody tr').first()).toContainText(
      '2026-01-02T00:00:00.000000001Z'
    );
    await expect(page.locator('.observation-table tbody tr').first()).toContainText('1000');
    await expect(page.locator('.observation-table tbody tr').first()).toContainText(
      '2 · Not evaluated'
    );
    await page
      .getByRole('button', { name: /^Inspect observation .+\.temp_count / })
      .first()
      .click();
    const inspector = page.getByRole('complementary', { name: 'Observation inspector' });
    await expect(inspector).toContainText('Units unknown');
    await expect(inspector).toContainText('Unconfigured');
    await expect(inspector).toContainText('2 · Not evaluated');
  } finally {
    await rename(hidden, original);
  }
});

test('does not infer numeric timestamp units and preserves explicit nanoseconds', async ({
  page
}) => {
  await page.goto('/ingestion');
  await page.getByRole('button', { name: 'Create configuration', exact: true }).click();
  await expandFolder(page, 'unconfigured');
  await page.getByRole('checkbox', { name: 'unconfigured/numeric.csv', exact: true }).check();
  await page.getByRole('tablist', { name: 'Source log types' }).getByRole('tab').nth(1).click();
  await expect(page.getByLabel('Timestamp field 1')).toHaveValue('time');
  await expect(page.getByLabel('Timestamp interpretation 1')).toHaveValue('none');
  await page.getByLabel('Timestamp field 1').selectOption('time');
  await page.getByLabel('Timestamp interpretation 1').selectOption('unix');
  await page.getByLabel('Unix time unit 1').selectOption('ns');
  await expect(
    page.getByRole('button', { name: 'Create & use configuration', exact: true })
  ).toBeEnabled();
  const created = await createConfiguration(page);
  await expect(page.getByRole('combobox', { name: /^Instrument configuration/ })).toHaveValue(
    created.path
  );
  await page.getByLabel('Archive name', { exact: true }).fill('numeric-sensor-import');
  await page.getByRole('button', { name: 'Start import job', exact: true }).click();
  const job = page
    .locator('.job-card')
    .filter({ has: page.getByRole('heading', { name: 'numeric-sensor-import', exact: true }) });
  await expect(job.getByText('completed', { exact: true })).toBeVisible();
  await job.getByRole('link', { name: 'Open explorer' }).click();
  await expect(page.locator('.observation-table tbody tr').first()).toContainText(
    '2026-01-02T00:00:00.000000001Z'
  );
  await expect(
    page.locator('.observation-table tbody tr').filter({ hasText: '.value' }).first()
  ).toContainText('12.5');
});

test('selects nested folders recursively, marks partial selections, guards mixed sources, and groups twenty chunks for import', async ({
  page
}) => {
  await page.goto('/ingestion');
  await page.getByRole('button', { name: 'Create configuration', exact: true }).click();
  const setup = page.getByRole('region', { name: 'Configuration setup', exact: true });
  const all = setup.getByRole('checkbox', { name: 'Select all files', exact: true });
  const batch = setup.getByRole('checkbox', { name: 'Select folder batch', exact: true });
  await all.check();
  await expect(all).toBeChecked();
  await expect(batch).toBeChecked();
  await all.uncheck();
  await expect(batch).not.toBeChecked();
  await batch.check();
  await expandFolder(page, 'batch');
  const cast = setup.getByRole('checkbox', { name: 'Select folder batch/cast-a', exact: true });
  await expect(cast).toBeChecked();
  await expandFolder(page, 'batch/cast-b');
  await expect(
    setup.getByRole('checkbox', { name: 'Select folder batch/cast-b/deeper', exact: true })
  ).toBeChecked();
  await expandFolder(page, 'batch/cast-a');
  const first = setup.getByRole('checkbox', { name: 'batch/cast-a/chunk-00.csv', exact: true });
  await expect(first).toBeChecked();
  await first.uncheck();
  await expect
    .poll(() => cast.evaluate((element: HTMLInputElement) => element.indeterminate))
    .toBe(true);
  await expect
    .poll(() => batch.evaluate((element: HTMLInputElement) => element.indeterminate))
    .toBe(true);
  await expect
    .poll(() => all.evaluate((element: HTMLInputElement) => element.indeterminate))
    .toBe(true);
  const mixedProbe = page.waitForResponse(
    (response) =>
      response.url().endsWith('/configurations/probe') &&
      response.request().postDataJSON().sources.includes('broken.bin')
  );
  await all.check();
  const unsupported = await (await mixedProbe).json();
  expect(
    unsupported.streams.some(
      (stream: { parser_type: string }) => stream.parser_type === 'unsupported'
    )
  ).toBe(true);
  await expect(
    setup.getByRole('button', { name: 'Create & use configuration', exact: true })
  ).toBeDisabled();
  await all.uncheck();
  const groupedProbe = page.waitForResponse(
    (response) =>
      response.url().endsWith('/configurations/probe') &&
      response.request().postDataJSON().sources.length === 20
  );
  await cast.check();
  const grouped = await (await groupedProbe).json();
  expect(grouped.streams).toHaveLength(1);
  expect(grouped.streams[0].source_count).toBe(20);
  expect(grouped.streams[0].sources).toHaveLength(20);
  await expect(
    setup.getByRole('button', { name: 'Create & use configuration', exact: true })
  ).toBeEnabled();
  await screenshot(page, 'folder-source-selection');
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await screenshot(page, 'folder-source-selection-mobile');
  await page.setViewportSize({ width: 1280, height: 720 });
  const created = await createConfiguration(page);
  expect(created.streams).toHaveLength(1);
  expect(created.streams[0].key).toBe('cast-a.records');
  await page.getByLabel('Archive name', { exact: true }).fill('folder-chunk-import');
  await page.getByRole('button', { name: 'Start import job', exact: true }).click();
  const job = page
    .locator('.job-card')
    .filter({ has: page.getByRole('heading', { name: 'folder-chunk-import', exact: true }) });
  await expect(job.getByText('completed', { exact: true })).toBeVisible();
  await expect(job).toContainText('20 / 20 sources');
  await expect(job).toContainText('20 records committed');
  await job.getByRole('link', { name: 'Open explorer' }).click();
  await expect(page.locator('.observation-table tbody tr')).toHaveCount(20);
  await expect(page.locator('.observation-table tbody tr').first()).toContainText(
    '2026-01-02T00:00:00.000000001Z'
  );
});

test('renders bulk source mapping controls only when opened and preserves mappings while collapsed', async ({
  page
}) => {
  await page.goto('/ingestion');
  const tree = page.getByRole('region', { name: 'Import source files', exact: true });
  await expect(tree).toBeVisible();
  await page
    .getByRole('combobox', { name: /^Instrument configuration/ })
    .selectOption('instruments.toml');
  await expandFolder(page, 'batch');
  await tree.getByRole('checkbox', { name: 'Select folder batch/cast-a', exact: true }).check();
  await expect(page.getByText('20 files selected', { exact: true })).toBeVisible();
  const mappings = page.locator('.individual-mappings');
  await expect(mappings).not.toHaveAttribute('open');
  await expect(page.locator('.source-row')).toHaveCount(0);
  await page
    .getByRole('combobox', { name: 'Map selected files to stream' })
    .selectOption('ctd.01.csv');
  await page.getByRole('button', { name: 'Apply stream', exact: true }).click();
  await expect(page.locator('.source-row')).toHaveCount(0);
  await mappings.locator('summary').click();
  await expect(page.locator('.source-row')).toHaveCount(20);
  await expect(page.getByLabel('Source file 1', { exact: false }).first()).toHaveValue(
    'batch/cast-a/chunk-00.csv'
  );
  await expect(page.getByLabel('Record stream 1', { exact: false }).first()).toHaveValue(
    'ctd.01.csv'
  );
  await page
    .getByRole('combobox', { name: 'Map selected files to stream' })
    .selectOption('ctd.02.csv');
  await page.getByRole('button', { name: 'Apply stream', exact: true }).click();
  await expect(page.locator('.source-row')).toHaveCount(20);
  await mappings.locator('summary').click();
  await expect(page.locator('.source-row')).toHaveCount(0);
  await mappings.locator('summary').click();
  await expect(page.getByLabel('Source file 1', { exact: false }).first()).toHaveValue(
    'batch/cast-a/chunk-00.csv'
  );
  await expect(page.getByLabel('Record stream 1', { exact: false }).first()).toHaveValue(
    'ctd.02.csv'
  );
});

test('bounds the automatic first query for a deployment with broad coverage', async ({
  page,
  request
}) => {
  const archive = await registered(request);
  await page.route(`**/api/ias/archives/${archive.id}/metadata*`, async (route) => {
    const response = await route.fetch();
    const metadata = await response.json();
    for (const coverage of Object.values(metadata.coverage) as {
      start_ns: string;
      end_ns: string;
    }[]) {
      coverage.start_ns = '1767312000000000000';
      coverage.end_ns = '1767398400000000000';
    }
    await route.fulfill({ response, json: metadata });
  });
  const initialQuery = page.waitForRequest(
    (request) => request.url().endsWith('/query/start') && request.method() === 'POST'
  );
  await page.goto(`/archives/${archive.id}`);
  const query = (await initialQuery).postDataJSON();
  expect(query.mode).toBe('native');
  const span = Date.parse(query.end) - Date.parse(query.start);
  expect(span).toBeGreaterThan(0);
  expect(span).toBeLessThanOrEqual(60_000);
  await expect(page.locator('.observation-table')).toBeVisible();
});
