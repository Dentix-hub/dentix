"""Compact CRC-protected Request Code encoding installation_id + 3 hardware hashes.

Binary layout (37 bytes total):
- version: 1 byte (0x01)
- installation_id: 16 bytes (UUIDv4 raw bytes)
- hw[0..2]: 3 * 6 bytes (48-bit salted SHA-256 truncated component hashes) = 18 bytes
- crc16_ccitt: 2 bytes (big-endian CRC-16/CCITT-FALSE over bytes 0..35)

Text encoding:
- Base32 uppercase without '=' padding (60 chars), grouped as
  `DNTX1-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX`
  (77 chars total, unambiguous copy/paste and QR friendly).
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import re
import uuid

PREFIX = "DNTX1"
FORMAT_VERSION = 0x01
_REQUEST_CODE_RE = re.compile(r"DNTX1(?:[\s-]*[A-Z2-7]){60}", re.IGNORECASE)


@dataclass(frozen=True)
class DecodedRequestCode:
    version: int
    installation_id: str
    hw_hashes: list[str]


def _crc16_ccitt(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def encode_request_code(installation_id: str, hw_hashes: list[str]) -> str:
    """Encode installation UUID and 3 12-hex-char hardware hashes into a Request Code."""
    inst_bytes = uuid.UUID(installation_id).bytes
    if len(hw_hashes) != 3:
        raise ValueError("Expected exactly 3 hardware hashes")
    hw_bytes = b"".join(bytes.fromhex(h) for h in hw_hashes)
    if len(hw_bytes) != 18:
        raise ValueError("Each hardware hash must be 6 bytes (12 hex chars)")

    body = bytes([FORMAT_VERSION]) + inst_bytes + hw_bytes
    crc = _crc16_ccitt(body).to_bytes(2, "big")
    raw = body + crc  # 37 bytes
    b32 = base64.b32encode(raw).decode("ascii").rstrip("=")
    groups = [b32[i : i + 5] for i in range(0, len(b32), 5)]
    return f"{PREFIX}-" + "-".join(groups)


def decode_request_code(code: str) -> DecodedRequestCode:
    """Decode and CRC-verify a clinic Request Code."""
    cleaned = "".join(ch for ch in (code or "").strip().upper() if ch.isalnum())
    if not cleaned.startswith(PREFIX):
        raise ValueError("Invalid request code prefix (expected DNTX1)")
    b32 = cleaned[len(PREFIX) :]
    pad_len = (-len(b32)) % 8
    try:
        raw = base64.b32decode(b32 + ("=" * pad_len), casefold=True)
    except Exception as exc:
        raise ValueError("Invalid request code encoding") from exc
    if len(raw) != 37:
        raise ValueError("Invalid request code length")

    body, crc_bytes = raw[:35], raw[35:]
    expected_crc = _crc16_ccitt(body)
    actual_crc = int.from_bytes(crc_bytes, "big")
    if expected_crc != actual_crc:
        raise ValueError("Request code checksum mismatch (check for typo)")

    version = body[0]
    if version != FORMAT_VERSION:
        raise ValueError(f"Unsupported request code version: {version}")

    installation_id = str(uuid.UUID(bytes=body[1:17]))
    hw_raw = body[17:35]
    hw_hashes = [hw_raw[i * 6 : (i + 1) * 6].hex() for i in range(3)]
    return DecodedRequestCode(
        version=version,
        installation_id=installation_id,
        hw_hashes=hw_hashes,
    )


def extract_request_code(raw: str) -> str:
    """Extract a `DNTX1-...` Request Code from copied WhatsApp/clipboard text."""
    text = raw or ""
    match = _REQUEST_CODE_RE.search(text)
    if match:
        return match.group(0)
    return text.strip()
