"""OAuth callback resolves tenant through restricted PostgreSQL, not user input."""
import uuid

import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from backend import models
from backend.auth import create_access_token
from backend.database import AsyncSessionLocal, RlsContext
from backend.main import app


@pytest.mark.asyncio
async def test_oauth_callback_browser_binding_and_separate_tenant_folders(monkeypatch):
    from backend.routers import clinic_google
    monkeypatch.setenv('FRONTEND_URL', 'https://frontend.example.test')
    monkeypatch.setenv('DENTIX_INSTALLATION_ID', 'synthetic-installation')
    monkeypatch.setattr('backend.services.clinic_google_attempts.authorization_url', lambda **kwargs: kwargs['state'])
    monkeypatch.setattr(clinic_google, 'exchange_and_verify', lambda **kwargs: {'sub': 'same-account', 'email': 'synthetic@example.test', 'refresh_token': 'synthetic-refresh'})
    class FakeProvider:
        def __init__(self, token):
            assert token == 'synthetic-refresh'
        def reserve_ids(self, count):
            return [uuid.uuid4().hex for _ in range(count)]
        def ensure_folder(self, **kwargs):
            return kwargs['folder_id']
    monkeypatch.setattr(clinic_google, 'ClinicDriveProvider', FakeProvider)
    suffix = uuid.uuid4().hex
    async with AsyncSessionLocal(context=RlsContext(tenant_id=None)) as session:
        async with session.bypass_rls() as db:
            tenants = [models.Tenant(name='OAuth Clinic A'), models.Tenant(name='OAuth Clinic B')]
            db.add_all(tenants)
            await db.flush()
            users = [models.User(tenant_id=t.id, username=f'oauth_{suffix}_{i}', email=f'{suffix}_{i}@example.com', hashed_password='synthetic', role='admin', is_active=True) for i, t in enumerate(tenants)]
            db.add_all(users)
            await db.commit()
            identities = [(u.id, u.username, u.tenant_id) for u in users]
    transport = ASGITransport(app=app)
    for user_id, username, tenant_id in identities:
        jwt = create_access_token(data={'sub': username, 'tenant_id': tenant_id, 'role': 'admin'})
        async with AsyncClient(transport=transport, base_url='http://test') as client:
            start = await client.get('/api/v1/settings/drive/auth', headers={'Authorization': f'Bearer {jwt}'})
            assert start.status_code == 200, start.text
            state = start.json()['data']['url']
            async with AsyncClient(transport=transport, base_url='http://test') as wrong_browser:
                denied = await wrong_browser.get('/api/v1/settings/drive/callback', params={'state': state, 'code': 'synthetic-code'})
                assert 'backup_status=error' in denied.headers['location']
            response = await client.get('/api/v1/settings/drive/callback', params={'state': state, 'code': 'synthetic-code'})
            assert 'backup_status=success' in response.headers['location']
            replay = await client.get('/api/v1/settings/drive/callback', params={'state': state, 'code': 'synthetic-code'})
            assert 'backup_status=error' in replay.headers['location']
    _, username, tenant_id = identities[0]
    jwt = create_access_token(data={'sub': username, 'tenant_id': tenant_id, 'role': 'admin'})
    async with AsyncClient(transport=transport, base_url='http://test') as client:
        disconnected = await client.delete('/api/v1/settings/drive/connection', headers={'Authorization': f'Bearer {jwt}'})
        assert disconnected.status_code == 200
    async with AsyncSessionLocal(context=RlsContext(tenant_id=None)) as session:
        async with session.bypass_rls() as db:
            rows = (await db.execute(select(models.Tenant).where(models.Tenant.id.in_([row[2] for row in identities])))).scalars().all()
            assert len(rows) == 2 and all(row.google_account_sub == 'same-account' for row in rows)
            assert len({row.google_root_folder_id for row in rows}) == 2
            assert len({row.google_backup_folder_id for row in rows}) == 2
            assert len({row.google_image_folder_id for row in rows}) == 2
            by_id = {row.id: row for row in rows}
            assert by_id[identities[0][2]].google_refresh_token is None
            assert by_id[identities[1][2]].google_refresh_token == 'synthetic-refresh'


@pytest.fixture
def diagnostic_encryption_key(monkeypatch):
    # The backend PostgreSQL smoke job does not set ENCRYPTION_KEY.
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))


@pytest.mark.asyncio
async def test_super_admin_diagnostics_scoped_read_only_and_callback_safety(monkeypatch, diagnostic_encryption_key):
    import hashlib

    from backend.routers import clinic_google
    from backend.services import integration_diagnostics as diag

    for key, value in {
        "FRONTEND_URL": "https://frontend.example.test",
        "DENTIX_INSTALLATION_ID": "synthetic-installation",
        "GOOGLE_CLIENT_ID": "synthetic-client",
        "GOOGLE_CLIENT_SECRET": "hidden-secret",
        "GOOGLE_REDIRECT_URI": "https://frontend.example.test/api/v1/settings/drive/callback",
    }.items():
        monkeypatch.setenv(key, value)
    suffix = uuid.uuid4().hex
    async with AsyncSessionLocal(context=RlsContext(tenant_id=None)) as session:
        async with session.bypass_rls() as db:
            a = models.Tenant(name="Diagnostic A", google_connection_status="connected",
                              google_refresh_token="hidden-refresh", google_account_sub="hidden-sub",
                              google_root_folder_id="root-id", google_backup_folder_id="backup-id",
                              google_image_folder_id="image-id")
            b = models.Tenant(name="Diagnostic B")
            db.add_all([a, b])
            await db.flush()
            admin = models.User(tenant_id=None, role="super_admin", username="su_" + suffix,
                                email=suffix + "@example.test", is_active=True, hashed_password="synthetic")
            owner = models.User(tenant_id=b.id, role="admin", username="owner_" + suffix,
                                email="a" + suffix + "@example.test", is_active=True, hashed_password="synthetic")
            db.add_all([admin, owner])
            await db.commit()
            first, second = a.id, b.id

    def headers(user):
        jwt = create_access_token(data={"sub": user.username, "tenant_id": user.tenant_id, "role": user.role})
        return {"Authorization": f"Bearer {jwt}"}

    seen = []
    class ReadOnly:
        def __init__(self, token, **kwargs):
            assert token == "hidden-refresh"

        def get_metadata(self, folder, **kwargs):
            seen.append(folder)
            return {"id": folder, "mimeType": "application/vnd.google-apps.folder", "parents": ["root-id"],
                    "appProperties": {"dentix_tenant": str(first if len(seen) <= 3 else second),
                                      "dentix_installation": "synthetic-installation",
                                      "dentix_account": hashlib.sha256(b"hidden-sub").hexdigest(),
                                      "dentix_kind": {"root-id": "root", "backup-id": "backups", "image-id": "images"}[folder]}}

    def reject(**kwargs):
        raise ValueError("hidden-provider-exception")

    monkeypatch.setattr(diag, "ClinicDriveProvider", ReadOnly)
    monkeypatch.setattr("backend.services.clinic_google_attempts.authorization_url", lambda **kw: kw["state"])
    monkeypatch.setattr(clinic_google, "exchange_and_verify", reject)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        base = "/api/v1/admin/system/diagnostics/"
        start = await client.get("/api/v1/settings/backup/auth", headers=headers(owner))
        state = start.json()["data"]["url"]
        failure = await client.get("/api/v1/settings/backup/callback", params={"state": state, "code": "hidden-code"})
        assert "backup_status=error" in failure.headers["location"]
        assert (await client.get(base + str(first), headers=headers(owner))).status_code == 403
        history = await client.get(base + str(second), headers=headers(admin))
        assert [x["reason"] for x in history.json()["data"]["errors"]] == ["oauth_exchange"]
        assert "hidden-" not in history.text
        another = await client.get("/api/v1/settings/backup/auth", headers=headers(owner))
        denied = await client.get("/api/v1/settings/backup/callback", params={
            "state": another.json()["data"]["url"], "error": "access_denied",
        })
        assert "backup_status=error" in denied.headers["location"]
        recent = await client.get(base + str(second), headers=headers(admin))
        assert recent.json()["data"]["errors"][0]["reason"] == "oauth_consent"
        check = await client.get(base + str(first), headers=headers(admin))
        assert check.json()["data"]["errors"] == [] and seen == []
        assert check.json()["data"]["drive"]["connection"]["ready"] is True
        assert "hidden-" not in check.text
        probe = await client.post(base + str(first) + "/drive", headers=headers(admin))
        assert probe.json()["data"]["ok"] is True
        assert seen == ["root-id", "backup-id", "image-id"]
        mismatch = await client.post(base + str(first) + "/drive", headers=headers(admin))
        assert mismatch.json()["data"]["reason"] == "drive_permission"
        assert "hidden-" not in mismatch.text
        async with diag.clinic_session(first) as db:
            stored = (await db.execute(select(models.Tenant).where(models.Tenant.id == first))).scalar_one()
            assert stored.google_refresh_token == "hidden-refresh" and stored.google_connection_status == "connected"
            assert stored.google_connection_generation == 0
            assert not (await db.execute(select(models.AuditLog.id).where(
                models.AuditLog.tenant_id == second))).first()


@pytest.mark.asyncio
async def test_platform_ai_probe_uses_real_gateway_with_synthetic_transport(monkeypatch, tmp_path, diagnostic_encryption_key):
    import json
    from httpx import AsyncHTTPTransport, Response
    from backend.routers.admin_system import _ai_gates
    from backend.services.integration_diagnostics import inspect_clinic
    from backend.tests.provider_profile_test_helper import configure_synthetic_provider_env

    suffix = uuid.uuid4().hex
    async with AsyncSessionLocal(context=RlsContext(tenant_id=None)) as session:
        async with session.bypass_rls() as db:
            tenant = models.Tenant(name="Do not transmit this clinic name")
            actor = models.User(tenant_id=None, role="super_admin", username="su_" + suffix,
                                email=suffix + "@example.test", is_active=True, hashed_password="synthetic")
            db.add_all([tenant, actor])
            await db.commit()
    configure_synthetic_provider_env(monkeypatch, tmp_path, account_ref="org_test_" + suffix)
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    monkeypatch.setenv("AI_GLOBAL_DISABLE", "false")
    monkeypatch.setenv("AI_READ_ONLY", "false")
    sent = []

    async def transport(self, request):
        sent.append(json.loads(request.content))
        return Response(200, request=request, json={
            "id": "test", "object": "chat.completion", "created": 1, "model": "openai/gpt-oss-20b",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": '{"status":"ok"}'}}],
            "usage": {"prompt_tokens": 15, "completion_tokens": 8, "total_tokens": 23},
        })

    monkeypatch.setattr(AsyncHTTPTransport, "handle_async_request", transport)
    result = await inspect_clinic(tenant.id, actor, _ai_gates(), "ai")
    assert result["ok"], result["reason"]
    assert len(sent) == 1
    assert sent[0]["messages"] == [{"role": "user", "content": 'Reply only with the JSON object {"status":"ok"}.'}]
    assert "tools" not in sent[0]
