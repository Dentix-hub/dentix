"""Embedded Ed25519 public key for DENTIX Local Edition offline license verification."""

from __future__ import annotations

import base64

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

# Production Ed25519 public key for DENTIX Local Edition offline license verification.
# Private key remains strictly offline on the license issuer's machine (never in Git).
# Raw 32-byte Ed25519 public key encoded in standard base64.
EMBEDDED_PUBLIC_KEY_B64 = "qT2KIX1lMU10QlCuNNpyvH/IDLCruQNwne6Qcoz8d0M="


def load_public_key(public_key_b64: str | None = None) -> Ed25519PublicKey:
    """Decode and validate an Ed25519 public key."""
    raw_b64 = (public_key_b64 or EMBEDDED_PUBLIC_KEY_B64).strip()
    raw = base64.b64decode(raw_b64, validate=True)
    if len(raw) != 32:
        raise ValueError(f"Ed25519 public key must be 32 bytes, got {len(raw)}")
    return Ed25519PublicKey.from_public_bytes(raw)
