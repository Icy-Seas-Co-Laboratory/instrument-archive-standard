import { expect, test } from '@playwright/test';

test('reviews a selected plot period across displayed and hidden channels with backend QC and audit', async ({
  page,
  request
}, testInfo) => {
  test.setTimeout(90_000);
  const registration = await request.post('/api/ias/archives', { data: { path: 'demo' } });
  expect(registration.ok()).toBeTruthy();
  const archive = await registration.json();
  const channel = 'ctd.01.temperature',
    hidden = 'ctd.01.pressure';
  await page.goto(`/archives/${archive.id}`);
  await expect(page.locator('.uplot')).toHaveCount(2);
  await page
    .locator('.channel-sidebar')
    .getByRole('checkbox', { name: hidden, exact: true })
    .uncheck();
  await expect(page.locator('.uplot')).toHaveCount(1);
  const executedStart = await page.getByLabel('Start (UTC)', { exact: true }).inputValue();
  await page.getByRole('button', { name: 'Flag period', exact: true }).click();
  // A flag selection uses the plot's source clock; it must not execute a zoom query.
  const overlay = page.locator('.u-over').first();
  await overlay.scrollIntoViewIfNeeded();
  const box = await overlay.boundingBox();
  expect(box).not.toBeNull();
  await page.mouse.move(box!.x + box!.width * 0.2, box!.y + box!.height * 0.5);
  await page.mouse.down();
  await page.mouse.move(box!.x + box!.width * 0.65, box!.y + box!.height * 0.5, { steps: 8 });
  await page.mouse.up();
  const editor = page.getByRole('region', { name: 'Manual period flags', exact: true });
  await expect(editor).toBeVisible();
  await expect(page.getByLabel('Start (UTC)', { exact: true })).toHaveValue(executedStart);
  await expect(editor.getByLabel('Flag start', { exact: true })).toHaveValue(/\.\d{9}Z$/);
  await expect(
    editor.getByRole('checkbox', { name: `Flag ${channel}`, exact: true })
  ).toBeChecked();
  await editor.getByRole('checkbox', { name: `Flag ${hidden}`, exact: true }).check();
  await expect(editor.locator('.hidden-badge')).toHaveText('1 not displayed');
  await expect(
    page.locator('.channel-sidebar').getByRole('checkbox', { name: hidden, exact: true })
  ).not.toBeChecked();
  // Use explicit exact boundaries for deterministic half-open membership.
  const start = '2026-01-02T00:00:02.000000001Z',
    end = '2026-01-02T00:00:08.000000001Z';
  await editor.getByLabel('Flag start', { exact: true }).fill(start);
  await editor.getByLabel('Flag end', { exact: true }).fill(end);
  await editor
    .getByLabel('Flag reason', { exact: true })
    .fill('Synthetic review: sensor fouling documented in cruise log');
  await editor.getByLabel('Flag reviewer', { exact: true }).fill('E2E reviewer');
  await editor.getByRole('button', { name: 'Review period flag', exact: true }).click();
  await editor.screenshot({ path: testInfo.outputPath('manual-period-review.png') });
  const viewport = page.viewportSize()!;
  await page.setViewportSize({ width: 430, height: 932 });
  await editor.screenshot({ path: testInfo.outputPath('manual-period-review-mobile.png') });
  await page.setViewportSize(viewport);
  const savedResponse = page.waitForResponse(
    (r) => r.url().endsWith('/manual-flags') && r.request().method() === 'POST'
  );
  await editor.getByRole('button', { name: 'Save period flag', exact: true }).click();
  const savedHttp = await savedResponse;
  expect(savedHttp.ok(), await savedHttp.text()).toBeTruthy();
  const saved = await savedHttp.json();
  expect(saved.flag.start_ns).toBe('1767312002000000001');
  expect(saved.flag.end_ns).toBe('1767312008000000001');
  expect(saved.flag.channels).toEqual(expect.arrayContaining([channel, hidden]));
  await expect(page.getByLabel('Manual flag bands')).toHaveCount(1);
  await expect(
    page.locator('.channel-sidebar').getByRole('checkbox', { name: hidden, exact: true })
  ).not.toBeChecked();
  // Backend is authoritative even for a channel that was not displayed when flagged.
  const queried = await request.post(`/api/ias/archives/${archive.id}/query`, {
    data: {
      mode: 'native',
      channels: [hidden],
      start,
      end,
      manual_flags_revision: saved.revision,
      max_points: 1200
    }
  });
  expect(queried.ok(), await queried.text()).toBeTruthy();
  const result = await queried.json();
  expect(result.series[0].manual_flags_revision).toBe(saved.revision);
  expect(result.series[0].rows.length).toBeGreaterThan(0);
  expect(
    result.series[0].rows.every(
      (r: { qc: number; manual_flags: { id: string }[] }) =>
        r.qc === 4 && r.manual_flags.some((f) => f.id === saved.flag.id)
    )
  ).toBeTruthy();
  await page
    .locator('.channel-sidebar')
    .getByRole('checkbox', { name: hidden, exact: true })
    .check();
  await expect(page.getByLabel('Manual flag bands')).toHaveCount(2);
  await page
    .getByRole('region', { name: `Plot ${hidden}`, exact: true })
    .screenshot({ path: testInfo.outputPath('hidden-channel-flag-bands.png') });
  await editor.getByRole('button', { name: 'Edit interval', exact: true }).click();
  await editor.getByLabel('Manual flag severity').selectOption('3');
  await editor.getByLabel('Flag reason', { exact: true }).fill('Review revised: fouling suspected');
  await editor.getByRole('button', { name: 'Review period flag', exact: true }).click();
  const revisedResponse = page.waitForResponse(
    (r) => r.url().endsWith(`/manual-flags/${saved.flag.id}`) && r.request().method() === 'PATCH'
  );
  await editor.getByRole('button', { name: 'Save period flag', exact: true }).click();
  expect((await (await revisedResponse).json()).flag.flag).toBe(3);
  await editor.getByRole('button', { name: 'Audit history', exact: true }).click();
  await expect(editor.getByLabel('Manual flag audit history')).toContainText('revise');
  await editor.getByRole('button', { name: 'Retract interval', exact: true }).click();
  await editor.getByLabel('Retraction reason', { exact: true }).fill('Synthetic review completed');
  const retractedResponse = page.waitForResponse(
    (r) =>
      r.url().endsWith(`/manual-flags/${saved.flag.id}/retract`) && r.request().method() === 'POST'
  );
  await editor.getByRole('button', { name: 'Confirm retraction', exact: true }).click();
  expect((await (await retractedResponse).json()).flag.active).toBe(false);
  await expect(page.getByLabel('Manual flag bands')).toHaveCount(0);
  await editor.getByRole('checkbox', { name: 'Include retracted' }).check();
  await expect(editor.locator('.flag-record')).toContainText('Retracted');
  await editor.getByRole('button', { name: 'Audit history', exact: true }).click();
  await expect(editor.getByLabel('Manual flag audit history')).toContainText(
    'Synthetic review completed'
  );
});
