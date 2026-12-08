"""Compact WhatsApp-safe Base62 + CRC-16 activation code codec (`DLIC1-...`).

Binary layout before Base62 encoding:
- version: 1 byte (0x01)
- signature: 64 bytes (raw Ed25519 signature over canonical payload JSON)
- compressed_payload: N bytes (zlib level 9 compressed canonical payload JSON)
- crc16_ccitt: 2 bytes (big-endian CRC-16/CCITT-FALSE over version + signature + compressed_payload)

Text encoding:
- `DLIC1-<Base62(0-9A-Za-z)>` (~330 chars, purely alphanumeric after `DLIC1-`, no Markdown/WhatsApp formatting chars).
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any
import zlib

from backend.local.licensing.request_code import _crc16_ccitt
from backend.local.licensing.verifier import LicenseFormatError, canonical_payload_bytes

ACTIVATION_CODE_PREFIX = "DLIC1"
ACTIVATION_CODE_VERSION = 0x01
BASE62_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_BASE62_INDEX = {ch: idx for idx, ch in enumerate(BASE62_ALPHABET)}
MAX_ACTIVATION_CODE_CHARS = 16384
MAX_DECOMPRESSED_PAYLOAD_BYTES = 65536


def _base62_encode(data: bytes) -> str:
    """Encode raw bytes to Base62 while preserving leading zero bytes."""
    if not data:
        raise LicenseFormatError("بيانات كود التفعيل فارغة")
    leading_zeros = len(data) - len(data.lstrip(b"\x00"))
    num = int.from_bytes(data, "big")
    chars: list[str] = []
    while num > 0:
        num, rem = divmod(num, 62)
        chars.append(BASE62_ALPHABET[rem])
    return ("0" * leading_zeros) + "".join(reversed(chars))


def _base62_decode(text: str) -> bytes:
    """Decode Base62 text back to exact original bytes."""
    if not text:
        raise LicenseFormatError("كود التفعيل غير مكتمل")
    leading_zeros = 0
    for ch in text:
        if ch == "0":
            leading_zeros += 1
        else:
            break

    rem = text[leading_zeros:]
    num = 0
    for ch in rem:
        idx = _BASE62_INDEX.get(ch)
        if idx is None:
            raise LicenseFormatError("كود التفعيل يحتوي على أحرف غير صالحة")
        num = (num * 62) + idx

    body = b"" if not rem else num.to_bytes((num.bit_length() + 7) // 8, "big")
    return (b"\x00" * leading_zeros) + body


def encode_activation_code(doc: dict[str, Any]) -> str:
    """Encode a signed `.dlic` dict (`version=1`, `payload`, `signature`) into `DLIC1-...`."""
    if not isinstance(doc, dict) or doc.get("version") != 1:
        raise LicenseFormatError("إصدار مستند الترخيص غير مدعوم")
    payload = doc.get("payload")
    signature_b64 = doc.get("signature")
    if not isinstance(payload, dict) or not isinstance(signature_b64, str):
        raise LicenseFormatError("بنية مستند الترخيص غير مكتملة")

    try:
        sig_bytes = base64.b64decode(signature_b64.strip(), validate=True)
    except ValueError as exc:
        raise LicenseFormatError("توقيع الترخيص غير صالح") from exc
    if len(sig_bytes) != 64:
        raise LicenseFormatError("طول توقيع Ed25519 غير صالح")

    compressed = zlib.compress(canonical_payload_bytes(payload), level=9)
    body = bytes([ACTIVATION_CODE_VERSION]) + sig_bytes + compressed
    crc = _crc16_ccitt(body).to_bytes(2, "big")
    return f"{ACTIVATION_CODE_PREFIX}-{_base62_encode(body + crc)}"


def _decode_base62_body(b62_str: str) -> bytes:
    raw = _base62_decode(b62_str)
    if len(raw) < 69:  # 1 (version) + 64 (Ed25519 sig) + >=2 (zlib header) + 2 (CRC)
        raise LicenseFormatError("كود التفعيل قصير أو غير مكتمل")

    body, crc_bytes = raw[:-2], raw[-2:]
    if _crc16_ccitt(body) != int.from_bytes(crc_bytes, "big"):
        raise LicenseFormatError(
            "كود التفعيل غير مكتمل أو به خطأ في النسخ — تأكد من نسخ الكود بالكامل"
        )

    if body[0] != ACTIVATION_CODE_VERSION:
        raise LicenseFormatError("إصدار كود التفعيل غير مدعوم")

    sig_bytes = body[1:65]
    compressed = body[65:]

    try:
        decomp = zlib.decompressobj()
        payload_bytes = decomp.decompress(compressed, MAX_DECOMPRESSED_PAYLOAD_BYTES + 1)
    except zlib.error as exc:
        raise LicenseFormatError("بيانات كود التفعيل تالفة") from exc

    if (
        len(payload_bytes) > MAX_DECOMPRESSED_PAYLOAD_BYTES
        or not decomp.eof
        or decomp.unconsumed_tail
    ):
        raise LicenseFormatError("بيانات كود التفعيل غير صالحة أو تتجاوز الحجم المسموح")

    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception as exc:
        raise LicenseFormatError("تعذر قراءة بيانات الترخيص من الكود") from exc

    if not isinstance(payload, dict):
        raise LicenseFormatError("بنية بيانات الترخيص داخل الكود غير صالحة")

    doc = {
        "version": 1,
        "payload": payload,
        "signature": base64.b64encode(sig_bytes).decode("ascii"),
    }
    return (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def decode_activation_code_to_dlic_bytes(code_or_json: str) -> bytes:
    """Decode a `DLIC1-...` activation code (including WhatsApp-wrapped copies) or raw `.dlic` JSON."""
    if not isinstance(code_or_json, str) or not code_or_json.strip():
        raise LicenseFormatError("يرجى إدخال كود التفعيل")
    if len(code_or_json) > MAX_ACTIVATION_CODE_CHARS:
        raise LicenseFormatError("حجم كود التفعيل يتجاوز الحد المسموح")

    stripped = code_or_json.strip()
    if stripped.startswith("{"):
        try:
            doc = json.loads(stripped)
        except Exception as exc:
            raise LicenseFormatError("صيغة JSON لملف الترخيص غير صالحة") from exc
        if not isinstance(doc, dict):
            raise LicenseFormatError("صيغة ملف الترخيص غير صالحة")
        return stripped.encode("utf-8")

    match = re.search(r"DLIC1-([0-9A-Za-z]+)", stripped)
    first_error: LicenseFormatError | None = None
    first_candidate = match.group(1) if match else ""
    if first_candidate:
        try:
            return _decode_base62_body(first_candidate)
        except LicenseFormatError as exc:
            first_error = exc

    prefix_marker = f"{ACTIVATION_CODE_PREFIX}-"
    idx = stripped.find(prefix_marker)
    if idx == -1:
        raise LicenseFormatError("صيغة كود التفعيل غير صالحة — يجب أن يبدأ بـ DLIC1-")

    after_prefix = stripped[idx + len(prefix_marker) :]
    wrapped_match = re.match(r"([0-9A-Za-z\s]+)", after_prefix)
    if wrapped_match:
        collapsed = re.sub(r"\s+", "", wrapped_match.group(1))
        if collapsed and collapsed != first_candidate:
            return _decode_base62_body(collapsed)

    if first_error is not None:
        raise first_error
    raise LicenseFormatError("كود التفعيل غير مكتمل")
