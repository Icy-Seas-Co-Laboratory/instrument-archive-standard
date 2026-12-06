import { defineConfig, devices } from '@playwright/test';

const production = process.env.IAS_E2E_PRODUCTION === '1';
const local = process.env.IAS_E2E_LOCAL === '1';

export default defineConfig({
  testDir: './tests/e2e',
  fullyParallel: false,
  workers: 1,
  timeout: 45_000,
  expect: { timeout: 12_000 },
  reporter: [['list'], ['html', { open: 'never' }]],
  use: {
    baseURL: 'http://127.0.0.1:5174',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    ...devices['Desktop Chrome']
  },
  webServer: local ? [{
    command: '../.venv/bin/python scripts/prepare-e2e.py && ../.venv/bin/ias open --workspace .e2e/local-workspace --archive-root .e2e/archives --import-root .e2e/imports --port 5174 --no-browser',
    url: 'http://127.0.0.1:5174/api/ias/workspace/health',
    reuseExistingServer: false,
    timeout: 120_000
  }] : [
    {
      command:
        '../.venv/bin/python scripts/prepare-e2e.py && ../.venv/bin/ias explorer --archive-root .e2e/archives --import-root .e2e/imports --state-root .e2e/state --host 127.0.0.1 --port 8011',
      url: 'http://127.0.0.1:8011/openapi.json',
      reuseExistingServer: false,
      timeout: 120_000
    },
    {
      command: production
        ? 'node build'
        : 'npm run dev -- --host 127.0.0.1 --port 5174 --strictPort',
      env: {
        IAS_API_URL: 'http://127.0.0.1:8011',
        HOST: '127.0.0.1',
        PORT: '5174',
        ORIGIN: 'http://127.0.0.1:5174'
      },
      url: 'http://127.0.0.1:5174',
      reuseExistingServer: false,
      timeout: 60_000
    }
  ]
});
