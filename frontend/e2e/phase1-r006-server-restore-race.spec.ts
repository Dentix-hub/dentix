/**
 * Phase 1 §M.4 (R-006) Server Restore Race Real-App Browser Regressions.
 *
 * Exercises built React frontend/dist + live FastAPI + disposable PG15 + real
 * cookie/CSRF auth with ZERO fake responses and ZERO production fault hooks.
 *
 * Uses a test-only spawned psycopg2 transaction holding a real PostgreSQL 15
 * pg_advisory_xact_lock(1146377304, tenant_id) to reproduce genuine restore
 * races from the real browser UI:
 * 1. Removed/regenerated patient ID during restore -> 409 restore_epoch_mismatch
 *    (never 404), zero auto-retry, 0 payments/intents, fenced entry preserved
 *    across reload, fresh epoch=1 payment on restored patient succeeds.
 * 2. Surviving patient ID during restore -> 409 restore_epoch_mismatch
 *    (never 200), zero auto-retry, 0 payments/intents, fenced entry preserved,
 *    fresh epoch=1 confirmed payment succeeds.
 */

import { test, expect, type Page, type APIRequestContext } from '@playwright/test';
import { execFileSync, spawn, type ChildProcess } from 'node:child_process';
import readline from 'node:readline';

const API_URL = process.env.REAL_APP_API_URL || 'http://127.0.0.1:8000/api/v1';
const OWNER_DB_URL = process.env.REAL_APP_OWNER_DB_URL || '';
const APP_DB_URL = process.env.REAL_APP_APP_DB_URL || OWNER_DB_URL;
const PY_BIN = process.env.REAL_APP_PYTHON_BIN || 'python3';
const GATE_NAMESPACE = 1146377304;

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
  const password = 'Dentix-R006Srv!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `R006Srv Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000096',
    }).toString(),
  });
  expect(reg.ok(), await reg.text()).toBeTruthy();

  const tenantRows = JSON.parse(execSql('SELECT tenant_id, id FROM users WHERE username = %s', [username]));
  const [tenantId, adminId] = tenantRows[0] as [number, number];
  execSql(
    "UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0 WHERE id = %s",
    [tenantId],
  );

  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });

  return { tenantId, adminId };
}

interface LockHolder {
  pid: number;
  commitAndClose: (sqlSteps: Array<{ sql: string; params: unknown[] }>) => Promise<Record<string, unknown>>;
  close: () => Promise<void>;
}

function startRestoreLockHolder(tenantId: number): Promise<LockHolder> {
  const script = `
import json, sys, psycopg2
url, ns, tid = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
conn = psycopg2.connect(url)
conn.autocommit = False
try:
    cur = conn.cursor()
    cur.execute("SELECT pg_backend_pid()")
    pid = int(cur.fetchone()[0])
    cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (ns, tid))
    print(json.dumps({"event": "locked", "pid": pid}), flush=True)
    line = sys.stdin.readline()
    if not line:
        conn.rollback()
        sys.exit(0)
    cmd = json.loads(line)
    if cmd.get("action") == "commit":
        last_rows = []
        for step in cmd.get("steps", []):
            cur.execute(step["sql"], step.get("params", []))
            if cur.description:
                last_rows = cur.fetchall()
        conn.commit()
        print(json.dumps({"event": "committed", "last_rows": last_rows}, default=str), flush=True)
    else:
        conn.rollback()
        print(json.dumps({"event": "rolled_back"}), flush=True)
finally:
    conn.close()
`;
  const child: ChildProcess = spawn(PY_BIN, ['-c', script, OWNER_DB_URL, String(GATE_NAMESPACE), String(tenantId)], {
    stdio: ['pipe', 'pipe', 'pipe'],
  });
  const rl = readline.createInterface({ input: child.stdout! });
  let closed = false;
  const stderrChunks: string[] = [];
  child.stderr?.on('data', (chunk) => stderrChunks.push(String(chunk)));

  const nextJson = () =>
    new Promise<Record<string, unknown>>((resolve, reject) => {
      const onLine = (line: string) => {
        rl.off('close', onClose);
        try {
          resolve(JSON.parse(line));
        } catch (err) {
          reject(err);
        }
      };
      const onClose = () => {
        reject(new Error(`Lock holder exited unexpectedly: ${stderrChunks.join('')}`));
      };
      rl.once('line', onLine);
      rl.once('close', onClose);
    });

  return nextJson().then((msg) => {
    if (msg.event !== 'locked') {
      throw new Error(`Expected locked event, got ${JSON.stringify(msg)}`);
    }
    const close = async () => {
      if (closed) return;
      closed = true;
      try {
        if (child.exitCode === null) {
          child.stdin?.write(JSON.stringify({ action: 'rollback' }) + '\n');
          child.stdin?.end();
        }
      } catch {
        // Ignore pipe errors during teardown.
      }
      await new Promise<void>((resolve) => {
        if (child.exitCode !== null) {
          resolve();
          return;
        }
        const timer = setTimeout(() => {
          child.kill('SIGKILL');
          resolve();
        }, 3000);
        child.once('exit', () => {
          clearTimeout(timer);
          resolve();
        });
      });
      rl.close();
    };
    const commitAndClose = async (steps: Array<{ sql: string; params: unknown[] }>) => {
      if (closed) throw new Error('Lock holder already closed');
      child.stdin?.write(JSON.stringify({ action: 'commit', steps }) + '\n');
      child.stdin?.end();
      const res = await nextJson();
      closed = true;
      await new Promise<void>((resolve) => {
        if (child.exitCode !== null) {
          resolve();
          return;
        }
        child.once('exit', () => resolve());
      });
      rl.close();
      return res;
    };
    return { pid: Number(msg.pid), commitAndClose, close };
  });
}

async function waitForAdvisoryShareWaiter(tenantId: number, ownerPid: number, timeoutMs = 10000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const rows = JSON.parse(
      execSql(
        `
        SELECT waiter.pid, waiter.locktype, waiter.mode, wa.usename
        FROM pg_locks AS owner
        JOIN pg_locks AS waiter
          ON waiter.locktype = 'advisory'
         AND waiter.classid = owner.classid
         AND waiter.objid = owner.objid
         AND waiter.objsubid = 2
         AND waiter.mode = 'ShareLock'
         AND waiter.granted = FALSE
         AND waiter.pid <> owner.pid
         AND owner.pid = ANY(pg_blocking_pids(waiter.pid))
        JOIN pg_stat_activity AS wa
          ON wa.pid = waiter.pid
         AND wa.datname = current_database()
        WHERE owner.pid = %s
          AND owner.locktype = 'advisory'
          AND owner.classid = (%s::int)::oid
          AND owner.objid = (%s::int)::oid
          AND owner.objsubid = 2
          AND owner.mode = 'ExclusiveLock'
          AND owner.granted = TRUE
        `,
        [ownerPid, GATE_NAMESPACE, tenantId],
      ),
    ) as unknown[];
    if (rows.length > 0) return;
    await new Promise((r) => setTimeout(r, 50));
  }
  throw new Error(`Did not observe advisory ShareLock waiter blocked by pid=${ownerPid} on (${GATE_NAMESPACE}, ${tenantId})`);
}

test('R-006 server race (browser): removed/regenerated patient ID returns 409 restore_epoch_mismatch (never 404) with zero writes', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006srv_rem');
  const oldPid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Race Removed Patient', '01066660610', 610, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1000, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, oldPid, adminId],
  );

  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('Race Removed Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('300');

  const postReqs: Array<{ key: string; epoch: string }> = [];
  page.on('request', (req) => {
    if (req.url().includes('/api/v1/payments') && req.method() === 'POST') {
      postReqs.push({
        key: req.headers()['idempotency-key'] || '',
        epoch: req.headers()['x-tenant-restore-epoch'] || '',
      });
    }
  });

  const holder = await startRestoreLockHolder(tenantId);
  let newPid = 0;
  try {
    const respPromise = page.waitForResponse(
      (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
    );
    await page.locator('form button[type="submit"]').click();
    await waitForAdvisoryShareWaiter(tenantId, holder.pid);

    const commitRes = await holder.commitAndClose([
      { sql: 'DELETE FROM treatments WHERE tenant_id = %s AND patient_id = %s', params: [tenantId, oldPid] },
      { sql: 'DELETE FROM patients WHERE tenant_id = %s AND id = %s', params: [tenantId, oldPid] },
      { sql: 'UPDATE tenants SET restore_epoch = 1 WHERE id = %s', params: [tenantId] },
      {
        sql: `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
              VALUES (%s, 'Race Restored Patient', '01066660610', 610, FALSE, 1, NOW()) RETURNING id`,
        params: [tenantId],
      },
    ]);
    const lastRows = commitRes.last_rows as Array<[number]>;
    newPid = Number(lastRows[0][0]);
    expect(newPid).not.toBe(oldPid);
    execSql(
      `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
       VALUES (%s, %s, %s, 'Crown', 1000, 0, NOW(), 'Completed', FALSE)`,
      [tenantId, newPid, adminId],
    );

    const resp409 = await respPromise;
    expect(resp409.status()).toBe(409);
    const body409 = await resp409.json();
    expect(body409?.detail?.code).toBe('restore_epoch_mismatch');
  } finally {
    await holder.close();
  }

  expect(postReqs).toHaveLength(1);
  expect(postReqs[0].epoch).toBe('0');
  await expect(page.getByTestId('fenced-operation-notice')).toBeVisible({ timeout: 10000 });
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);

  // Reload: fenced entry persists in banner, restored patient loads, fresh epoch=1 succeeds.
  await page.reload();
  await expect(page.getByTestId('fenced-operations-banner')).toBeVisible({ timeout: 15000 });
  await expect(page.getByText('Race Restored Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('300');
  const okPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await page.locator('form button[type="submit"]').click();
  const okResp = await okPromise;
  expect(okResp.status()).toBeLessThan(300);

  expect(postReqs).toHaveLength(2);
  expect(postReqs[1].epoch).toBe('1');
  expect(postReqs[1].key).not.toBe(postReqs[0].key);
  const payRows = JSON.parse(
    execSql('SELECT patient_id, amount FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  ) as Array<[number, string]>;
  expect(payRows).toHaveLength(1);
  expect(payRows[0][0]).toBe(newPid);
  expect(Number(payRows[0][1])).toBe(300);
  const intents = JSON.parse(
    execSql('SELECT status, restore_epoch FROM financial_intents WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(intents).toEqual([['completed', 1]]);
});

test('R-006 server race (browser): surviving patient ID returns 409 restore_epoch_mismatch (never 200) with zero writes', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006srv_surv');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Race Surviving Patient', '01066660620', 620, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1000, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, pid, adminId],
  );

  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('Race Surviving Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('300');

  const postReqs: Array<{ key: string; epoch: string }> = [];
  page.on('request', (req) => {
    if (req.url().includes('/api/v1/payments') && req.method() === 'POST') {
      postReqs.push({
        key: req.headers()['idempotency-key'] || '',
        epoch: req.headers()['x-tenant-restore-epoch'] || '',
      });
    }
  });

  const holder = await startRestoreLockHolder(tenantId);
  try {
    const respPromise = page.waitForResponse(
      (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
    );
    await page.locator('form button[type="submit"]').click();
    await waitForAdvisoryShareWaiter(tenantId, holder.pid);

    await holder.commitAndClose([
      { sql: 'UPDATE tenants SET restore_epoch = 1 WHERE id = %s', params: [tenantId] },
    ]);

    const resp409 = await respPromise;
    expect(resp409.status()).toBe(409);
    const body409 = await resp409.json();
    expect(body409?.detail?.code).toBe('restore_epoch_mismatch');
  } finally {
    await holder.close();
  }

  expect(postReqs).toHaveLength(1);
  expect(postReqs[0].epoch).toBe('0');
  await expect(page.getByTestId('fenced-operation-notice')).toBeVisible({ timeout: 10000 });
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);

  // Reload, open modal for surviving patient, explicitly confirm new post-restore op, succeed.
  await page.reload();
  await expect(page.getByTestId('fenced-operations-banner')).toBeVisible({ timeout: 15000 });
  await expect(page.getByText('Race Surviving Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await expect(page.getByTestId('fenced-operation-notice')).toBeVisible({ timeout: 10000 });
  await page.locator('#finance-payment-amount').fill('300');
  await page.getByTestId('fenced-op-confirm-checkbox').check();
  const okPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await page.locator('form button[type="submit"]').click();
  const okResp = await okPromise;
  expect(okResp.status()).toBeLessThan(300);

  expect(postReqs).toHaveLength(2);
  expect(postReqs[1].epoch).toBe('1');
  expect(postReqs[1].key).not.toBe(postReqs[0].key);
  const payRows = JSON.parse(
    execSql('SELECT patient_id, amount FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  ) as Array<[number, string]>;
  expect(payRows).toHaveLength(1);
  expect(payRows[0][0]).toBe(pid);
  expect(Number(payRows[0][1])).toBe(300);
  const intents = JSON.parse(
    execSql('SELECT status, restore_epoch FROM financial_intents WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(intents).toEqual([['completed', 1]]);
});
