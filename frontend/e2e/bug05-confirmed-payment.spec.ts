/**
 * BUG-05 Real-App E2E Regression: Confirmed-Only Patient Profile Payment.
 *
 * Uses the built React UI + live FastAPI (v2 financial contract) + disposable
 * PostgreSQL 15 with ZERO fake business responses or requests.
 *
 * Hand-worked arithmetic:
 *   Treatment net cost = 200 EGP
 *   Initial paid       =  75 EGP (receipt #1)  -> Remaining = 125 EGP
 *   New payment        =  55 EGP
 *   Confirmed paid     =  75 + 55 = 130 EGP    -> Remaining = 200 - 130 = 70 EGP
 */

import { test, expect, type Page, type APIRequestContext, type Response } from '@playwright/test';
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
  const password = 'Dentix-Bug05!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `Bug05 Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000055',
    }).toString(),
  });
  expect(reg.ok(), await reg.text()).toBeTruthy();

  const [[tenantId, adminId]] = JSON.parse(
    execSql('SELECT tenant_id, id FROM users WHERE username = %s', [username]),
  ) as [[number, number]];
  execSql(
    "UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0 WHERE id = %s",
    [tenantId],
  );

  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });

  return { tenantId, adminId, username, password };
}

function amountPattern(value: number): RegExp {
  return new RegExp(`(?<!\\d)${value}(?!\\d)`);
}

function billingView(page: Page) {
  const paymentRows = page
    .locator('h3', { hasText: /سجل المدفوعات|Payments Record/i })
    .locator('../..')
    .locator('tbody tr');
  return {
    paidCard: page.locator('p', { hasText: /^(المدفوع|Paid)$/ }).locator('..'),
    remainingCard: page.locator('p', { hasText: /^(المتبقي|Remaining)$/ }).locator('..'),
    paymentsTab: page.getByRole('tab', { name: /سجل المدفوعات|Payments/i }).first(),
    paymentRows,
    receiptRow: (receiptNum: number) =>
      paymentRows.filter({
        has: page.locator('td:first-child span', { hasText: new RegExp(`^#${receiptNum}$`) }),
      }),
  };
}

test('BUG-05: patient profile payment holds UI totals & receipt until server confirms, blocks offline dispatch, syncs second tab, and persists 130 across reload', async ({
  page,
  context,
  request,
}) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'bug05_pay');

  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Bug05 Payment Patient', '01055550005', 505, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Composite Filling', 200, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, pid, adminId],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 75, NOW(), 1, FALSE)`,
    [tenantId, pid, adminId],
  );

  // Open Tab 1 on patient profile billing -> Payments sub-tab and verify initial 75 paid / 125 remaining.
  const tab1 = billingView(page);
  await page.goto(`/patients/${pid}?tab=billing`);
  await tab1.paymentsTab.click();
  await expect(tab1.paidCard).toContainText(amountPattern(75), { timeout: 10000 });
  await expect(tab1.remainingCard).toContainText(amountPattern(125));
  await expect(tab1.paymentRows).toHaveCount(1);
  await expect(tab1.receiptRow(1)).toHaveCount(1);
  await expect(tab1.receiptRow(1).locator('td').nth(2)).toContainText(amountPattern(75));

  let page2: Page | null = null;
  let releaseResponse = () => {};
  const holdGate = new Promise<void>((resolve) => {
    releaseResponse = resolve;
  });

  try {
    // Intercept ONLY POST /api/v1/payments: execute the real server request, then HOLD the real response.
    let postCount = 0;
    let responseHeld = false;
    let serverStatus = 0;
    let createdReceiptNumber: number | null = null;
    let seenHeaders: Record<string, string> = {};

    await page.route('**/api/v1/payments', async (route) => {
      if (route.request().method() !== 'POST') {
        await route.continue();
        return;
      }
      postCount += 1;
      seenHeaders = route.request().headers();
      const realResp = await route.fetch();
      serverStatus = realResp.status();
      const body = await realResp.json().catch(() => null);
      createdReceiptNumber = typeof body?.data?.receipt_number === 'number' ? body.data.receipt_number : null;
      responseHeld = true;
      await holdGate;
      try {
        await route.fulfill({ response: realResp });
      } catch {
        // Ignore teardown race if an assertion fails while the response is held.
      }
    });

    await page.getByRole('button', { name: /إضافة دفعة|Add Payment/i }).click();
    const dialog = page.getByRole('dialog').last();
    await expect(dialog).toBeVisible({ timeout: 10000 });
    const amountInput = dialog.locator('input[type="number"]').first();
    const submitBtn = dialog.getByRole('button', { name: /^إضافة$|^Add$/i });
    const pendingPaymentLabel = /^(جارٍ تسجيل الدفعة|Recording payment\.\.\.)$/;
    const pendingSubmitBtn = dialog.getByRole('button', { name: pendingPaymentLabel });
    await amountInput.fill('55');

    // Offline prevention: fail closed without dispatching a POST or inserting a receipt row.
    await context.setOffline(true);
    await expect.poll(() => page.evaluate(() => navigator.onLine)).toBe(false);
    await expect(page.getByTestId('network-status-banner')).toBeVisible({ timeout: 5000 });
    await page.evaluate(() => {
      window.addEventListener(
        'dentix:offline-write-blocked',
        () => {
          document.body.dataset.bug05OfflineBlocked = 'yes';
        },
        { once: true },
      );
    });
    await submitBtn.click();
    await expect(page.locator('body')).toHaveAttribute('data-bug05-offline-blocked', 'yes');
    expect(postCount).toBe(0);
    await expect(dialog).toBeVisible();
    await expect(amountInput).toHaveValue('55');
    await expect(tab1.paymentRows).toHaveCount(1);
    await expect(tab1.paidCard).toContainText(amountPattern(75));
    await expect(tab1.remainingCard).toContainText(amountPattern(125));
    expect(await page.evaluate(() => window.localStorage.getItem('dentix:v2:unresolved-ops'))).toBeNull();

    // Restore online: verify reconnect probe & payment revalidation finish in any order with zero auto-replay.
    let sawHealthOk = false;
    let sawPaymentsRevalidate = false;
    const onReconnectResponse = (res: Response) => {
      if (res.request().method() !== 'GET' || res.status() !== 200) return;
      const url = res.url();
      if (url.includes('/api/v1/health')) sawHealthOk = true;
      if (url.includes(`/api/v1/patients/${pid}/payments`)) sawPaymentsRevalidate = true;
    };
    page.on('response', onReconnectResponse);
    try {
      await context.setOffline(false);
      await expect.poll(() => page.evaluate(() => navigator.onLine), { timeout: 10000 }).toBe(true);
      await expect(page.getByTestId('network-status-banner')).toHaveCount(0, { timeout: 15000 });
      await expect
        .poll(() => ({ sawHealthOk, sawPaymentsRevalidate }), { timeout: 15000 })
        .toEqual({ sawHealthOk: true, sawPaymentsRevalidate: true });
    } finally {
      page.off('response', onReconnectResponse);
    }
    expect(postCount).toBe(0);
    await expect(amountInput).toHaveValue('55');
    await expect(submitBtn).toBeEnabled();

    // Open sibling Tab 2 in the same context (already online) on the same patient billing view.
    page2 = await context.newPage();
    const tab2 = billingView(page2);
    await page2.goto(`/patients/${pid}?tab=billing`);
    await tab2.paymentsTab.click();
    await expect(tab2.paidCard).toContainText(amountPattern(75), { timeout: 10000 });
    await expect(tab2.remainingCard).toContainText(amountPattern(125));
    await expect(tab2.paymentRows).toHaveCount(1);
    await page.bringToFront();
    await expect(submitBtn).toBeEnabled();

    // Single real 55 submission; server response is held in flight.
    await submitBtn.click();
    await expect.poll(() => responseHeld, { timeout: 15000 }).toBe(true);
    expect(postCount).toBe(1);
    expect(serverStatus).toBe(200);
    expect(createdReceiptNumber).not.toBeNull();
    expect(createdReceiptNumber).not.toBe(1);
    expect(seenHeaders['x-client-contract-version']).toBe('2');
    expect(seenHeaders['x-tenant-restore-epoch']).toBe('0');
    expect((seenHeaders['idempotency-key'] || '').length).toBeGreaterThan(5);

    // While server response is HELD (pending): pending label + disabled button, NO extra receipt row, and unchanged totals (75 paid / 125 remaining).
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole('status')).toHaveText(pendingPaymentLabel);
    await expect(pendingSubmitBtn).toBeVisible();
    await expect(pendingSubmitBtn).toBeDisabled();
    await expect(submitBtn).toHaveCount(0);
    await expect(tab1.paymentRows).toHaveCount(1);
    await expect(page.getByText(/#temp-/)).toHaveCount(0);
    await expect(tab1.paidCard).toContainText(amountPattern(75));
    await expect(tab1.paidCard).not.toContainText(amountPattern(130));
    await expect(tab1.remainingCard).toContainText(amountPattern(125));
    await expect(tab2.paymentRows).toHaveCount(1);
    await expect(tab2.paidCard).toContainText(amountPattern(75));
    await expect(tab2.remainingCard).toContainText(amountPattern(125));

    // Release the actual server response: UI commits 130 paid / 70 remaining + one new real receipt, and Tab 2 syncs.
    releaseResponse();
    await expect(dialog).toHaveCount(0, { timeout: 10000 });
    await expect(tab1.paidCard).toContainText(amountPattern(130), { timeout: 10000 });
    await expect(tab1.remainingCard).toContainText(amountPattern(70));
    await expect(tab1.paymentRows).toHaveCount(2);
    await expect(page.getByText(/#temp-/)).toHaveCount(0);
    await expect(tab1.receiptRow(createdReceiptNumber!).locator('td').nth(2)).toContainText(amountPattern(55));

    await expect(tab2.paidCard).toContainText(amountPattern(130), { timeout: 10000 });
    await expect(tab2.remainingCard).toContainText(amountPattern(70));
    await expect(tab2.paymentRows).toHaveCount(2);
    await expect(tab2.receiptRow(createdReceiptNumber!).locator('td').nth(2)).toContainText(amountPattern(55));

    // Reload Tab 1 and verify authoritative 130 total + one new receipt persist.
    await page.reload();
    await tab1.paymentsTab.click();
    await expect(tab1.paidCard).toContainText(amountPattern(130), { timeout: 10000 });
    await expect(tab1.remainingCard).toContainText(amountPattern(70));
    await expect(tab1.paymentRows).toHaveCount(2);
    await expect(page.getByText(/#temp-/)).toHaveCount(0);
    await expect(tab1.receiptRow(1).locator('td').nth(2)).toContainText(amountPattern(75));
    await expect(tab1.receiptRow(createdReceiptNumber!).locator('td').nth(2)).toContainText(amountPattern(55));

    // Restricted NOBYPASSRLS PG15 check: strictly 2 payments totaling 130 and 1 completed financial intent.
    const dbPayments = JSON.parse(
      execSql(
        'SELECT receipt_number, amount, is_voided FROM payments WHERE tenant_id = %s AND patient_id = %s ORDER BY id ASC',
        [tenantId, pid],
        { url: APP_DB_URL, tenantId },
      ),
    ) as Array<[number, string, boolean]>;
    expect(dbPayments.map(([receipt, amt, voided]) => [receipt, Number(amt), voided])).toEqual([
      [1, 75, false],
      [createdReceiptNumber, 55, false],
    ]);

    const dbIntents = JSON.parse(
      execSql(
        "SELECT status FROM financial_intents WHERE tenant_id = %s AND operation = 'payment.create' AND target_id = %s",
        [tenantId, String(pid)],
        { url: APP_DB_URL, tenantId },
      ),
    ) as Array<[string]>;
    expect(dbIntents).toEqual([['completed']]);
  } finally {
    releaseResponse();
    await context.setOffline(false).catch(() => {});
    if (page2) await page2.close().catch(() => {});
  }
});


/**
 * BUG-07 Real-App E2E Verification: Installment Collection + Cross-Tab Sync.
 *
 * Hand-worked arithmetic:
 *   Treatment net cost = 1000 EGP
 *   Seeded ordinary payments = 50 (receipt #1) + 50 (receipt #2) = 100 EGP -> Remaining = 900 EGP
 *   Installment plan = 900 EGP across 3 installments (300 EGP each, down payment 0)
 *   UI installment collection = 75 EGP on installment #1:
 *     Patient summary: Paid = 50 + 50 + 75 = 175 EGP, Remaining = 1000 - 175 = 825 EGP
 *     Payments list: 3 rows (#1 = 50, #2 = 50, new receipt = 75)
 *     Installment plan total paid = 75.00 EGP ONLY (remaining 825.00; prior ordinary payments untouched)
 */
test('BUG-07: installment collection of 75 updates summary to 175/825, payments list, and installment total 75 on both tabs without reload', async ({
  page,
  context,
  request,
}) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'bug07_inst');

  execSql(
    `INSERT INTO feature_flags (key, description, is_global_enabled, rollout_percentage)
     VALUES ('installments', 'Installments', FALSE, 0)
     ON CONFLICT (key) DO NOTHING`,
  );
  execSql(
    "DELETE FROM tenant_features WHERE tenant_id = %s AND feature_key = 'installments'",
    [tenantId],
  );
  execSql(
    "INSERT INTO tenant_features (tenant_id, feature_key, is_enabled) VALUES (%s, 'installments', TRUE)",
    [tenantId],
  );

  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Bug07 Installment Patient', '01077770007', 707, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Root Canal', 1000, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, pid, adminId],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, notes, is_voided)
     VALUES (%s, %s, %s, 50, NOW() - INTERVAL '2 hours', 1, 'Ordinary payment 1', FALSE),
            (%s, %s, %s, 50, NOW() - INTERVAL '1 hour', 2, 'Ordinary payment 2', FALSE)`,
    [tenantId, pid, adminId, tenantId, pid, adminId],
  );

  const tab1 = billingView(page);
  await page.goto(`/patients/${pid}?tab=billing`);
  await tab1.paymentsTab.click();
  await expect(tab1.paidCard).toContainText(amountPattern(100), { timeout: 10000 });
  await expect(tab1.remainingCard).toContainText(amountPattern(900));
  await expect(tab1.paymentRows).toHaveCount(2);
  await expect(tab1.receiptRow(1).locator('td').nth(2)).toContainText(amountPattern(50));
  await expect(tab1.receiptRow(2).locator('td').nth(2)).toContainText(amountPattern(50));
  await expect(page.getByTestId('patient-installments-section')).toBeVisible({ timeout: 15000 });

  let page2: Page | null = null;
  try {
    page2 = await context.newPage();
    const tab2 = billingView(page2);
    await page2.goto(`/patients/${pid}?tab=billing`);
    await tab2.paymentsTab.click();
    await expect(tab2.paidCard).toContainText(amountPattern(100), { timeout: 10000 });
    await expect(tab2.remainingCard).toContainText(amountPattern(900));
    await expect(tab2.paymentRows).toHaveCount(2);
    await expect(page2.getByTestId('patient-installments-section')).toBeVisible({ timeout: 15000 });
    await page.bringToFront();

    // Create installment plan (900 / 3 items of 300) via real UI on Tab 1.
    await page.getByTestId('btn-split-installments').click();
    const planDialog = page.getByRole('dialog').last();
    await expect(planDialog).toBeVisible({ timeout: 10000 });
    const planInputs = planDialog.locator('input');
    await planInputs.nth(0).fill('Bug07 Plan');
    await planInputs.nth(1).fill('900');
    await planInputs.nth(2).fill('0');
    await planInputs.nth(3).fill('3');
    const firstDue = new Date(Date.now() + 30 * 86400_000).toISOString().slice(0, 10);
    await planInputs.nth(4).fill(firstDue);
    const planRespPromise = page.waitForResponse(
      (res) =>
        res.url().includes('/api/v1/installments/plans') &&
        res.request().method() === 'POST' &&
        !res.url().includes('/collect'),
    );
    await planDialog.locator('form button[type="submit"]').click();
    const planResp = await planRespPromise;
    expect(planResp.status()).toBe(200);
    const planBody = (await planResp.json()).data as { id: number; items: Array<{ id: number }> };
    expect(planBody.items).toHaveLength(3);
    const planId = planBody.id;
    const item1Id = planBody.items[0].id;
    await expect(planDialog).toHaveCount(0, { timeout: 10000 });

    // Both tabs show the new plan with 0.00 paid (existing ordinary payments not auto-allocated).
    await expect(page.getByTestId(`installment-plan-${planId}`)).toContainText(/(المدفوع|Paid):\s*0\.00/, {
      timeout: 10000,
    });
    await expect(page2.getByTestId(`installment-plan-${planId}`)).toContainText(/(المدفوع|Paid):\s*0\.00/, {
      timeout: 10000,
    });

    // Collect 75 against installment #1 via actual UI on Tab 1.
    await page.getByTestId(`btn-collect-item-${item1Id}`).click();
    const collectDialog = page.getByRole('dialog').last();
    await expect(collectDialog).toBeVisible({ timeout: 10000 });
    await collectDialog.locator('input[type="number"]').first().fill('75');
    const collectRespPromise = page.waitForResponse(
      (res) =>
        res.url().includes(`/api/v1/installments/plans/${planId}/collect`) &&
        res.request().method() === 'POST',
    );
    await collectDialog.locator('form button[type="submit"]').click();
    const collectResp = await collectRespPromise;
    expect(collectResp.status()).toBe(200);
    const collectBody = (await collectResp.json()).data as {
      payment_id: number;
      plan: { paid_amount: string; remaining_amount: string };
    };
    expect(Number(collectBody.plan.paid_amount)).toBe(75);
    expect(Number(collectBody.plan.remaining_amount)).toBe(825);
    await expect(collectDialog).toHaveCount(0, { timeout: 10000 });

    const [[collectedReceiptNumber]] = JSON.parse(
      execSql(
        'SELECT receipt_number FROM payments WHERE tenant_id = %s AND patient_id = %s AND id = %s',
        [tenantId, pid, collectBody.payment_id],
        { url: APP_DB_URL, tenantId },
      ),
    ) as [[number]];
    expect(collectedReceiptNumber).toBeGreaterThan(2);

    // Verify summary (175 paid / 825 remaining), 3-row payments list, and installment total 75 ONLY
    // on BOTH Tab 1 and Tab 2 automatically without reload or bringing Tab 2 to front.
    const assertSyncedTab = async (targetPage: Page, view: ReturnType<typeof billingView>) => {
      await expect(view.paidCard).toContainText(amountPattern(175), { timeout: 10000 });
      await expect(view.remainingCard).toContainText(amountPattern(825), { timeout: 10000 });
      await expect(view.paymentRows).toHaveCount(3, { timeout: 10000 });
      await expect(view.receiptRow(1).locator('td').nth(2)).toContainText(amountPattern(50));
      await expect(view.receiptRow(2).locator('td').nth(2)).toContainText(amountPattern(50));
      await expect(view.receiptRow(collectedReceiptNumber).locator('td').nth(2)).toContainText(amountPattern(75));

      const planCard = targetPage.getByTestId(`installment-plan-${planId}`);
      await expect(planCard).toContainText(/(المدفوع|Paid):\s*75\.00/, { timeout: 10000 });
      await expect(planCard).toContainText(/(المتبقي|Remaining):\s*825\.00/);
      await expect(planCard).not.toContainText(amountPattern(175));
      await expect(targetPage.getByTestId(`installment-item-${item1Id}`).locator('td').nth(3)).toContainText(
        amountPattern(75),
      );
    };

    await assertSyncedTab(page, tab1);
    await assertSyncedTab(page2, tab2);

    // Restricted NOBYPASSRLS PG15 check with explicit tenant predicates.
    const dbPayments = JSON.parse(
      execSql(
        'SELECT receipt_number, amount, is_voided FROM payments WHERE tenant_id = %s AND patient_id = %s ORDER BY id ASC',
        [tenantId, pid],
        { url: APP_DB_URL, tenantId },
      ),
    ) as Array<[number, string, boolean]>;
    expect(dbPayments.map(([receipt, amt, voided]) => [receipt, Number(amt), voided])).toEqual([
      [1, 50, false],
      [2, 50, false],
      [collectedReceiptNumber, 75, false],
    ]);

    const dbAllocations = JSON.parse(
      execSql(
        `SELECT a.payment_id, a.amount, a.is_voided
         FROM installment_payment_allocations a
         JOIN installment_items i ON i.id = a.installment_item_id AND i.tenant_id = a.tenant_id
         WHERE a.tenant_id = %s AND i.plan_id = %s
         ORDER BY a.id ASC`,
        [tenantId, planId],
        { url: APP_DB_URL, tenantId },
      ),
    ) as Array<[number, string, boolean]>;
    expect(dbAllocations.map(([payId, amt, voided]) => [payId, Number(amt), voided])).toEqual([
      [collectBody.payment_id, 75, false],
    ]);

    const dbIntents = JSON.parse(
      execSql(
        `SELECT operation, status
         FROM financial_intents
         WHERE tenant_id = %s AND operation IN ('installment.plan.create', 'installment.collect')
         ORDER BY operation ASC`,
        [tenantId],
        { url: APP_DB_URL, tenantId },
      ),
    ) as Array<[string, string]>;
    expect(dbIntents).toEqual([
      ['installment.collect', 'completed'],
      ['installment.plan.create', 'completed'],
    ]);
  } finally {
    if (page2) await page2.close().catch(() => {});
  }
});

async function loginApiToken(
  apiContext: APIRequestContext,
  username: string,
  password: string,
): Promise<string> {
  const res = await apiContext.post(`${API_URL}/auth/token`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({ username, password }).toString(),
  });
  expect(res.status()).toBe(200);
  const body = (await res.json()) as { access_token?: string };
  expect(typeof body.access_token).toBe('string');
  expect((body.access_token || '').length).toBeGreaterThan(0);
  return body.access_token!;
}

/**
 * BUG-05 Real-App E2E Regression: Lost-Response Uncertainty & Same-Key Retry Across All 3 Payment Entry Points.
 *
 * Hand-worked arithmetic:
 *   Treatment net cost = 200 EGP (0 initial paid -> 200 EGP remaining)
 *   Submitted payment  =  55 EGP (server accepts, browser response dropped via route.fetch -> abort)
 *   Manual retry       =  55 EGP with identical payload + Idempotency-Key -> same receipt id, 1 persisted receipt (55 EGP)
 */
const UNCERTAIN_PAYMENT_ENTRY_POINTS = [
  { id: 'patient-details', label: 'patient details' },
  { id: 'patient-accounts', label: 'patient accounts' },
  { id: 'cash-transactions', label: 'cash transactions' },
] as const;

for (const entryPoint of UNCERTAIN_PAYMENT_ENTRY_POINTS) {
  test(`BUG-05 (${entryPoint.label}): dropped response after commit shows explicit uncertainty and manual retry returns same receipt without duplication`, async ({
    page,
    request,
    playwright,
  }) => {
    const { username, password } = await registerAndLogin(page, request, `bug05_unc_${entryPoint.id.replace(/-/g, '_')}`);
    const patientName = `Uncertain Retry ${entryPoint.id}`;

    // Seed synthetic patient + 200 EGP treatment via real API (no raw SQL needed).
    const seedToken = await loginApiToken(request, username, password);
    const seedHeaders = { Authorization: `Bearer ${seedToken}` };
    const patientRes = await request.post(`${API_URL}/patients`, {
      headers: seedHeaders,
      data: { name: patientName, phone: '01055550055' },
    });
    expect(patientRes.status()).toBe(200);
    const pid = ((await patientRes.json()) as { data?: { id?: number } }).data?.id;
    expect(typeof pid).toBe('number');

    const treatmentRes = await request.post(`${API_URL}/treatments`, {
      headers: seedHeaders,
      data: {
        patient_id: pid,
        procedure: 'Composite Filling',
        cost: 200,
        discount: 0,
        tooth_number: 11,
        status: 'Done',
      },
    });
    expect(treatmentRes.status()).toBe(200);

    type PaymentAttempt = {
      status: number;
      idempotencyKey: string;
      contractVersion: string;
      restoreEpoch: string;
      payload: Record<string, unknown>;
      paymentId: number | null;
      receiptNumber: number | null;
    };
    const attempts: PaymentAttempt[] = [];

    await page.route('**/api/v1/payments', async (route) => {
      if (route.request().method() !== 'POST') {
        await route.continue();
        return;
      }
      const headers = route.request().headers();
      const payload = JSON.parse(route.request().postData() || '{}') as Record<string, unknown>;
      const realResp = await route.fetch();
      const body = (await realResp.json().catch(() => null)) as {
        data?: { id?: number; receipt_number?: number };
      } | null;
      attempts.push({
        status: realResp.status(),
        idempotencyKey: headers['idempotency-key'] || '',
        contractVersion: headers['x-client-contract-version'] || '',
        restoreEpoch: headers['x-tenant-restore-epoch'] || '',
        payload,
        paymentId: typeof body?.data?.id === 'number' ? body.data.id : null,
        receiptNumber: typeof body?.data?.receipt_number === 'number' ? body.data.receipt_number : null,
      });
      if (attempts.length === 1) {
        await route.abort('failed');
        return;
      }
      await route.fulfill({ response: realResp });
    });

    try {
      let dialog = page.getByRole('dialog').last();
      let amountInput = dialog.locator('#finance-payment-amount');
      let submitBtn = dialog.locator('form button[type="submit"]');

      if (entryPoint.id === 'patient-details') {
        const view = billingView(page);
        await page.goto(`/patients/${pid}?tab=billing`);
        await expect(view.remainingCard).toContainText(amountPattern(200), { timeout: 10000 });
        await page.getByRole('button', { name: /إضافة دفعة|Add Payment/i }).click();
        dialog = page.getByRole('dialog').last();
        await expect(dialog).toBeVisible({ timeout: 10000 });
        amountInput = dialog.locator('input[type="number"]').first();
        submitBtn = dialog.getByRole('button', { name: /^إضافة$|^Add$/i });
      } else if (entryPoint.id === 'patient-accounts') {
        await page.goto('/finance/patient-accounts');
        await expect(page.getByText(patientName).first()).toBeVisible({ timeout: 10000 });
        await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
        dialog = page.getByRole('dialog').last();
        await expect(dialog).toBeVisible({ timeout: 10000 });
      } else {
        await page.goto(`/finance/cash-movements/payments?patient_id=${pid}`);
        await page.getByRole('button', { name: /تسجيل دفعة|Record/i }).first().click();
        dialog = page.getByRole('dialog').last();
        await expect(dialog).toBeVisible({ timeout: 10000 });
        await expect(dialog.getByRole('combobox')).toHaveValue(patientName, { timeout: 10000 });
      }

      await amountInput.fill('55');
      await expect(submitBtn).toBeEnabled({ timeout: 10000 });

      // Attempt 1: real server commits 55, browser response is aborted -> explicit uncertainty shown.
      await submitBtn.click();
      await expect.poll(() => attempts.length, { timeout: 15000 }).toBe(1);
      expect(attempts[0].status).toBe(200);
      expect(attempts[0].contractVersion).toBe('2');
      expect(attempts[0].restoreEpoch).toBe('0');
      expect(attempts[0].idempotencyKey.length).toBeGreaterThanOrEqual(8);
      expect(attempts[0].paymentId).not.toBeNull();
      expect(attempts[0].receiptNumber).not.toBeNull();
      expect(Number(attempts[0].payload.amount)).toBe(55);

      const uncertainNotice = dialog.getByTestId('payment-uncertain-notice');
      await expect(uncertainNotice).toBeVisible({ timeout: 10000 });
      await expect(uncertainNotice).toHaveAttribute('role', 'alert');
      await expect(uncertainNotice).toContainText(/نتيجة التحصيل غير مؤكدة|Payment outcome is uncertain/i);
      await expect(amountInput).toHaveValue('55');
      await expect(amountInput).toBeDisabled();
      await expect(submitBtn).toBeEnabled({ timeout: 10000 });

      // Attempt 2: manual retry sends exact same payload and Idempotency-Key -> replays same receipt id.
      await submitBtn.click();
      await expect.poll(() => attempts.length, { timeout: 15000 }).toBe(2);
      await expect(dialog).toHaveCount(0, { timeout: 10000 });
      expect(attempts[1].status).toBe(200);
      expect(attempts[1].contractVersion).toBe('2');
      expect(attempts[1].restoreEpoch).toBe('0');
      expect(attempts[1].idempotencyKey === attempts[0].idempotencyKey, 'retry must reuse exact Idempotency-Key').toBe(
        true,
      );
      expect(attempts[1].payload).toEqual(attempts[0].payload);
      expect(attempts[1].paymentId).toBe(attempts[0].paymentId);
      expect(attempts[1].receiptNumber).toBe(attempts[0].receiptNumber);
      await expect
        .poll(() => page.evaluate(() => window.localStorage.getItem('dentix:v2:unresolved-ops')))
        .toBeNull();

      // Verify single persisted receipt via real API after a brand-new login (fresh API context).
      const verifyApi = await playwright.request.newContext();
      try {
        const verifyToken = await loginApiToken(verifyApi, username, password);
        const paymentsRes = await verifyApi.get(`${API_URL}/patients/${pid}/payments`, {
          headers: { Authorization: `Bearer ${verifyToken}` },
        });
        expect(paymentsRes.status()).toBe(200);
        const paymentsBody = (await paymentsRes.json()) as {
          data?: Array<{
            id: number;
            receipt_number?: number | null;
            amount: string | number;
            is_voided?: boolean;
          }>;
        };
        const persisted = paymentsBody.data ?? [];
        expect(persisted).toHaveLength(1);
        expect(persisted[0].id).toBe(attempts[0].paymentId);
        expect(persisted[0].receipt_number).toBe(attempts[0].receiptNumber);
        expect(Number(persisted[0].amount)).toBe(55);
        expect(persisted[0].is_voided).toBe(false);
      } finally {
        await verifyApi.dispose();
      }
    } finally {
      await page.unroute('**/api/v1/payments').catch(() => {});
    }
  });
}
