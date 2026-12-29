/**
 * Real-application E2E harness smoke test (Phase 0 / Amendment 6).
 *
 * Uses the REAL built Dentix React app served from frontend/dist,
 * REAL FastAPI backend, REAL disposable PostgreSQL 15, REAL auth cookies/CSRF,
 * and verifies reload persistence. Zero synthetic HTML, zero mocks.
 */

import { test, expect } from '@playwright/test';

const API_URL = process.env.REAL_APP_API_URL || 'http://127.0.0.1:8000/api/v1';

test('real-app harness smoke: register clinic, log in via UI, create patient, reload persists', async ({ page, request }) => {
  const unique = `${Date.now()}_${Math.floor(Math.random() * 10000)}`;
  const adminUser = `smoke_admin_${unique}`;
  const adminPass = 'Dentix-Smoke!2026_X9';
  const patientName = `Real Smoke Patient ${unique}`;

  const healthRes = await request.get(`${API_URL}/health`);
  expect(healthRes.ok()).toBeTruthy();

  const regRes = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `Real Smoke Clinic ${unique}`,
      admin_username: adminUser,
      admin_email: `smoke_${unique}@example.invalid`,
      admin_password: adminPass,
      contact_phone: '01000000001',
    }).toString(),
  });
  expect(regRes.ok(), await regRes.text()).toBeTruthy();

  await page.goto('/login');
  await page.locator('input[type="text"]').fill(adminUser);
  await page.locator('input[type="password"]').fill(adminPass);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });

  // Authenticate a real patient write through the browser session (cookies + CSRF).
  const created = await page.evaluate(
    async ({ apiUrl, name }) => {
      const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
      const res = await fetch(`${apiUrl}/patients`, {
        method: 'POST',
        credentials: 'include',
        headers: {
          'Content-Type': 'application/json',
          'X-Client-Contract-Version': '2',
          ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
        },
        body: JSON.stringify({
          name,
          phone: '01012345678',
          age: 34,
        }),
      });
      const text = await res.text();
      return { ok: res.ok, status: res.status, text };
    },
    { apiUrl: API_URL, name: patientName },
  );
  expect(created.ok, `POST /patients failed (${created.status}): ${created.text}`).toBeTruthy();
  const parsed = JSON.parse(created.text);
  const patientId = parsed?.data?.id ?? parsed?.id;
  expect(patientId).toBeTruthy();

  await page.goto(`/patients/${patientId}`);
  await expect(page.getByText(patientName).first()).toBeVisible({ timeout: 15000 });

  await page.reload();
  await expect(page.getByText(patientName).first()).toBeVisible({ timeout: 15000 });
});
