"""
PII Scrubber Module.
Masks sensitive information (phones, national IDs, emails, cards, names, records)
using isolated, request-scoped aliases so PII is never leaked across requests,
users, or clinics, and never sent plaintext to external AI providers.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Dict, Iterable, Optional, Tuple


_ARABIC_INDIC_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
DEFAULT_MAX_JSON_DECODE_DEPTH = 3


def normalize_digits(text: str) -> str:
    """Convert Arabic-Indic and Persian digits to ASCII digits for reliable matching."""
    if not text:
        return text
    return text.translate(_ARABIC_INDIC_TRANS)


_CLINICAL_PRE_CTX = re.compile(
    r"(?:^|(?<![A-Za-z0-9_\u0621-\u065F\u0670-\u06D3]))(?:"
    r"tooth|teeth|fdi|site|location|surface|canal|root|pocket|depth|probing|width|length|height|size|"
    r"weight|temp|temperature|bp|pulse|score|grade|stage|age|aged|yr|yrs|dose|"
    r"amount|price|cost|fee|balance|total|qty|count|mg|ml|mm|cm|kg|%|#|"
    r"(?:و|ب|ف|ل|لل)?(?:ال)?(?:سن|أسنان|اسنان|ضرس|موقع|مكان|سطح|قناة|جذر|جيب|عمق|"
    r"مقاس|قراءة|قياس|نسبة|درجة|عمر|عمره|عمرها|وزن|حرارة|نبض|مبلغ|تكلفة|سعر|رصيد|اجمالي|إجمالي|عدد|جرعة)"
    r")\s*[:=#-]?\s*$",
    re.IGNORECASE,
)
_CLINICAL_POST_CTX = re.compile(
    r"^\s*(?:[%°]|(?:"
    r"years?|yrs?|yr|yo|y/o|months?|mos?|mo|weeks?|wks?|wk|days?|hours?|hrs?|hr|minutes?|mins?|min|seconds?|secs?|sec|"
    r"mm|cm|km|m|mg|ug|mcg|kg|g|ml|dl|l|iu|cc|hz|db|kv|ma|bpm|mmhg|"
    r"egp|usd|sar|eur|gbp|aed|percent|degrees?|"
    r"teeth|tooth|canals|roots|visits|sessions|times|units|tablets|capsules|drops|doses|"
    r"سنة|سنوات|عام|عاما|عاماً|أعوام|اعوام|شهر|شهور|أشهر|اشهر|أسبوع|اسبوع|أسابيع|اسابيع|"
    r"يوم|أيام|ايام|ساعة|ساعات|دقيقة|دقائق|مم|سم|متر|مجم|جم|كجم|مل|لتر|مللي|ملليمتر|مليلتر|"
    r"بالمائة|بالمية|درجة|نبضة|جنيه|جنيها|جنيهاً|ريال|دولار|يورو|درهم|"
    r"جلسة|جلسات|زيارة|زيارات|مرة|مرات|حبة|أقراص|قرص|كبسولة|نقط|جرعة|أسنان|اسنان|ضروس|قنوات"
    r")(?![A-Za-z0-9_\u0621-\u065F\u0670-\u06D3]))",
    re.IGNORECASE,
)


def is_protected_clinical_number(
    norm_text: str,
    val_start: int,
    val_end: int,
    *,
    check_units: bool = True,
) -> bool:
    """Return True if a numeric span is part of a decimal token, date/code, or clinical measurement/age."""
    if val_start > 0 and norm_text[val_start - 1] in {"/", "-", "["}:
        return True
    if val_end < len(norm_text) and norm_text[val_end] in {"/", "-", "]"}:
        return True
    # Preserve decimal and digit-grouped tokens (e.g. 46.5, 46٫5, ٤٦.٥, 1,001)
    if val_start >= 2 and norm_text[val_start - 1] in {".", ",", "٫"} and norm_text[val_start - 2].isdigit():
        return True
    if val_end + 1 < len(norm_text) and norm_text[val_end] in {".", ",", "٫"} and norm_text[val_end + 1].isdigit():
        return True
    if check_units:
        before = norm_text[max(0, val_start - 40) : val_start]
        after = norm_text[val_end : min(len(norm_text), val_end + 40)]
        if _CLINICAL_PRE_CTX.search(before) or _CLINICAL_POST_CTX.search(after):
            return True
    return False


def _contains_structured_json_element(value: object) -> bool:
    """Return True if decoded JSON holds an object or payload-bearing array."""
    if isinstance(value, dict):
        return True
    if isinstance(value, list):
        return any(
            isinstance(item, (dict, str))
            or (isinstance(item, list) and _contains_structured_json_element(item))
            for item in value
        )
    return False


def contains_decodable_json_payload(text: str) -> bool:
    """Detect whether text still embeds decodable JSON dict/payload-array structures."""
    if not text or ("{" not in text and "[" not in text):
        return False
    decoder = json.JSONDecoder()
    idx = 0
    n = len(text)
    while idx < n:
        nb = text.find("{", idx)
        nk = text.find("[", idx)
        cands = [pos for pos in (nb, nk) if pos != -1]
        if not cands:
            return False
        start = min(cands)
        try:
            parsed, end_idx = decoder.raw_decode(text, start)
        except (ValueError, TypeError):
            idx = start + 1
            continue
        if _contains_structured_json_element(parsed):
            return True
        idx = end_idx
    return False


class RequestScrubber:
    """Isolated per-request PII scrubber scoped to (tenant_id, user_id, request_id)."""

    # Pre-compiled patterns (applied on digit-normalized copy for numeric PII)
    EMAIL_PATTERN = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
    CARD_PATTERN = re.compile(r"\b(?:\d[ -]*?){13,16}\b")
    NID_PATTERN = re.compile(r"(?<!\d)[23]\d{13}(?!\d)|(?<!\d)\d{14}(?!\d)")
    PHONE_PATTERN = re.compile(
        r"(?<!\d)(?:\+?20|0020)?[\s\-]?0?1[0125](?:[\s\-]?\d){8}(?!\d)"
        r"|(?<!\d)\+\d{1,3}[\s\-]?\d{6,12}(?!\d)"
    )
    LONG_NUMBER_ID_PATTERN = re.compile(r"(?<!\d)\d{10,14}(?!\d)")
    MRN_PATTERN = re.compile(
        r"\b(?:"
        r"MRN[\s:#-]*(?:(?:no\.?|number|id)\s*[:=#-]?\s*)?"
        r"|(?:record|file|patient)(?:\s+(?:no\.?|number|id)|[\s:#-]*#|\s*[:#-])"
        r")\s*(?=[A-Za-z0-9-]*\d)[A-Za-z0-9-]{2,}\b",
        re.IGNORECASE,
    )
    PATIENT_ID_REF_EN = re.compile(
        r"\b(patient_id|patient\s+(?:id|no\.?|number)|patient\s*#|patient)\s*([:=#-]?)\s*(\d+)\b",
        re.IGNORECASE,
    )
    PATIENT_ID_REF_AR = re.compile(
        r"((?:ل?المريض(?:ة)?|مريض(?:ة)?|لمريض(?:ة)?|ملف)\s*(?:رقم|كود|#)?|(?:رقم|كود)\s+(?:ل?المريض(?:ة)?|الملف))\s*([:=#-]?)\s*(\d+)"
    )
    NAMED_PERSON_EN = re.compile(
        r"\b(?:patient_name|patient\s+name|full_name|name)\s*[:=-]\s*(?!\[)([A-Za-z\u0621-\u065F\u0670-\u06D3]+(?:\s+[A-Za-z\u0621-\u065F\u0670-\u06D3]+){0,3})",
        re.IGNORECASE,
    )
    NAMED_PERSON_AR = re.compile(
        r"(?:اسم[_\s]+المريض|اسم[_\s]+المريضة|المريضة|المريض)\s*[:=-]\s*(?!\[)([\u0621-\u065F\u0670-\u06D3]+(?:\s+[\u0621-\u065F\u0670-\u06D3]+){0,3})"
    )
    JSON_NAME_KV = re.compile(
        r'("(?:patient_name|full_name|name|اسم_المريض|اسم المريض)"\s*:\s*")([^"]+)(")',
        re.IGNORECASE,
    )
    JSON_ID_KV = re.compile(
        r'("(?:patient_id|national_id|nid|mrn)"\s*:\s*)(\d+|"[^"]+")',
        re.IGNORECASE,
    )
    ADDRESS_PATTERN = re.compile(
        r"(?:\b(?:address|lives?\s+at)|(?:العنوان|يسكن\s+في))\s*[:=-]?\s*([^\n،,;]{3,80})",
        re.IGNORECASE,
    )

    def __init__(
        self,
        tenant_id: Optional[int] = None,
        user_id: Optional[int] = None,
        request_id: Optional[str] = None,
        bound_patient_id: Optional[int] = None,
    ):
        self.tenant_id = tenant_id
        self.user_id = user_id
        self.request_id = request_id or uuid.uuid4().hex
        self.bound_patient_id = bound_patient_id
        self._aliases: Dict[str, str] = {}
        self._reverse: Dict[str, str] = {}
        self._counters: Dict[str, int] = {}

    def _register_alias(self, prefix: str, original: str) -> str:
        clean = original.strip()
        if not clean:
            return original
        if clean in self._reverse:
            return self._reverse[clean]
        idx = self._counters.get(prefix, 0)
        self._counters[prefix] = idx + 1
        token = f"[{prefix}-{idx}]"
        self._aliases[token] = clean
        self._reverse[clean] = token
        return token

    @property
    def aliases(self) -> Dict[str, str]:
        return dict(self._aliases)

    def known_values(self) -> list[str]:
        return list(self._aliases.values())

    def known_pii_values(self) -> list[str]:
        """Return only non-bare-numeric identity secrets for egress defense-in-depth.

        Excludes PATIENT_ID and short/bare numbers so local IDs (e.g. 46) never
        trigger global string replacement across tooth numbers or financial amounts.
        """
        result: list[str] = []
        for token, val in self._aliases.items():
            if token.startswith("[PATIENT_ID-"):
                continue
            clean = (val or "").strip()
            if not clean:
                continue
            if clean.isdigit() and len(clean) < 7:
                continue
            result.append(val)
        return result

    def scrub(
        self,
        text: str,
        extra_names: Optional[Iterable[str]] = None,
    ) -> str:
        """Scrub PII from text using this request's isolated alias table."""
        if not text:
            return text

        safe_text = text

        # 1. Replace explicit known patient/person names first (longest first)
        if extra_names:
            names = sorted(
                {n.strip() for n in extra_names if isinstance(n, str) and len(n.strip()) >= 2},
                key=len,
                reverse=True,
            )
            for name in names:
                if name in safe_text:
                    token = self._register_alias("PATIENT", name)
                    safe_text = safe_text.replace(name, token)

        # 2. Structured JSON / key-value PII fields and named person labels
        safe_text = self.JSON_NAME_KV.sub(
            lambda m: f'{m.group(1)}{self._register_alias("PATIENT", m.group(2))}{m.group(3)}',
            safe_text,
        )
        safe_text = self.JSON_ID_KV.sub(
            lambda m: f'{m.group(1)}"{self._register_alias("PATIENT_ID", m.group(2).strip(chr(34)))}"',
            safe_text,
        )
        safe_text = self.NAMED_PERSON_EN.sub(
            lambda m: f"name: {self._register_alias('PATIENT', m.group(1))}",
            safe_text,
        )
        safe_text = self.NAMED_PERSON_AR.sub(
            lambda m: f"اسم المريض: {self._register_alias('PATIENT', m.group(1))}",
            safe_text,
        )

        # 2b. Explicit patient ID references (English & Arabic, including Arabic-Indic digits)
        safe_text = self._scrub_patient_id_refs(safe_text)
        if self.bound_patient_id is not None:
            safe_text = self._scrub_bound_patient_id(safe_text, self.bound_patient_id)

        # 3. Emails & Addresses & MRN
        safe_text = self.EMAIL_PATTERN.sub(
            lambda m: self._register_alias("EMAIL", m.group(0)),
            safe_text,
        )
        safe_text = self.ADDRESS_PATTERN.sub(
            lambda m: f"address: {self._register_alias('ADDRESS', m.group(1))}",
            safe_text,
        )
        safe_text = self.MRN_PATTERN.sub(
            lambda m: self._register_alias("RECORD", m.group(0)),
            safe_text,
        )

        # 4. Normalize Arabic-Indic digits for numeric PII detection without corrupting non-numeric prose
        digit_norm = normalize_digits(safe_text)
        if digit_norm != safe_text:
            # Replace numeric PII matches found on digit_norm back in safe_text by span
            safe_text = self._scrub_numeric_spans(safe_text, digit_norm)
        else:
            safe_text = self._scrub_numeric_direct(safe_text)

        return safe_text

    _EXPLICIT_ID_PREFIX_EN = re.compile(
        r"(?:patient_id|patient\s+(?:id|no\.?|number)|patient\s*#)", re.IGNORECASE
    )
    _EXPLICIT_ID_PREFIX_AR = re.compile(r"(?:رقم|كود|#)")

    def _scrub_patient_id_refs(self, text: str) -> str:
        """Scrub patient_id / Arabic patient number references while preserving clinical quantities."""
        norm = normalize_digits(text)
        spans: list[tuple[int, int, str, str]] = []
        for pattern, explicit_re in (
            (self.PATIENT_ID_REF_EN, self._EXPLICIT_ID_PREFIX_EN),
            (self.PATIENT_ID_REF_AR, self._EXPLICIT_ID_PREFIX_AR),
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
                if not any(not (e <= os_ or s >= oe) for os_, oe, _, _ in spans):
                    spans.append((s, e, text[s:val_s], text[val_s:val_e]))
        if not spans:
            return text
        spans.sort(key=lambda item: item[0])
        parts: list[str] = []
        cursor = 0
        for s, e, prefix_txt, raw_id in spans:
            parts.append(text[cursor:s])
            parts.append(f"{prefix_txt}{self._register_alias('PATIENT_ID', raw_id)}")
            cursor = e
        parts.append(text[cursor:])
        return "".join(parts)

    def _scrub_bound_patient_id(self, text: str, bound_patient_id: int) -> str:
        """Mask standalone bound patient ID when used as identity while keeping clinical numbers."""
        pid_str = str(int(bound_patient_id))
        if not pid_str or not text:
            return text
        norm = normalize_digits(text)
        pattern = re.compile(rf"(?<!\d){re.escape(pid_str)}(?!\d)")
        spans: list[tuple[int, int]] = []
        for match in pattern.finditer(norm):
            s, e = match.span()
            if is_protected_clinical_number(norm, s, e, check_units=True):
                continue
            spans.append((s, e))
        if not spans:
            return text
        parts: list[str] = []
        cursor = 0
        for s, e in spans:
            parts.append(text[cursor:s])
            parts.append(self._register_alias("PATIENT_ID", text[s:e]))
            cursor = e
        parts.append(text[cursor:])
        return "".join(parts)

    def _scrub_numeric_direct(self, text: str) -> str:
        out = self.NID_PATTERN.sub(lambda m: self._register_alias("NID", m.group(0)), text)
        out = self.PHONE_PATTERN.sub(lambda m: self._register_alias("PHONE", m.group(0)), out)
        out = self.CARD_PATTERN.sub(lambda m: self._register_alias("CARD", m.group(0)), out)
        out = self.LONG_NUMBER_ID_PATTERN.sub(lambda m: self._register_alias("ID", m.group(0)), out)
        return out

    def _scrub_numeric_spans(self, original: str, normalized: str) -> str:
        """Apply numeric regexes on normalized digits and replace exact spans in original."""
        spans: list[tuple[int, int, str]] = []
        for prefix, pattern in (
            ("NID", self.NID_PATTERN),
            ("PHONE", self.PHONE_PATTERN),
            ("CARD", self.CARD_PATTERN),
            ("ID", self.LONG_NUMBER_ID_PATTERN),
        ):
            for match in pattern.finditer(normalized):
                s, e = match.span()
                if not any(not (e <= os_ or s >= oe) for os_, oe, _ in spans):
                    spans.append((s, e, prefix))
        if not spans:
            return original
        spans.sort(key=lambda item: item[0])
        parts: list[str] = []
        cursor = 0
        for s, e, prefix in spans:
            parts.append(original[cursor:s])
            parts.append(self._register_alias(prefix, original[s:e]))
            cursor = e
        parts.append(original[cursor:])
        return "".join(parts)

    def restore(
        self,
        text: str,
        *,
        tenant_id: Optional[int] = None,
        user_id: Optional[int] = None,
        request_id: Optional[str] = None,
    ) -> str:
        """Restore aliases only if caller scope matches this request scrubber."""
        if not text:
            return text
        if tenant_id is not None and self.tenant_id is not None and tenant_id != self.tenant_id:
            return text
        if user_id is not None and self.user_id is not None and user_id != self.user_id:
            return text
        if request_id is not None and request_id != self.request_id:
            return text

        restored = text
        for token, original in self._aliases.items():
            restored = restored.replace(token, original)
        return restored


class PIIScrubber:
    """Stateless-per-call PII scrubber preserving legacy static/instance interface."""

    PHONE_PATTERN = RequestScrubber.PHONE_PATTERN
    NID_PATTERN = RequestScrubber.NID_PATTERN

    def __init__(self):
        # Never store cross-request aliases on shared singleton instances.
        self.mapping: Dict[str, str] = {}

    @staticmethod
    def scrub(text: str) -> Tuple[str, Dict[str, str]]:
        """Scrub PII from text using a fresh per-call alias map."""
        if not text:
            return text, {}
        scoped = RequestScrubber()
        safe_text = scoped.scrub(text)
        return safe_text, scoped.aliases

    @staticmethod
    def restore(text: str, aliases: Dict[str, str]) -> str:
        """Restore aliases in text using the caller-supplied per-request map."""
        if not text or not aliases:
            return text
        restored = text
        for token, original in aliases.items():
            restored = restored.replace(token, original)
        return restored


scrubber = PIIScrubber()
