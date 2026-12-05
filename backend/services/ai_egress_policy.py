"""Single fail-closed policy boundary for every external AI provider call."""

from __future__ import annotations

import json
import logging
import os
import re
from copy import deepcopy
from typing import Any

from backend.ai.privacy.scrubber import (
    RequestScrubber,
    is_protected_clinical_number,
    normalize_digits,
)
from backend.core.config import get_external_ai_phi_mode

logger = logging.getLogger(__name__)


class AIEgressDenied(RuntimeError):
    """Raised before a provider call when privacy policy denies the egress."""


_TRUE = {"1", "true", "yes"}
_PATIENT_CONTAINERS = {"patient", "patients"}
_NON_PATIENT_CONTAINERS = {"recent_treatments", "treatments", "appointments", "payments"}
_PATIENT_NAME_KEYS = {"patient_name", "full_name", "اسم_المريض", "اسم المريض"}
_REDACTIONS = (
    (re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}"), "[EMAIL]"),
    (re.compile(r"(?<!\d)(?:\+?20)?01[0125]\d{8}(?!\d)"), "[PHONE]"),
    (re.compile(r"(?<!\d)\d{14}(?!\d)"), "[NATIONAL_ID]"),
    (
        re.compile(
            r"((?:record|file)\s*(?:no\.?|number|id|#)\s*[:=#-]?|MRN[\s:#-]*(?:(?:no\.?|number|id)\s*[:=#-]?\s*)?)\s*(?=[A-Za-z0-9-]*\d)[A-Za-z0-9-]{2,}\b",
            re.I,
        ),
        "[RECORD_ID]",
    ),
    (re.compile(r'("(?:patient_name|full_name)"\s*:\s*")([^"]+)(")', re.I), r'\1[PERSON]\3'),
    (re.compile(r'("patient_id"\s*:\s*)(\d+)', re.I), r'\1"[PATIENT_ID]"'),
    (re.compile(r"\b(?:19|20)\d{2}[-/.](?:0?[1-9]|1[0-2])[-/.](?:0?[1-9]|[12]\d|3[01])\b"), "[DATE]"),
    (
        re.compile(
            r"\b(?:name|patient name)\s*[:=-]\s*(?!\[)[\w\u0621-\u065f\u0670-\u06d3]+(?:\s+[\w\u0621-\u065f\u0670-\u06d3]+){0,3}",
            re.I,
        ),
        "name: [PERSON]",
    ),
    (
        re.compile(
            r"(?:اسم[_\s]+المريض|اسم[_\s]+المريضة)\s*[:=-]?\s*(?!\[)[\u0621-\u065f\u0670-\u06d3]+(?:\s+[\u0621-\u065f\u0670-\u06d3]+){0,3}"
        ),
        "اسم المريض: [PERSON]",
    ),
    (
        re.compile(
            r"(?:المريض|المريضة)\s*[:=-]\s*(?!\[)[\u0621-\u065f\u0670-\u06d3]+(?:\s+[\u0621-\u065f\u0670-\u06d3]+){0,3}"
        ),
        "اسم المريض: [PERSON]",
    ),
    (re.compile(r"\b(?:address|lives? at)\s*[:=-]\s*(?!\[)[^\n,;]{3,80}", re.I), "address: [ADDRESS]"),
    (re.compile(r"(?:العنوان|يسكن في)\s*[:=-]?\s*(?!\[)[^\n،;]{3,80}"), "العنوان: [ADDRESS]"),
)
_RESIDUAL_HIGH_RISK = (
    re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}"),
    re.compile(r"(?<!\d)(?:\+?20)?01[0125]\d{8}(?!\d)"),
    re.compile(r"(?<!\d)\d{10,14}(?!\d)"),
    re.compile(r"\b(?:MRN|national id|الرقم القومي)\b(?!\s*[:=-]?\s*\[(?:NID-\d+|NATIONAL_ID)\])", re.I),
    re.compile(r"(?:patient name|اسم المريض)(?!\s*[:=-]?\s*\[(?:PERSON|PATIENT-\d+)\])", re.I),
    re.compile(r"\bpatient_id\s*[:=#]?\s*\d+\b", re.I),
)


_MASKED_TOKEN_RE = re.compile(r"^\[[A-Z0-9_:-]+\]$")


def _scrub_patient_json_obj(
    obj: Any,
    *,
    in_patient: bool = False,
    container: bool = False,
    _depth: int = 0,
) -> Any:
    """Defense-in-depth structured redaction for patient containers and encoded strings at egress.

    ``in_patient`` marks values belonging to a patient entity; ``container`` marks a value
    sitting directly under a ``patient``/``patients`` key (or list items thereof). Both
    flags are preserved across str->JSON decode boundaries so entity context is never lost.
    """
    if isinstance(obj, dict):
        effective_in_patient = in_patient or (
            isinstance(obj.get("kind"), str)
            and obj.get("kind").strip().lower() == "patient"
        )
        cleaned: dict[Any, Any] = {}
        for k, v in obj.items():
            key_l = str(k).strip().lower()
            if key_l in _PATIENT_CONTAINERS:
                cleaned[k] = _scrub_patient_json_obj(v, in_patient=True, container=True, _depth=_depth)
            elif key_l in _NON_PATIENT_CONTAINERS:
                cleaned[k] = _scrub_patient_json_obj(v, in_patient=False, _depth=_depth)
            elif isinstance(v, (dict, list)):
                cleaned[k] = _scrub_patient_json_obj(v, in_patient=effective_in_patient, _depth=_depth)
            elif v is not None:
                sval = str(v).strip()
                is_masked = bool(_MASKED_TOKEN_RE.match(sval))
                if not is_masked and (
                    key_l == "patient_id" or (effective_in_patient and key_l == "id")
                ):
                    cleaned[k] = "[PATIENT_ID]"
                elif not is_masked and (
                    key_l in _PATIENT_NAME_KEYS or (effective_in_patient and key_l == "name")
                ):
                    cleaned[k] = "[PERSON]"
                elif not is_masked and key_l in {"phone", "mobile", "الهاتف"}:
                    cleaned[k] = "[PHONE]"
                elif not is_masked and key_l in {"national_id", "nid", "الرقم_القومي"}:
                    cleaned[k] = "[NATIONAL_ID]"
                elif not is_masked and key_l == "email":
                    cleaned[k] = "[EMAIL]"
                elif not is_masked and key_l == "address":
                    cleaned[k] = "[ADDRESS]"
                elif isinstance(v, str) and ("{" in v or "[" in v):
                    cleaned[k] = _redact_patient_json_containers(
                        v, in_patient=effective_in_patient, _depth=_depth
                    )
                else:
                    cleaned[k] = v
            else:
                cleaned[k] = v
        return cleaned
    if isinstance(obj, list):
        return [
            _scrub_patient_json_obj(item, in_patient=in_patient, container=container, _depth=_depth)
            for item in obj
        ]
    if isinstance(obj, str):
        if "{" in obj or "[" in obj:
            if container and _MASKED_TOKEN_RE.match(obj.strip()):
                return obj
            return _redact_patient_json_containers(
                obj, in_patient=in_patient, container=container, _depth=_depth
            )
        if container and obj.strip() and not _MASKED_TOKEN_RE.match(obj.strip()):
            return "[PATIENT]"
        return obj
    if container and obj is not None and not isinstance(obj, bool):
        return "[PATIENT_ID]"
    return obj


def _redact_patient_json_containers(
    text: str,
    *,
    in_patient: bool = False,
    container: bool = False,
    _depth: int = 0,
) -> str:
    """Redact unmasked patient-container identities (incl. nested encoded JSON) within depth budget."""
    if "{" not in text and "[" not in text:
        return text
    from backend.ai.privacy.scrubber import (
        DEFAULT_MAX_JSON_DECODE_DEPTH,
        contains_decodable_json_payload,
    )

    if _depth >= DEFAULT_MAX_JSON_DECODE_DEPTH:
        if contains_decodable_json_payload(text):
            raise AIEgressDenied(
                "AI de-identification confidence gate rejected deeply nested encoded payload"
            )
        return text

    decoder = json.JSONDecoder()
    parts: list[str] = []
    idx = 0
    n = len(text)
    changed = False
    while idx < n:
        nb = text.find("{", idx)
        nk = text.find("[", idx)
        cands = [pos for pos in (nb, nk) if pos != -1]
        if not cands:
            parts.append(text[idx:])
            break
        start = min(cands)
        if start > idx:
            parts.append(text[idx:start])
        try:
            parsed, end_idx = decoder.raw_decode(text, start)
        except (ValueError, TypeError):
            parts.append(text[start])
            idx = start + 1
            continue
        if isinstance(parsed, (dict, list)):
            scrubbed = _scrub_patient_json_obj(
                parsed, in_patient=in_patient, container=container, _depth=_depth + 1
            )
            if scrubbed != parsed:
                changed = True
                parts.append(json.dumps(scrubbed, ensure_ascii=False))
            else:
                parts.append(text[start:end_idx])
        else:
            parts.append(text[start:end_idx])
        idx = end_idx
    return "".join(parts) if changed else text


def _redact_patient_id_refs(text: str) -> str:
    """Redact patient_id references without corrupting decimals or clinical age/measurement units."""
    norm = normalize_digits(text)
    spans: list[tuple[int, int, str]] = []
    for pattern, explicit_re in (
        (RequestScrubber.PATIENT_ID_REF_EN, RequestScrubber._EXPLICIT_ID_PREFIX_EN),
        (RequestScrubber.PATIENT_ID_REF_AR, RequestScrubber._EXPLICIT_ID_PREFIX_AR),
    ):
        for match in pattern.finditer(norm):
            s, e = match.span()
            val_s, val_e = match.span(3)
            label_part = match.group(1) or ""
            sep_part = match.group(2) or ""
            is_explicit = bool(explicit_re.search(label_part)) or sep_part in {":", "=", "#"}
            if is_protected_clinical_number(
                norm, val_s, val_e, check_units=not is_explicit
            ):
                continue
            if not any(not (e <= os_ or s >= oe) for os_, oe, _ in spans):
                spans.append((s, e, text[s:val_s]))
    if not spans:
        return text
    spans.sort(key=lambda item: item[0])
    parts: list[str] = []
    cursor = 0
    for s, e, prefix_txt in spans:
        parts.append(text[cursor:s])
        parts.append(f"{prefix_txt}[PATIENT_ID]")
        cursor = e
    parts.append(text[cursor:])
    return "".join(parts)


def _deidentify(text: str, known_pii: list[str] | None = None) -> str:
    sanitized = _redact_patient_json_containers(text)
    if known_pii:
        for secret in sorted(
            {s.strip() for s in known_pii if isinstance(s, str) and len(s.strip()) >= 2},
            key=len,
            reverse=True,
        ):
            if secret in sanitized:
                sanitized = sanitized.replace(secret, "[REDACTED]")
    sanitized = _redact_patient_id_refs(sanitized)
    for pattern, replacement in _REDACTIONS:
        sanitized = pattern.sub(replacement, sanitized)
    digit_normalized = normalize_digits(sanitized)
    if digit_normalized != sanitized:
        redacted_norm = digit_normalized
        for pattern, replacement in _REDACTIONS:
            redacted_norm = pattern.sub(replacement, redacted_norm)
        if redacted_norm != digit_normalized:
            sanitized = redacted_norm
    if any(pattern.search(sanitized) for pattern in _RESIDUAL_HIGH_RISK):
        raise AIEgressDenied("AI de-identification confidence gate rejected the payload")
    return sanitized


def prepare_ai_messages(
    messages: list[dict[str, Any]],
    *,
    tenant_id: int | None = None,
    known_pii: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Authorize and transform provider messages without logging their content."""
    mode = get_external_ai_phi_mode()
    if mode == "deny":
        logger.warning("External AI egress denied by policy", extra={"tenant_id": tenant_id})
        raise AIEgressDenied("External AI processing is disabled by privacy policy")

    if mode == "contracted":
        approved = os.getenv("EXTERNAL_AI_CONTRACT_APPROVED", "false").strip().lower()
        if approved not in _TRUE:
            logger.error(
                "External AI contracted mode lacks approval marker",
                extra={"tenant_id": tenant_id},
            )
            raise AIEgressDenied("External AI contractual approval is not configured")
        return deepcopy(messages)

    prepared = deepcopy(messages)
    for idx, message in enumerate(prepared):
        role = str(message.get("role") or "").strip().lower()
        if role not in {"system", "user", "assistant"}:
            raise AIEgressDenied("Untrusted AI message role rejected by egress policy")
        if role == "system" and idx > 0:
            raise AIEgressDenied("Non-leading system message rejected by egress policy")
        content = message.get("content")
        if isinstance(content, str):
            message["content"] = _deidentify(content, known_pii=known_pii)
        elif content is not None:
            raise AIEgressDenied("Unsupported AI message content cannot be de-identified")
    logger.info("External AI payload de-identified", extra={"tenant_id": tenant_id})
    return prepared
