import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { expect, test, type Locator, type Page } from '@playwright/test';

const channel = 'ctd.01.temperature';
const start = '2026-01-02T00:00:00.000000001Z';
const end = '2026-01-02T00:00:12.000000000Z';
function completed(page: Page) {
  return page
    .waitForResponse(
      async (response) => {
        if (
          !/\/query\/jobs\/[^/]+$/.test(response.url()) ||
          response.request().method() !== 'GET' ||
          !response.ok()
        )
          return false;
        const job = await response.json();
        return (
          job.status === 'failed' ||
          (job.status === 'completed' &&
            job.result?.series?.some((item: { channel: string }) => item.channel === channel))
        );
      },
      { timeout: 20_000 }
    )
    .then(async (response) => {
      const job = await response.json();
      if (job.status === 'failed') throw new Error(job.error);
      return job.result;
    });
}
async function save(page: Page, settings: Locator) {
  const saved = page.waitForResponse(
    (response) =>
      response.url().endsWith('/analysis-profiles') && response.request().method() === 'POST'
  );
  await settings.getByText('More profile actions', { exact: true }).click();
  await settings.getByRole('button', { name: 'Save profile only', exact: true }).click();
  const response = await saved;
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

test('configures reusable retrieval on a dedicated page and requires explicit queries after profile handoff', async ({
  page,
  request
}) => {
  test.setTimeout(90_000);
  page.setDefaultTimeout(12_000);
  const science: string[] = [];
  page.on('request', (item) => {
    if (item.method() === 'POST' && /\/(?:query\/start|observations)$/.test(item.url()))
      science.push(item.url());
  });
  const registration = await request.post('/api/ias/archives', { data: { path: 'demo' } });
  expect(registration.ok(), await registration.text()).toBeTruthy();
  const archive = await registration.json();
  const openingOverview = page.waitForResponse(
    (response) => response.url().endsWith('/metadata?detail=overview') && response.ok()
  );
  await page.goto(`/archives/${archive.id}`);
  expect((await (await openingOverview).json()).metadata_detail).toBe('overview');
  await expect(page.locator('.uplot')).toHaveCount(2);
  await expect(page.locator('details.analysis-settings')).toHaveCount(0);
  await page
    .locator('.channel-sidebar')
    .getByRole('checkbox', { name: 'ctd.01.pressure', exact: true })
    .uncheck();
  await expect(page.locator('.uplot')).toHaveCount(1);
  await page.getByLabel('Query mode').selectOption('series');
  await page.getByLabel('Start (UTC)').fill(start);
  await page.getByLabel('End (UTC)').fill(end);
  await page.getByLabel('Step (seconds)').fill('1');

  async function editor() {
    const before = science.length;
    await page.getByRole('link', { name: 'Manage archive settings', exact: true }).click();
    await expect(
      page.getByRole('heading', { name: 'Archive settings', exact: true })
    ).toBeVisible();
    // Packaged Python serving must support direct reloads of the settings route.
    await page.reload();
    await expect(
      page.getByRole('heading', { name: 'Archive settings', exact: true })
    ).toBeVisible();
    await expect(
      page.getByRole('button', { name: 'Preview without saving', exact: true })
    ).toBeVisible();
    expect(science).toHaveLength(before);
    await expect(page.locator('.uplot')).toHaveCount(0);
    await page.getByRole('button', { name: `Edit ${channel}`, exact: true }).click();
    return page.locator('details.analysis-settings');
  }
  async function apply(settings: Locator) {
    const before = science.length;
    await settings.getByRole('button', { name: 'Preview without saving', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Signal explorer', exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Run query', exact: true })).toBeEnabled();
    await expect(
      page
        .locator('.notice')
        .filter({ hasText: /restored\. Run query to load observations/ })
        .first()
    ).toBeVisible();
    expect(science).toHaveLength(before);
    await expect(page.locator('.observation-table')).toHaveCount(0);
    await expect(page.locator('details.analysis-settings')).toHaveCount(0);
    const result = completed(page);
    await page.getByRole('button', { name: 'Run query', exact: true }).click();
    return result;
  }

  let settings = await editor();
  await settings.getByLabel('Profile name').fill('Reusable cruise review');
  await settings.getByLabel('Display name').fill('Reviewed temperature');
  await settings.getByLabel('Output units').fill('review_degree_C');
  await settings.getByLabel('Interpolation method').selectOption('nearest');
  await settings.getByLabel('Maximum distance (seconds)').fill('2');
  const nearestRevision = await save(page, settings);
  const nearest = await apply(settings);
  expect(nearest.analysis_profile_digest).toBe(nearestRevision.revision);
  expect(nearest.series[0].display_name).toBe('Reviewed temperature');
  expect(nearest.series[0].rows.some((row: { value: unknown }) => row.value != null)).toBe(true);
  expect(
    nearest.series[0].rows.every(
      (row: { analysis_profile_digest: string }) =>
        row.analysis_profile_digest === nearestRevision.revision
    )
  ).toBe(true);
  await expect(
    page.locator('.plot-panel').getByText('Reviewed temperature', { exact: true })
  ).toBeVisible();
  await page.screenshot({
    path: 'test-results/retrieval-explorer-desktop.png',
    fullPage: true,
    animations: 'disabled'
  });

  settings = await editor();
  await settings.getByLabel('Interpolation method').selectOption('previous');
  await settings.getByLabel('Maximum age (seconds)').fill('2');
  const previous = await apply(settings);
  expect(previous.analysis_profile_digest).not.toBe(nearestRevision.revision);
  expect(previous.series[0].rows.some((row: { status: string }) => row.status === 'held')).toBe(
    true
  );

  settings = await editor();
  await settings.getByLabel('Interpolation method').selectOption('nearest');
  await settings.getByLabel('Filter method').selectOption('lowpass');
  await settings.getByLabel('Time constant (seconds)').fill('1');
  await settings.getByLabel('Reset after source gap (seconds)').fill('2');
  await settings.getByLabel('Warm-up duration (seconds)').fill('0');
  await settings.getByLabel('Flag values outside an acceptable range').check();
  await settings.getByLabel('Minimum (output units)').fill('0');
  await settings.getByLabel('Maximum (output units)').fill('1');
  await settings.getByLabel('Profile name').fill('Reusable low-pass review');
  await page.screenshot({
    path: 'test-results/retrieval-settings-desktop.png',
    fullPage: true,
    animations: 'disabled'
  });
  const filteredRevision = await save(page, settings);
  expect(filteredRevision.id).toBe(nearestRevision.id);
  expect(filteredRevision.revision).not.toBe(nearestRevision.revision);
  const filtered = await apply(settings);
  expect(filtered.analysis_profile_digest).toBe(filteredRevision.revision);
  const filteredRows = filtered.series[0].rows;
  expect(
    filteredRows.some((row: { analysis_context: unknown }) =>
      JSON.stringify(row.analysis_context).includes('lowpass')
    )
  ).toBe(true);
  expect(
    filteredRows.some(
      (row: { source_qc: number; output_qc: number }) =>
        [1, 2].includes(row.source_qc) && row.output_qc === 4
    )
  ).toBe(true);
  const query = {
    channels: [channel],
    mode: 'series',
    start,
    end,
    step_seconds: 1,
    analysis: filteredRevision.profile
  };
  const observations = await request.post(`/api/ias/archives/${archive.id}/observations`, {
    data: { ...query, page_size: 100, qc_filter: 'all' }
  });
  expect(observations.ok(), await observations.text()).toBeTruthy();
  const fullPage = await observations.json();
  expect(fullPage.analysis_profile_digest).toBe(filteredRevision.revision);
  expect(fullPage.rows.map((row: { value: unknown }) => row.value)).toEqual(
    filteredRows.map((row: { value: unknown }) => row.value)
  );
  expect(fullPage.rows[0].timestamp_ns).toBe('1767312000000000001');

  const downloaded = page.waitForEvent('download');
  await page.getByRole('button', { name: '↓ Export displayed CSV', exact: true }).click();
  const csvDownload = await downloaded;
  const csv = await readFile((await csvDownload.path())!);
  const manifestLink = page.getByRole('link', {
    name: 'Download processing manifest',
    exact: true
  });
  await expect(manifestLink).toBeVisible();
  const manifestResponse = await request.get((await manifestLink.getAttribute('href'))!);
  expect(manifestResponse.ok(), await manifestResponse.text()).toBeTruthy();
  const manifest = await manifestResponse.json();
  expect(manifest.analysis_profile_digest).toBe(filteredRevision.revision);
  expect(manifest.analysis_profile).toEqual(filteredRevision.profile);
  expect(manifest.query.start).toBe(start);
  expect(manifest.csv.rows).toBe(fullPage.rows.length);
  expect(manifest.csv.sha256).toBe(createHash('sha256').update(csv).digest('hex'));
  expect(csv.toString()).toContain(filteredRevision.revision);
  expect(csv.toString().split('\n')[0]).toContain('source_qc');

  settings = await editor();
  await settings.getByLabel('Output evaluation').selectOption('aggregation');
  await settings.getByLabel('Aggregation method').selectOption('mean');
  await settings.getByLabel('Aggregation window (seconds)').fill('2');
  await settings.getByLabel('Aggregation alignment').selectOption('trailing');
  await page.setViewportSize({ width: 390, height: 844 });
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(390);
  await page.screenshot({
    path: 'test-results/retrieval-settings-mobile.png',
    fullPage: true,
    animations: 'disabled'
  });
  await page.setViewportSize({ width: 1280, height: 720 });
  const aggregated = await apply(settings);
  expect(aggregated.analysis_profile_digest).not.toBe(filteredRevision.revision);
  expect(
    aggregated.series[0].rows.some(
      (row: { status: string; method: string }) =>
        row.status === 'aggregated' && row.method === 'aggregate_mean'
    )
  ).toBe(true);
  expect(aggregated.analysis_profile.channels[channel].interpolation).toBeNull();

  let before = science.length;
  await page.getByLabel('Analysis profile', { exact: true }).selectOption('');
  await expect(page.locator('.uplot')).toHaveCount(0);
  await expect(page.locator('.observation-table')).toHaveCount(0);
  expect(science).toHaveLength(before);
  const original = completed(page);
  await page.getByRole('button', { name: 'Run query', exact: true }).click();
  expect((await original).analysis_profile_digest).toBeUndefined();
  await expect(page.locator('.plot-panel').getByText(channel, { exact: true })).toBeVisible();
  const metadata = await (await request.get(`/api/ias/archives/${archive.id}/metadata`)).json();
  expect(metadata.channels.find((item: { key: string }) => item.key === channel).units).toBe(
    'degree_Celsius'
  );
  const revision = await (
    await request.get(
      `/api/ias/archives/${archive.id}/analysis-profiles/${nearestRevision.id}/revisions/${nearestRevision.revision}`
    )
  ).json();
  expect(revision.profile.name).toBe('Reusable cruise review');
  before = science.length;
  await page.getByLabel('Analysis profile', { exact: true }).selectOption(filteredRevision.id);
  await page.reload();
  await expect(page.getByRole('button', { name: 'Run query', exact: true })).toBeEnabled();
  await expect(
    page
      .locator('.notice')
      .filter({ hasText: 'Reusable low-pass review restored. Run query to load observations.' })
  ).toBeVisible();
  expect(science).toHaveLength(before);
  await expect(page.locator('.observation-table')).toHaveCount(0);
});

test('does not start unbounded queries when overview catalog bounds are unavailable', async ({
  page,
  request
}) => {
  const registration = await request.post('/api/ias/archives', { data: { path: 'demo' } });
  const archive = await registration.json();
  await page.route(`**/api/ias/archives/${archive.id}/metadata?detail=overview`, async (route) => {
    const response = await route.fetch();
    const metadata = await response.json();
    for (const coverage of Object.values(metadata.coverage) as {
      start_ns: string | null;
      end_ns: string | null;
      count: number | null;
      untimed_count: number | null;
      status: string;
    }[]) {
      coverage.start_ns = null;
      coverage.end_ns = null;
      coverage.count = null;
      coverage.untimed_count = null;
      coverage.status = 'unknown';
    }
    metadata.coverage_status = 'unknown';
    await route.fulfill({ response, json: metadata });
  });
  const science: string[] = [];
  page.on('request', (item) => {
    if (item.method() === 'POST' && /\/(?:query\/start|observations)$/.test(item.url()))
      science.push(item.url());
  });
  await page.goto(`/archives/${archive.id}`);
  await expect(page.getByText(/No bounded time range is available/)).toBeVisible();
  expect(science).toHaveLength(0);
  await expect(page.locator('.uplot')).toHaveCount(0);
  await page.getByRole('button', { name: 'Load detailed coverage', exact: true }).click();
  await expect(
    page.getByRole('button', { name: 'Load detailed coverage', exact: true })
  ).toHaveCount(0);
  expect(science).toHaveLength(0);
  await page.getByRole('button', { name: 'Full coverage', exact: true }).click();
  await expect(page.getByLabel('Start (UTC)')).not.toHaveValue('');
  expect(science).toHaveLength(0);
  const result = completed(page);
  await page.getByRole('button', { name: 'Run query', exact: true }).click();
  expect((await result).series.length).toBeGreaterThan(0);
});

test('waits for exact coverage bounds before enabling queries or CSV export', async ({
  page,
  request
}) => {
  const registration = await request.post('/api/ias/archives', { data: { path: 'demo' } });
  const archive = await registration.json();
  await page.route(`**/api/ias/archives/${archive.id}/metadata?detail=overview`, async (route) => {
    const response = await route.fetch();
    const metadata = await response.json();
    metadata.metadata_detail = 'overview';
    metadata.coverage_status = 'estimated';
    await route.fulfill({ response, json: metadata });
  });
  let release!: () => void;
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  let entered!: () => void;
  const requested = new Promise<void>((resolve) => {
    entered = resolve;
  });
  await page.route(`**/api/ias/archives/${archive.id}/metadata`, async (route) => {
    const response = await route.fetch();
    const metadata = await response.json();
    for (const coverage of Object.values(metadata.coverage) as {
      start_ns: string;
      end_ns: string;
    }[]) {
      coverage.start_ns = '1767312002000000000';
      coverage.end_ns = '1767312005000000000';
    }
    entered();
    await held;
    await route.fulfill({ response, json: metadata });
  });
  const science: string[] = [];
  page.on('request', (item) => {
    if (item.method() === 'POST' && /\/(?:query\/start|observations|exports)$/.test(item.url()))
      science.push(item.url());
  });
  try {
    await page.goto(`/archives/${archive.id}`);
    await expect(page.locator('.uplot')).toHaveCount(2);
    await expect(page.locator('.table-scroll')).toHaveAttribute('aria-busy', 'false');
    await page.getByLabel('Start (UTC)').fill('2026-01-02T00:00:00Z');
    const before = science.length;
    await page.getByRole('button', { name: 'Full coverage', exact: true }).click();
    await requested;
    await expect(page.getByLabel('Start (UTC)')).toBeDisabled();
    await expect(page.getByLabel('End (UTC)')).toBeDisabled();
    await expect(page.getByRole('button', { name: 'Run query', exact: true })).toBeDisabled();
    await expect(
      page.getByRole('button', { name: '↓ Export displayed CSV', exact: true })
    ).toBeDisabled();
    await expect(
      page.getByRole('button', { name: 'Loading exact bounds…', exact: true })
    ).toBeVisible();
    expect(science).toHaveLength(before);
    release();
    await expect(page.getByRole('button', { name: 'Run query', exact: true })).toBeEnabled();
    await expect(page.getByLabel('Start (UTC)')).toHaveValue('2026-01-02T00:00:02.000000000Z');
    await expect(page.getByLabel('End (UTC)')).toHaveValue('2026-01-02T00:00:05.000000000Z');
    expect(science).toHaveLength(before);
    const run = page.waitForRequest(
      (item) => item.method() === 'POST' && item.url().endsWith('/query/start')
    );
    await page.getByRole('button', { name: 'Run query', exact: true }).click();
    const body = (await run).postDataJSON();
    expect(body.start).toBe('2026-01-02T00:00:02.000000000Z');
    expect(body.end).toBe('2026-01-02T00:00:05.000000000Z');
  } finally {
    release();
  }
});
