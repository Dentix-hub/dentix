/**
 * PR439 R-006 Real-App Browser E2E Regression Suite for Web AI `create_payment`.
 *
 * Exercises built React frontend/dist + live FastAPI (ENFORCE_V2_FINANCIAL_CONTRACT=1)
 * + disposable PostgreSQL 15 (restricted NOBYPASSRLS reads + owner seeding) + real
 * cookie/CSRF auth + real page.reload(). Zero mocked business responses and zero
 * external LLM calls: ready drafts are seeded encrypted with the runner's
 * ENCRYPTION_KEY and surfaced via the backend's zero-quota local "confirm" intent.
 *
 * Covers:
 * 1. Fresh post-restore `create_payment` confirmation at epoch=1 succeeds with
 *    matched v2 headers + body key, 1 DB payment, 1 execution, cleared recovery store.
 * 2. Lost-response same-epoch retry:
 *    - Part A: post-commit abort -> uncertain -> manual `action-draft-retry-confirm`
 *      reuses exact key + epoch=0 -> server replays -> exactly 1 payment, zero PII stored.
 *    - Part B: pre-commit abort -> reload -> read-only recovery (zero auto-POST) ->
 *      manual confirm reuses exact persisted key + epoch=0 -> exactly 1 payment.
 * 3. Stale after restore: epoch=0 confirm after tenant advances to 1 returns
 *    409 restore_epoch_mismatch, zero auto-retries, zero DB writes, fenced across
 *    reload without relabeling, fresh post-restore draft succeeds at epoch=1.
 * 4. Missing epoch under enforced v2 returns 426 (`missing_restore_epoch`) with
 *    zero DB writes; unknown epoch in UI fails closed with zero POST requests.
 * 5. Non-financial `create_patient` control succeeds without restore epoch header
 *    or recovery store entry.
 */

import { test, expect, type Page, type APIRequestContext } from '@playwright/test';
import { execFileSync } from 'node:child_process';

const API_URL = process.env.REAL_APP_API_URL || 'http://127.0.0.1:8000/api/v1';
const OWNER_DB_URL = process.env.REAL_APP_OWNER_DB_URL || '';
const APP_DB_URL = process.env.REAL_APP_APP_DB_URL || OWNER_DB_URL;
const PY_BIN = process.env.REAL_APP_PYTHON_BIN || 'python3';
const REPO_ROOT = process.env.REAL_APP_REPO_ROOT || process.cwd();
const ENCRYPTION_KEY = process.env.ENCRYPTION_KEY || '';
const STORAGE_KEY = 'dentix:v2:unresolved-ops';

function execSql(
  sql: string,
  params: unknown[] = [],
  {
    url = OWNER_DB_URL,
    tenantId,
    userId,
  }: { url?: string; tenantId?: number; userId?: number } = {},
): string {
  const script = `
import json, sys, psycopg2
url, sql, raw_params, tid, uid = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), sys.argv[4], sys.argv[5]
with psycopg2.connect(url) as conn:
    with conn.cursor() as cur:
        if tid:
            cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (tid,))
        if uid:
            cur.execute("SELECT set_config('rls.user_id', %s, true)", (uid,))
        cur.execute(sql, raw_params)
        if cur.description:
            print(json.dumps(cur.fetchall(), default=str))
        else:
            print("[]")
    conn.commit()
`;
  return execFileSync(
    PY_BIN,
    ['-c', script, url, sql, JSON.stringify(params), tenantId ? String(tenantId) : '', userId ? String(userId) : ''],
    { encoding: 'utf-8' },
  ).trim();
}

function seedAssistantDraft(opts: {
  tenantId: number;
  ownerUserId: number;
  patientId: number | null;
  toolName: string;
  parameters: Record<string, unknown>;
  conversationId?: string;
}): { conversationId: string; actionId: string; draftId: string; challenge: string } {
  const script = `
import json, os, sys, uuid
from datetime import datetime, timedelta, timezone
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

repo_root = sys.argv[1]
if repo_root not in sys.path:
    sys.path.insert(0, repo_root)

cfg = json.loads(sys.argv[2])
from backend import models
from backend.core.security import AssistantContentEncryption
from backend.services.assistant_actions_service import mint_action_challenge
from backend.services.assistant_storage import store_assistant_action_draft

cipher = AssistantContentEncryption(key=os.environ["ENCRYPTION_KEY"])
now_utc = datetime.now(timezone.utc)
now_naive = now_utc.replace(tzinfo=None)
conv_id = cfg.get("conversationId") or str(uuid.uuid4())
action_id = str(uuid.uuid4())
draft_id = str(uuid.uuid4())
kind = "patient" if cfg["patientId"] is not None else "general"

engine = create_engine(cfg["ownerUrl"], future=True)
try:
    with Session(engine) as db:
        existing_conv = db.get(models.AssistantConversation, conv_id)
        if existing_conv is None:
            db.add(models.AssistantConversation(
                id=conv_id,
                tenant_id=int(cfg["tenantId"]),
                owner_user_id=int(cfg["ownerUserId"]),
                kind=kind,
                patient_id=cfg["patientId"],
                version=1,
                created_at=now_naive,
                last_message_at=now_naive,
                expires_at=now_naive + timedelta(days=30),
            ))
            db.flush()
        d_row = store_assistant_action_draft(
            db,
            draft_id=draft_id,
            action_id=action_id,
            tenant_id=int(cfg["tenantId"]),
            owner_user_id=int(cfg["ownerUserId"]),
            conversation_id=conv_id,
            tool_name=cfg["toolName"],
            parameters=cfg["parameters"],
            patient_id=cfg["patientId"],
            state="ready",
            version=1,
            expires_at=now_naive + timedelta(hours=1),
            cipher=cipher,
        )
        db.flush()
        challenge = mint_action_challenge(d_row, now=now_utc, cipher=cipher)
        db.commit()
    print(json.dumps({
        "conversationId": conv_id,
        "actionId": action_id,
        "draftId": draft_id,
        "challenge": challenge,
    }))
finally:
    engine.dispose()
`;
  const payload = JSON.stringify({
    ownerUrl: OWNER_DB_URL,
    ...opts,
  });
  const out = execFileSync(PY_BIN, ['-c', script, REPO_ROOT, payload], {
    encoding: 'utf-8',
    env: {
      ...process.env,
      PYTHONPATH: REPO_ROOT,
      DATABASE_URL: OWNER_DB_URL,
      DB_SSL_MODE: 'disable',
      ENVIRONMENT: 'test',
      SECRET_KEY: 'dentix-real-app-e2e-secret-key-not-for-prod-at-least-32',
      ENCRYPTION_KEY,
    },
  }).trim();
  const lines = out.split(/\r?\n/).filter(Boolean);
  return JSON.parse(lines[lines.length - 1]);
}

function enableAssistantFlags(tenantId: number) {
  for (const flagKey of ['assistant_durable_rollout', 'assistant_writers_enabled']) {
    execSql(
      `INSERT INTO feature_flags (key, is_global_enabled, rollout_percentage, description)
       VALUES (%s, TRUE, 100, 'PR439 R006 E2E AI flag')
       ON CONFLICT (key) DO UPDATE SET is_global_enabled = TRUE, rollout_percentage = 100`,
      [flagKey],
    );
    execSql('DELETE FROM tenant_features WHERE tenant_id = %s AND feature_key = %s', [tenantId, flagKey]);
    execSql(
      'INSERT INTO tenant_features (tenant_id, feature_key, is_enabled) VALUES (%s, %s, TRUE)',
      [tenantId, flagKey],
    );
  }
}

async function registerAndLogin(
  page: Page,
  request: APIRequestContext,
  tag: string,
  restoreEpoch = 0,
) {
  const unique = `${tag}_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  const username = `e2e_${unique}`;
  const password = 'Dentix-R006AiE2E!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `R006AI Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000097',
    }).toString(),
  });
  expect(reg.ok(), await reg.text()).toBeTruthy();

  const tenantRows = JSON.parse(execSql('SELECT tenant_id, id FROM users WHERE username = %s', [username]));
  const [tenantId, adminId] = tenantRows[0] as [number, number];
  execSql(
    "UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = %s WHERE id = %s",
    [restoreEpoch, tenantId],
  );
  // Ensure the tenant's subscription plan enables AI with daily quota.
  execSql(
    `UPDATE subscription_plans
     SET is_ai_enabled = TRUE, ai_daily_limit = GREATEST(COALESCE(ai_daily_limit, 0), 50)
     WHERE id = (SELECT plan_id FROM tenants WHERE id = %s)`,
    [tenantId],
  );
  enableAssistantFlags(tenantId);

  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });

  return { tenantId, adminId };
}

async function openAssistantOnPatientChart(page: Page, patientId: number) {
  await page.goto(`/patients/${patientId}?tab=chart`);
  const launcher = page.getByTestId('patient-chart-assistant-launcher');
  await expect(launcher).toBeVisible({ timeout: 15000 });
  await launcher.click();
  const panel = page.getByTestId('assistant-panel');
  await expect(panel).toBeVisible({ timeout: 10000 });
  await expect(panel).toHaveAttribute('data-history-ready', 'true', { timeout: 15000 });
  return panel;
}

async function openFloatingAssistant(page: Page) {
  const launcher = page.getByTestId('assistant-floating-launcher');
  await expect(launcher).toBeVisible({ timeout: 15000 });
  await launcher.click();
  const panel = page.getByTestId('assistant-panel');
  await expect(panel).toBeVisible({ timeout: 10000 });
  await expect(panel).toHaveAttribute('data-history-ready', 'true', { timeout: 15000 });
  return panel;
}

async function surfaceSeededDraftViaLocalConfirm(panel: ReturnType<Page['getByTestId']>) {
  const input = panel.locator('input[type="text"]');
  await input.fill('confirm');
  await input.press('Enter');
  await expect(panel.getByTestId('action-draft-preview')).toBeVisible({ timeout: 15000 });
}

test('PR439 R-006 AI create_payment (browser): fresh post-restore epoch=1 succeeds with matched key/epoch headers', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006ai_fresh', 1);
  const patId = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'AI PostRestore Pat', '01077770001', 801, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1000, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, patId, adminId],
  );
  const seeded = seedAssistantDraft({
    tenantId,
    ownerUserId: adminId,
    patientId: patId,
    toolName: 'create_payment',
    parameters: {
      patient_id: patId,
      patient_name: 'AI PostRestore Pat',
      amount: '225.00',
      notes: 'Post-restore AI receipt',
    },
  });

  const panel = await openAssistantOnPatientChart(page, patId);
  await surfaceSeededDraftViaLocalConfirm(panel);

  const reqPromise = page.waitForRequest(
    (req) => req.url().includes(`/api/v1/ai/actions/${seeded.actionId}/confirm`) && req.method() === 'POST',
  );
  const respPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/ai/actions/${seeded.actionId}/confirm`) && res.request().method() === 'POST',
  );
  await panel.getByTestId('action-draft-confirm').click();
  const [req, resp] = await Promise.all([reqPromise, respPromise]);
  expect(resp.status()).toBe(200);
  expect(req.headers()['x-client-contract-version']).toBe('2');
  expect(req.headers()['x-tenant-restore-epoch']).toBe('1');
  const hdrKey = req.headers()['idempotency-key'];
  expect(hdrKey?.length).toBeGreaterThanOrEqual(8);
  expect(JSON.parse(req.postData() || '{}').idempotency_key).toBe(hdrKey);

  await expect(panel.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'succeeded', { timeout: 10000 });
  const pays = JSON.parse(
    execSql('SELECT patient_id, amount FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(pays).toEqual([[patId, '225.00']]);
  const execs = JSON.parse(
    execSql('SELECT state, target_entity_type FROM assistant_executions WHERE tenant_id = %s', [tenantId], {
      url: APP_DB_URL,
      tenantId,
      userId: adminId,
    }),
  );
  expect(execs).toEqual([['succeeded', 'payment']]);
  expect(await page.evaluate((k) => window.localStorage.getItem(k), STORAGE_KEY)).toBeNull();
});

test('PR439 R-006 AI create_payment (browser): lost-response same-epoch retry and reload recovery replay exactly once with zero PII stored', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006ai_retry', 0);
  const patId = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'AI LostResp Secret', '01077770002', 802, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1200, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, patId, adminId],
  );

  // Part A: post-commit lost response -> manual retry button replays exact key/epoch -> 1 payment.
  const draftA = seedAssistantDraft({
    tenantId,
    ownerUserId: adminId,
    patientId: patId,
    toolName: 'create_payment',
    parameters: {
      patient_id: patId,
      patient_name: 'AI LostResp Secret',
      amount: '175.00',
      notes: 'TOP_SECRET_RECEIPT_NOTE',
    },
  });
  const seenKeysA: string[] = [];
  let attemptA = 0;
  await page.route(`**/api/v1/ai/actions/${draftA.actionId}/confirm`, async (route) => {
    attemptA += 1;
    seenKeysA.push(route.request().headers()['idempotency-key'] || '');
    if (attemptA === 1) {
      const realResp = await route.fetch();
      expect(realResp.status()).toBe(200);
      await route.abort('failed');
      return;
    }
    await route.continue();
  });

  const panelA = await openAssistantOnPatientChart(page, patId);
  await surfaceSeededDraftViaLocalConfirm(panelA);
  await panelA.getByTestId('action-draft-confirm').click();
  await expect.poll(() => attemptA, { timeout: 10000 }).toBe(1);
  await expect(panelA.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'uncertain', { timeout: 10000 });
  await expect(panelA.getByTestId('action-draft-confirm')).toBeDisabled();

  const rawStoreA = await page.evaluate((k) => window.localStorage.getItem(k) || '', STORAGE_KEY);
  expect(rawStoreA).toContain(seenKeysA[0]);
  expect(rawStoreA).not.toContain('AI LostResp Secret');
  expect(rawStoreA).not.toContain('01077770002');
  expect(rawStoreA).not.toContain('175.00');
  expect(rawStoreA).not.toContain('TOP_SECRET_RECEIPT_NOTE');
  expect(rawStoreA).not.toContain(draftA.challenge);

  const retryRespPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/ai/actions/${draftA.actionId}/confirm`) && res.request().method() === 'POST',
  );
  await panelA.getByTestId('action-draft-retry-confirm').click();
  const retryResp = await retryRespPromise;
  expect(retryResp.status()).toBe(200);
  const retryJson = await retryResp.json();
  expect(retryJson?.data?.replayed).toBe(true);
  expect(seenKeysA).toEqual([seenKeysA[0], seenKeysA[0]]);
  await expect(panelA.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'succeeded', { timeout: 10000 });
  expect(await page.evaluate((k) => window.localStorage.getItem(k), STORAGE_KEY)).toBeNull();

  // Part B: pre-commit lost response -> reload -> read-only recovery (zero auto-POST) -> manual confirm reuses exact key.
  const draftB = seedAssistantDraft({
    tenantId,
    ownerUserId: adminId,
    patientId: patId,
    toolName: 'create_payment',
    conversationId: draftA.conversationId,
    parameters: {
      patient_id: patId,
      patient_name: 'AI LostResp Secret',
      amount: '125.00',
    },
  });
  const seenKeysB: string[] = [];
  let attemptB = 0;
  await page.route(`**/api/v1/ai/actions/${draftB.actionId}/confirm`, async (route) => {
    attemptB += 1;
    seenKeysB.push(route.request().headers()['idempotency-key'] || '');
    if (attemptB === 1) {
      await route.abort('failed');
      return;
    }
    await route.continue();
  });

  await surfaceSeededDraftViaLocalConfirm(panelA);
  await panelA.getByTestId('action-draft-confirm').click();
  await expect.poll(() => attemptB, { timeout: 10000 }).toBe(1);
  await expect(panelA.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'uncertain', { timeout: 10000 });

  await page.reload();
  const panelB = await openAssistantOnPatientChart(page, patId);
  await expect(panelB.getByTestId('action-draft-preview')).toBeVisible({ timeout: 15000 });
  // Zero auto-resubmit after reload!
  expect(attemptB).toBe(1);

  const okRespBPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/ai/actions/${draftB.actionId}/confirm`) && res.request().method() === 'POST',
  );
  await panelB.getByTestId('action-draft-confirm').click();
  expect((await okRespBPromise).status()).toBe(200);
  expect(seenKeysB).toEqual([seenKeysB[0], seenKeysB[0]]);
  await expect(panelB.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'succeeded', { timeout: 10000 });

  const pays = JSON.parse(
    execSql('SELECT amount FROM payments WHERE tenant_id = %s ORDER BY id', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(pays).toEqual([['175.00'], ['125.00']]);
  expect(await page.evaluate((k) => window.localStorage.getItem(k), STORAGE_KEY)).toBeNull();
});

test('PR439 R-006 AI create_payment (browser): stale after restore returns 409 zero writes and stays fenced across reload', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006ai_stale', 0);
  const patId = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'AI Stale Pat', '01077770003', 803, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1000, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, patId, adminId],
  );
  const staleDraft = seedAssistantDraft({
    tenantId,
    ownerUserId: adminId,
    patientId: patId,
    toolName: 'create_payment',
    parameters: {
      patient_id: patId,
      patient_name: 'AI Stale Pat',
      amount: '300.00',
    },
  });

  const panel = await openAssistantOnPatientChart(page, patId);
  await surfaceSeededDraftViaLocalConfirm(panel);

  // Advance tenant restore_epoch 0 -> 1 behind the browser's back.
  execSql('UPDATE tenants SET restore_epoch = 1 WHERE id = %s', [tenantId]);

  const postReqs: Array<{ key: string; epoch: string }> = [];
  page.on('request', (req) => {
    if (req.url().includes('/api/v1/ai/actions/') && req.url().endsWith('/confirm') && req.method() === 'POST') {
      postReqs.push({
        key: req.headers()['idempotency-key'] || '',
        epoch: req.headers()['x-tenant-restore-epoch'] || '',
      });
    }
  });

  const resp409Promise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/ai/actions/${staleDraft.actionId}/confirm`) && res.request().method() === 'POST',
  );
  await panel.getByTestId('action-draft-confirm').click();
  const resp409 = await resp409Promise;
  expect(resp409.status()).toBe(409);
  expect((await resp409.json())?.detail?.code).toBe('restore_epoch_mismatch');
  expect(postReqs).toHaveLength(1);
  expect(postReqs[0].epoch).toBe('0');
  await expect(panel.getByTestId('action-draft-confirm')).toHaveAttribute('aria-busy', 'false', { timeout: 10000 });
  await expect(panel.getByTestId('action-draft-confirm')).toBeDisabled();
  await expect(panel.getByTestId('ai-fenced-operation-notice')).toBeVisible({ timeout: 10000 });

  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);
  expect(
    JSON.parse(
      execSql('SELECT COUNT(*) FROM assistant_executions WHERE tenant_id = %s', [tenantId], {
        url: APP_DB_URL,
        tenantId,
        userId: adminId,
      }),
    )[0][0],
  ).toBe(0);

  // Reload: fenced banner persists, original epoch=0 preserved (never relabeled!), zero auto-POSTs.
  // Note: fencedByEpoch may remain unset after an in-session 409 on split-origin preview because
  // pre-existing backend/main.py CORSMiddleware omits "Cache-Control" required by restoreEpoch.js.
  await page.reload();
  await expect(page.getByTestId('fenced-operations-banner')).toBeVisible({ timeout: 15000 });
  const stored = await page.evaluate((k) => JSON.parse(window.localStorage.getItem(k) || '{}'), STORAGE_KEY);
  const entries = Object.values(stored) as Array<Record<string, unknown>>;
  expect(entries).toHaveLength(1);
  expect(entries[0].status).toBe('fenced');
  expect(entries[0].restoreEpoch).toBe(0);
  expect(entries[0].fencedReason).toBe('restore_epoch_mismatch');
  expect(entries[0].idempotencyKey).toBe(postReqs[0].key);
  expect(postReqs).toHaveLength(1);

  // Fresh post-restore draft at epoch=1 succeeds with distinct key while old fenced entry stays preserved.
  const freshDraft = seedAssistantDraft({
    tenantId,
    ownerUserId: adminId,
    patientId: patId,
    toolName: 'create_payment',
    conversationId: staleDraft.conversationId,
    parameters: {
      patient_id: patId,
      patient_name: 'AI Stale Pat',
      amount: '210.00',
    },
  });
  const panel2 = await openAssistantOnPatientChart(page, patId);
  await surfaceSeededDraftViaLocalConfirm(panel2);
  const respOkPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/ai/actions/${freshDraft.actionId}/confirm`) && res.request().method() === 'POST',
  );
  await panel2.getByTestId('action-draft-confirm').click();
  expect((await respOkPromise).status()).toBe(200);
  expect(postReqs).toHaveLength(2);
  expect(postReqs[1].epoch).toBe('1');
  expect(postReqs[1].key).not.toBe(postReqs[0].key);
  expect(
    JSON.parse(execSql('SELECT amount FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId })),
  ).toEqual([['210.00']]);
  await expect(page.getByTestId('fenced-operations-banner')).toBeVisible();

  // Part B: unresolved epoch=1 entry fenced with fencedByEpoch=2 across restore + reload via /users/me.
  const unresolvedDraft = seedAssistantDraft({
    tenantId,
    ownerUserId: adminId,
    patientId: patId,
    toolName: 'create_payment',
    conversationId: staleDraft.conversationId,
    parameters: {
      patient_id: patId,
      patient_name: 'AI Stale Pat',
      amount: '140.00',
    },
  });
  await page.route(`**/api/v1/ai/actions/${unresolvedDraft.actionId}/confirm`, async (route) => {
    await route.abort('failed');
  });
  await surfaceSeededDraftViaLocalConfirm(panel2);
  await panel2.getByTestId('action-draft-confirm').click();
  await expect(panel2.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'uncertain', { timeout: 10000 });
  const preAdvance = await page.evaluate((k) => JSON.parse(window.localStorage.getItem(k) || '{}'), STORAGE_KEY);
  const preUnresolved = (Object.values(preAdvance) as Array<Record<string, unknown>>).filter((e) => e.status === 'unresolved');
  expect(preUnresolved).toHaveLength(1);
  expect(preUnresolved[0].restoreEpoch).toBe(1);
  const preAdvanceKey = preUnresolved[0].idempotencyKey;

  execSql('UPDATE tenants SET restore_epoch = 2 WHERE id = %s', [tenantId]);
  await page.reload();
  await expect(page.getByTestId('fenced-operations-banner')).toBeVisible({ timeout: 15000 });
  const afterAdvance = await page.evaluate((k) => JSON.parse(window.localStorage.getItem(k) || '{}'), STORAGE_KEY);
  const fencedAfterAdvance = (Object.values(afterAdvance) as Array<Record<string, unknown>>).filter((e) => e.idempotencyKey === preAdvanceKey);
  expect(fencedAfterAdvance).toHaveLength(1);
  expect(fencedAfterAdvance[0].status).toBe('fenced');
  expect(fencedAfterAdvance[0].restoreEpoch).toBe(1);
  expect(fencedAfterAdvance[0].fencedByEpoch).toBe(2);
  // Zero auto-resubmits on reload or reopening assistant panel.
  const countBeforeOpen = postReqs.length;
  await openAssistantOnPatientChart(page, patId);
  expect(postReqs).toHaveLength(countBeforeOpen);
});

test('PR439 R-006 AI create_payment (browser): missing epoch rejected 426 and unknown epoch fails closed in UI', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006ai_missing', 0);
  const patId = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'AI MissingEpoch Pat', '01077770004', 804, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1000, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, patId, adminId],
  );
  const draft = seedAssistantDraft({
    tenantId,
    ownerUserId: adminId,
    patientId: patId,
    toolName: 'create_payment',
    parameters: {
      patient_id: patId,
      patient_name: 'AI MissingEpoch Pat',
      amount: '160.00',
    },
  });

  // 1) Direct v2 POST omitting X-Tenant-Restore-Epoch -> 426 missing_restore_epoch, 0 writes.
  const directStatus = await page.evaluate(
    async ({ apiUrl, actionId, challenge }) => {
      const m = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = m ? decodeURIComponent(m[1]) : '';
      const key = `e2e-noepoch-${Date.now()}`;
      const res = await fetch(`${apiUrl}/ai/actions/${actionId}/confirm`, {
        method: 'POST',
        credentials: 'include',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': csrf,
          'X-Client-Contract-Version': '2',
          'Idempotency-Key': key,
        },
        body: JSON.stringify({ version: 1, challenge, idempotency_key: key }),
      });
      return { status: res.status, body: await res.json() };
    },
    { apiUrl: API_URL, actionId: draft.actionId, challenge: draft.challenge },
  );
  expect(directStatus.status).toBe(426);
  expect(directStatus.body?.detail?.code).toBe('client_upgrade_required');
  expect(directStatus.body?.detail?.reason).toBe('missing_restore_epoch');
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);

  // 2) Unknown epoch in UI (session & settings/tenant omit restore_epoch on reload) -> 0 POSTs sent!
  await page.route('**/api/v1/users/me*', async (route) => {
    const res = await route.fetch();
    const json = await res.json();
    if (json?.data?.tenant) delete json.data.tenant.restore_epoch;
    await route.fulfill({ response: res, json });
  });
  await page.route('**/api/auth/session*', async (route) => {
    const res = await route.fetch();
    const json = await res.json();
    if (json?.data) delete json.data.restore_epoch;
    await route.fulfill({ response: res, json });
  });
  await page.route('**/api/v1/settings/tenant*', async (route) => {
    const res = await route.fetch();
    const json = await res.json();
    if (json?.data) delete json.data.restore_epoch;
    await route.fulfill({ response: res, json });
  });

  let confirmPostCount = 0;
  page.on('request', (req) => {
    if (req.url().includes('/api/v1/ai/actions/') && req.url().endsWith('/confirm') && req.method() === 'POST') {
      confirmPostCount += 1;
    }
  });

  await page.reload();
  const panel = await openAssistantOnPatientChart(page, patId);
  await surfaceSeededDraftViaLocalConfirm(panel);
  await panel.getByTestId('action-draft-confirm').click();
  await expect(panel.getByTestId('assistant-message-log')).toContainText(/restore epoch|نسخة استعادة/i, { timeout: 10000 });
  expect(confirmPostCount).toBe(0);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);
});

test('PR439 R-006 AI create_payment (browser): Pass-2 CSRF-only bypass blocked 426 and stripped receipt epoch replay fails 503', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006ai_pass2_neg', 1);
  const patId = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'AI Pass2 Neg Pat', '01077770006', 806, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1000, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, patId, adminId],
  );
  const draft = seedAssistantDraft({
    tenantId,
    ownerUserId: adminId,
    patientId: patId,
    toolName: 'create_payment',
    parameters: {
      patient_id: patId,
      patient_name: 'AI Pass2 Neg Pat',
      amount: '180.00',
    },
  });

  const postConfirm = async (extraHeaders: Record<string, string>, idemKey: string) =>
    page.evaluate(
      async ({ apiUrl, actionId, challenge, headers, key }) => {
        const m = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
        const csrf = m ? decodeURIComponent(m[1]) : '';
        const res = await fetch(`${apiUrl}/ai/actions/${actionId}/confirm`, {
          method: 'POST',
          credentials: 'include',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': csrf,
            ...headers,
          },
          body: JSON.stringify({ version: 1, challenge, idempotency_key: key }),
        });
        return { status: res.status, body: await res.json() };
      },
      { apiUrl: API_URL, actionId: draft.actionId, challenge: draft.challenge, headers: extraHeaders, key: idemKey },
    );

  const key = `e2e-pass2-${Date.now()}`;

  // 1) v2 headers missing X-Tenant-Restore-Epoch -> 426 missing_restore_epoch, 0 writes.
  const noEpoch = await postConfirm({ 'X-Client-Contract-Version': '2', 'Idempotency-Key': key }, key);
  expect(noEpoch.status).toBe(426);
  expect(noEpoch.body?.detail?.reason).toBe('missing_restore_epoch');

  // 2) Same draft/body with ONLY X-CSRF-Token -> 426 missing_client_contract_version, 0 payments, 0 executions.
  const csrfOnly = await postConfirm({}, key);
  expect(csrfOnly.status).toBe(426);
  expect(csrfOnly.body?.detail?.code).toBe('client_upgrade_required');
  expect(csrfOnly.body?.detail?.reason).toBe('missing_client_contract_version');
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);
  expect(
    JSON.parse(
      execSql('SELECT COUNT(*) FROM assistant_executions WHERE tenant_id = %s', [tenantId], {
        url: APP_DB_URL,
        tenantId,
        userId: adminId,
      }),
    )[0][0],
  ).toBe(0);

  // 3) Valid v2 confirm at epoch=1 -> 200, 1 payment.
  const valid = await postConfirm(
    {
      'X-Client-Contract-Version': '2',
      'Idempotency-Key': key,
      'X-Tenant-Restore-Epoch': '1',
    },
    key,
  );
  expect(valid.status).toBe(200);
  expect(
    JSON.parse(execSql('SELECT amount FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId })),
  ).toEqual([['180.00']]);

  // 4) Replay succeeded draft with ONLY X-CSRF-Token -> 426 missing_client_contract_version BEFORE replay.
  const replayCsrfOnly = await postConfirm({}, key);
  expect(replayCsrfOnly.status).toBe(426);
  expect(replayCsrfOnly.body?.detail?.reason).toBe('missing_client_contract_version');

  // 5) Strip "restore_epoch" from assistant_request_runs.execution_receipt_refs and replay with valid v2 headers -> 503 restore_epoch_unknown.
  const runRows = JSON.parse(
    execSql(
      'SELECT id, execution_receipt_refs FROM assistant_request_runs WHERE tenant_id = %s',
      [tenantId],
    ),
  );
  expect(runRows).toHaveLength(1);
  const [runId, rawRefs] = runRows[0] as [string, Record<string, unknown> | string];
  const parsedRefs = typeof rawRefs === 'string' ? JSON.parse(rawRefs) : rawRefs;
  expect(parsedRefs.restore_epoch).toBe(1);
  const stripped = { ...parsedRefs };
  delete stripped.restore_epoch;
  execSql(
    'UPDATE assistant_request_runs SET execution_receipt_refs = %s::jsonb WHERE id = %s',
    [JSON.stringify(stripped), runId],
  );

  const replayMissingEpochRef = await postConfirm(
    {
      'X-Client-Contract-Version': '2',
      'Idempotency-Key': key,
      'X-Tenant-Restore-Epoch': '1',
    },
    key,
  );
  expect(replayMissingEpochRef.status).toBe(503);
  expect(replayMissingEpochRef.body?.detail?.code).toBe('restore_epoch_unknown');
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(1);
  const afterRefsRaw = JSON.parse(
    execSql('SELECT execution_receipt_refs FROM assistant_request_runs WHERE id = %s', [runId]),
  )[0][0];
  const afterRefs = typeof afterRefsRaw === 'string' ? JSON.parse(afterRefsRaw) : afterRefsRaw;
  expect(Object.prototype.hasOwnProperty.call(afterRefs, 'restore_epoch')).toBe(false);
});

test('PR439 R-006 non-financial control (browser): create_patient succeeds without restore epoch header or recovery entry', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006ai_nonfin', 0);
  const seeded = seedAssistantDraft({
    tenantId,
    ownerUserId: adminId,
    patientId: null,
    toolName: 'create_patient',
    parameters: {
      patient_name: 'AI NonFin Browser Pat',
      phone: '01077770005',
      age: 34,
    },
  });

  const panel = await openFloatingAssistant(page);
  await surfaceSeededDraftViaLocalConfirm(panel);

  const reqPromise = page.waitForRequest(
    (req) => req.url().includes(`/api/v1/ai/actions/${seeded.actionId}/confirm`) && req.method() === 'POST',
  );
  const respPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/ai/actions/${seeded.actionId}/confirm`) && res.request().method() === 'POST',
  );
  await panel.getByTestId('action-draft-confirm').click();
  const [req, resp] = await Promise.all([reqPromise, respPromise]);
  expect(resp.status()).toBe(200);
  expect(req.headers()['x-tenant-restore-epoch']).toBeUndefined();
  expect(await page.evaluate((k) => window.localStorage.getItem(k), STORAGE_KEY)).toBeNull();
  await expect(panel.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'succeeded', { timeout: 10000 });

  const pats = JSON.parse(
    execSql("SELECT name FROM patients WHERE tenant_id = %s AND name = 'AI NonFin Browser Pat'", [tenantId], {
      url: APP_DB_URL,
      tenantId,
    }),
  );
  expect(pats).toEqual([['AI NonFin Browser Pat']]);
});
