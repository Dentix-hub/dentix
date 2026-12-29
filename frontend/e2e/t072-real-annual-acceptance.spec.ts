/**
 * Task T-072 Real-App Annual Acceptance E2E Suite.
 *
 * Runs against REAL built Dentix React (frontend/dist) + live uvicorn FastAPI
 * (ENFORCE_V2_FINANCIAL_CONTRACT=1) + disposable PostgreSQL 15:
 *  - Real /login authentication per clinic (Africa/Cairo, Asia/Riyadh, Europe/London)
 *  - Lockstep 365 days x 3 clinics (2026) via genuine v2 HTTP business actions
 *  - 25 distinct actual UI checkpoints (PR-23 distribution: 9 + 8 + 8) on
 *    /finance/overview with full page.reload() persistence verification
 *  - 3 real browser CSV download reconciliations (summary/export.csv)
 *  - 3 Dashboard Month-12 position checks (gross, credit, net) with reload
 *  - Arabic/English reload check on Cairo Month 12
 *  - Restricted NOBYPASSRLS tenant isolation & audit preservation check
 *
 * Never aborts early on a UI divergence: records every mismatch and completes
 * all remaining independent checks before asserting final report parity.
 */

import { test, expect, type Page } from '@playwright/test';
import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import readline from 'node:readline';

const OWNER_DB_URL = process.env.REAL_APP_OWNER_DB_URL || '';
const APP_DB_URL = process.env.REAL_APP_APP_DB_URL || OWNER_DB_URL;
const PY_BIN = process.env.REAL_APP_PYTHON_BIN || 'python3';
const REPO_ROOT = process.env.REAL_APP_REPO_ROOT || process.cwd();
const SYNTH_PASSWORD = process.env.T072_SYNTH_PASSWORD || 'Dentix-T072!Annual_2026';

interface DriverResponse {
  ok: boolean;
  cmd?: string;
  data?: any;
  error?: string;
}

class HarnessDriver {
  private proc: ChildProcessWithoutNullStreams;
  private rl: readline.Interface;
  private waiters: Array<{
    resolve: (v: DriverResponse) => void;
    reject: (e: Error) => void;
  }> = [];
  private stderrBuf = '';

  constructor() {
    this.proc = spawn(
      PY_BIN,
      ['-u', '-m', 'backend.testing.simulation.t072_real_annual_harness'],
      {
        cwd: REPO_ROOT,
        env: {
          ...process.env,
          PYTHONPATH: REPO_ROOT,
          DATABASE_URL: APP_DB_URL,
          SYSTEM_DATABASE_URL: OWNER_DB_URL,
          DB_SSL_MODE: 'disable',
          ENVIRONMENT: 'test',
          RATE_LIMIT_MODE: 'off',
          ENABLE_IN_PROCESS_WORKERS: 'false',
          ENFORCE_V2_FINANCIAL_CONTRACT: '1',
          SECRET_KEY: 'dentix-t072-real-app-e2e-secret-key-at-least-32-chars',
          T072_SYNTH_PASSWORD: SYNTH_PASSWORD,
        },
        stdio: ['pipe', 'pipe', 'pipe'],
      },
    );
    this.proc.stderr.on('data', (chunk) => {
      this.stderrBuf = (this.stderrBuf + String(chunk)).slice(-4000);
    });
    this.proc.on('exit', (code) => {
      while (this.waiters.length > 0) {
        const w = this.waiters.shift()!;
        w.reject(
          new Error(`Harness exited early (code=${code}). stderr tail:\n${this.stderrBuf}`),
        );
      }
    });
    this.rl = readline.createInterface({ input: this.proc.stdout });
    this.rl.on('line', (line) => {
      const trimmed = line.trim();
      if (!trimmed) return;
      const w = this.waiters.shift();
      if (!w) return;
      try {
        w.resolve(JSON.parse(trimmed) as DriverResponse);
      } catch (err) {
        w.reject(new Error(`Invalid JSONL from harness: ${trimmed.slice(0, 300)} (${err})`));
      }
    });
  }

  async send(payload: Record<string, unknown>): Promise<any> {
    return new Promise((resolve, reject) => {
      this.waiters.push({
        resolve: (resp) => {
          if (!resp.ok) {
            reject(new Error(`Harness cmd ${payload.cmd} failed: ${resp.error || 'unknown'}`));
          } else {
            resolve(resp.data);
          }
        },
        reject,
      });
      this.proc.stdin.write(`${JSON.stringify(payload)}\n`);
    });
  }

  async close(): Promise<void> {
    this.rl.close();
    this.proc.stdin.end();
    await new Promise<void>((resolve) => {
      const timer = setTimeout(() => {
        this.proc.kill('SIGTERM');
        resolve();
      }, 5000);
      this.proc.once('exit', () => {
        clearTimeout(timer);
        resolve();
      });
    });
  }
}

function moneyLabel(decStr: string): string {
  return `${canonicalMoney(decStr)} EGP`;
}

function canonicalMoney(value: string): string {
  const match = /^(-?)([0-9]+)(?:\.([0-9]+))?$/.exec(String(value));
  if (!match) throw new Error('Missing or invalid amount');
  const fraction = (match[3] || '').replace(/0+$/, '');
  const whole = match[2].replace(/^0+(?=\d)/, '');
  const sign = whole === '0' && !fraction ? '' : match[1];
  return sign + whole + (fraction ? '.' + fraction : '');
}

function parseSimpleCsv(rawText: string): Record<string, string> {
  const clean = rawText.replace(/^\uFEFF/, '');
  const lines = clean.split(/\r?\n/);
  const map: Record<string, string> = {};
  let inTable = false;
  for (const line of lines) {
    if (!inTable) {
      if (line.trim() === '') {
        inTable = true;
      }
      continue;
    }
    if (line.trim() === '' || line.startsWith('Metric,')) continue;
    const commaIdx = line.lastIndexOf(',');
    if (commaIdx > 0) {
      const key = line.slice(0, commaIdx).replace(/^"|"$/g, '').trim();
      const val = line.slice(commaIdx + 1).replace(/^"|"$/g, '').trim();
      map[key] = val;
    }
  }
  return map;
}

async function loginRealApp(page: Page, username: string): Promise<void> {
  await page.addInitScript(() => {
    if (!localStorage.getItem('i18nextLng')) localStorage.setItem('i18nextLng', 'en');
  });
  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(SYNTH_PASSWORD);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });
}

test('T-072 (real-app): 365 days x 3 clinics (Cairo/Riyadh/London), 25 UI checkpoints with reload, 3 browser CSV exports, and Dashboard position parity', async ({
  browser,
}) => {
  test.setTimeout(1_800_000);
  const UI_REPORT_PATH = process.env.T072_UI_REPORT_PATH || test.info().outputPath('t072-ui-report.json');

  const driver = new HarnessDriver();
  const uiFailures: Array<Record<string, unknown>> = [];
  const checkpointResults: Array<Record<string, unknown>> = [];
  const csvResults: Array<Record<string, unknown>> = [];
  const dashboardResults: Array<Record<string, unknown>> = [];
  let checkpointsVerified = 0;
  let browserCsvExportsVerified = 0;
  let dashboardReloadsVerified = 0;
  let arabicReloadVerified = false;
  let finalReport: any = null;

  const recordCheck = async (
    label: string,
    checkpointId: string,
    fn: () => Promise<void>,
  ): Promise<boolean> => {
    try {
      await fn();
      return true;
    } catch (err) {
      uiFailures.push({
        checkpoint_id: checkpointId,
        check: label,
        error: String(err).slice(0, 600),
      });
      return false;
    }
  };

  try {
    const clinics = (await driver.send({ cmd: 'bootstrap_clinics' })) as Array<{
      clinic_idx: number;
      clinic_name: string;
      timezone: string;
      tenant_id: number;
      admin_username: string;
      checkpoint_months: number[];
    }>;
    expect(clinics.length).toBe(3);

    for (const clinic of clinics) {
      const ctx = await browser.newContext({ acceptDownloads: true });
      const page = await ctx.newPage();
      try {
        await loginRealApp(page, clinic.admin_username);
        let latestAnnualExpected: any = null;

        for (let month = 1; month <= 12; month += 1) {
          const monthOut = await driver.send({
            cmd: 'run_month',
            clinic_idx: clinic.clinic_idx,
            month,
          });
          latestAnnualExpected = monthOut.expected_cumulative;

          if (monthOut.is_checkpoint && monthOut.checkpoint) {
            const cp = monthOut.checkpoint;
            const expMon = cp.expected_monthly;
            const expCum = cp.expected_cumulative;
            const cpId = String(cp.checkpoint_id);
            const url = `/finance/overview?from=${cp.month_start}&to=${cp.month_end}`;

            const compPromise = page.waitForResponse(
              (res) =>
                res.url().includes('/api/v1/accounting/comprehensive-stats') &&
                res.url().includes(cp.month_start) &&
                res.request().method() === 'GET' &&
                res.status() === 200,
              { timeout: 25000 },
            );
            const trendPromise = page.waitForResponse(
              (res) =>
                res.url().includes('/api/v1/metrics/profitability/trend') &&
                res.url().includes(cp.month_start) &&
                res.request().method() === 'GET' &&
                res.status() === 200,
              { timeout: 25000 },
            );

            await page.goto(url);
            await compPromise;
            await trendPromise;

            const netInvCard = page.locator('a[href="/finance/reports"]').filter({
              has: page.getByRole('heading', { name: 'Net Invoiced Revenue', exact: true }),
            });
            const cashCard = page.locator('a[href="/finance/payments"]').filter({
              has: page.getByRole('heading', { name: 'Cash Collected', exact: true }),
            });
            const creditCard = page.locator('a[href="/finance/patient-accounts"]').filter({
              has: page.getByRole('heading', { name: 'Total patient credit balance', exact: true }),
            });
            const obligationsSection = page.getByRole('region', {
              name: 'Outstanding Obligations & Balances',
            });
            const recBlock = obligationsSection.locator('div').filter({
              has: page.getByRole('heading', { name: 'Patient Receivables (All-Time)', exact: true }),
            }).first();
            const labDebtBlock = obligationsSection.locator('div').filter({
              has: page.getByRole('heading', { name: 'Lab Dues (Debt)', exact: true }),
            }).first();

            let ok = true;
            ok = (await recordCheck('headline_net_invoiced', cpId, async () => {
              await expect(netInvCard.locator(`span[aria-label="${moneyLabel(expMon.net_production)}"]`)).toBeVisible();
            })) && ok;
            ok = (await recordCheck('headline_cash_collected', cpId, async () => {
              await expect(cashCard.locator(`span[aria-label="${moneyLabel(expMon.external_cash_net)}"]`)).toBeVisible();
            })) && ok;
            ok = (await recordCheck('headline_credit_balance', cpId, async () => {
              await expect(creditCard.locator(`span[aria-label="${moneyLabel(expCum.patient_credit_liabilities)}"]`)).toBeVisible();
            })) && ok;
            ok = (await recordCheck('accrual_status_verified', cpId, async () => {
              await expect(page.getByTestId('accrual-status-badge')).toContainText('Verified');
            })) && ok;
            ok = (await recordCheck('accrual_net_production', cpId, async () => {
              await expect(page.getByTestId('accrual-net-production').getByLabel(moneyLabel(expMon.net_production), { exact: true })).toBeVisible();
            })) && ok;
            ok = (await recordCheck('accrual_incurred_lab', cpId, async () => {
              await expect(page.getByTestId('accrual-incurred-lab-costs').getByLabel(moneyLabel(expMon.incurred_lab_costs), { exact: true })).toBeVisible();
            })) && ok;
            ok = (await recordCheck('cash_lab_payments', cpId, async () => {
              await expect(page.getByTestId('cash-lab-payments').getByLabel(moneyLabel(expMon.paid_lab_payments), { exact: true })).toBeVisible();
            })) && ok;
            ok = (await recordCheck('cash_expenses', cpId, async () => {
              await expect(page.getByTestId('cash-expenses').getByLabel(moneyLabel(expMon.paid_expenses), { exact: true })).toBeVisible();
            })) && ok;
            ok = (await recordCheck('cash_net_movement', cpId, async () => {
              await expect(page.getByTestId('cash-net-movement').getByLabel(moneyLabel(expMon.cash_movement), { exact: true })).toBeVisible();
            })) && ok;
            ok = (await recordCheck('obligations_receivables', cpId, async () => {
              await expect(recBlock.locator(`span[aria-label="${moneyLabel(expCum.gross_receivables)}"]`).first()).toBeVisible();
            })) && ok;
            ok = (await recordCheck('obligations_lab_debt', cpId, async () => {
              await expect(labDebtBlock.locator('span[aria-label="0 EGP"]').first()).toBeVisible();
            })) && ok;

            // Reload persistence verification
            const reloadCompPromise = page.waitForResponse(
              (res) =>
                res.url().includes('/api/v1/accounting/comprehensive-stats') &&
                res.url().includes(cp.month_start) &&
                res.request().method() === 'GET' &&
                res.status() === 200,
              { timeout: 25000 },
            );
            await page.reload();
            await reloadCompPromise;

            ok = (await recordCheck('reload_net_invoiced', cpId, async () => {
              await expect(netInvCard.locator(`span[aria-label="${moneyLabel(expMon.net_production)}"]`)).toBeVisible();
            })) && ok;
            ok = (await recordCheck('reload_cash_collected', cpId, async () => {
              await expect(cashCard.locator(`span[aria-label="${moneyLabel(expMon.external_cash_net)}"]`)).toBeVisible();
            })) && ok;
            ok = (await recordCheck('reload_credit_balance', cpId, async () => {
              await expect(creditCard.locator(`span[aria-label="${moneyLabel(expCum.patient_credit_liabilities)}"]`)).toBeVisible();
            })) && ok;
            ok = (await recordCheck('reload_accrual_net_production', cpId, async () => {
              await expect(page.getByTestId('accrual-net-production').getByLabel(moneyLabel(expMon.net_production), { exact: true })).toBeVisible();
            })) && ok;
            ok = (await recordCheck('reload_cash_net_movement', cpId, async () => {
              await expect(page.getByTestId('cash-net-movement').getByLabel(moneyLabel(expMon.cash_movement), { exact: true })).toBeVisible();
            })) && ok;
            ok = (await recordCheck('reload_obligations_receivables', cpId, async () => {
              await expect(recBlock.locator(`span[aria-label="${moneyLabel(expCum.gross_receivables)}"]`).first()).toBeVisible();
            })) && ok;

            checkpointResults.push({
              checkpoint_id: cpId,
              clinic_name: clinic.clinic_name,
              timezone: clinic.timezone,
              period_month: cp.period_month,
              ok,
            });
            if (ok) checkpointsVerified += 1;
          }
        }

        // Server CSV reconciliations (3 endpoints per clinic).
        const csvServer = await driver.send({
          cmd: 'reconcile_csv',
          clinic_idx: clinic.clinic_idx,
        });

        // Real browser CSV download reconciliation on full-year overview.
        const annualId = `${clinic.clinic_name.split(' ')[0].toLowerCase()}-annual-csv`;
        const csvOk = await recordCheck('browser_summary_csv_download', annualId, async () => {
          const yearCompPromise = page.waitForResponse(
            (res) =>
              res.url().includes('/api/v1/accounting/comprehensive-stats') &&
              res.url().includes('2026-01-01') &&
              res.status() === 200,
            { timeout: 25000 },
          );
          await page.goto('/finance/overview?from=2026-01-01&to=2026-12-31');
          await yearCompPromise;

          const exportBtn = page.getByRole('button', { name: 'Export Summary' });
          await expect(exportBtn).toBeEnabled({ timeout: 15000 });
          const downloadPromise = page.waitForEvent('download', { timeout: 25000 });
          await exportBtn.click();
          const download = await downloadPromise;
          expect(download.suggestedFilename()).toContain('finance-summary');
          const dlPath = await download.path();
          expect(dlPath).toBeTruthy();
          const rawCsv = fs.readFileSync(dlPath!, 'utf-8');
          const metrics = parseSimpleCsv(rawCsv);
          const expAnn = csvServer.expected_annual;
          expect(canonicalMoney(metrics['Net invoiced'])).toBe(canonicalMoney(expAnn.net_production));
          expect(canonicalMoney(metrics['Collected'])).toBe(canonicalMoney(expAnn.external_cash_net));
          expect(canonicalMoney(metrics['Manual expenses'])).toBe(canonicalMoney(expAnn.paid_expenses));
          expect(canonicalMoney(metrics['Lab costs'])).toBe(canonicalMoney(expAnn.paid_lab_payments));
          csvResults.push({
            clinic_name: clinic.clinic_name,
            filename: download.suggestedFilename(),
            metrics,
            expected: expAnn,
            ok: true,
          });
        });
        if (csvOk) browserCsvExportsVerified += 1;

        // Real Dashboard Month-12 position check (visited once AFTER M12 so cache is fresh).
        const dashId = `${clinic.clinic_name.split(' ')[0].toLowerCase()}-dashboard-m12`;
        const dashOk = await recordCheck('dashboard_m12_positions_and_reload', dashId, async () => {
          const dashPromise = page.waitForResponse(
            (res) =>
              res.url().includes('/api/v1/stats/dashboard') &&
              res.request().method() === 'GET' &&
              res.status() === 200,
            { timeout: 25000 },
          );
          await page.goto('/');
          await dashPromise;

          const expGross = Number(latestAnnualExpected.gross_receivables);
          const expCredit = Number(latestAnnualExpected.patient_credit_liabilities);
          const expNet = Number(latestAnnualExpected.net_position);
          const fmtEn = (n: number) =>
            new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 }).format(n);

          await expect(page.getByTestId('dashboard-patient-position-gross-receivables')).toContainText(fmtEn(expGross));
          await expect(page.getByTestId('dashboard-patient-position-credit-liabilities')).toContainText(fmtEn(expCredit));
          await expect(page.getByTestId('dashboard-patient-position-net-position')).toContainText(fmtEn(expNet));

          const dashReloadPromise = page.waitForResponse(
            (res) =>
              res.url().includes('/api/v1/stats/dashboard') &&
              res.request().method() === 'GET' &&
              res.status() === 200,
            { timeout: 25000 },
          );
          await page.reload();
          await dashReloadPromise;
          await expect(page.getByTestId('dashboard-patient-position-gross-receivables')).toContainText(fmtEn(expGross));
          await expect(page.getByTestId('dashboard-patient-position-credit-liabilities')).toContainText(fmtEn(expCredit));
          await expect(page.getByTestId('dashboard-patient-position-net-position')).toContainText(fmtEn(expNet));
          dashboardResults.push({
            clinic_name: clinic.clinic_name,
            expected: { gross: expGross, credit: expCredit, net: expNet },
            ok: true,
          });
        });
        if (dashOk) dashboardReloadsVerified += 1;

        // Cairo Arabic/English reload check on Month 12.
        if (clinic.clinic_idx === 0) {
          arabicReloadVerified = await recordCheck('arabic_switch_reload', 'cairo-2026-12-ar', async () => {
            await page.goto('/finance/overview?from=2026-12-01&to=2026-12-31');
            await expect(
              page.getByRole('heading', { name: 'Total patient credit balance', exact: true }),
            ).toBeVisible({ timeout: 15000 });
            await page.getByRole('button', { name: 'Language' }).click();
            const arHeading = page.getByRole('heading', {
              name: 'إجمالي الأرصدة الدائنة للمرضى',
              exact: true,
            });
            await expect(arHeading).toBeVisible({ timeout: 15000 });
            await page.reload();
            await expect(arHeading).toBeVisible({ timeout: 15000 });
            const arCreditCard = page
              .locator('a[href="/finance/patient-accounts"]')
              .filter({ has: arHeading });
            await expect(
              arCreditCard.locator(`span[aria-label="${moneyLabel(latestAnnualExpected.patient_credit_liabilities)}"]`),
            ).toBeVisible();
          });
        }
      } finally {
        await ctx.close();
      }
    }

    await driver.send({ cmd: 'verify_rls_and_audit' });
    finalReport = await driver.send({ cmd: 'finalize' });
  } finally {
    await driver.close();
    const outObj = {
      checkpoints_verified: checkpointsVerified,
      browser_csv_exports_verified: browserCsvExportsVerified,
      dashboard_reloads_verified: dashboardReloadsVerified,
      arabic_reload_verified: arabicReloadVerified,
      ui_failures: uiFailures,
      checkpoint_results: checkpointResults,
      csv_results: csvResults,
      dashboard_results: dashboardResults,
      backend_report: finalReport,
    };
    fs.mkdirSync(path.dirname(UI_REPORT_PATH), { recursive: true });
    fs.writeFileSync(UI_REPORT_PATH, `${JSON.stringify(outObj, null, 2)}\n`, 'utf-8');
  }

  expect(checkpointsVerified, `UI failures: ${JSON.stringify(uiFailures.slice(0, 5))}`).toBe(25);
  expect(browserCsvExportsVerified).toBe(3);
  expect(dashboardReloadsVerified).toBe(3);
  expect(arabicReloadVerified).toBe(true);
  expect(uiFailures).toEqual([]);
  expect(finalReport?.execution_counts?.clinic_days).toBe(1095);
  expect(finalReport?.execution_counts?.daily_flow_checks).toBe(1095);
  expect(finalReport?.diagnostic_observations).toEqual([]);
  expect(finalReport?.clock_observations).toEqual([]);
  expect(finalReport?.execution_counts?.monthly_snapshots).toBe(36);
  expect(finalReport?.execution_counts?.period_locks).toBe(36);
  expect(finalReport?.execution_counts?.csv_reconciliations).toBe(3);
  expect(finalReport?.first_divergence).toBeNull();
  expect(finalReport?.http_failures).toEqual([]);
  expect(finalReport?.monthly_divergences).toEqual([]);
  expect(finalReport?.daily_divergences).toEqual([]);
  expect(finalReport?.csv_divergences).toEqual([]);
  expect(finalReport?.rls_divergences).toEqual([]);
});
