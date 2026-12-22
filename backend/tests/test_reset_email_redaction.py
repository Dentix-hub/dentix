import json
import logging
import urllib.error

from backend import email_service


class _FakeHTTPResponse:
    def __init__(self, status: int = 200):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_missing_smtp_never_logs_reset_link_in_debug(monkeypatch, caplog):
    monkeypatch.setenv('DEBUG', 'true')
    monkeypatch.setattr(email_service, 'RESEND_API_KEY', '')
    monkeypatch.setattr(email_service, 'SMTP_USER', '')
    monkeypatch.setattr(email_service, 'SMTP_PASSWORD', '')
    with caplog.at_level(logging.INFO):
        assert not email_service.send_password_reset_email(
            'synthetic@example.com', 'synthetic-reset-token', 'synthetic'
        )
    assert 'synthetic-reset-token' not in caplog.text
    assert 'reset-password?token=' not in caplog.text


def test_password_reset_uses_resend_when_api_key_set(monkeypatch, caplog):
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured['url'] = req.full_url
        captured['method'] = req.get_method()
        captured['headers'] = {k.lower(): v for k, v in req.header_items()}
        captured['payload'] = json.loads(req.data.decode('utf-8'))
        captured['timeout'] = timeout
        return _FakeHTTPResponse(status=200)

    monkeypatch.setattr(email_service, 'RESEND_API_KEY', 're_test_secret_key')
    monkeypatch.setattr(email_service, 'EMAIL_FROM', 'support@dentixs.app')
    monkeypatch.setattr(email_service, 'EMAIL_REPLY_TO', 'support@dentixs.app')
    monkeypatch.setattr(email_service, 'APP_URL', 'https://dentixs.app')
    monkeypatch.setattr('urllib.request.urlopen', fake_urlopen)

    with caplog.at_level(logging.INFO):
        ok = email_service.send_password_reset_email(
            'patient@example.com', 'tok-xyz-123', 'Dr. Test'
        )

    assert ok is True
    assert captured['url'] == 'https://api.resend.com/emails'
    assert captured['method'] == 'POST'
    assert captured['headers']['authorization'] == 'Bearer re_test_secret_key'
    payload = captured['payload']
    assert payload['from'] == 'DENTIX <support@dentixs.app>'
    assert payload['to'] == ['patient@example.com']
    assert payload['reply_to'] == 'support@dentixs.app'
    assert payload['headers']['X-Entity-Ref-ID']
    assert payload['subject']
    reset_url = 'https://dentixs.app/reset-password?token=tok-xyz-123'
    assert reset_url in payload['text']
    assert f'href="{reset_url}"' in payload['html']
    assert 'bgcolor="#0369a1"' in payload['html']
    assert '<bdi dir="auto">Dr. Test</bdi>' in payload['html']
    assert 'role="presentation"' in payload['html']
    assert 'linear-gradient' not in payload['html']
    assert '🏥' not in payload['html'] and '🏥' not in payload['text']
    assert '⚠' not in payload['html'] and '⚠' not in payload['text']
    assert 'support@dentixs.app' in payload['html']
    assert 'support@dentixs.app' in payload['text']
    assert 'tok-xyz-123' not in caplog.text
    assert 'patient@example.com' not in caplog.text
    assert 're_test_secret_key' not in caplog.text


def test_password_reset_html_escapes_username_and_excludes_emojis():
    text_body, html_body = email_service._build_password_reset_bodies(
        username='<script>alert(1)</script>',
        reset_link='https://dentixs.app/reset-password?token=abc&x=1',
        support_email='support@dentixs.app',
    )

    assert '<script>' not in html_body
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in html_body
    assert '<bdi dir="auto">&lt;script&gt;alert(1)&lt;/script&gt;</bdi>' in html_body
    assert 'href="https://dentixs.app/reset-password?token=abc&amp;x=1"' in html_body
    assert 'https://dentixs.app/reset-password?token=abc&x=1' in text_body
    assert '🏥' not in html_body and '🏥' not in text_body
    assert '⚠' not in html_body and '⚠' not in text_body


def test_send_plain_email_routes_through_resend(monkeypatch):
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured['payload'] = json.loads(req.data.decode('utf-8'))
        return _FakeHTTPResponse(status=202)

    monkeypatch.setattr(email_service, 'RESEND_API_KEY', 're_plain_key')
    monkeypatch.setattr(email_service, 'EMAIL_FROM', 'support@dentixs.app')
    monkeypatch.setattr(email_service, 'EMAIL_REPLY_TO', 'support@dentixs.app')
    monkeypatch.setattr('urllib.request.urlopen', fake_urlopen)

    ok = email_service.send_plain_email('user@example.com', 'Hello', 'Plain body')

    assert ok is True
    assert captured['payload']['to'] == ['user@example.com']
    assert captured['payload']['subject'] == 'Hello'
    assert captured['payload']['text'] == 'Plain body'
    assert 'html' not in captured['payload']


def test_resend_error_returns_false_without_leaking_secrets(monkeypatch, caplog):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(
            url='https://api.resend.com/emails',
            code=403,
            msg='Forbidden for secret-token patient@example.com re_leak_key',
            hdrs=None,
            fp=None,
        )

    monkeypatch.setattr(email_service, 'RESEND_API_KEY', 're_leak_key')
    monkeypatch.setattr('urllib.request.urlopen', fake_urlopen)

    with caplog.at_level(logging.INFO):
        ok = email_service._resend_send(
            'patient@example.com', 'Reset', 'link with secret-token'
        )

    assert ok is False
    assert 'HTTPError' in caplog.text
    assert '403' in caplog.text
    assert 'patient@example.com' not in caplog.text
    assert 'secret-token' not in caplog.text
    assert 're_leak_key' not in caplog.text
