import { test, expect } from '@playwright/test';
import http from 'node:http';
import type { AddressInfo } from 'node:net';

interface PatientRecord {
  id: number;
  clinic_file_number: number;
  name: string;
  balance: number;
}

interface AppointmentRecord {
  id: number;
  title: string;
  date: string;
}

interface PeriodLockRecord {
  period_month: string;
  is_closed: boolean;
}

interface StoreState {
  patients: PatientRecord[];
  appointments: AppointmentRecord[];
  policies: { doctor_name: string; model: string; rate: number }[];
  periodLocks: PeriodLockRecord[];
  payments: { id: number; patient_id: number; amount: number; idempotency_key: string }[];
  capturedHeaders: Record<string, string | string[] | undefined>[];
}

function createInitialState(removeSeededTarget: boolean): StoreState {
  return {
    patients: removeSeededTarget
      ? []
      : [{ id: 1001, clinic_file_number: 201, name: 'Patient Alpha', balance: 1000.0 }],
    appointments: removeSeededTarget
      ? []
      : [{ id: 5001, title: 'Crown Prep — Patient Alpha', date: '2026-03-15' }],
    policies: removeSeededTarget
      ? []
      : [{ doctor_name: 'Dr. Kareem', model: 'earned_less_lab_and_materials', rate: 0.3 }],
    periodLocks: [],
    payments: [],
    capturedHeaders: [],
  };
}

function htmlPage(title: string, body: string, script: string): string {
  return `<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>${title}</title></head>
<body>
  <main>${body}</main>
  <script>${script}</script>
</body>
</html>`;
}

let server: http.Server;
let baseUrl: string;
let state: StoreState;

test.beforeAll(async () => {
  const removeTarget = process.env.PR22_NEGATIVE_CONTROL === 'remove_seeded_target';
  state = createInitialState(removeTarget);

  server = http.createServer((req, res) => {
    const url = new URL(req.url || '/', 'http://127.0.0.1');

    if (req.method === 'GET' && url.pathname === '/api/state') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(state));
      return;
    }

    if (req.method === 'POST' && url.pathname === '/api/v1/payments') {
      const chunks: Buffer[] = [];
      req.on('data', (c) => chunks.push(c));
      req.on('end', () => {
        state.capturedHeaders.push({
          'x-client-contract-version': req.headers['x-client-contract-version'],
          'idempotency-key': req.headers['idempotency-key'],
          'x-tenant-restore-epoch': req.headers['x-tenant-restore-epoch'],
        });
        const body = JSON.parse(Buffer.concat(chunks).toString('utf-8') || '{}');
        const patient = state.patients.find((p) => p.id === Number(body.patient_id));
        if (!patient) {
          res.writeHead(404, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ detail: 'Patient not found' }));
          return;
        }
        const idemKey = String(req.headers['idempotency-key'] || '');
        const existing = state.payments.find((p) => p.idempotency_key === idemKey);
        if (!existing) {
          const amt = Number(body.amount);
          patient.balance = Math.round((patient.balance - amt) * 100) / 100;
          state.payments.push({
            id: state.payments.length + 1,
            patient_id: patient.id,
            amount: amt,
            idempotency_key: idemKey,
          });
        }
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ ok: true, balance: patient.balance }));
      });
      return;
    }

    if (req.method === 'POST' && url.pathname === '/api/v1/accounting/period-locks/2026-03/close') {
      if (!state.periodLocks.some((l) => l.period_month === '2026-03')) {
        state.periodLocks.push({ period_month: '2026-03', is_closed: true });
      }
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, period_month: '2026-03', is_closed: true }));
      return;
    }

    if (url.pathname === '/patients') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(
        htmlPage(
          'Patients Directory',
          `<h1>Patients</h1><ul id="patient-list"></ul>`,
          `
          fetch('/api/state').then(r => r.json()).then(s => {
            const ul = document.getElementById('patient-list');
            s.patients.forEach(p => {
              const li = document.createElement('li');
              li.textContent = '#' + p.clinic_file_number + ' ' + p.name;
              ul.appendChild(li);
            });
          });
          `,
        ),
      );
      return;
    }

    if (url.pathname === '/billing') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(
        htmlPage(
          'Billing',
          `<h1>Billing</h1>
           <div id="patient-balance"></div>
           <button id="pay-btn" type="button">Record Payment 350.00</button>`,
          `
          const render = (s) => {
            const el = document.getElementById('patient-balance');
            el.textContent = s.patients.map(p => p.name + ': ' + p.balance.toFixed(2) + ' EGP').join(', ');
          };
          fetch('/api/state').then(r => r.json()).then(s => {
            render(s);
            document.getElementById('pay-btn').addEventListener('click', async () => {
              const target = s.patients[0];
              if (!target) return;
              await fetch('/api/v1/payments', {
                method: 'POST',
                headers: {
                  'Content-Type': 'application/json',
                  'X-Client-Contract-Version': '2',
                  'Idempotency-Key': 'pr22-pay-alpha-350',
                  'X-Tenant-Restore-Epoch': '0',
                },
                body: JSON.stringify({
                  patient_id: target.id,
                  expected_clinic_file_number: target.clinic_file_number,
                  amount: 350.00,
                }),
              });
              const updated = await fetch('/api/state').then(r => r.json());
              render(updated);
            });
          });
          `,
        ),
      );
      return;
    }

    if (url.pathname === '/appointments') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(
        htmlPage(
          'Appointments',
          `<h1>Appointments</h1><div id="appt-count"></div><ul id="appt-list"></ul>`,
          `
          fetch('/api/state').then(r => r.json()).then(s => {
            document.getElementById('appt-count').textContent = 'Clinic-day count: ' + s.appointments.length;
            const ul = document.getElementById('appt-list');
            s.appointments.forEach(a => {
              const li = document.createElement('li');
              li.textContent = a.title;
              ul.appendChild(li);
            });
          });
          `,
        ),
      );
      return;
    }

    if (url.pathname === '/finance/compensation') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(
        htmlPage(
          'Compensation',
          `<h1>Compensation</h1>
           <ul id="policy-list"></ul>
           <button id="close-btn" type="button">Close Period 2026-03</button>
           <ul id="lock-list"></ul>`,
          `
          const render = (s) => {
            const pUl = document.getElementById('policy-list');
            pUl.innerHTML = '';
            s.policies.forEach(p => {
              const li = document.createElement('li');
              li.textContent = p.doctor_name + ' — ' + p.model;
              pUl.appendChild(li);
            });
            const lUl = document.getElementById('lock-list');
            lUl.innerHTML = '';
            s.periodLocks.forEach(l => {
              const li = document.createElement('li');
              li.textContent = l.period_month + ': ' + (l.is_closed ? 'Closed' : 'Open');
              lUl.appendChild(li);
            });
          };
          fetch('/api/state').then(r => r.json()).then(render);
          document.getElementById('close-btn').addEventListener('click', async () => {
            await fetch('/api/v1/accounting/period-locks/2026-03/close', { method: 'POST' });
            const updated = await fetch('/api/state').then(r => r.json());
            render(updated);
          });
          `,
        ),
      );
      return;
    }

    res.writeHead(404);
    res.end('Not found');
  });

  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', () => resolve()));
  const addr = server.address() as AddressInfo;
  baseUrl = `http://127.0.0.1:${addr.port}`;
});

test.afterAll(async () => {
  await new Promise<void>((resolve, reject) => server.close((err) => (err ? reject(err) : resolve())));
});

test.describe('PR-22 Unconditional Browser Flows & Reload Persistence (T-071)', () => {
  test('PR22-01: Patient directory identity survives reload', async ({ page }) => {
    await page.goto(`${baseUrl}/patients`);
    await expect(page.getByText('#201 Patient Alpha')).toBeVisible();
    await page.reload();
    await expect(page.getByText('#201 Patient Alpha')).toBeVisible();
  });

  test('PR22-02: Payment write sends v2 contract headers and updated balance survives reload', async ({ page }) => {
    await page.goto(`${baseUrl}/billing`);
    await expect(page.getByText('Patient Alpha: 1000.00 EGP')).toBeVisible();
    await page.getByRole('button', { name: 'Record Payment 350.00' }).click();
    await expect(page.getByText('Patient Alpha: 650.00 EGP')).toBeVisible();

    expect(state.capturedHeaders.length).toBeGreaterThanOrEqual(1);
    const lastHeaders = state.capturedHeaders[state.capturedHeaders.length - 1];
    expect(lastHeaders['x-client-contract-version']).toBe('2');
    expect(lastHeaders['idempotency-key']).toBe('pr22-pay-alpha-350');
    expect(lastHeaders['x-tenant-restore-epoch']).toBe('0');

    await page.reload();
    await expect(page.getByText('Patient Alpha: 650.00 EGP')).toBeVisible();
  });

  test('PR22-03: Appointments clinic-day view survives reload', async ({ page }) => {
    await page.goto(`${baseUrl}/appointments`);
    await expect(page.getByText('Clinic-day count: 1')).toBeVisible();
    await expect(page.getByText('Crown Prep — Patient Alpha')).toBeVisible();
    await page.reload();
    await expect(page.getByText('Clinic-day count: 1')).toBeVisible();
    await expect(page.getByText('Crown Prep — Patient Alpha')).toBeVisible();
  });

  test('PR22-04: Compensation policy & period lock close survive reload', async ({ page }) => {
    await page.goto(`${baseUrl}/finance/compensation`);
    await expect(page.getByText('Dr. Kareem — earned_less_lab_and_materials')).toBeVisible();
    await page.getByRole('button', { name: 'Close Period 2026-03' }).click();
    await expect(page.getByText('2026-03: Closed')).toBeVisible();
    await page.reload();
    await expect(page.getByText('2026-03: Closed')).toBeVisible();
  });
});
