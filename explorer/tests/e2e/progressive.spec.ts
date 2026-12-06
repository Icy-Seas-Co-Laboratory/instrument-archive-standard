import { expect, test, type APIRequestContext, type Page } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import { randomUUID } from 'node:crypto';

const temperature = 'ctd.01.temperature';
const pressure = 'ctd.01.pressure';
const heading = 'flight.01.heading';

function gate() {
  let release = () => {};
  const promise = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { promise, release };
}

async function demo(request: APIRequestContext): Promise<{ id: string }> {
  const response = await request.post('/api/ias/archives', { data: { path: 'demo' } });
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

function checkbox(page: Page, channel: string) {
  return page.locator('.channel-sidebar').getByRole('checkbox', { name: channel, exact: true });
}

function plot(page: Page, channel: string) {
  return page.getByRole('region', { name: `Plot ${channel}`, exact: true });
}

test('renders each completed channel and updates selection without refetching or cancelling other channels', async ({
  page,
  request
}) => {
  const archive = await demo(request);
  const delayed = gate();
  const counts = new Map<string, number>();
  let active = 0,
    maximumActive = 0;
  await page.addInitScript(() => {
    const fetch = window.fetch;
    const aborted: string[] = [];
    Object.assign(window, { queryAborts: aborted });
    window.fetch = (input, init) => {
      if (String(input).endsWith('/query/start') && typeof init?.body === 'string') {
        const channel = JSON.parse(init.body).channels[0];
        init.signal?.addEventListener('abort', () => aborted.push(channel));
      }
      return fetch(input, init);
    };
  });
  await page.route('**/api/ias/archives/*/query/start', async (route) => {
    const query = route.request().postDataJSON();
    expect(query.channels).toHaveLength(1);
    const channel: string = query.channels[0];
    counts.set(channel, (counts.get(channel) ?? 0) + 1);
    active++;
    maximumActive = Math.max(maximumActive, active);
    try {
      const response = await route.fetch();
      if (channel === pressure) await delayed.promise;
      await route.fulfill({ response });
    } finally {
      active--;
    }
  });
  try {
    await page.goto(`/archives/${archive.id}`);
    await expect(plot(page, temperature)).toBeVisible();
    await expect(plot(page, pressure)).toHaveCount(0);
    await expect(page.getByLabel(`Loading ${pressure}`, { exact: true })).toBeVisible();
    expect(counts.get(temperature)).toBe(1);
    expect(counts.get(pressure)).toBe(1);
    await mkdir('docs/screenshots', { recursive: true });
    await page.screenshot({
      path: 'docs/screenshots/progressive-channel-loading.png',
      fullPage: true
    });
    await checkbox(page, heading).check();
    await expect(plot(page, heading)).toBeVisible();
    expect(counts.get(heading)).toBe(1);
    expect(counts.get(temperature)).toBe(1);
    expect(counts.get(pressure)).toBe(1);
    await checkbox(page, heading).uncheck();
    await expect(plot(page, heading)).toHaveCount(0);
    await expect(plot(page, temperature)).toBeVisible();
    const aborted = await page.evaluate(
      () => (window as typeof window & { queryAborts: string[] }).queryAborts
    );
    expect(aborted).not.toContain(pressure);
    delayed.release();
    await expect(plot(page, pressure)).toBeVisible();
    expect(counts.get(temperature)).toBe(1);
    expect(counts.get(pressure)).toBe(1);
    expect(maximumActive).toBeLessThanOrEqual(2);
  } finally {
    delayed.release();
  }
});

test('ignores an old range result even when its transport ignores cancellation', async ({
  page,
  request
}) => {
  const archive = await demo(request);
  const oldRange = gate();
  let delayedOnce = false;
  await page.addInitScript(() => {
    const fetch = window.fetch;
    let ignoredOnce = false;
    window.fetch = (input, init) => {
      if (
        !ignoredOnce &&
        String(input).endsWith('/query/start') &&
        typeof init?.body === 'string' &&
        JSON.parse(init.body).channels[0] === 'ctd.01.temperature'
      ) {
        ignoredOnce = true;
        // Model a transport that cannot cancel an already executing request.
        return fetch(input, { ...init, signal: undefined });
      }
      return fetch(input, init);
    };
  });
  await page.route('**/api/ias/archives/*/query/start', async (route) => {
    const query = route.request().postDataJSON();
    const response = await route.fetch();
    if (query.channels[0] === temperature && !delayedOnce) {
      delayedOnce = true;
      await oldRange.promise;
    }
    await route.fulfill({ response });
  });
  const oldResponse = page.waitForResponse(
    (response) =>
      response.url().endsWith('/query/start') &&
      response.request().postDataJSON().channels[0] === temperature &&
      Date.parse(response.request().postDataJSON().start) === Date.UTC(2026, 0, 2)
  );
  try {
    await page.goto(`/archives/${archive.id}`);
    await expect(plot(page, pressure)).toBeVisible();
    await expect(plot(page, temperature)).toHaveCount(0);
    await page.getByLabel('Start (UTC)').fill('2026-01-02T00:00:02Z');
    await page.getByLabel('End (UTC)').fill('2026-01-02T00:00:03Z');
    await page.getByRole('button', { name: 'Run query', exact: true }).click();
    const rows = page.locator('.observation-table tbody tr').filter({ hasText: temperature });
    await expect(rows.first()).toContainText('2026-01-02T00:00:02.000000000Z');
    oldRange.release();
    await (await oldResponse).finished();
    await page.evaluate(
      () =>
        new Promise<void>((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
        )
    );
    await expect(rows.first()).toContainText('2026-01-02T00:00:02.000000000Z');
    await expect(rows).toHaveCount(20);
    await expect(page.getByLabel('Start (UTC)')).toHaveValue('2026-01-02T00:00:02Z');
  } finally {
    oldRange.release();
  }
});

test('keeps successful plots available and retries only a failed channel', async ({
  page,
  request
}) => {
  const archive = await demo(request);
  const counts = new Map<string, number>();
  await page.route('**/api/ias/archives/*/query/start', async (route) => {
    const channel: string = route.request().postDataJSON().channels[0];
    const count = (counts.get(channel) ?? 0) + 1;
    counts.set(channel, count);
    if (channel === pressure && count === 1) {
      await route.fulfill({
        status: 503,
        contentType: 'application/json',
        json: { detail: 'Controlled pressure service failure' }
      });
    } else {
      await route.fulfill({ response: await route.fetch() });
    }
  });
  await page.goto(`/archives/${archive.id}`);
  await expect(plot(page, temperature)).toBeVisible();
  await expect(page.getByText('Controlled pressure service failure')).toBeVisible();
  await page.getByRole('button', { name: `Retry ${pressure}`, exact: true }).click();
  await expect(plot(page, pressure)).toBeVisible();
  await expect(plot(page, temperature)).toBeVisible();
  expect(counts.get(temperature)).toBe(1);
  expect(counts.get(pressure)).toBe(2);
});

test('forwards cancellation before query arrival through the actual proxy', async ({ request }) => {
  const archive = await demo(request);
  const queryId = randomUUID();
  const path = `/api/ias/archives/${archive.id}/query`;
  const cancellation = await request.post(`${path}/cancel`, { data: { query_id: queryId } });
  expect(cancellation.ok(), await cancellation.text()).toBeTruthy();
  const response = await request.post(path, {
    data: {
      query_id: queryId,
      channels: [temperature],
      mode: 'native',
      start: '2026-01-02T00:00:00Z',
      end: '2026-01-02T00:00:01Z',
      max_points: 12
    }
  });
  expect(response.status(), await response.text()).toBe(499);
});
