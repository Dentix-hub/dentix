"""
Encryption Module for Smart Clinic Management System.

This module provides secure encryption/decryption services following
best practices for key management, rotation, and validation.

IMPORTANT: ENCRYPTION_KEY must be set in environment for production.
Generate with: python -c "from cryptography.fernet import Fernet; logger.info(Fernet.generate_key().decode())"
"""

import base64
import hashlib
import logging
import os
from functools import lru_cache
from typing import Optional, Sequence

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.types import String, TypeDecorator

logger = logging.getLogger(__name__)


# ============================================
# CUSTOM EXCEPTIONS
# ============================================


class EncryptionError(Exception):
    """Base exception for encryption operations."""

    pass


class InvalidKeyError(EncryptionError):
    """Raised when encryption key is invalid."""

    pass


class KeyNotConfiguredError(EncryptionError):
    """Raised when encryption key is not configured."""

    pass


class KeyRotationError(EncryptionError):
    """Raised when key rotation fails."""

    pass


class DecryptionError(EncryptionError):
    """Raised when decryption fails."""

    pass


# ============================================
# ENCRYPTION MANAGER
# ============================================


class EncryptionManager:
    """
    Manages all encryption operations for the application.

    Features:
    - Key validation
    - Encryption/decryption
    - Key rotation support
    - Graceful fallback for legacy data

    Usage:
        manager = EncryptionManager()
        encrypted = manager.encrypt("sensitive data")
        decrypted = manager.decrypt(encrypted)
    """

    def __init__(self, key: Optional[str] = None):
        """
        Initialize the encryption manager.

        Args:
            key: Optional encryption key. If not provided, reads from ENCRYPTION_KEY env var.

        Raises:
            KeyNotConfiguredError: If no key is provided and ENCRYPTION_KEY is not set (in production).
        """
        self._key = key or os.getenv("ENCRYPTION_KEY")
        self._environment = os.getenv("ENVIRONMENT", "development")
        self._fernet: Optional[Fernet] = None

        # Validate and initialize
        if self._key:
            if not self.validate_key(self._key):
                raise InvalidKeyError(
                    "Invalid encryption key format. Must be 32-byte base64 encoded."
                )
            self._fernet = Fernet(
                self._key.encode() if isinstance(self._key, str) else self._key
            )
            logger.info("Encryption manager initialized successfully")
        elif self._environment == "production":
            raise KeyNotConfiguredError(
                "CRITICAL: ENCRYPTION_KEY is not set in production environment. "
                "Application cannot start without encryption key."
            )
        else:
            # Development mode: generate temporary key with warning
            logger.warning(
                "[WARNING] ENCRYPTION_KEY not set. Using temporary key for development. "
                "DO NOT use in production!"
            )
            temp_key = Fernet.generate_key()
            self._key = temp_key.decode()
            self._fernet = Fernet(temp_key)

    @staticmethod
    def generate_key() -> str:
        """
        Generate a new Fernet encryption key.

        Returns:
            Base64-encoded 32-byte key string.
        """
        return Fernet.generate_key().decode()

    @staticmethod
    def validate_key(key: str) -> bool:
        """
        Validate that a key is properly formatted for Fernet.

        Args:
            key: The key to validate.

        Returns:
            True if valid, False otherwise.
        """
        try:
            # Fernet keys must be 32 bytes, base64-encoded (44 chars with padding)
            if not key or len(key) != 44:
                return False

            # Try to decode and create Fernet instance
            decoded = base64.urlsafe_b64decode(key.encode())
            if len(decoded) != 32:
                return False

            Fernet(key.encode())
            return True
        except Exception:
            return False

    def encrypt(self, data: str) -> str:
        """
        Encrypt a string value.

        Args:
            data: The plaintext string to encrypt.

        Returns:
            Encrypted string (base64 encoded).

        Raises:
            EncryptionError: If encryption fails.
        """
        if not self._fernet:
            raise EncryptionError("Encryption manager not initialized")

        if data is None:
            return None

        try:
            if isinstance(data, str):
                data = data.encode("utf-8")
            encrypted = self._fernet.encrypt(data)
            return encrypted.decode("utf-8")
        except Exception as e:
            logger.error(f"Encryption failed: {e}")
            raise EncryptionError(f"Failed to encrypt data: {e}") from e

    def decrypt(
        self, encrypted_data: str, allow_plaintext_fallback: bool = True
    ) -> str:
        """
        Decrypt an encrypted string value.

        Args:
            encrypted_data: The encrypted string to decrypt.
            allow_plaintext_fallback: If True, returns data as-is if decryption fails
                                     (useful for legacy/migration data).

        Returns:
            Decrypted plaintext string.

        Raises:
            DecryptionError: If decryption fails and fallback is disabled.
        """
        if not self._fernet:
            raise EncryptionError("Encryption manager not initialized")

        if encrypted_data is None:
            return None

        try:
            decrypted = self._fernet.decrypt(encrypted_data.encode("utf-8"))
            return decrypted.decode("utf-8")
        except InvalidToken:
            if allow_plaintext_fallback:
                # Graceful fallback for legacy/plain-text data during migration
                logger.debug("Decryption failed, returning as plaintext (legacy data)")
                return encrypted_data
            raise DecryptionError(
                "Failed to decrypt data. Invalid token or corrupted data."
            )
        except Exception as e:
            if allow_plaintext_fallback:
                return encrypted_data
            logger.error(f"Decryption failed: {e}")
            raise DecryptionError(f"Failed to decrypt data: {e}") from e

    def rotate_key(self, new_key: str, data_list: list[str]) -> list[str]:
        """
        Rotate encryption key by re-encrypting data with new key.

        Args:
            new_key: The new encryption key to use.
            data_list: List of encrypted strings to re-encrypt.

        Returns:
            List of re-encrypted strings with new key.

        Raises:
            KeyRotationError: If rotation fails.
        """
        if not self.validate_key(new_key):
            raise KeyRotationError("New key is invalid")

        try:
            new_fernet = Fernet(new_key.encode())
            rotated = []

            for encrypted_data in data_list:
                # Decrypt with old key
                plaintext = self.decrypt(encrypted_data, allow_plaintext_fallback=False)
                # Encrypt with new key
                new_encrypted = new_fernet.encrypt(plaintext.encode("utf-8")).decode(
                    "utf-8"
                )
                rotated.append(new_encrypted)

            logger.info(f"Successfully rotated {len(rotated)} encrypted values")
            return rotated
        except Exception as e:
            logger.error(f"Key rotation failed: {e}")
            raise KeyRotationError(f"Failed to rotate encryption key: {e}") from e

    @property
    def is_configured(self) -> bool:
        """Check if encryption is properly configured."""
        return self._fernet is not None


def _derive_key_id(key: str) -> str:
    """Return a non-secret deterministic identifier for a Fernet key."""
    digest = hashlib.sha256(key.encode("ascii")).hexdigest()[:12]
    return f"fernet-v1-{digest}"


class AssistantContentEncryption:
    """Fail-closed envelope encryption for assistant messages and action draft parameters.

    - Never falls back to an ephemeral development key when ENCRYPTION_KEY is missing.
    - Never falls back to plaintext on encryption or decryption failure.
    - Never logs key material or plaintext content.
    - Supports key rotation via ENCRYPTION_PREVIOUS_KEYS (comma-separated Fernet keys).
    """

    def __init__(
        self,
        key: Optional[str] = None,
        *,
        previous_keys: Optional[Sequence[str]] = None,
        key_id: Optional[str] = None,
    ) -> None:
        raw_key = (key if key is not None else os.getenv("ENCRYPTION_KEY", "")).strip()
        if not raw_key:
            raise KeyNotConfiguredError(
                "ENCRYPTION_KEY must be configured for assistant content encryption."
            )
        if not EncryptionManager.validate_key(raw_key):
            raise InvalidKeyError(
                "Invalid ENCRYPTION_KEY format for assistant content encryption."
            )

        self._active_key_id = (
            key_id or os.getenv("ENCRYPTION_KEY_ID", "").strip() or _derive_key_id(raw_key)
        )
        self._active_fernet = Fernet(raw_key.encode("ascii"))

        if previous_keys is None:
            raw_prev = os.getenv("ENCRYPTION_PREVIOUS_KEYS", "")
            prev_list = [item.strip() for item in raw_prev.split(",") if item.strip()]
        else:
            prev_list = [str(item).strip() for item in previous_keys if str(item).strip()]

        self._fernets_by_id: dict[str, Fernet] = {self._active_key_id: self._active_fernet}
        self._ordered_fernets: list[Fernet] = [self._active_fernet]
        for prev_key in prev_list:
            if not EncryptionManager.validate_key(prev_key):
                raise InvalidKeyError(
                    "Invalid ENCRYPTION_PREVIOUS_KEYS entry for assistant content encryption."
                )
            prev_id = _derive_key_id(prev_key)
            if prev_id not in self._fernets_by_id:
                f = Fernet(prev_key.encode("ascii"))
                self._fernets_by_id[prev_id] = f
                self._ordered_fernets.append(f)

    @property
    def active_key_id(self) -> str:
        return self._active_key_id

    @staticmethod
    def is_encrypted_token(value: str) -> bool:
        """Return True iff value has the structural form of a Fernet ciphertext token."""
        if not isinstance(value, str) or not value.startswith("gAAAAA"):
            return False
        try:
            raw = base64.urlsafe_b64decode(value.encode("ascii"))
        except Exception:
            return False
        return len(raw) >= 57 and raw[0] == 0x80

    def encrypt(self, plaintext: str) -> tuple[str, str]:
        """Encrypt non-empty plaintext and return (ciphertext, active_key_id)."""
        if not isinstance(plaintext, str) or plaintext == "":
            raise EncryptionError("Assistant content to encrypt must be a non-empty string.")
        try:
            token = self._active_fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")
            return token, self._active_key_id
        except Exception as exc:
            raise EncryptionError("Failed to encrypt assistant content.") from exc

    def decrypt(self, ciphertext: str, *, key_id: Optional[str] = None) -> str:
        """Decrypt ciphertext strictly without plaintext fallback."""
        if not isinstance(ciphertext, str) or not self.is_encrypted_token(ciphertext):
            raise DecryptionError("Assistant content is not a valid encrypted token.")

        candidates: list[Fernet] = []
        if key_id and key_id in self._fernets_by_id:
            candidates.append(self._fernets_by_id[key_id])
        for f in self._ordered_fernets:
            if f not in candidates:
                candidates.append(f)

        token_bytes = ciphertext.encode("ascii")
        for f in candidates:
            try:
                return f.decrypt(token_bytes).decode("utf-8")
            except InvalidToken:
                continue
            except Exception as exc:
                raise DecryptionError("Failed to decrypt assistant content.") from exc

        raise DecryptionError("Failed to decrypt assistant content with configured keys.")

    def rotate(self, ciphertext: str, *, key_id: Optional[str] = None) -> tuple[str, str]:
        """Re-encrypt ciphertext under the active key."""
        plaintext = self.decrypt(ciphertext, key_id=key_id)
        return self.encrypt(plaintext)


def get_assistant_content_encryption() -> AssistantContentEncryption:
    """Return a fail-closed AssistantContentEncryption bound to current env keys."""
    return AssistantContentEncryption()


# ============================================
# SINGLETON INSTANCE
# ============================================


@lru_cache(maxsize=1)
def get_encryption_manager() -> EncryptionManager:
    """Get singleton encryption manager instance."""
    return EncryptionManager()


# ============================================
# SQLALCHEMY TYPE DECORATOR
# ============================================


class EncryptedString(TypeDecorator):
    """
    SQLAlchemy type that encrypts data on write and decrypts on read.

    Usage:
        class Patient(Base):
            medical_notes = Column(EncryptedString, nullable=True)
    """

    impl = String
    cache_ok = True

    def process_bind_param(self, value, dialect):
        """Encrypt on insert/update."""
        if value is None:
            return None
        try:
            manager = get_encryption_manager()
            return manager.encrypt(value)
        except Exception as e:
            logger.error(f"Failed to encrypt field: {e}")
            # In dev mode, allow plaintext fallback
            if os.getenv("ENVIRONMENT") != "production":
                return value
            raise

    def process_result_value(self, value, dialect):
        """Decrypt on select."""
        if value is None:
            return None
        try:
            manager = get_encryption_manager()
            return manager.decrypt(value, allow_plaintext_fallback=True)
        except Exception as e:
            logger.error(f"Failed to decrypt field: {e}")
            # Graceful fallback for legacy data
            return value


# ============================================
# BACKWARD COMPATIBILITY
# ============================================

# Legacy support: Create encryption manager and fernet for existing code
try:
    _manager = get_encryption_manager()
    fernet = _manager._fernet
    ENC_KEY = _manager._key
except Exception as e:
    logger.warning(f"Could not initialize default encryption: {e}")
    fernet = None
    ENC_KEY = None
