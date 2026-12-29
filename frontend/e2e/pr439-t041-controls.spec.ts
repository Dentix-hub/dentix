/**
 * PR439 T-041 real-application browser controls proof.
 *
 * Exercises the built React app + live FastAPI + disposable PostgreSQL 15:
 * 1. Clinic procedures UI exposes all 150 procedures and the last eligible
 *    procedure remains reachable after real login and page reload.
 * 2. Clinic appointments next-visit queue exposes all 51 requested requests
 *    and the last eligible request remains reachable after real login/reload.
 * 3. Superadmin tenants table exposes all 101 tenants through Load More and
 *    the last eligible tenant remains reachable after real login/reload.
 *
 * Default mode runs the positive proof. Setting T041_NEGATIVE_CONTROL to
 * "procedures", "visit", or "tenants" runs a dedicated negative-control test
 * that removes that target from synthetic PG15 data and must fail on the
 * visible-UI target assertion.
 */

import {
  test,
  expect,
  type APIRequestContext,
  type Browser,
  type Page,
} from '@playwright/test';
import { execFileSync } from 'node:child_process';

const API_URL = process.env.REAL_APP_API_URL || 'http://127.0.0.1:8000/api/v1';
const OWNER_DB_URL = process.env.REAL_APP_OWNER_DB_URL || '';
const PY_BIN = process.env.REAL_APP_PYTHON_BIN || 'python3';
const REPO_ROOT = process.env.REAL_APP_REPO_ROOT || process.cwd();
const ENCRYPTION_KEY = process.env.ENCRYPTION_KEY || '';
const BASE_URL = process.env.PLAYWRIGHT_BASE_URL || 'http://127.0.0.1:4173';

type NegativeTarget = 'procedures' | 'visit' | 'tenants';

interface ScenarioNames {
  clinicName: string;
  adminUsername: string;
  adminEmail: string;
  password: string;
  patientName: string;
  targetProcedureName: string;
  targetRequestReason: string;
  targetTenantName: string;
  superUsername: string;
  superEmail: string;
}

interface SeededScenario {
  tenantId: number;
  adminId: number;
  patientId: number;
  targetProcedureId: number;
  targetProcedureName: string;
  targetRequestId: number;
  targetRequestReason: string;
  targetTenantId: number;
  targetTenantName: string;
  procedureTotal: number;
  requestTotal: number;
  tenantTotal: number;
  superUsername: string;
  superEmail: string;
  adminUsername: string;
  password: string;
  patientName: string;
}

function resolveNegativeTarget(raw: string): NegativeTarget | null {
  const value = raw.trim().toLowerCase();
  if (!value || value === '0' || value === 'false' || value === 'off') return null;
  if (value === 'visit' || value === 'visit-requests' || value === 'requests') return 'visit';
  if (value === 'tenants' || value === 'tenant') return 'tenants';
  if (value === 'procedures') return 'procedures';
  throw new Error('Invalid T041_NEGATIVE_CONTROL');
}

function execSql(sql: string, params: unknown[] = []): string {
  const script = `
import json, os, sys, psycopg2
url, sql, raw_params = os.environ["REAL_APP_OWNER_DB_URL"], sys.argv[1], json.loads(sys.argv[2])
with psycopg2.connect(url) as conn:
    with conn.cursor() as cur:
        cur.execute(sql, raw_params)
        print(json.dumps(cur.fetchall(), default=str) if cur.description else "[]")
    conn.commit()
`;
  return execFileSync(
    PY_BIN,
    ['-c', script, sql, JSON.stringify(params)],
    { encoding: 'utf-8' },
  ).trim();
}

function seedScenario(
  names: ScenarioNames,
  ids: { tenantId: number; adminId: number },
): {
  patientId: number;
  targetProcedureId: number;
  targetRequestId: number;
  targetTenantId: number;
  procedureTotal: number;
  requestTotal: number;
  tenantTotal: number;
} {
  const script = `
import json, os, sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

repo_root = sys.argv[1]
cfg = json.loads(sys.argv[2])
if repo_root not in sys.path:
    sys.path.insert(0, repo_root)

from backend import models

tenant_id = int(cfg["tenantId"])
admin_id = int(cfg["adminId"])
proc_target_name = cfg["targetProcedureName"]
req_target_reason = cfg["targetRequestReason"]
tenant_target_name = cfg["targetTenantName"]
patient_name = cfg["patientName"]
tag = cfg["tag"]

engine = create_engine(os.environ["REAL_APP_OWNER_DB_URL"], future=True)
try:
    with Session(engine) as db:
        # The clinic-facing endpoint runs under tenant RLS, so the visible
        # procedure catalog consists of tenant-owned rows (startup-seeded
        # global templates with tenant_id NULL are not visible to tenant reads).
        existing_procedures = int(
            db.execute(
                select(func.count())
                .select_from(models.Procedure)
                .where(models.Procedure.tenant_id == tenant_id)
            ).scalar_one()
        )
        procedure_fillers = 150 - existing_procedures - 1
        if procedure_fillers < 0:
            raise RuntimeError(
                f"Expected at most 149 existing tenant-visible procedures, found {existing_procedures}"
            )
        for index in range(procedure_fillers):
            db.add(
                models.Procedure(
                    name=f"T041 Bulk Procedure {tag} {index:03d}",
                    category="diagnostic",
                    price=Decimal("100.00"),
                    tenant_id=tenant_id,
                )
            )
        if procedure_fillers:
            db.commit()
        target_procedure = models.Procedure(
            name=proc_target_name,
            category="diagnostic",
            price=Decimal("321.00"),
            tenant_id=tenant_id,
        )
        db.add(target_procedure)
        db.commit()
        db.refresh(target_procedure)
        procedure_total = int(
            db.execute(
                select(func.count())
                .select_from(models.Procedure)
                .where(models.Procedure.tenant_id == tenant_id)
            ).scalar_one()
        )

        patient = models.Patient(
            tenant_id=tenant_id,
            name=patient_name,
            phone="01000000410",
            clinic_file_number=4101,
            assigned_doctor_id=admin_id,
            medical_history=None,
            is_deleted=False,
            version=1,
        )
        db.add(patient)
        db.commit()
        db.refresh(patient)

        now = datetime.now(timezone.utc)
        for index in range(50):
            db.add(
                models.NextVisitRequest(
                    tenant_id=tenant_id,
                    patient_id=patient.id,
                    requested_by_user_id=admin_id,
                    assigned_doctor_id=admin_id,
                    reason=f"T041 Newer Follow-up {tag} {index:02d}",
                    suggested_duration_minutes=30,
                    status="requested",
                    preferred_time_window_start=None,
                    preferred_time_window_end=None,
                    created_at=now - timedelta(minutes=index + 1),
                )
            )
        db.commit()
        target_request = models.NextVisitRequest(
            tenant_id=tenant_id,
            patient_id=patient.id,
            requested_by_user_id=admin_id,
            assigned_doctor_id=admin_id,
            reason=req_target_reason,
            suggested_duration_minutes=30,
            status="requested",
            preferred_time_window_start=None,
            preferred_time_window_end=None,
            created_at=now - timedelta(days=2),
        )
        db.add(target_request)
        db.commit()
        db.refresh(target_request)
        request_total = int(
            db.execute(
                select(func.count())
                .select_from(models.NextVisitRequest)
                .where(
                    models.NextVisitRequest.tenant_id == tenant_id,
                    models.NextVisitRequest.status == "requested",
                )
            ).scalar_one()
        )

        existing_tenants = int(
            db.execute(select(func.count()).select_from(models.Tenant)).scalar_one()
        )
        tenant_fillers = 101 - existing_tenants - 1
        if tenant_fillers < 0:
            raise RuntimeError(
                f"Expected at most 100 existing tenants, found {existing_tenants}"
            )
        for index in range(tenant_fillers):
            db.add(
                models.Tenant(
                    name=f"T041 Bulk Tenant {tag} {index:03d}",
                    is_active=True,
                )
            )
        if tenant_fillers:
            db.commit()
        target_tenant = models.Tenant(name=tenant_target_name, is_active=True)
        db.add(target_tenant)
        db.commit()
        db.refresh(target_tenant)
        tenant_total = int(
            db.execute(select(func.count()).select_from(models.Tenant)).scalar_one()
        )

        admin = db.get(models.User, admin_id)
        if admin is None:
            raise RuntimeError(f"Admin user {admin_id} was not found")
        superadmin = models.User(
            username=cfg["superUsername"],
            email=cfg["superEmail"],
            full_name="T041 Synthetic Superadmin",
            hashed_password=admin.hashed_password,
            role="super_admin",
            tenant_id=None,
            failed_login_attempts=0,
            is_2fa_enabled=False,
            is_active=True,
            is_deleted=False,
        )
        db.add(superadmin)
        db.commit()

        print(
            json.dumps(
                {
                    "patientId": int(patient.id),
                    "targetProcedureId": int(target_procedure.id),
                    "targetRequestId": int(target_request.id),
                    "targetTenantId": int(target_tenant.id),
                    "procedureTotal": procedure_total,
                    "requestTotal": request_total,
                    "tenantTotal": tenant_total,
                }
            )
        )
finally:
    engine.dispose()
`;
  const payload = JSON.stringify({
    tenantId: ids.tenantId,
    adminId: ids.adminId,
    tag: names.adminUsername.replace(/^t041_/, ''),
    targetProcedureName: names.targetProcedureName,
    targetRequestReason: names.targetRequestReason,
    targetTenantName: names.targetTenantName,
    patientName: names.patientName,
    superUsername: names.superUsername,
    superEmail: names.superEmail,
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

async function expectJsonOk(
  res: { status(): number; text(): Promise<string> },
  label: string,
  expectedStatus = 200,
): Promise<any> {
  const text = await res.text();
  expect(res.status(), `${label} failed: ${text}`).toBe(expectedStatus);
  try {
    return JSON.parse(text);
  } catch {
    throw new Error(`${label} returned non-JSON: ${text}`);
  }
}

async function loginApi(
  request: APIRequestContext,
  username: string,
  password: string,
): Promise<string> {
  const res = await request.post(`${API_URL}/auth/token`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      username,
      password,
      remember_me: 'true',
    }).toString(),
  });
  const body = await expectJsonOk(res, `POST /auth/token (${username})`);
  expect(typeof body.access_token, JSON.stringify(body)).toBe('string');
  return body.access_token as string;
}

async function getJson(
  request: APIRequestContext,
  url: string,
  token: string,
): Promise<any> {
  const res = await request.get(url, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return expectJsonOk(res, `GET ${url}`);
}

async function loginViaUi(page: Page, username: string, password: string) {
  await page.goto('/login');
  await page.locator('#login-username').fill(username);
  await page.locator('#login-password').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });
}

async function prepareScenario(request: APIRequestContext, tag: string): Promise<SeededScenario> {
  // Fail before registration or fixture mutation outside the isolated harness.
  const owner = new URL(OWNER_DB_URL);
  expect(owner.protocol).toBe('postgresql:');
  expect(owner.hostname).toBe('127.0.0.1');
  expect(owner.username).toBe('dentix_synth_owner');
  expect(owner.pathname).toMatch(/^\/dentix_synth_[a-f0-9]{12}$/);
  for (const address of [API_URL, BASE_URL]) {
    expect(new URL(address).hostname).toBe('127.0.0.1');
  }
  const unique = `${tag}_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  const names: ScenarioNames = {
    clinicName: `T041 Control Clinic ${unique}`,
    adminUsername: `t041_admin_${unique}`,
    adminEmail: `t041_admin_${unique}@example.invalid`,
    password: 'Dentix-T041!2026_Secure',
    patientName: `T041 Queue Patient ${unique}`,
    targetProcedureName: `T041 Target Procedure ${unique}`,
    targetRequestReason: `T041 Target Follow-up ${unique}`,
    targetTenantName: `T041 Target Tenant ${unique}`,
    superUsername: `t041_super_${unique}`,
    superEmail: `t041_super_${unique}@example.invalid`,
  };

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: names.clinicName,
      admin_username: names.adminUsername,
      admin_email: names.adminEmail,
      admin_password: names.password,
      contact_phone: '01000000410',
    }).toString(),
  });
  const regText = await reg.text();
  expect(reg.ok(), `POST /auth/register_clinic failed: ${regText}`).toBeTruthy();

  const rows = JSON.parse(
    execSql('SELECT tenant_id, id FROM users WHERE username = %s', [names.adminUsername]),
  );
  expect(rows).toHaveLength(1);
  const [tenantId, adminId] = rows[0] as [number, number];
  expect(typeof tenantId).toBe('number');
  expect(typeof adminId).toBe('number');

  const seeded = seedScenario(names, { tenantId, adminId });
  expect(seeded.procedureTotal).toBe(150);
  expect(seeded.requestTotal).toBe(51);
  expect(seeded.tenantTotal).toBe(101);

  return {
    tenantId,
    adminId,
    ...seeded,
    targetProcedureName: names.targetProcedureName,
    targetRequestReason: names.targetRequestReason,
    targetTenantName: names.targetTenantName,
    superUsername: names.superUsername,
    superEmail: names.superEmail,
    adminUsername: names.adminUsername,
    password: names.password,
    patientName: names.patientName,
  };
}

function assertFeatureFlagCurrent(tenantId: number) {
  const globalRows = JSON.parse(
    execSql(
      "SELECT is_global_enabled, rollout_percentage FROM feature_flags WHERE key = %s",
      ['clinical_vnext_native_writes'],
    ),
  );
  expect(globalRows).toHaveLength(1);
  expect(globalRows[0][0]).toBe(true);
  expect(globalRows[0][1]).toBe(100);

  const overrideRows = JSON.parse(
    execSql(
      'SELECT is_enabled FROM tenant_features WHERE tenant_id = %s AND feature_key = %s',
      [tenantId, 'clinical_vnext_native_writes'],
    ),
  );
  for (const [isEnabled] of overrideRows as Array<[boolean]>) {
    expect(isEnabled).toBe(true);
  }
}

function hasQuery(
  queries: URLSearchParams[],
  expected: Record<string, string | null>,
): boolean {
  return queries.some((params) =>
    Object.entries(expected).every(([key, value]) => params.get(key) === value),
  );
}

async function verifyRawEndpointsBeforeUi(
  request: APIRequestContext,
  scenario: SeededScenario,
) {
  assertFeatureFlagCurrent(scenario.tenantId);

  const adminToken = await loginApi(request, scenario.adminUsername, scenario.password);
  const featuresBody = await getJson(request, `${API_URL}/settings/features`, adminToken);
  expect(featuresBody?.data?.features).toContain('clinical_vnext_native_writes');

  const procPage1 = await getJson(
    request,
    `${API_URL}/procedures?skip=0&limit=100`,
    adminToken,
  );
  expect(Array.isArray(procPage1)).toBe(true);
  expect(procPage1).toHaveLength(100);
  expect(procPage1.some((proc: any) => proc.id === scenario.targetProcedureId)).toBe(false);

  const procPage2 = await getJson(
    request,
    `${API_URL}/procedures?skip=100&limit=100`,
    adminToken,
  );
  expect(procPage2).toHaveLength(50);
  expect(procPage2[procPage2.length - 1].id).toBe(scenario.targetProcedureId);
  expect(procPage2[procPage2.length - 1].name).toBe(scenario.targetProcedureName);
  const procedureIds = new Set(
    [...procPage1, ...procPage2].map((proc: any) => proc.id),
  );
  expect(procedureIds.size).toBe(150);
  expect(procedureIds.has(scenario.targetProcedureId)).toBe(true);

  const requestPage1 = await getJson(
    request,
    `${API_URL}/next-visit-requests?status=all&skip=0&limit=50`,
    adminToken,
  );
  expect(Array.isArray(requestPage1?.data)).toBe(true);
  expect(requestPage1.data).toHaveLength(50);
  expect(
    requestPage1.data.some((req: any) => req.id === scenario.targetRequestId),
  ).toBe(false);
  expect(requestPage1.data.every((req: any) => req.status === 'requested')).toBe(true);

  const requestPage2 = await getJson(
    request,
    `${API_URL}/next-visit-requests?status=all&skip=50&limit=50`,
    adminToken,
  );
  expect(requestPage2.data).toHaveLength(1);
  expect(requestPage2.data[0].id).toBe(scenario.targetRequestId);
  expect(requestPage2.data[0].reason).toBe(scenario.targetRequestReason);
  expect(requestPage2.data[0].status).toBe('requested');

  const superToken = await loginApi(request, scenario.superUsername, scenario.password);
  const tenantPage1 = await getJson(
    request,
    `${API_URL}/admin/tenants?skip=0&limit=50`,
    superToken,
  );
  expect(Array.isArray(tenantPage1?.data)).toBe(true);
  expect(tenantPage1.data).toHaveLength(50);
  expect(tenantPage1.data.some((tenant: any) => tenant.id === scenario.targetTenantId)).toBe(false);

  const tenantPage2 = await getJson(
    request,
    `${API_URL}/admin/tenants?skip=50&limit=50`,
    superToken,
  );
  expect(tenantPage2.data).toHaveLength(50);
  expect(tenantPage2.data.some((tenant: any) => tenant.id === scenario.targetTenantId)).toBe(false);

  const tenantPage3 = await getJson(
    request,
    `${API_URL}/admin/tenants?skip=100&limit=50`,
    superToken,
  );
  expect(tenantPage3.data).toHaveLength(1);
  expect(tenantPage3.data[0].id).toBe(scenario.targetTenantId);
  expect(tenantPage3.data[0].name).toBe(scenario.targetTenantName);
  const tenantIds = [
    ...tenantPage1.data,
    ...tenantPage2.data,
    ...tenantPage3.data,
  ].map((tenant: any) => tenant.id);
  expect(new Set(tenantIds).size).toBe(101);
}

async function verifyProceduresUi(page: Page, scenario: SeededScenario) {
  const procedureQueries: URLSearchParams[] = [];
  const onRequest = (req: any) => {
    if (req.method() !== 'GET') return;
    const url = new URL(req.url());
    if (url.pathname === '/api/v1/procedures') {
      procedureQueries.push(url.searchParams);
    }
  };
  page.on('request', onRequest);

  try {
    await page.addInitScript(() => {
      window.localStorage.setItem('i18nextLng', 'en');
    });
    await loginViaUi(page, scenario.adminUsername, scenario.password);
    await page.goto('/settings?tab=services');
    await expect(page).toHaveURL(/\/settings\?tab=services/);
    await expect(page.getByTestId('settings-subtab-procedures')).toBeVisible({
      timeout: 20000,
    });

    const rows = page.locator('[data-testid^="procedure-settings-row-"]');
    const targetRow = page.getByTestId(
      `procedure-settings-row-${scenario.targetProcedureId}`,
    );
    await expect(rows).toHaveCount(150, { timeout: 25000 });
    await expect(rows.last()).toHaveAttribute(
      'data-testid',
      `procedure-settings-row-${scenario.targetProcedureId}`,
    );
    await targetRow.scrollIntoViewIfNeeded();
    await expect(targetRow).toBeVisible();
    await expect(targetRow).toContainText(scenario.targetProcedureName);
    expect(
      hasQuery(procedureQueries, { skip: null, limit: null }),
      `Expected initial procedures page request, saw ${JSON.stringify(
        procedureQueries.map((q) => q.toString()),
      )}`,
    ).toBe(true);
    expect(
      hasQuery(procedureQueries, { skip: '100', limit: '100' }),
      `Expected procedures pagination request skip=100&limit=100, saw ${JSON.stringify(
        procedureQueries.map((q) => q.toString()),
      )}`,
    ).toBe(true);

    const searchInput = page.getByPlaceholder(/Search procedures|بحث عن إجراء/);
    await expect(searchInput).toBeVisible();
    await searchInput.fill(scenario.targetProcedureName);
    await expect(rows).toHaveCount(1);
    await expect(targetRow).toBeVisible();
    await searchInput.fill('');
    await expect(rows).toHaveCount(150);

    procedureQueries.length = 0;
    await page.reload();
    await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });
    await expect(page.getByTestId('settings-subtab-procedures')).toBeVisible({
      timeout: 20000,
    });
    await expect(rows).toHaveCount(150, { timeout: 25000 });
    await expect(rows.last()).toHaveAttribute(
      'data-testid',
      `procedure-settings-row-${scenario.targetProcedureId}`,
    );
    await targetRow.scrollIntoViewIfNeeded();
    await expect(targetRow).toBeVisible();
    await expect(targetRow).toContainText(scenario.targetProcedureName);
    expect(
      hasQuery(procedureQueries, { skip: null, limit: null }),
      `Expected reload initial procedures page request, saw ${JSON.stringify(
        procedureQueries.map((q) => q.toString()),
      )}`,
    ).toBe(true);
    expect(
      hasQuery(procedureQueries, { skip: '100', limit: '100' }),
      `Expected reload procedures pagination request skip=100&limit=100, saw ${JSON.stringify(
        procedureQueries.map((q) => q.toString()),
      )}`,
    ).toBe(true);
  } finally {
    page.off('request', onRequest);
  }
}

async function verifyVisitQueueUi(page: Page, scenario: SeededScenario) {
  const requestQueries: URLSearchParams[] = [];
  const onRequest = (req: any) => {
    if (req.method() !== 'GET') return;
    const url = new URL(req.url());
    if (url.pathname === '/api/v1/next-visit-requests') {
      requestQueries.push(url.searchParams);
    }
  };
  page.on('request', onRequest);

  try {
    requestQueries.length = 0;
    await page.goto('/appointments');
    const queue = page.getByTestId('reception-next-visit-queue');
    await expect(queue).toBeVisible({ timeout: 20000 });
    const pendingBadge = page.getByTestId('nvr-pending-badge');
    await expect(pendingBadge).toContainText('51', { timeout: 25000 });
    const toggle = page.getByTestId('nvr-collapse-toggle');
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await toggle.click();
    await expect(toggle).toHaveAttribute('aria-expanded', 'true');
    await expect(page.getByTestId('nvr-filter-requested')).toBeVisible();
    await expect(page.getByTestId('nvr-filter-all')).toBeVisible();

    const cards = page.locator('[data-testid^="next-visit-request-card-"]');
    const targetCard = page.getByTestId(
      `next-visit-request-card-${scenario.targetRequestId}`,
    );
    await expect(cards).toHaveCount(51, { timeout: 20000 });
    await expect(cards.last()).toHaveAttribute(
      'data-testid',
      `next-visit-request-card-${scenario.targetRequestId}`,
    );
    await targetCard.scrollIntoViewIfNeeded();
    await expect(targetCard).toBeVisible();
    await expect(targetCard).toContainText(scenario.targetRequestReason);
    await expect(targetCard).toContainText(scenario.patientName);
    await expect(targetCard).toContainText(/Requested|مطلوب حجز/);
    expect(
      hasQuery(requestQueries, {
        status: 'all',
        skip: '0',
        limit: '50',
      }),
      `Expected initial next-visit request page request, saw ${JSON.stringify(
        requestQueries.map((q) => q.toString()),
      )}`,
    ).toBe(true);
    expect(
      hasQuery(requestQueries, {
        status: 'all',
        skip: '50',
        limit: '50',
      }),
      `Expected next-visit request pagination request skip=50&limit=50, saw ${JSON.stringify(
        requestQueries.map((q) => q.toString()),
      )}`,
    ).toBe(true);

    requestQueries.length = 0;
    await page.reload();
    await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });
    await expect(page.getByTestId('reception-next-visit-queue')).toBeVisible({
      timeout: 20000,
    });
    await expect(page.getByTestId('nvr-pending-badge')).toContainText('51', {
      timeout: 25000,
    });
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await toggle.click();
    await expect(toggle).toHaveAttribute('aria-expanded', 'true');
    await expect(cards).toHaveCount(51, { timeout: 20000 });
    await expect(cards.last()).toHaveAttribute(
      'data-testid',
      `next-visit-request-card-${scenario.targetRequestId}`,
    );
    await targetCard.scrollIntoViewIfNeeded();
    await expect(targetCard).toBeVisible();
    await expect(targetCard).toContainText(scenario.targetRequestReason);
    await expect(targetCard).toContainText(scenario.patientName);
    await expect(targetCard).toContainText(/Requested|مطلوب حجز/);
    expect(
      hasQuery(requestQueries, {
        status: 'all',
        skip: '0',
        limit: '50',
      }),
      `Expected reload initial next-visit request page request, saw ${JSON.stringify(
        requestQueries.map((q) => q.toString()),
      )}`,
    ).toBe(true);
    expect(
      hasQuery(requestQueries, {
        status: 'all',
        skip: '50',
        limit: '50',
      }),
      `Expected reload next-visit request pagination request skip=50&limit=50, saw ${JSON.stringify(
        requestQueries.map((q) => q.toString()),
      )}`,
    ).toBe(true);
  } finally {
    page.off('request', onRequest);
  }
}

async function verifyTenantsUi(browser: Browser, scenario: SeededScenario) {
  const superContext = await browser.newContext({ baseURL: BASE_URL });
  await superContext.addInitScript(() => {
    window.localStorage.setItem('i18nextLng', 'en');
  });
  const superPage = await superContext.newPage();
  const tenantQueries: URLSearchParams[] = [];
  const onRequest = (req: any) => {
    if (req.method() !== 'GET') return;
    const url = new URL(req.url());
    if (url.pathname === '/api/v1/admin/tenants') {
      tenantQueries.push(url.searchParams);
    }
  };
  superPage.on('request', onRequest);

  try {
    await loginViaUi(superPage, scenario.superUsername, scenario.password);
    await superPage.goto('/admin/tenants');
    const rows = superPage.locator('tbody tr');
    const targetRow = rows.filter({ hasText: scenario.targetTenantName });
    const loadMore = superPage.getByRole('button', { name: /^Load More$/ });

    await expect(rows).toHaveCount(50, { timeout: 25000 });
    await expect(targetRow).toHaveCount(0);
    await expect(loadMore).toBeVisible();
    expect(
      hasQuery(tenantQueries, { skip: '0', limit: '50' }),
      `Expected initial tenants page request, saw ${JSON.stringify(
        tenantQueries.map((q) => q.toString()),
      )}`,
    ).toBe(true);

    await loadMore.click();
    await expect(rows).toHaveCount(100, { timeout: 20000 });
    await expect(targetRow).toHaveCount(0);
    expect(
      hasQuery(tenantQueries, { skip: '50', limit: '50' }),
      `Expected second tenants page request skip=50&limit=50, saw ${JSON.stringify(
        tenantQueries.map((q) => q.toString()),
      )}`,
    ).toBe(true);

    await expect(loadMore).toBeVisible({ timeout: 20000 });
    await loadMore.click();
    await expect(rows).toHaveCount(101, { timeout: 20000 });
    await expect(loadMore).toHaveCount(0);
    await expect(rows.last()).toContainText(scenario.targetTenantName);
    await targetRow.scrollIntoViewIfNeeded();
    await expect(targetRow).toBeVisible();
    await expect(targetRow).toContainText(scenario.targetTenantName);
    expect(
      hasQuery(tenantQueries, { skip: '100', limit: '50' }),
      `Expected third tenants page request skip=100&limit=50, saw ${JSON.stringify(
        tenantQueries.map((q) => q.toString()),
      )}`,
    ).toBe(true);

    tenantQueries.length = 0;
    await superPage.reload();
    await expect(superPage.locator('nav').first()).toBeVisible({ timeout: 20000 });
    await expect(rows).toHaveCount(50, { timeout: 25000 });
    await expect(targetRow).toHaveCount(0);
    await expect(loadMore).toBeVisible();
    expect(
      hasQuery(tenantQueries, { skip: '0', limit: '50' }),
      `Expected reload initial tenants page request, saw ${JSON.stringify(
        tenantQueries.map((q) => q.toString()),
      )}`,
    ).toBe(true);

    await loadMore.click();
    await expect(rows).toHaveCount(100, { timeout: 20000 });
    await expect(targetRow).toHaveCount(0);
    expect(
      hasQuery(tenantQueries, { skip: '50', limit: '50' }),
      `Expected reload second tenants page request skip=50&limit=50, saw ${JSON.stringify(
        tenantQueries.map((q) => q.toString()),
      )}`,
    ).toBe(true);

    await expect(loadMore).toBeVisible({ timeout: 20000 });
    await loadMore.click();
    await expect(rows).toHaveCount(101, { timeout: 20000 });
    await expect(loadMore).toHaveCount(0);
    await expect(rows.last()).toContainText(scenario.targetTenantName);
    await targetRow.scrollIntoViewIfNeeded();
    await expect(targetRow).toBeVisible();
    await expect(targetRow).toContainText(scenario.targetTenantName);
    expect(
      hasQuery(tenantQueries, { skip: '100', limit: '50' }),
      `Expected reload third tenants page request skip=100&limit=50, saw ${JSON.stringify(
        tenantQueries.map((q) => q.toString()),
      )}`,
    ).toBe(true);
  } finally {
    superPage.off('request', onRequest);
    await superContext.close();
  }
}

const NEGATIVE_TARGET = resolveNegativeTarget(process.env.T041_NEGATIVE_CONTROL || '');

if (NEGATIVE_TARGET) {
  test(`PR439 T041 negative control (${NEGATIVE_TARGET}): removed target fails visible UI assertion`, async ({
    browser,
    page,
    request,
  }) => {
    test.setTimeout(180000);
    const scenario = await prepareScenario(request, `t041_neg_${NEGATIVE_TARGET}`);

    if (NEGATIVE_TARGET === 'procedures') {
      execSql('DELETE FROM procedures WHERE id = %s AND tenant_id = %s', [
        scenario.targetProcedureId,
        scenario.tenantId,
      ]);
      const countRows = JSON.parse(
        execSql(
          'SELECT COUNT(*) FROM procedures WHERE tenant_id = %s',
          [scenario.tenantId],
        ),
      );
      expect(countRows[0][0]).toBe(149);

      await page.addInitScript(() => {
        window.localStorage.setItem('i18nextLng', 'en');
      });
      await loginViaUi(page, scenario.adminUsername, scenario.password);
      await page.goto('/settings?tab=services');
      await expect(page.getByTestId('settings-subtab-procedures')).toBeVisible({
        timeout: 20000,
      });
      const rows = page.locator('[data-testid^="procedure-settings-row-"]');
      await expect(rows).toHaveCount(149, { timeout: 25000 });
      // Intentionally expected to fail: the seeded target row was removed.
      await expect(
        page.getByTestId(`procedure-settings-row-${scenario.targetProcedureId}`),
      ).toBeVisible({ timeout: 5000 });
      return;
    }

    if (NEGATIVE_TARGET === 'visit') {
      execSql('DELETE FROM next_visit_requests WHERE id = %s AND tenant_id = %s', [
        scenario.targetRequestId,
        scenario.tenantId,
      ]);
      const countRows = JSON.parse(
        execSql(
          "SELECT COUNT(*) FROM next_visit_requests WHERE tenant_id = %s AND status = 'requested'",
          [scenario.tenantId],
        ),
      );
      expect(countRows[0][0]).toBe(50);

      await page.addInitScript(() => {
        window.localStorage.setItem('i18nextLng', 'en');
      });
      await loginViaUi(page, scenario.adminUsername, scenario.password);
      await page.goto('/appointments');
      await expect(page.getByTestId('reception-next-visit-queue')).toBeVisible({
        timeout: 20000,
      });
      await expect(page.getByTestId('nvr-pending-badge')).toContainText('50', {
        timeout: 25000,
      });
      await page.getByTestId('nvr-collapse-toggle').click();
      const cards = page.locator('[data-testid^="next-visit-request-card-"]');
      await expect(cards).toHaveCount(50, { timeout: 20000 });
      // Intentionally expected to fail: the seeded target request was removed.
      await expect(
        page.getByTestId(`next-visit-request-card-${scenario.targetRequestId}`),
      ).toBeVisible({ timeout: 5000 });
      return;
    }

    execSql('DELETE FROM tenants WHERE id = %s AND name = %s', [scenario.targetTenantId, scenario.targetTenantName]);
    const countRows = JSON.parse(execSql('SELECT COUNT(*) FROM tenants'));
    expect(countRows[0][0]).toBe(100);

    const superContext = await browser.newContext({ baseURL: BASE_URL });
    await superContext.addInitScript(() => {
      window.localStorage.setItem('i18nextLng', 'en');
    });
    const superPage = await superContext.newPage();
    try {
      await loginViaUi(superPage, scenario.superUsername, scenario.password);
      await superPage.goto('/admin/tenants');
      const rows = superPage.locator('tbody tr');
      await expect(rows).toHaveCount(50, { timeout: 25000 });
      const loadMore = superPage.getByRole('button', { name: /^Load More$/ });
      await loadMore.click();
      await expect(rows).toHaveCount(100, { timeout: 20000 });
      // Intentionally expected to fail: the seeded target tenant was removed.
      await expect(
        rows.filter({ hasText: scenario.targetTenantName }),
      ).toBeVisible({ timeout: 5000 });
    } finally {
      await superContext.close();
    }
  });
} else {
  test('PR439 T041 controls (browser): all 150 procedures, 51 requests, and 101 tenants reach the last eligible target after auth + reload', async ({
    browser,
    page,
    request,
  }) => {
    test.setTimeout(180000);
    const scenario = await prepareScenario(request, 't041_main');

    await verifyRawEndpointsBeforeUi(request, scenario);
    await verifyProceduresUi(page, scenario);
    await verifyVisitQueueUi(page, scenario);
    await verifyTenantsUi(browser, scenario);
  });
}
