#!/usr/bin/env python3
"""1-Click Local Visual License Generator for DENTIX (Eslam signer PC only).

Runs strictly on loopback (127.0.0.1) with a per-session secret token and opens
a clean Arabic RTL browser window to turn clinic WhatsApp Request Codes (`DNTX1-...`)
into compact copy-pasteable `DLIC1-...` activation codes + `.dlic` backups + CSV ledger.
"""

from __future__ import annotations

import argparse
import csv
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
from typing import Any
from urllib.parse import parse_qs, urlparse
import webbrowser

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.local.licensing.activation_code import encode_activation_code  # noqa: E402
from backend.local.licensing.request_code import (  # noqa: E402
    decode_request_code,
    extract_request_code,
)
from local_edition.tools.sign_license import (  # noqa: E402
    _load_private_key,
    sign_license_document,
)

LEDGER_COLUMNS = [
    "issued_at",
    "license_id",
    "customer",
    "tier",
    "seats",
    "license_type",
    "updates_until",
    "expires_at",
    "installation_id",
    "dlic_file",
]


def get_default_private_key_path() -> Path:
    env_path = os.getenv("DENTIX_SIGNING_PRIVATE_KEY_PATH", "").strip()
    if env_path:
        return Path(env_path).expanduser()
    if os.name == "nt":
        return Path(r"C:\dentix-keys\dentix_signing_private.dlic.key")
    return Path.home() / "dentix-keys" / "dentix_signing_private.dlic.key"


def get_default_output_dir() -> Path:
    env_dir = os.getenv("DENTIX_LICENSES_OUT_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    if os.name == "nt":
        return Path(r"C:\dentix-releases\licenses")
    return PROJECT_ROOT / "dist-licenses"


def _sanitize_slug(customer: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f\s]+', "_", customer.strip())
    cleaned = cleaned.strip("._")
    return (cleaned[:40] or "clinic")


def _append_ledger_row(ledger_path: Path, payload: dict[str, Any], dlic_filename: str) -> None:
    write_header = not ledger_path.exists()
    encoding = "utf-8-sig" if write_header else "utf-8"
    with ledger_path.open("a", encoding=encoding, newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=LEDGER_COLUMNS)
        if write_header:
            writer.writeheader()
        writer.writerow(
            {
                "issued_at": payload["issued_at"],
                "license_id": payload["license_id"],
                "customer": payload["customer"],
                "tier": payload["tier"],
                "seats": payload["seats"],
                "license_type": payload["license_type"],
                "updates_until": payload.get("updates_until") or "",
                "expires_at": payload.get("expires_at") or "",
                "installation_id": payload["installation_id"],
                "dlic_file": dlic_filename,
            }
        )


def generate_license_bundle(
    *,
    private_key_path: Path,
    request_code_raw: str,
    customer: str,
    tier: str,
    license_type: str,
    trial_days: int = 14,
    updates_until: str | None = None,
    output_dir: Path,
) -> dict[str, Any]:
    """Sign license, save `.dlic` backup, append CSV ledger row, and format WhatsApp reply."""
    key_path = Path(private_key_path).expanduser()
    if not key_path.is_file():
        raise FileNotFoundError(f"ملف المفتاح السري غير موجود في المسار: {key_path}")

    private_key = _load_private_key(str(key_path))
    customer_clean = (customer or "").strip() or "عيادة DENTIX"
    extracted = extract_request_code(request_code_raw)
    doc = sign_license_document(
        private_key=private_key,
        request_code=extracted,
        customer=customer_clean,
        tier=tier,
        license_type=license_type,
        updates_until=updates_until or None,
        trial_days=trial_days,
    )
    activation_code = encode_activation_code(doc)
    payload = doc["payload"]

    out_dir = Path(output_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = _sanitize_slug(customer_clean)
    dlic_path = out_dir / f"{slug}_{payload['license_id']}.dlic"
    dlic_path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    ledger_path = out_dir / "issued_licenses.csv"
    _append_ledger_row(ledger_path, payload, dlic_path.name)

    tier_ar = (
        "المركز (حتى 15 مستخدم)"
        if payload["tier"] == "center"
        else "العيادة (حتى 5 مستخدمين)"
    )
    type_ar = (
        f"تجريبي ({max(trial_days, 1)} يوم)"
        if payload["license_type"] == "trial"
        else "دائم"
    )
    whatsapp_message = (
        f"مرحباً {customer_clean}، تم إصدار ترخيص DENTIX بنجاح ({tier_ar} - {type_ar}).\n"
        "انسخ كود التفعيل التالي والصقه في شاشة التفعيل داخل البرنامج واضغط (تفعيل النسخة الآن):\n\n"
        f"{activation_code}"
    )

    return {
        "activation_code": activation_code,
        "whatsapp_message": whatsapp_message,
        "dlic_path": str(dlic_path),
        "output_dir": str(out_dir),
        "ledger_path": str(ledger_path),
        "payload": payload,
    }


def _render_html(token: str) -> str:
    safe_token_js = json.dumps(token)
    return f"""<!doctype html>
<html lang="ar" dir="rtl">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>أداة تفعيل DENTIX — للمُصدر فقط</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: "Segoe UI", Tahoma, Arial, sans-serif;
      background: #f1f5f9;
      color: #0f172a;
      padding: 24px 16px 40px;
    }}
    .wrap {{ max-width: 780px; margin: 0 auto; }}
    .card {{
      background: #ffffff;
      border: 1px solid #cbd5e1;
      border-radius: 18px;
      padding: 22px 24px;
      margin-bottom: 18px;
      box-shadow: 0 2px 10px rgba(15, 23, 42, 0.04);
    }}
    .hdr {{ display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }}
    h1 {{ margin: 0; font-size: 22px; color: #0369a1; }}
    .sub {{ margin: 4px 0 0; font-size: 13px; color: #475569; }}
    label {{ display: block; font-weight: 700; font-size: 13px; margin: 14px 0 6px; }}
    input, select, textarea {{
      width: 100%;
      padding: 10px 12px;
      border: 1px solid #cbd5e1;
      border-radius: 12px;
      font-size: 13px;
      font-family: inherit;
      background: #f8fafc;
    }}
    textarea, .mono {{ font-family: Consolas, "Courier New", monospace; }}
    .grid2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }}
    @media (max-width: 640px) {{ .grid2 {{ grid-template-columns: 1fr; }} }}
    .btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      border: 0;
      border-radius: 12px;
      padding: 11px 18px;
      font-size: 14px;
      font-weight: 700;
      cursor: pointer;
    }}
    .btn-primary {{ background: #0284c7; color: #fff; width: 100%; margin-top: 16px; }}
    .btn-primary:hover {{ background: #0369a1; }}
    .btn-primary:disabled {{ opacity: 0.5; cursor: not-allowed; }}
    .btn-wa {{ background: #059669; color: #fff; }}
    .btn-wa:hover {{ background: #047857; }}
    .btn-dark {{ background: #0f172a; color: #fff; }}
    .btn-light {{ background: #e2e8f0; color: #0f172a; }}
    .btn-danger {{ background: #fee2e2; color: #b91c1c; padding: 8px 14px; font-size: 12px; }}
    .badge {{
      display: inline-block;
      margin-top: 6px;
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 700;
    }}
    .ok {{ background: #dcfce7; color: #166534; }}
    .warn {{ background: #fef3c7; color: #92400e; }}
    .err {{ background: #fee2e2; color: #b91c1c; }}
    .actions {{ display: flex; flex-wrap: wrap; gap: 10px; margin-top: 12px; }}
    .hidden {{ display: none; }}
    .meta {{ font-size: 12px; color: #475569; margin-top: 10px; line-height: 1.7; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <div class="hdr">
        <div>
          <h1>أداة إصدار التفعيل — DENTIX المحلية</h1>
          <p class="sub">تعمل محلياً على جهازك فقط — الصق رسالة العميل من واتساب واضغط إصدار</p>
        </div>
        <button type="button" id="closeBtn" class="btn btn-danger">إغلاق الأداة</button>
      </div>
      <div id="keyStatus" class="meta">جاري التحقق من المفتاح السري...</div>
    </div>

    <div class="card">
      <label for="reqInput">1. رسالة العميل أو كود الطلب (DNTX1-...)</label>
      <textarea id="reqInput" dir="ltr" rows="3" placeholder="الصق رسالة الواتساب كاملة أو كود DNTX1-... هنا"></textarea>
      <div id="inspectBadge" class="hidden"></div>

      <div class="grid2">
        <div>
          <label for="customerInput">2. اسم العيادة / العميل</label>
          <input id="customerInput" type="text" placeholder="مثال: عيادة النور لطب الأسنان" />
        </div>
        <div>
          <label for="tierSelect">3. الباقة</label>
          <select id="tierSelect">
            <option value="clinic">عيادة — Clinic (حتى 5 مستخدمين)</option>
            <option value="center">مركز — Center (حتى 15 مستخدم)</option>
          </select>
        </div>
      </div>

      <div class="grid2">
        <div>
          <label for="typeSelect">4. نوع الترخيص</label>
          <select id="typeSelect">
            <option value="perpetual">دائم — Perpetual</option>
            <option value="trial">تجريبي — Trial</option>
          </select>
        </div>
        <div id="trialWrap" class="hidden">
          <label for="trialDays">عدد أيام التجربة</label>
          <input id="trialDays" type="number" min="1" max="365" value="14" dir="ltr" />
        </div>
      </div>

      <details style="margin-top: 14px;">
        <summary style="cursor: pointer; font-size: 12px; font-weight: 700; color: #475569;">إعدادات متقدمة (مسار المفتاح ومجلد الحفظ)</summary>
        <label for="keyPath">مسار المفتاح السري (.dlic.key)</label>
        <input id="keyPath" type="text" dir="ltr" />
        <label for="outDir">مجلد حفظ ملفات .dlic وسجل المبيعات</label>
        <input id="outDir" type="text" dir="ltr" />
      </details>

      <button type="button" id="genBtn" class="btn btn-primary">إصدار كود التفعيل الآن</button>
      <div id="genError" class="hidden badge err" style="margin-top: 12px;"></div>
    </div>

    <div id="resultCard" class="card hidden">
      <h2 style="margin: 0 0 8px; font-size: 17px; color: #166534;">تم الإصدار بنجاح ✅</h2>
      <label for="waMsgOut">رسالة واتساب جاهزة للعميل:</label>
      <textarea id="waMsgOut" rows="5" readonly></textarea>
      <label for="codeOut">كود التفعيل فقط (DLIC1-...):</label>
      <textarea id="codeOut" dir="ltr" rows="3" readonly></textarea>
      <div class="actions">
        <button type="button" id="copyWaBtn" class="btn btn-wa">نسخ رسالة الواتساب بالكامل</button>
        <button type="button" id="copyCodeBtn" class="btn btn-dark">نسخ الكود فقط</button>
        <button type="button" id="openFolderBtn" class="btn btn-light">فتح مجلد الحفظ</button>
      </div>
      <div id="savedMeta" class="meta"></div>
    </div>
  </div>

  <script>
    const TOKEN = {safe_token_js};
    const headers = () => ({{ 'Content-Type': 'application/json', 'X-Signer-Token': TOKEN }});

    const reqInput = document.getElementById('reqInput');
    const inspectBadge = document.getElementById('inspectBadge');
    const customerInput = document.getElementById('customerInput');
    const tierSelect = document.getElementById('tierSelect');
    const typeSelect = document.getElementById('typeSelect');
    const trialWrap = document.getElementById('trialWrap');
    const trialDays = document.getElementById('trialDays');
    const keyPath = document.getElementById('keyPath');
    const outDir = document.getElementById('outDir');
    const keyStatus = document.getElementById('keyStatus');
    const genBtn = document.getElementById('genBtn');
    const genError = document.getElementById('genError');
    const resultCard = document.getElementById('resultCard');
    const waMsgOut = document.getElementById('waMsgOut');
    const codeOut = document.getElementById('codeOut');
    const savedMeta = document.getElementById('savedMeta');

    async function loadConfig() {{
      const res = await fetch('/api/config', {{ headers: {{ 'X-Signer-Token': TOKEN }} }});
      const data = await res.json();
      keyPath.value = data.private_key_path || '';
      outDir.value = data.output_dir || '';
      keyStatus.textContent = '';
      const span = document.createElement('span');
      span.className = 'badge ' + (data.key_exists ? 'ok' : 'err');
      span.textContent = data.key_exists
        ? 'المفتاح السري جاهز: ' + data.private_key_path
        : 'تنبيه: المفتاح السري غير موجود في ' + data.private_key_path;
      keyStatus.appendChild(span);
    }}

    let inspectTimer = null;
    reqInput.addEventListener('input', () => {{
      clearTimeout(inspectTimer);
      const raw = reqInput.value.trim();
      if (!raw) {{
        inspectBadge.className = 'hidden';
        return;
      }}
      inspectTimer = setTimeout(async () => {{
        const res = await fetch('/api/inspect-request', {{
          method: 'POST',
          headers: headers(),
          body: JSON.stringify({{ request_code: raw }}),
        }});
        const data = await res.json();
        inspectBadge.className = 'badge ' + (data.valid ? 'ok' : 'warn');
        inspectBadge.textContent = data.valid
          ? 'كود جهاز صحيح — Installation ID: ' + data.installation_id
          : (data.error || 'تأكد من لصق كود الطلب كاملاً');
      }}, 200);
    }});

    typeSelect.addEventListener('change', () => {{
      trialWrap.classList.toggle('hidden', typeSelect.value !== 'trial');
    }});

    genBtn.addEventListener('click', async () => {{
      genError.className = 'hidden';
      genBtn.disabled = true;
      genBtn.textContent = 'جاري الإصدار...';
      try {{
        const res = await fetch('/api/generate', {{
          method: 'POST',
          headers: headers(),
          body: JSON.stringify({{
            request_code: reqInput.value,
            customer: customerInput.value,
            tier: tierSelect.value,
            license_type: typeSelect.value,
            trial_days: Number(trialDays.value || 14),
            private_key_path: keyPath.value,
            output_dir: outDir.value,
          }}),
        }});
        const data = await res.json();
        if (!res.ok) {{
          throw new Error(data.error || 'فشل إصدار الترخيص');
        }}
        waMsgOut.value = data.whatsapp_message;
        codeOut.value = data.activation_code;
        savedMeta.textContent = 'تم حفظ نسخة احتياطية .dlic في: ' + data.dlic_path + ' | سجل التراخيص: ' + data.ledger_path;
        resultCard.classList.remove('hidden');
      }} catch (err) {{
        genError.textContent = err.message || 'حدث خطأ غير متوقع';
        genError.className = 'badge err';
      }} finally {{
        genBtn.disabled = false;
        genBtn.textContent = 'إصدار كود التفعيل الآن';
      }}
    }});

    async function copyText(btn, text, origLabel) {{
      await navigator.clipboard.writeText(text);
      btn.textContent = 'تم النسخ ✅';
      setTimeout(() => {{ btn.textContent = origLabel; }}, 1800);
    }}

    document.getElementById('copyWaBtn').addEventListener('click', (e) =>
      copyText(e.currentTarget, waMsgOut.value, 'نسخ رسالة الواتساب بالكامل')
    );
    document.getElementById('copyCodeBtn').addEventListener('click', (e) =>
      copyText(e.currentTarget, codeOut.value, 'نسخ الكود فقط')
    );
    document.getElementById('openFolderBtn').addEventListener('click', async () => {{
      await fetch('/api/open-folder', {{
        method: 'POST',
        headers: headers(),
        body: JSON.stringify({{ output_dir: outDir.value }}),
      }});
    }});
    document.getElementById('closeBtn').addEventListener('click', async () => {{
      try {{
        await fetch('/api/shutdown', {{ method: 'POST', headers: {{ 'X-Signer-Token': TOKEN }} }});
      }} finally {{
        document.body.innerHTML = '<div style="font-family: Tahoma, sans-serif; text-align: center; padding: 60px; direction: rtl;"><h2>تم إغلاق أداة التفعيل بأمان</h2><p>يمكنك إغلاق هذه النافذة الآن.</p></div>';
      }}
    }});

    loadConfig();
  </script>
</body>
</html>
"""


def create_server(
    *,
    default_key_path: Path | None = None,
    default_output_dir: Path | None = None,
    token: str | None = None,
    port: int = 0,
) -> tuple[ThreadingHTTPServer, str]:
    """Build a loopback-only HTTP server protected by a per-session secret token."""
    session_token = token or secrets.token_urlsafe(24)
    key_path = Path(default_key_path) if default_key_path else get_default_private_key_path()
    out_dir = Path(default_output_dir) if default_output_dir else get_default_output_dir()
    html_bytes = _render_html(session_token).encode("utf-8")

    class SignerHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            del format, args

        def _send_bytes(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, data: dict[str, Any]) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self._send_bytes(status, "application/json; charset=utf-8", raw)

        def _check_header_token(self) -> bool:
            supplied = self.headers.get("X-Signer-Token", "")
            return bool(supplied) and hmac.compare_digest(supplied, session_token)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0 or length > 65536:
                raise ValueError("طلب غير صالح")
            raw = self.rfile.read(length)
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("بيانات الطلب غير صالحة")
            return parsed

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/":
                qs = parse_qs(parsed.query)
                supplied = (qs.get("token") or [""])[0]
                if not supplied or not hmac.compare_digest(supplied, session_token):
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
                    return
                self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", html_bytes)
                return

            if parsed.path == "/api/config":
                if not self._check_header_token():
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "private_key_path": str(key_path),
                        "key_exists": key_path.is_file(),
                        "output_dir": str(out_dir),
                    },
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            if not self._check_header_token():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
                return

            parsed = urlparse(self.path)
            if parsed.path == "/api/shutdown":
                self._send_json(HTTPStatus.OK, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return

            try:
                body = self._read_json_body()
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if parsed.path == "/api/inspect-request":
                try:
                    extracted = extract_request_code(str(body.get("request_code") or ""))
                    decoded = decode_request_code(extracted)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "valid": True,
                            "request_code": extracted,
                            "installation_id": decoded.installation_id,
                        },
                    )
                except Exception:
                    self._send_json(
                        HTTPStatus.OK,
                        {"valid": False, "error": "تأكد من لصق كود DNTX1-... كاملاً وبشكل صحيح"},
                    )
                return

            if parsed.path == "/api/generate":
                try:
                    target_key = Path(str(body.get("private_key_path") or key_path))
                    target_out = Path(str(body.get("output_dir") or out_dir))
                    result = generate_license_bundle(
                        private_key_path=target_key,
                        request_code_raw=str(body.get("request_code") or ""),
                        customer=str(body.get("customer") or ""),
                        tier=str(body.get("tier") or "clinic"),
                        license_type=str(body.get("license_type") or "perpetual"),
                        trial_days=int(body.get("trial_days") or 14),
                        output_dir=target_out,
                    )
                    self._send_json(HTTPStatus.OK, result)
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if parsed.path == "/api/open-folder":
                target = Path(str(body.get("output_dir") or out_dir)).expanduser()
                target.mkdir(parents=True, exist_ok=True)
                if os.name == "nt" and hasattr(os, "startfile"):
                    os.startfile(str(target))  # type: ignore[attr-defined]
                self._send_json(HTTPStatus.OK, {"opened": str(target)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    server = ThreadingHTTPServer(("127.0.0.1", port), SignerHandler)
    return server, session_token


def _open_app_window(url: str) -> None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    if os.name == "nt":
        for exe in candidates:
            if Path(exe).is_file():
                subprocess.Popen([exe, f"--app={url}"])
                return
    webbrowser.open(url)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DENTIX Local License Generator UI")
    parser.add_argument("--private-key", type=Path, default=None)
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)

    server, token = create_server(
        default_key_path=args.private_key,
        default_output_dir=args.output_dir,
        port=args.port,
    )
    bound_port = server.server_address[1]
    url = f"http://127.0.0.1:{bound_port}/?token={token}"
    print(f"DENTIX License Generator running at: {url}")
    if not args.no_browser:
        _open_app_window(url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
