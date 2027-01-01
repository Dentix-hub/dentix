"""Per-browser Google OAuth state and provider-scope regressions."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import select

from backend import models
from backend.services.clinic_google_attempts import start_google_attempt, consume_google_attempt
from backend.services.clinic_google_oauth import GoogleConnectionError


@pytest.mark.asyncio
async def test_attempt_is_browser_bound_single_use_and_rechecks_role(async_db_session, admin_user):
    admin_user = await async_db_session.get(models.User, admin_user.id)
    with patch('backend.services.clinic_google_attempts.authorization_url', side_effect=lambda **kwargs: kwargs['state']):
        state, browser = await start_google_attempt(async_db_session, user=admin_user)
        attempt = (await async_db_session.execute(select(models.GoogleOAuthAttempt).where(models.GoogleOAuthAttempt.user_id == admin_user.id))).scalar_one()
        with pytest.raises(GoogleConnectionError):
            await consume_google_attempt(async_db_session, tenant_id=admin_user.tenant_id, attempt_id=attempt.id, state=state, browser_secret='different-browser')
        details = await consume_google_attempt(async_db_session, tenant_id=admin_user.tenant_id, attempt_id=attempt.id, state=state, browser_secret=browser)
        assert details['user_id'] == admin_user.id and details['verifier']
        with pytest.raises(GoogleConnectionError):
            await consume_google_attempt(async_db_session, tenant_id=admin_user.tenant_id, attempt_id=attempt.id, state=state, browser_secret=browser)
        state2, browser2 = await start_google_attempt(async_db_session, user=admin_user, browser_secret=browser)
        attempt2 = (await async_db_session.execute(select(models.GoogleOAuthAttempt).where(models.GoogleOAuthAttempt.state_digest != attempt.state_digest))).scalar_one()
        admin_user.role = 'doctor'
        async_db_session.add(admin_user)
        await async_db_session.commit()
        with pytest.raises(GoogleConnectionError):
            await consume_google_attempt(async_db_session, tenant_id=admin_user.tenant_id, attempt_id=attempt2.id, state=state2, browser_secret=browser2)


@pytest.mark.asyncio
async def test_expired_state_and_other_tenant_are_rejected(async_db_session, admin_user):
    admin_user = await async_db_session.get(models.User, admin_user.id)
    with patch('backend.services.clinic_google_attempts.authorization_url', side_effect=lambda **kwargs: kwargs['state']):
        state, browser = await start_google_attempt(async_db_session, user=admin_user)
        attempt = (await async_db_session.execute(select(models.GoogleOAuthAttempt))).scalar_one()
        with pytest.raises(GoogleConnectionError):
            await consume_google_attempt(async_db_session, tenant_id=admin_user.tenant_id + 1000, attempt_id=attempt.id, state=state, browser_secret=browser)
        attempt.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await async_db_session.commit()
        with pytest.raises(GoogleConnectionError):
            await consume_google_attempt(async_db_session, tenant_id=admin_user.tenant_id, attempt_id=attempt.id, state=state, browser_secret=browser)


def test_provider_requires_offline_token_exact_scopes_and_nonce(monkeypatch):
    from types import SimpleNamespace
    from backend.services import clinic_google_oauth as oauth
    nonce = 'synthetic-nonce'
    class FakeFlow:
        credentials = SimpleNamespace(refresh_token='synthetic-refresh')
        def fetch_token(self, **kwargs):
            assert kwargs['timeout'] == 9
            # OAuthlib SDK returns a list, not a string
            return {'scope': ['openid', 'email', oauth.DRIVE_SCOPE], 'id_token': 'synthetic-id-token'}
    monkeypatch.setattr(oauth, 'oauth_config', lambda: ({'web': {'client_id': 'synthetic-client'}}, 'https://example.test/callback', 9))
    monkeypatch.setattr(oauth, '_flow', lambda _: FakeFlow())
    monkeypatch.setattr(oauth.id_token, 'verify_oauth2_token', lambda *args, **kwargs: {'iss': 'https://accounts.google.com', 'sub': 'stable-sub', 'nonce': nonce, 'email': 'synthetic@example.test'})
    result = oauth.exchange_and_verify(code='synthetic-code', verifier='synthetic-verifier', nonce_digest=oauth.digest(nonce))
    assert result['sub'] == 'stable-sub' and result['refresh_token'] == 'synthetic-refresh'

    # Test EMAIL_SCOPE normalization
    class EmailScopeFlow(FakeFlow):
        def fetch_token(self, **kwargs):
            return {'scope': ['openid', oauth.EMAIL_SCOPE, oauth.DRIVE_SCOPE], 'id_token': 'synthetic-id-token'}
    monkeypatch.setattr(oauth, '_flow', lambda _: EmailScopeFlow())
    res_email = oauth.exchange_and_verify(code='synthetic-code', verifier='synthetic-verifier', nonce_digest=oauth.digest(nonce))
    assert res_email['sub'] == 'stable-sub'

    # Test string representation
    class StringScopeFlow(FakeFlow):
        def fetch_token(self, **kwargs):
            return {'scope': f'openid {oauth.EMAIL_SCOPE} {oauth.DRIVE_SCOPE}', 'id_token': 'synthetic-id-token'}
    monkeypatch.setattr(oauth, '_flow', lambda _: StringScopeFlow())
    assert oauth.exchange_and_verify(code='synthetic-code', verifier='synthetic-verifier', nonce_digest=oauth.digest(nonce))['sub'] == 'stable-sub'

    # Test missing scopes
    class MissingScopeFlow(FakeFlow):
        def fetch_token(self, **kwargs):
            return {'scope': ['openid', 'email'], 'id_token': 'synthetic-id-token'}
    monkeypatch.setattr(oauth, '_flow', lambda _: MissingScopeFlow())
    with pytest.raises(GoogleConnectionError):
        oauth.exchange_and_verify(code='synthetic-code', verifier='synthetic-verifier', nonce_digest=oauth.digest(nonce))

    # Test malformed scope types
    for malformed in [None, 12345, ['openid', None], {'scope': 'openid'}]:
        class MalformedScopeFlow(FakeFlow):
            def fetch_token(self, **kwargs):
                return {'scope': malformed, 'id_token': 'synthetic-id-token'}
        monkeypatch.setattr(oauth, '_flow', lambda _: MalformedScopeFlow())
        with pytest.raises(GoogleConnectionError):
            oauth.exchange_and_verify(code='synthetic-code', verifier='synthetic-verifier', nonce_digest=oauth.digest(nonce))

    with pytest.raises(GoogleConnectionError):
        oauth.exchange_and_verify(code='synthetic-code', verifier='synthetic-verifier', nonce_digest=oauth.digest('wrong'))
    class BroadFlow(FakeFlow):
        def fetch_token(self, **kwargs):
            return {'scope': ['openid', 'email', oauth.DRIVE_SCOPE, 'https://www.googleapis.com/auth/drive'], 'id_token': 'synthetic-id-token'}
    monkeypatch.setattr(oauth, '_flow', lambda _: BroadFlow())
    with pytest.raises(GoogleConnectionError):
        oauth.exchange_and_verify(code='synthetic-code', verifier='synthetic-verifier', nonce_digest=oauth.digest(nonce))
    class NoRefreshFlow(FakeFlow):
        credentials = SimpleNamespace(refresh_token=None)
    monkeypatch.setattr(oauth, '_flow', lambda _: NoRefreshFlow())
    with pytest.raises(GoogleConnectionError):
        oauth.exchange_and_verify(code='synthetic-code', verifier='synthetic-verifier', nonce_digest=oauth.digest(nonce))


def test_oauthlib_compliance_hook_normalizes_email_scope():
    import json
    import requests
    from backend.services import clinic_google_oauth as oauth
    hook = oauth._normalize_access_token_response

    resp = requests.Response()
    resp.status_code = 200
    resp.headers['content-type'] = 'application/json'
    resp.encoding = 'utf-8'
    body = {
        'access_token': 'synthetic-token',
        'token_type': 'Bearer',
        'scope': f'{oauth.DRIVE_SCOPE} openid {oauth.EMAIL_SCOPE}'
    }
    resp._content = json.dumps(body).encode('utf-8')
    modified = hook(resp)
    assert json.loads(modified.text)['scope'] == f'{oauth.DRIVE_SCOPE} openid email'

    # List scope variant
    body['scope'] = [oauth.DRIVE_SCOPE, 'openid', oauth.EMAIL_SCOPE]
    resp._content = json.dumps(body).encode('utf-8')
    modified2 = hook(resp)
    assert json.loads(modified2.text)['scope'] == [oauth.DRIVE_SCOPE, 'openid', 'email']


@pytest.mark.asyncio
async def test_folder_reservations_survive_failure_without_losing_connection(async_db_session, admin_user, monkeypatch):
    import uuid
    from backend.services.clinic_google_connection import finish_google_connection
    monkeypatch.setenv('DENTIX_INSTALLATION_ID', 'synthetic-installation')
    monkeypatch.setattr('backend.services.clinic_google_attempts.authorization_url', lambda **kwargs: kwargs['state'])
    class Provider:
        def __init__(self):
            self.fail_once = True
            self.created = []
            self.reservations = []
        def reserve_ids(self, count):
            ids = [uuid.uuid4().hex for _ in range(count)]
            self.reservations.append(ids)
            return ids
        def ensure_folder(self, **kwargs):
            self.created.append(kwargs['folder_id'])
            if kwargs['kind'] == 'backups' and self.fail_once:
                self.fail_once = False
                raise RuntimeError('synthetic outage')
    provider = Provider()
    local_admin = await async_db_session.get(models.User, admin_user.id)
    tenant = await async_db_session.get(models.Tenant, admin_user.tenant_id)
    tenant.google_refresh_token = 'healthy-old-token'
    tenant.google_account_sub = 'same-account'
    tenant.google_connection_status = 'connected'
    await async_db_session.commit()
    state, browser = await start_google_attempt(async_db_session, user=local_admin)
    attempt = (await async_db_session.execute(select(models.GoogleOAuthAttempt).where(models.GoogleOAuthAttempt.user_id == local_admin.id))).scalar_one()
    details = await consume_google_attempt(async_db_session, tenant_id=tenant.id, attempt_id=attempt.id, state=state, browser_secret=browser)
    identity = {'sub': 'same-account', 'email': 'synthetic@example.test', 'refresh_token': 'new-token'}
    with pytest.raises(RuntimeError):
        await finish_google_connection(details=details, identity=identity, provider=provider)
    await async_db_session.refresh(tenant)
    assert tenant.google_refresh_token == 'healthy-old-token'
    state2, _ = await start_google_attempt(async_db_session, user=local_admin, browser_secret=browser)
    attempt2 = (await async_db_session.execute(select(models.GoogleOAuthAttempt).where(models.GoogleOAuthAttempt.state_digest != attempt.state_digest))).scalar_one()
    details2 = await consume_google_attempt(async_db_session, tenant_id=tenant.id, attempt_id=attempt2.id, state=state2, browser_secret=browser)
    await finish_google_connection(details=details2, identity=identity, provider=provider)
    await async_db_session.refresh(tenant)
    assert tenant.google_refresh_token == 'new-token'
    assert [tenant.google_root_folder_id, tenant.google_backup_folder_id, tenant.google_image_folder_id] == provider.reservations[0]
    assert tenant.google_connection_generation == 1


def test_drive_error_classification_and_clinic_credentials_ignore_service_accounts(monkeypatch):
    import json
    import httplib2
    from googleapiclient.errors import HttpError
    from backend.services import clinic_drive_provider as provider
    monkeypatch.setenv('GOOGLE_SERVICE_ACCOUNT_JSON', '{"type":"synthetic"}')
    monkeypatch.setattr(provider, 'oauth_config', lambda: ({'web': {'client_id': 'id', 'client_secret': 'secret', 'token_uri': 'https://example.test/token'}}, 'https://example.test/callback', 7))
    captured = {}
    def fake_build(*args, **kwargs):
        captured['http'] = kwargs['http']
        return object()
    monkeypatch.setattr(provider, 'build', fake_build)
    provider.ClinicDriveProvider('clinic-user-token')
    assert captured['http'].credentials.refresh_token == 'clinic-user-token'
    assert captured['http'].http.timeout == 7
    def error(status, reason):
        body = json.dumps({'error': {'errors': [{'reason': reason}]}}).encode()
        return HttpError(httplib2.Response({'status': str(status)}), body)
    assert provider.classify_error(error(403, 'storageQuotaExceeded')) == 'quota'
    assert provider.classify_error(error(403, 'rateLimitExceeded')) == 'rate_limit'
    assert provider.classify_error(error(403, 'insufficientFilePermissions')) == 'permission'
    assert provider.classify_error(error(401, 'authError')) == 'reconnect'
    assert provider.classify_error(error(503, 'backendError')) == 'transient'


@pytest.mark.asyncio
async def test_stale_provider_failure_cannot_invalidate_reconnected_account(async_db_session, admin_user):
    from backend.services.clinic_google_connection import mark_needs_reconnect
    tenant = await async_db_session.get(models.Tenant, admin_user.tenant_id)
    tenant.google_connection_status = 'connected'
    tenant.google_connection_generation = 8
    await async_db_session.commit()
    assert not await mark_needs_reconnect(async_db_session, tenant_id=tenant.id, generation=7)
    await async_db_session.refresh(tenant)
    assert tenant.google_connection_status == 'connected' and tenant.google_connection_generation == 8
    assert await mark_needs_reconnect(async_db_session, tenant_id=tenant.id, generation=8)
    await async_db_session.refresh(tenant)
    assert tenant.google_connection_status == 'needs_reconnect' and tenant.google_connection_generation == 9


def test_drive_backup_metadata_rejects_cross_tenant_and_wrong_folder():
    from types import SimpleNamespace
    from backend.services.clinic_drive_provider import ClinicDriveProvider, DriveFailure
    class Request:
        def __init__(self, value):
            self.value = value
        def execute(self, **kwargs):
            return self.value
    class Files:
        def __init__(self, value):
            self.value = value
        def get(self, **kwargs):
            return Request(self.value)
    meta = {'id': 'file', 'parents': ['folder-a'], 'trashed': False, 'sha256Checksum': 'digest',
            'appProperties': {'dentix_tenant': '7', 'dentix_installation': 'env', 'dentix_kind': 'backup', 'dentix_sha256': 'digest'}}
    provider = ClinicDriveProvider.__new__(ClinicDriveProvider)
    provider.service = SimpleNamespace(files=lambda: Files(meta))
    assert provider.verify_backup(file_id='file', folder_id='folder-a', tenant_id=7, installation_id='env', digest='digest') == meta
    with pytest.raises(DriveFailure):
        provider.verify_backup(file_id='file', folder_id='folder-b', tenant_id=7, installation_id='env')
    with pytest.raises(DriveFailure):
        provider.verify_backup(file_id='file', folder_id='folder-a', tenant_id=8, installation_id='env')
    with pytest.raises(DriveFailure):
        provider.verify_backup(file_id='file', folder_id='folder-a', tenant_id=7, installation_id='other-env')


def test_drive_backup_listing_checks_folder_metadata_and_pagination():
    from types import SimpleNamespace
    from backend.services.clinic_drive_provider import ClinicDriveProvider, DriveFailure
    calls = []
    class Request:
        def execute(self, **kwargs):
            return {'files': [{'id': 'file', 'parents': ['folder'], 'appProperties': {
                'dentix_tenant': '7', 'dentix_installation': 'env', 'dentix_kind': 'backup'}}], 'nextPageToken': 'next'}
    class Files:
        def list(self, **kwargs):
            calls.append(kwargs)
            return Request()
    provider = ClinicDriveProvider.__new__(ClinicDriveProvider)
    provider.service = SimpleNamespace(files=lambda: Files())
    files, next_page = provider.list_backups(folder_id='folder', tenant_id=7, installation_id='env', page_token='previous')
    assert files[0]['id'] == 'file' and next_page == 'next'
    assert calls[0]['pageToken'] == 'previous'
    with pytest.raises(DriveFailure):
        provider.list_backups(folder_id='other-folder', tenant_id=7, installation_id='env')


@pytest.mark.parametrize("status,reason,expected", [
    (403, "storageQuotaExceeded", "quota"),
    (403, "insufficientFilePermissions", "permission"),
    (401, "authError", "reconnect"),
    (409, "conflict", "conflict"),
    (404, "notFound", "not_found"),
])
def test_folder_creation_failure_survives_missing_metadata(monkeypatch, status, reason, expected):
    import json
    from unittest.mock import Mock

    import httplib2
    from googleapiclient.errors import HttpError

    from backend.services import clinic_drive_provider as drive

    def error(code, name):
        body = json.dumps({"error": {"errors": [{"reason": name}]}}).encode()
        return HttpError(httplib2.Response({"status": str(code)}), body)

    service = Mock()
    files = service.files.return_value
    files.get.return_value.execute.side_effect = error(404, "notFound")
    files.create.return_value.execute.side_effect = error(status, reason)
    config = {"web": {"client_id": "id", "client_secret": "fake", "token_uri": "https://example.test/token"}}
    monkeypatch.setattr(drive, "oauth_config", lambda: (config, "https://example.test/callback", 7))
    monkeypatch.setattr(drive, "build", lambda *args, **kwargs: service)
    provider = drive.ClinicDriveProvider("synthetic")
    params = dict(folder_id="reserved", name="DENTIX", parent_id=None, tenant_id=1,
                  installation_id="synthetic", account_sub="account", kind="root")
    with pytest.raises(drive.DriveFailure) as failure:
        provider.ensure_folder(**params)
    assert failure.value.category == expected

    # A previous request may have completed. Only accept the exact matching folder.
    created = files.create.call_args.kwargs["body"]
    files.get.return_value.execute.side_effect = [error(404, "notFound"), created]
    assert provider.ensure_folder(**params) == "reserved"
    files.get.return_value.execute.side_effect = [error(404, "notFound"), {**created, "appProperties": {}}]
    with pytest.raises(drive.DriveFailure) as mismatch:
        provider.ensure_folder(**params)
    assert mismatch.value.category == "permission"


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [{"images"}, {"root", "backups", "images"}, set()])
async def test_reconnect_only_reserves_missing_folders(async_db_session, admin_user, monkeypatch, missing):
    from backend.services.clinic_google_connection import finish_google_connection
    from backend.services.clinic_drive_provider import DriveFailure

    monkeypatch.setenv("DENTIX_INSTALLATION_ID", "synthetic")
    monkeypatch.setattr("backend.services.clinic_google_attempts.authorization_url", lambda **kw: kw["state"])
    user = await async_db_session.get(models.User, admin_user.id)
    tenant = await async_db_session.get(models.Tenant, user.tenant_id)
    tenant.google_account_sub = "original"
    tenant.google_connection_status = "needs_reconnect"
    tenant.google_root_folder_id = "root"
    tenant.google_backup_folder_id = "backups"
    tenant.google_image_folder_id = "images"
    await async_db_session.commit()
    reservations = []
    verified = []

    class Drive:
        def reserve_ids(self, count):
            reservations.append(count)
            return [f"new-{i}" for i in range(count)]

        def get_metadata(self, folder_id):
            if folder_id in missing:
                raise DriveFailure("not_found")
            return {"id": folder_id}

        def ensure_folder(self, *, folder_id, parent_id, **kwargs):
            if folder_id in missing:
                raise DriveFailure("transient")  # Drive rejects reuse of a previously issued ID
            verified.append((folder_id, parent_id))
            return folder_id

    state, browser = await start_google_attempt(async_db_session, user=user)
    attempt = (await async_db_session.execute(select(models.GoogleOAuthAttempt))).scalar_one()
    details = await consume_google_attempt(async_db_session, tenant_id=tenant.id, attempt_id=attempt.id,
                                           state=state, browser_secret=browser)
    await finish_google_connection(details=details, identity={"sub": "original", "refresh_token": "new"}, provider=Drive())
    await async_db_session.refresh(tenant)
    assert tenant.google_connection_status == "connected"
    ids = (tenant.google_root_folder_id, tenant.google_backup_folder_id, tenant.google_image_folder_id)
    assert reservations == ([len(missing)] if missing else [])
    for old, current in zip(("root", "backups", "images"), ids):
        assert current.startswith("new-") if old in missing else current == old
    assert verified == [(ids[0], None), (ids[1], ids[0]), (ids[2], ids[0])]


@pytest.mark.asyncio
async def test_reconnect_keeps_inaccessible_image_folder_with_attached_files(
    async_db_session, admin_user, test_patient, monkeypatch
):
    from unittest.mock import Mock
    from backend.services.clinic_google_connection import finish_google_connection
    from backend.services.clinic_drive_provider import DriveFailure

    monkeypatch.setenv("DENTIX_INSTALLATION_ID", "synthetic")
    tenant = await async_db_session.get(models.Tenant, admin_user.tenant_id)
    tenant.google_connection_status = "needs_reconnect"
    tenant.google_account_sub = "original"
    tenant.google_root_folder_id = "root"
    tenant.google_backup_folder_id = "backups"
    tenant.google_image_folder_id = "images"
    tenant.google_refresh_token = "previous"
    async_db_session.add(models.Attachment(tenant_id=tenant.id, patient_id=test_patient.id,
                                          storage_provider="google_drive", file_path="synthetic",
                                          filename="synthetic", file_type="image"))
    await async_db_session.commit()
    drive = Mock()
    drive.get_metadata.side_effect = [{"id": "root"}, {"id": "backups"}, DriveFailure("not_found")]
    drive.reserve_ids.return_value = ["replacement"]
    details = dict(tenant_id=tenant.id, user_id=admin_user.id, generation=tenant.google_connection_generation)
    with pytest.raises(DriveFailure) as failure:
        await finish_google_connection(details=details, identity={"sub": "original", "refresh_token": "new"}, provider=drive)
    assert failure.value.category == "not_found"
    drive.ensure_folder.assert_not_called()
    await async_db_session.refresh(tenant)
    assert tenant.google_image_folder_id == "images" and tenant.google_refresh_token == "previous"
    assert tenant.google_connection_status == "needs_reconnect"


@pytest.mark.parametrize("reason", ["permission", "transient", "reconnect"])
def test_failed_drive_read_does_not_authorize_replacement(reason):
    from unittest.mock import Mock
    from backend.services.clinic_google_connection import _reconnect_folders
    from backend.services.clinic_drive_provider import DriveFailure

    drive = Mock()
    drive.get_metadata.side_effect = DriveFailure(reason)
    with pytest.raises(DriveFailure) as failure:
        _reconnect_folders(drive, ("root", "backups", "images"))
    assert failure.value.category == reason
    drive.reserve_ids.assert_not_called()


def test_drive_bad_request_does_not_repeat_the_same_write():
    import httplib2
    from googleapiclient.errors import HttpError
    from unittest.mock import Mock
    from backend.services.clinic_drive_provider import DriveFailure, execute_with_retry

    request = Mock()
    request.execute.side_effect = HttpError(httplib2.Response({"status": "400"}), b'{"error":{"message":"private"}}')
    with patch("backend.services.clinic_drive_provider.time.sleep"), pytest.raises(DriveFailure) as failure:
        execute_with_retry(lambda: request)
    request.execute.assert_called_once_with(num_retries=0)
    assert failure.value.category == "bad_request"
    assert "private" not in str(failure.value)
