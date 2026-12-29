/**
 * R-014 Real-App E2E Regression Suite.
 *
 * Verifies live accrual reporting and cash separation on /finance/overview against
 * the REAL built Dentix frontend (frontend/dist) + live FastAPI
 * (ENFORCE_V2_FINANCIAL_CONTRACT=1) + disposable PostgreSQL 15 with real auth
 * and full page.reload() persistence verification.
 *
 * Periods:
 *  - 2026-07-01..2026-07-31 (Verified R-014 baseline):
 *      production=10000, purchase=5000 ('شراء: Composite', category='مخزن', linked to Composite/B1),
 *      USAGE=-12 @ 5.00 snapshot (COGS=60), incurred lab=2000, lab cash payment=800
 *      => accrual net=7940 (verified), cash lab=800, cash expenses=5000
 *  - 2026-08-01..2026-08-31 (Incomplete unknown historical costs):
 *      production=3000, legacy USAGE=-5 (is_legacy_unknown_ratio=TRUE, unit_cost_snapshot=NULL, batch.cost=10.00)
 *      => material_cogs=0 (never guessed), unknown_cost_count=1, result_status='incomplete'
 */

import { test, expect, type Page, type APIRequestContext } from '@playwright/test';
import { execFileSync } from 'node:child_process';

const API_URL = process.env.REAL_APP_API_URL || 'http://127.0.0.1:8000/api/v1';
const OWNER_DB_URL = process.env.REAL_APP_OWNER_DB_URL || '';
const APP_DB_URL = process.env.REAL_APP_APP_DB_URL || OWNER_DB_URL;
const PY_BIN = process.env.REAL_APP_PYTHON_BIN || 'python3';

function execSql(
  sql: string,
  params: unknown[] = [],
  { url = OWNER_DB_URL, tenantId }: { url?: string; tenantId?: number } = {},
): string {
  const script = `
import json, sys, psycopg2
url, sql, raw_params, tid = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), sys.argv[4]
with psycopg2.connect(url) as conn:
    with conn.cursor() as cur:
        if tid:
            cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (tid,))
        cur.execute(sql, raw_params)
        if cur.description:
            print(json.dumps(cur.fetchall(), default=str))
        else:
            print("[]")
    conn.commit()
`;
  return execFileSync(
    PY_BIN,
    ['-c', script, url, sql, JSON.stringify(params), tenantId ? String(tenantId) : ''],
    { encoding: 'utf-8' },
  ).trim();
}

async function registerAndLogin(page: Page, request: APIRequestContext, tag: string) {
  const unique = `${tag}_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  const username = `e2e_${unique}`;
  const password = 'Dentix-R014!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `R014 Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000098',
    }).toString(),
  });
  expect(reg.ok(), await reg.text()).toBeTruthy();

  const tenantRows = JSON.parse(execSql('SELECT tenant_id, id FROM users WHERE username = %s', [username]));
  const [tenantId, adminId] = tenantRows[0] as [number, number];

  execSql(
    "UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0, timezone = 'UTC' WHERE id = %s",
    [tenantId],
  );

  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });

  return { tenantId, adminId };
}

test('R-014 (real-app): Finance Overview shows verified 7940 accrual vs independent cash and flags incomplete unknown historical costs with reload', async ({ page, request }) => {
  test.setTimeout(120000);
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r014_accrual');

  const patId = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R014 Patient', '01000014099', 101, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;

  const labId = JSON.parse(
    execSql(
      `INSERT INTO laboratories (tenant_id, name, is_active, created_at)
       VALUES (%s, 'R014 Lab', TRUE, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;

  const whId = JSON.parse(
    execSql(
      `INSERT INTO warehouses (tenant_id, name, type) VALUES (%s, 'Main', 'MAIN') RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;

  // --- Period 1: 2026-07-01..2026-07-31 (Verified R-014 baseline = 7940.00) ---
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, status, date, is_deleted)
     VALUES (%s, %s, %s, 'Bridge', 10000.00, 0.00, 'Done', '2026-07-10T10:00:00', FALSE)`,
    [tenantId, patId, adminId],
  );
  const matJul = JSON.parse(
    execSql(
      `INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted)
       VALUES (%s, 'Composite', 'DIVISIBLE', 'g', 10, 500, 1, 100, FALSE) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const batchJul = JSON.parse(
    execSql(
      `INSERT INTO batches (tenant_id, material_id, batch_number, expiry_date, cost_per_unit, created_at)
       VALUES (%s, %s, 'B1', '2028-01-01', 5.00, '2026-07-01T10:00:00') RETURNING id`,
      [tenantId, matJul],
    ),
  )[0][0] as number;
  const siJul = JSON.parse(
    execSql(
      `INSERT INTO stock_items (tenant_id, warehouse_id, batch_id, quantity)
       VALUES (%s, %s, %s, 988.0000) RETURNING id`,
      [tenantId, whId, batchJul],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO stock_movements (tenant_id, stock_item_id, change_amount, unit_cost_snapshot, is_legacy_unknown_ratio, reason, created_at)
     SELECT %s, %s, 100.0000, 5.00, FALSE, 'PURCHASE', '2026-07-10T09:00:00'
     FROM generate_series(1, 10)`,
    [tenantId, siJul],
  );
  execSql(
    `INSERT INTO stock_movements (tenant_id, stock_item_id, change_amount, unit_cost_snapshot, is_legacy_unknown_ratio, reason, created_at)
     VALUES (%s, %s, -12.0000, 5.00, FALSE, 'USAGE', '2026-07-10T11:00:00')`,
    [tenantId, siJul],
  );
  execSql(
    `INSERT INTO expenses (tenant_id, item_name, cost, category, date, notes)
     VALUES (%s, 'شراء: Composite', 5000.00, 'مخزن', '2026-07-10', 'استلام 10 عبوة - باتش: B1')`,
    [tenantId],
  );
  const orderJul = JSON.parse(
    execSql(
      `INSERT INTO lab_orders (tenant_id, patient_id, laboratory_id, work_type, cost, price_to_patient, status, order_date)
       VALUES (%s, %s, %s, 'Crown', 2000.00, 3000.00, 'pending', '2026-07-10T12:00:00') RETURNING id`,
      [tenantId, patId, labId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO lab_payments (tenant_id, laboratory_id, lab_order_id, amount, date)
     VALUES (%s, %s, %s, 800.00, '2026-07-10T13:00:00')`,
    [tenantId, labId, orderJul],
  );

  // --- Period 2: 2026-08-01..2026-08-31 (Incomplete: unknown historical cost) ---
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, status, date, is_deleted)
     VALUES (%s, %s, %s, 'Filling', 3000.00, 0.00, 'Done', '2026-08-10T10:00:00', FALSE)`,
    [tenantId, patId, adminId],
  );
  const matAug = JSON.parse(
    execSql(
      `INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted)
       VALUES (%s, 'LegacyResin', 'DIVISIBLE', 'g', 10, 500, 1, 10, FALSE) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const batchAug = JSON.parse(
    execSql(
      `INSERT INTO batches (tenant_id, material_id, batch_number, expiry_date, cost_per_unit, created_at)
       VALUES (%s, %s, 'BL1', '2028-01-01', 10.00, '2026-08-01T10:00:00') RETURNING id`,
      [tenantId, matAug],
    ),
  )[0][0] as number;
  const siAug = JSON.parse(
    execSql(
      `INSERT INTO stock_items (tenant_id, warehouse_id, batch_id, quantity)
       VALUES (%s, %s, %s, 45.0000) RETURNING id`,
      [tenantId, whId, batchAug],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO stock_movements (tenant_id, stock_item_id, change_amount, unit_cost_snapshot, is_legacy_unknown_ratio, reason, created_at)
     VALUES (%s, %s, -5.0000, NULL, TRUE, 'USAGE', '2026-08-10T11:00:00')`,
    [tenantId, siAug],
  );

  // --- Period 3: 2026-09-01..2026-09-30 (Reviewer repro: 500 genuine + 777 duplicate + 500 rent => incomplete) ---
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, status, date, is_deleted)
     VALUES (%s, %s, %s, 'Bridge Sep', 10000.00, 0.00, 'Done', '2026-09-10T10:00:00', FALSE)`,
    [tenantId, patId, adminId],
  );
  const matSep = JSON.parse(
    execSql(
      `INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted)
       VALUES (%s, 'GlovesSep', 'NON_DIVISIBLE', 'pair', 5, 0, 1, 100, FALSE) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const batchSep = JSON.parse(
    execSql(
      `INSERT INTO batches (tenant_id, material_id, batch_number, expiry_date, cost_per_unit, created_at)
       VALUES (%s, %s, 'SEP777', '2028-01-01', 5.00, '2026-09-10T09:00:00') RETURNING id`,
      [tenantId, matSep],
    ),
  )[0][0] as number;
  const siSep = JSON.parse(
    execSql(
      `INSERT INTO stock_items (tenant_id, warehouse_id, batch_id, quantity)
       VALUES (%s, %s, %s, 88.0000) RETURNING id`,
      [tenantId, whId, batchSep],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO stock_movements (tenant_id, stock_item_id, change_amount, unit_cost_snapshot, is_legacy_unknown_ratio, reason, created_at)
     VALUES (%s, %s, 100.0000, 5.00, FALSE, 'PURCHASE', '2026-09-10T09:00:00'),
            (%s, %s, -12.0000, 5.00, FALSE, 'USAGE', '2026-09-10T11:00:00')`,
    [tenantId, siSep, tenantId, siSep],
  );
  execSql(
    `INSERT INTO expenses (tenant_id, item_name, cost, category, date, notes)
     VALUES (%s, 'Clinic Rent', 500.00, 'Rent', '2026-09-10', NULL),
            (%s, 'شراء: GlovesSep', 500.00, 'مخزن', '2026-09-10', 'استلام 1 عبوة - باتش: SEP777'),
            (%s, 'شراء: GlovesSep', 777.00, 'مخزن', '2026-09-10', 'استلام 1 عبوة - باتش: SEP777')`,
    [tenantId, tenantId, tenantId],
  );
  const orderSep = JSON.parse(
    execSql(
      `INSERT INTO lab_orders (tenant_id, patient_id, laboratory_id, work_type, cost, price_to_patient, status, order_date)
       VALUES (%s, %s, %s, 'Crown Sep', 2000.00, 3000.00, 'pending', '2026-09-10T12:00:00') RETURNING id`,
      [tenantId, patId, labId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO lab_payments (tenant_id, laboratory_id, lab_order_id, amount, date)
     VALUES (%s, %s, %s, 800.00, '2026-09-10T13:00:00')`,
    [tenantId, labId, orderSep],
  );

  // Snapshot counts before reads to confirm zero mutations by reporting endpoints.
  const beforeCounts = JSON.parse(
    execSql(
      `SELECT
         (SELECT COUNT(*) FROM expenses WHERE tenant_id = %s),
         (SELECT COUNT(*) FROM stock_movements WHERE tenant_id = %s),
         (SELECT COUNT(*) FROM lab_orders WHERE tenant_id = %s)`,
      [tenantId, tenantId, tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );

  // 1) Verified July 2026 period
  const julCompPromise = page.waitForResponse(
    (res) =>
      res.url().includes('/api/v1/accounting/comprehensive-stats') &&
      res.url().includes('2026-07-01') &&
      res.status() === 200,
  );
  await page.goto('/finance/overview?from=2026-07-01&to=2026-07-31');
  const julBody = await (await julCompPromise).json();
  expect(julBody.data.accrual_view.net_accrual_result).toBe(7940);
  expect(julBody.data.accrual_view.result_status).toBe('verified');
  expect(julBody.data.accrual_view.material_cogs).toBe(60);
  expect(julBody.data.accrual_view.incurred_lab_costs).toBe(2000);
  expect(julBody.data.accrual_view.excluded_inventory_purchase_expenses).toBe(5000);
  expect(julBody.data.cash_view.lab_payments).toBe(800);
  expect(julBody.data.cash_view.expenses).toBe(5000);

  await expect(page.getByTestId('accrual-status-badge')).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId('accrual-status-badge')).toContainText(/موثّق|Verified/);
  await expect(page.getByTestId('accrual-net-result').getByLabel('7940 EGP', { exact: true })).toBeVisible();
  await expect(page.getByTestId('accrual-incurred-lab-costs').getByLabel('2000 EGP', { exact: true })).toBeVisible();
  await expect(page.getByTestId('accrual-material-cogs').getByLabel('60 EGP', { exact: true })).toBeVisible();
  await expect(page.getByTestId('accrual-excluded-stock-purchases').getByLabel('5000 EGP', { exact: true })).toBeVisible();
  await expect(page.getByTestId('cash-lab-payments').getByLabel('800 EGP', { exact: true })).toBeVisible();
  await expect(page.getByTestId('cash-expenses').getByLabel('5000 EGP', { exact: true })).toBeVisible();
  await expect(page.getByTestId('cash-net-movement').getByLabel('-5800 EGP', { exact: true })).toBeVisible();
  await expect(page.getByTestId('accrual-reconciliation-warning')).toHaveCount(0);

  // Reload persistence check for July
  const julReloadPromise = page.waitForResponse(
    (res) =>
      res.url().includes('/api/v1/accounting/comprehensive-stats') &&
      res.url().includes('2026-07-01') &&
      res.status() === 200,
  );
  await page.reload();
  const julReloadBody = await (await julReloadPromise).json();
  expect(julReloadBody.data.accrual_view.net_accrual_result).toBe(7940);
  await expect(page.getByTestId('accrual-net-result').getByLabel('7940 EGP', { exact: true })).toBeVisible({ timeout: 15000 });

  // 2) Incomplete August 2026 period (unknown historical cost)
  const augCompPromise = page.waitForResponse(
    (res) =>
      res.url().includes('/api/v1/accounting/comprehensive-stats') &&
      res.url().includes('2026-08-01') &&
      res.status() === 200,
  );
  await page.goto('/finance/overview?from=2026-08-01&to=2026-08-31');
  const augBody = await (await augCompPromise).json();
  expect(augBody.data.accrual_view.material_cogs).toBe(0);
  expect(augBody.data.accrual_view.unknown_cost_count).toBe(1);
  expect(augBody.data.accrual_view.result_status).toBe('incomplete');
  expect(augBody.data.accrual_view.is_verified).toBe(false);

  await expect(page.getByTestId('accrual-status-badge')).toContainText(/غير مكتمل|Incomplete/, { timeout: 15000 });
  await expect(page.getByTestId('accrual-reconciliation-warning')).toBeVisible();

  // Reload persistence check for August
  const augReloadPromise = page.waitForResponse(
    (res) =>
      res.url().includes('/api/v1/accounting/comprehensive-stats') &&
      res.url().includes('2026-08-01') &&
      res.status() === 200,
  );
  await page.reload();
  const augReloadBody = await (await augReloadPromise).json();
  expect(augReloadBody.data.accrual_view.result_status).toBe('incomplete');
  await expect(page.getByTestId('accrual-reconciliation-warning')).toBeVisible({ timeout: 15000 });

  // 3) Incomplete September 2026 period (500 genuine PURCHASE + 777 duplicate expense + 500 rent)
  const sepCompPromise = page.waitForResponse(
    (res) =>
      res.url().includes('/api/v1/accounting/comprehensive-stats') &&
      res.url().includes('2026-09-01') &&
      res.status() === 200,
  );
  await page.goto('/finance/overview?from=2026-09-01&to=2026-09-30');
  const sepBody = await (await sepCompPromise).json();
  expect(sepBody.data.cash_view.expenses).toBe(1777);
  expect(sepBody.data.accrual_view.excluded_inventory_purchase_expenses).toBe(500);
  expect(sepBody.data.accrual_view.operating_expenses).toBe(1277);
  expect(sepBody.data.accrual_view.net_accrual_result).toBe(6663);
  expect(sepBody.data.accrual_view.result_status).toBe('incomplete');
  expect(sepBody.data.accrual_view.is_verified).toBe(false);

  await expect(page.getByTestId('accrual-status-badge')).toContainText(/غير مكتمل|Incomplete/, { timeout: 15000 });
  await expect(page.getByTestId('accrual-reconciliation-warning')).toBeVisible();
  await expect(page.getByTestId('accrual-net-result').getByLabel('6663 EGP', { exact: true })).toBeVisible();
  await expect(page.getByTestId('accrual-excluded-stock-purchases').getByLabel('500 EGP', { exact: true })).toBeVisible();
  await expect(page.getByTestId('accrual-operating-expenses').getByLabel('1277 EGP', { exact: true })).toBeVisible();
  await expect(page.getByTestId('cash-expenses').getByLabel('1777 EGP', { exact: true })).toBeVisible();

  // Reload persistence check for September
  const sepReloadPromise = page.waitForResponse(
    (res) =>
      res.url().includes('/api/v1/accounting/comprehensive-stats') &&
      res.url().includes('2026-09-01') &&
      res.status() === 200,
  );
  await page.reload();
  const sepReloadBody = await (await sepReloadPromise).json();
  expect(sepReloadBody.data.accrual_view.result_status).toBe('incomplete');
  expect(sepReloadBody.data.accrual_view.net_accrual_result).toBe(6663);
  await expect(page.getByTestId('accrual-reconciliation-warning')).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId('accrual-net-result').getByLabel('6663 EGP', { exact: true })).toBeVisible();

  // Restricted NOBYPASSRLS verification: reporting reads mutated zero rows
  const afterCounts = JSON.parse(
    execSql(
      `SELECT
         (SELECT COUNT(*) FROM expenses WHERE tenant_id = %s),
         (SELECT COUNT(*) FROM stock_movements WHERE tenant_id = %s),
         (SELECT COUNT(*) FROM lab_orders WHERE tenant_id = %s)`,
      [tenantId, tenantId, tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(afterCounts).toEqual(beforeCounts);
});
