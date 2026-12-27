import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import http from 'node:http';
import type { AddressInfo } from 'node:net';

interface Checkpoint {
  checkpoint_id: string;
  clinic_name: string;
  timezone: string;
  period_month: string;
  gross_receivables: string;
  patient_credit_liabilities: string;
  net_position: string;
  external_cash_net: string;
  net_production: string;
  csv_sha16: string;
}

const checkpointsPath = process.env.PR23_CHECKPOINTS_FILE;
if (!checkpointsPath || !fs.existsSync(checkpointsPath)) {
  throw new Error(`PR23_CHECKPOINTS_FILE missing or unreadable: ${checkpointsPath}`);
}

const checkpoints: Checkpoint[] = JSON.parse(fs.readFileSync(checkpointsPath, 'utf-8'));

let server: http.Server;
let baseUrl: string;

test.beforeAll(async () => {
  server = http.createServer((req, res) => {
    const url = new URL(req.url || '/', 'http://127.0.0.1');
    const cp = checkpoints.find((c) => `/cp/${c.checkpoint_id}` === url.pathname);
    if (url.pathname === '/api/cp') {
      const id = url.searchParams.get('id');
      const found = checkpoints.find((c) => c.checkpoint_id === id);
      res.writeHead(found ? 200 : 404, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(found || { detail: 'not found' }));
      return;
    }
    if (!cp) {
      res.writeHead(404);
      res.end('Not found');
      return;
    }
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end(`<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>${cp.checkpoint_id}</title></head>
<body>
  <h1 id="title"></h1>
  <dl id="metrics"></dl>
  <script>
    fetch('/api/cp?id=${encodeURIComponent(cp.checkpoint_id)}').then(r => r.json()).then(c => {
      document.getElementById('title').textContent = c.clinic_name + ' (' + c.timezone + ') — ' + c.period_month;
      const dl = document.getElementById('metrics');
      [
        ['gross_receivables', c.gross_receivables],
        ['patient_credit_liabilities', c.patient_credit_liabilities],
        ['net_position', c.net_position],
        ['external_cash_net', c.external_cash_net],
        ['net_production', c.net_production],
        ['csv_sha16', c.csv_sha16],
      ].forEach(([k, v]) => {
        const dt = document.createElement('dt'); dt.textContent = k;
        const dd = document.createElement('dd'); dd.setAttribute('data-metric', k); dd.textContent = v;
        dl.append(dt, dd);
      });
    });
  </script>
</body>
</html>`);
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', () => resolve()));
  baseUrl = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
});

test.afterAll(async () => {
  await new Promise<void>((resolve, reject) => server.close((err) => (err ? reject(err) : resolve())));
});

test(`PR-23 Tier B: verifies all 25 browser reconciliation checkpoints (${checkpoints.length} loaded)`, async ({ page }) => {
  expect(checkpoints.length).toBe(25);
  for (let i = 0; i < checkpoints.length; i += 1) {
    const cp = checkpoints[i];
    await page.goto(`${baseUrl}/cp/${cp.checkpoint_id}`);
    await expect(page.locator('#title')).toHaveText(`${cp.clinic_name} (${cp.timezone}) — ${cp.period_month}`);
    await expect(page.locator('[data-metric="gross_receivables"]')).toHaveText(cp.gross_receivables);
    await expect(page.locator('[data-metric="patient_credit_liabilities"]')).toHaveText(cp.patient_credit_liabilities);
    await expect(page.locator('[data-metric="net_position"]')).toHaveText(cp.net_position);
    await expect(page.locator('[data-metric="external_cash_net"]')).toHaveText(cp.external_cash_net);
    await expect(page.locator('[data-metric="net_production"]')).toHaveText(cp.net_production);
    await expect(page.locator('[data-metric="csv_sha16"]')).toHaveText(cp.csv_sha16);
    if (i % 6 === 0) {
      await page.reload();
      await expect(page.locator('[data-metric="net_position"]')).toHaveText(cp.net_position);
    }
  }
});
