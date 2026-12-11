import { defineConfig } from '@playwright/test';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '../../..');
const python = path.join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const securityEnv = { VALENTINA_OPERATOR_TOKEN: 'synthetic-browser-test-token', HMA_ENV: 'production' };

export default defineConfig({
  testDir: './tests/ui',
  outputDir: './test-results/playwright',
  workers: 1,
  use: { baseURL: 'http://127.0.0.1:5173', channel: process.platform === 'win32' ? 'msedge' : undefined,
    viewport: { width: 1500, height: 1000 }, trace: 'retain-on-failure' },
  webServer: [
    { command: `"${python}" "${path.join(root, 'scripts/sprint5_demo.py')}"`, url: 'http://127.0.0.1:8000/health', reuseExistingServer: false, env: securityEnv },
    { command: 'npm run dev -- --strictPort', url: 'http://127.0.0.1:5173', reuseExistingServer: false, env: securityEnv },
  ],
});
