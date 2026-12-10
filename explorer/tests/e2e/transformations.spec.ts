import { expect, test } from '@playwright/test';

const input = 'ctd.01.temperature';
const output = 'ctd.01.revised_temperature';

test('saves a calibrated record recipe and compares stored values with the output', async ({
  page,
  request
}) => {
  const registration = await request.post('/api/ias/archives', { data: { path: 'demo' } });
  expect(registration.ok(), await registration.text()).toBeTruthy();
  const archive = await registration.json();
  await page.goto(`/archives/${archive.id}/settings?channel=${input}`);
  await page.getByLabel('Profile name').fill('CTD calibration review');
  await page.getByLabel('Start with stored raw values').check();
  await page.getByText('Scientific transformations', { exact: true }).click();
  await page.getByRole('button', { name: 'Add transformation' }).click();
  const editor = page.getByRole('group', { name: 'New transformation' });
  await editor.getByLabel('Formula').selectOption('affine@1');
  await editor.getByLabel('Output key').fill(output);
  await editor.getByLabel('Output units').fill('degC');
  await editor.getByLabel('value field').selectOption(input);
  await editor.getByLabel('Slope').fill('0.01');
  await editor.getByLabel('Intercept').fill('-3');
  await expect(editor.getByText('Output = 0.01 × input + (-3)')).toBeVisible();
  await editor.getByRole('button', { name: 'Keep step in draft' }).click();
  const saved = page.waitForResponse(
    (response) =>
      response.url().endsWith('/analysis-profiles') && response.request().method() === 'POST'
  );
  await page.getByRole('button', { name: 'Save and use in Explorer' }).click();
  const savedResponse = await saved;
  expect(savedResponse.ok(), await savedResponse.text()).toBeTruthy();
  await expect(page.getByRole('heading', { name: 'Signal explorer' })).toBeVisible();
  await page.getByRole('button', { name: 'Select recipe inputs and outputs' }).click();
  await expect(page.getByRole('checkbox', { name: input, exact: true })).toBeChecked();
  await expect(page.getByRole('checkbox', { name: output, exact: true })).toBeChecked();
  await page.getByRole('button', { name: 'Run query' }).click();
  await expect(page.getByRole('region', { name: `Plot ${output}`, exact: true })).toBeVisible();
  await page.getByLabel('Browse channel').selectOption(output);
  await expect(page.getByRole('row').nth(1)).toContainText('7 degC');
  await page.getByLabel('Browse channel').selectOption(input);
  await expect(page.getByRole('row').nth(1)).toContainText('1000 count');
  const originalStart = await page.getByLabel('Start (UTC)').inputValue();
  await page.getByLabel('Start (UTC)').fill('2026-01-02T00:00:04Z');
  const exporting = page.waitForRequest(
    (item) => item.method() === 'POST' && item.url().endsWith('/exports')
  );
  await page.getByRole('button', { name: 'Export displayed CSV' }).click();
  const body = (await exporting).postDataJSON();
  expect(body.start).toBe(originalStart);
  expect(body.display_values).toBe('raw');
  expect(body.channels).toEqual([input, output]);
});
