"""
Unit Tests for Core Services.

Tests for encryption, logging, and utility functions.
"""


# ============================================
# ENCRYPTION TESTS
# ============================================


class TestEncryptionManager:
    """Tests for EncryptionManager class."""

    def test_generate_key_returns_valid_key(self):
        """Test that generated key is valid format."""
        from backend.core.security import EncryptionManager

        key = EncryptionManager.generate_key()

        assert key is not None
        assert len(key) == 44  # Fernet key length
        assert EncryptionManager.validate_key(key)

    def test_validate_key_rejects_invalid_keys(self):
        """Test that invalid keys are rejected."""
        from backend.core.security import EncryptionManager

        assert not EncryptionManager.validate_key("")
        assert not EncryptionManager.validate_key("short")
        assert not EncryptionManager.validate_key("x" * 100)

    def test_encrypt_decrypt_roundtrip(self):
        """Test encryption and decryption produces original value."""
        from backend.core.security import EncryptionManager

        # Generate key for testing
        key = EncryptionManager.generate_key()
        manager = EncryptionManager(key=key)

        original = "sensitive patient data"
        encrypted = manager.encrypt(original)
        decrypted = manager.decrypt(encrypted)

        assert decrypted == original
        assert encrypted != original

    def test_encrypt_returns_none_for_none(self):
        """Test that None input returns None."""
        from backend.core.security import EncryptionManager

        key = EncryptionManager.generate_key()
        manager = EncryptionManager(key=key)

        assert manager.encrypt(None) is None
        assert manager.decrypt(None) is None


# ============================================
# EXCEPTION TESTS
# ============================================


class TestCustomExceptions:
    """Tests for custom exception classes."""

    def test_validation_exception_has_correct_status(self):
        """Test ValidationException has 422 status."""
        from backend.core.exceptions import ValidationException

        exc = ValidationException("Invalid input", field="email")

        assert exc.status_code == 422
        assert exc.code == "VALIDATION_ERROR"
        assert exc.details["field"] == "email"

    def test_resource_not_found_formats_message(self):
        """Test ResourceNotFoundException formats message correctly."""
        from backend.core.exceptions import ResourceNotFoundException

        exc = ResourceNotFoundException("Patient", 123)

        assert exc.status_code == 404
        assert "Patient" in exc.message
        assert "123" in exc.message

    def test_rate_limit_exception_includes_retry_after(self):
        """Test RateLimitException includes retry info."""
        from backend.core.exceptions import RateLimitException

        exc = RateLimitException(retry_after=60)

        assert exc.status_code == 429
        assert exc.details["retry_after"] == 60


# ============================================
# HEALTH CHECK TESTS
# ============================================


class TestHealthChecks:
    """Tests for health check functions."""

    def test_basic_health_returns_healthy(self, client):
        """Test basic health endpoint returns healthy."""
        response = client.get("/api/v1/health")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert "version" in data

    def test_liveness_probe_returns_alive(self, client):
        """Test liveness probe endpoint."""
        response = client.get("/api/v1/health/live")

        assert response.status_code == 200
        assert response.json()["status"] == "alive"

    def test_readiness_probe_returns_ready(self, client, db_session):
        """Test Kubernetes readiness probe with current compatible Alembic revision."""
        from sqlalchemy import text
        from backend.routers.health import DEFAULT_COMPATIBLE_SCHEMA_REVISIONS

        db_session.execute(
            text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL)")
        )
        db_session.execute(text("DELETE FROM alembic_version"))
        db_session.execute(
            text("INSERT INTO alembic_version (version_num) VALUES (:rev)"),
            {"rev": next(iter(DEFAULT_COMPATIBLE_SCHEMA_REVISIONS))},
        )
        db_session.commit()

        response = client.get("/api/v1/health/ready")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ready"
        assert "checks" in data


# ============================================
# LOG SECRET SCRUBBING TESTS (CRITICAL-01)
# ============================================


class TestLogSecretScrubbing:
    """Session credentials must never survive into log output."""

    FAKE_BEARER = "Bearer eyJhbGciOiJIUzI1NiJ9.fake-payload-signature"
    FAKE_COOKIE = (
        "cookie: session=abc123def456; access_token=tok_9f8e7d6c5b4a"
    )
    FAKE_TOKEN_PARAM = "token=super-secret-refresh-value"

    def _formatted_outputs(self, message: str):
        import logging

        from backend.core.logging import DevFormatter, StructuredFormatter

        record = logging.LogRecord(
            name="test", level=logging.ERROR, pathname=__file__,
            lineno=1, msg=message, args=None, exc_info=None,
        )
        return StructuredFormatter().format(record), DevFormatter().format(record)

    def test_scrub_phi_redacts_bearer_tokens(self):
        from backend.core.logging import _scrub_phi

        scrubbed = _scrub_phi(f"Authorization: {self.FAKE_BEARER}")
        assert self.FAKE_BEARER not in scrubbed
        assert "fake-payload-signature" not in scrubbed
        assert "TOKEN_REDACTED" in scrubbed

    def test_scrub_phi_redacts_cookies_and_token_params(self):
        from backend.core.logging import _scrub_phi

        scrubbed = _scrub_phi(f"{self.FAKE_COOKIE} {self.FAKE_TOKEN_PARAM}")
        assert "abc123def456" not in scrubbed
        assert "tok_9f8e7d6c5b4a" not in scrubbed
        assert "super-secret-refresh-value" not in scrubbed

    def test_structured_formatter_never_leaks_credentials(self):
        structured, dev = self._formatted_outputs(
            f"405 debug dump Authorization={self.FAKE_BEARER}; "
            f"{self.FAKE_COOKIE}; refresh_token=rt_1234567890abcdef"
        )
        for output in (structured, dev):
            assert "fake-payload-signature" not in output
            assert "abc123def456" not in output
            assert "rt_1234567890abcdef" not in output

    def test_sanitize_headers_redacts_sensitive_names(self):
        from backend.core.logging import sanitize_headers

        headers = {
            "Authorization": self.FAKE_BEARER,
            "Cookie": "session=abc123def456",
            "Set-Cookie": "refresh_token=xyz789; HttpOnly",
            "X-Api-Key": "ak_live_deadbeef",
            "Content-Type": "application/json",
        }
        safe = sanitize_headers(headers)

        assert safe["Authorization"] == "[REDACTED]"
        assert safe["Cookie"] == "[REDACTED]"
        assert safe["Set-Cookie"] == "[REDACTED]"
        assert safe["X-Api-Key"] == "[REDACTED]"
        assert safe["Content-Type"] == "application/json"
        # Original mapping untouched
        assert headers["Cookie"] == "session=abc123def456"
