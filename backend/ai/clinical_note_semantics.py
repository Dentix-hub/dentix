"""Deterministic semantic preservation checks for AI-drafted clinical notes (T025)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re
from typing import Any, Optional, Sequence

from backend.models.clinical_core import FDI_TOOTH_KEYS

_ARABIC_INDIC_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789.")

_NEGATION_TOKENS = (
    "no",
    "not",
    "without",
    "negative",
    "absent",
    "denies",
    "denied",
    "deny",
    "none",
    "never",
    "free of",
    "ruled out",
    "rule out",
    "r/o",
    "لا",
    "لا يوجد",
    "لا توجد",
    "ولا",
    "ولا يوجد",
    "ولا توجد",
    "ليس",
    "ليست",
    "لم",
    "لن",
    "بدون",
    "بلا",
    "دون",
    "عدم",
    "عدم وجود",
    "انعدام",
    "غير",
    "غير مصاب",
    "غير موجود",
    "غير موجودة",
    "منفي",
    "خالي من",
    "خالية من",
    "خلو",
    "ما في",
    "مافي",
    "مافيش",
    "مفيش",
    "مأخدش",
    "مخدش",
    "معندوش",
    "عندوش",
    "مبياخدش",
    "مياخدش",
    "سلبي",
    "سلبية",
    "نفي",
    "ينفي",
    "تنفي",
    "نفى",
    "نفت",
    "ينكر",
    "تنكر",
    "أنكر",
    "أنكرت",
    "استبعاد",
    "مستبعد",
)

_SUSPICION_MARKERS = (
    "suspect",
    "suspected",
    "suspicion",
    "possible",
    "possibly",
    "probable",
    "probably",
    "likely",
    "may be",
    "might be",
    "query",
    "differential",
    "ddx",
    "rule out",
    "r/o",
    "?",
    "يشتبه",
    "مشتبه",
    "اشتباه",
    "احتمال",
    "محتمل",
    "مرجح",
    "قد يكون",
    "قد تكون",
    "ربما",
    "غير مؤكد",
    "غير مؤكدة",
    "تشخيص تفريقي",
)

_CERTAINTY_MARKERS = (
    "confirmed",
    "definite",
    "definitely",
    "diagnosed with",
    "established diagnosis",
    "proven",
    "مؤكد",
    "مؤكدة",
    "تشخيص مؤكد",
    "ثابت",
    "ثابتة",
    "قطعي",
    "قطعياً",
)

_INVENTED_CLAUSE_MARKERS = (
    "diagnosis:",
    "impression:",
    "assessment:",
    "recommendation:",
    "recommended:",
    "recommend ",
    "advise ",
    "prescribe ",
    "plan:",
    "التشخيص:",
    "التقييم:",
    "التوصية:",
    "التوصيات:",
    "نوصي",
    "يوصى",
    "ينصح ب",
    "الخطة العلاجية:",
    "العلاج المقترح:",
)

# Measurement / dosage pattern: number followed by a unit, or blood-pressure ratio N/M
_BP_PATTERN = re.compile(r"\b(\d{2,3})\s*/\s*(\d{2,3})\b")
_MEASUREMENT_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)\s*"
    r"(mg|mcg|ug|g|kg|ml|l|mm|cm|m|%|bpm|mmhg|c|f|°c|°f|days?|weeks?|months?|hrs?|hours?|"
    r"مجم|ملجم|جم|كجم|مل|ملم|مم|سم|بالمئة|يوم|أيام|ايام|أسبوع|أسابيع|شهر|أشهر|ساعة|ساعات|مرة|مرات)\b",
    re.IGNORECASE,
)

_UNIT_ALIASES = {
    "mlجم": "مجم",
    "ملجم": "مجم",
    "مجم": "مجم",
    "mg": "mg",
    "mcg": "mcg",
    "ug": "mcg",
    "g": "g",
    "جم": "جم",
    "kg": "kg",
    "كجم": "كجم",
    "ml": "ml",
    "مل": "مل",
    "l": "l",
    "mm": "mm",
    "ملم": "mm",
    "مم": "mm",
    "cm": "cm",
    "سم": "سم",
    "m": "m",
    "%": "%",
    "بالمئة": "%",
    "bpm": "bpm",
    "mmhg": "mmhg",
    "°c": "c",
    "c": "c",
    "°f": "f",
    "f": "f",
    "day": "days",
    "days": "days",
    "يوم": "days",
    "أيام": "days",
    "ايام": "days",
    "week": "weeks",
    "weeks": "weeks",
    "أسبوع": "weeks",
    "أسابيع": "weeks",
    "month": "months",
    "months": "months",
    "شهر": "months",
    "أشهر": "months",
    "hr": "hours",
    "hrs": "hours",
    "hour": "hours",
    "hours": "hours",
    "ساعة": "hours",
    "ساعات": "hours",
    "مرة": "times",
    "مرات": "times",
}

_TOOTH_CONTEXT_PATTERN = re.compile(
    r"(?:tooth|fdi|(?:ال)?سن|(?:ال)?ضرس|(?:ال)?رحى|(?:ال)?ناب|(?:ال)?قاطع)(?:\s+رقم)?\s*[:#\-]?\s*([1-8][1-8])\b"
    r"|#\s*([1-8][1-8])\b",
    re.IGNORECASE,
)
_BARE_FDI_PATTERN = re.compile(r"\b([1-8][1-8])\b")

_PALMER_TO_FDI = {
    **{f"UR{i}": f"1{i}" for i in range(1, 9)},
    **{f"UL{i}": f"2{i}" for i in range(1, 9)},
    **{f"LL{i}": f"3{i}" for i in range(1, 9)},
    **{f"LR{i}": f"4{i}" for i in range(1, 9)},
}
_PALMER_PATTERN = re.compile(r"\b(UR|UL|LL|LR)\s*([1-8])\b", re.IGNORECASE)

_CLINICAL_CONCEPTS = (
    ("allergy", ("allergy", "allergic", "حساسية")),
    ("bleeding", ("bleeding", "hemorrhage", "نزيف", "نزف")),
    ("pain", ("pain", "ache", "ألم", "الم", "وجع")),
    ("swelling", ("swelling", "edema", "تورم", "انتفاخ", "وذمة")),
    ("fever", ("fever", "حمى", "حرارة", "سخونة")),
    ("caries", ("caries", "decay", "cavity", "تسوس", "نخر")),
    ("abscess", ("abscess", "pus", "خراج", "صديد", "قيح")),
    ("fracture", ("fracture", "crack", "كسر", "شرخ", "صدع")),
    ("mobility", ("mobility", "loose", "حركة", "تخلخل")),
    ("periapical", ("periapical", "radiolucency", "ذروي", "ذروية", "شفوفية")),
    ("diabetes", ("diabetes", "diabetic", "سكري")),
    ("hypertension", ("hypertension", "ضغط")),
    ("pregnancy", ("pregnant", "pregnancy", "حمل", "حامل")),
    ("extraction", ("extraction", "extract", "خلع")),
    ("root_canal", ("rct", "endodontic", "root canal", "عصب", "جذور", "لب")),
    ("filling", ("filling", "restoration", "composite", "حشوة", "حشو", "ترميم")),
    ("crown", ("crown", "تاج", "تلبيسة")),
    ("scaling", ("scaling", "cleaning", "تنظيف", "جير")),
)

_PROCEDURE_CODES_RE = re.compile(r"\b(D\d{4}|EXO|RCT|FIL|CRN|SCL)\b", re.IGNORECASE)


@dataclass(frozen=True)
class ClinicalNoteSemanticCheckResult:
    ok: bool
    violations: tuple[str, ...]
    reason: Optional[str] = None


def normalize_clinical_text(text: str) -> str:
    return (text or "").translate(_ARABIC_INDIC_TRANS).strip()


def normalize_fdi_tooth_key(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    cleaned = normalize_clinical_text(str(value)).upper().lstrip("#")
    match_palmer = _PALMER_PATTERN.search(cleaned)
    if match_palmer:
        candidate = _PALMER_TO_FDI.get(f"{match_palmer.group(1).upper()}{match_palmer.group(2)}")
        if candidate in FDI_TOOTH_KEYS:
            return candidate
    digits_only = re.sub(r"[^0-9]", "", cleaned)
    if digits_only in FDI_TOOTH_KEYS:
        return digits_only
    return None


def extract_fdi_tooth_references(text: str, *, allow_bare: bool = True) -> set[str]:
    normalized = normalize_clinical_text(text)
    refs: set[str] = set()
    for match in _PALMER_PATTERN.finditer(normalized):
        mapped = _PALMER_TO_FDI.get(f"{match.group(1).upper()}{match.group(2)}")
        if mapped in FDI_TOOTH_KEYS:
            refs.add(mapped)
    for match in _TOOTH_CONTEXT_PATTERN.finditer(normalized):
        cand = match.group(1) or match.group(2)
        if cand in FDI_TOOTH_KEYS:
            refs.add(cand)
    if allow_bare:
        # Exclude numbers followed by measurement units (e.g., "38 c", "24 hours", "12 mg")
        stripped = _MEASUREMENT_PATTERN.sub(" ", normalized)
        stripped = _BP_PATTERN.sub(" ", stripped)
        for match in _BARE_FDI_PATTERN.finditer(stripped):
            cand = match.group(1)
            if cand in FDI_TOOTH_KEYS:
                refs.add(cand)
    return refs


def _extract_measurements(text: str) -> list[tuple[str, str]]:
    normalized = normalize_clinical_text(text).lower()
    out: list[tuple[str, str]] = []
    for match in _BP_PATTERN.finditer(normalized):
        out.append((f"{match.group(1)}/{match.group(2)}", "bp"))
    for match in _MEASUREMENT_PATTERN.finditer(normalized):
        raw_num = match.group(1).rstrip("0").rstrip(".") if "." in match.group(1) else match.group(1)
        if not raw_num:
            raw_num = "0"
        raw_unit = match.group(2).lower()
        out.append((raw_num, _UNIT_ALIASES.get(raw_unit, raw_unit)))
    return out


def _has_marker(text_lower: str, markers: Sequence[str]) -> bool:
    for marker in markers:
        if marker == "?":
            if "?" in text_lower or "؟" in text_lower:
                return True
            continue
        if marker.endswith((" ", ":")):
            if marker in text_lower:
                return True
            continue
        has_arabic = any("\u0600" <= ch <= "\u06ff" for ch in marker)
        prefix = r"(?:(?<!\w)[وفب]?)" if has_arabic else r"(?<!\w)"
        pattern = re.compile(rf"{prefix}{re.escape(marker)}(?!\w)", re.IGNORECASE)
        if pattern.search(text_lower):
            return True
    return False


def _has_negation(text_lower: str) -> bool:
    if _has_marker(text_lower, _NEGATION_TOKENS):
        return True
    # Egyptian/Levantine circumfix negation (e.g., مأخدش، معندوش، مبيحسش)
    return bool(re.search(r"(?<!\w)ما?[\u0621-\u064a]{3,}ش(?!\w)", text_lower))


def _concept_polarity(text_lower: str, aliases: Sequence[str]) -> Optional[bool]:
    """Return True if positive, False if negated near alias, None if concept absent."""
    found_any = False
    saw_negated = False
    saw_positive = False
    for alias in aliases:
        for match in re.finditer(rf"(?<!\w){re.escape(alias)}(?!\w)", text_lower):
            found_any = True
            start = max(0, match.start() - 32)
            end = min(len(text_lower), match.end() + 24)
            window_before = text_lower[start:match.start()]
            window_after = text_lower[match.end():end]
            if _has_negation(window_before) or _has_marker(
                window_after, ("absent", "negative", "ruled out", "منفي", "غير موجود", "غير موجودة", "مستبعد")
            ):
                saw_negated = True
            else:
                saw_positive = True
    if not found_any:
        return None
    if saw_negated and not saw_positive:
        return False
    if saw_positive and not saw_negated:
        return True
    return None


def verify_clinical_note_semantics(
    *,
    source_text: Optional[str],
    params: dict[str, Any],
) -> ClinicalNoteSemanticCheckResult:
    """Detect unauthorized clinical meaning rewrites between user text and drafted note params."""
    violations: list[str] = []
    source_norm = normalize_clinical_text(source_text or "")
    content_raw = str(params.get("content") or "").strip()
    content_norm = normalize_clinical_text(content_raw)
    if not source_norm or not content_norm:
        return ClinicalNoteSemanticCheckResult(ok=True, violations=())

    source_lower = source_norm.lower()
    content_lower = content_norm.lower()

    # 1. Negation polarity preservation (clause-concept level + overall negation cue flip)
    concept_mismatch = False
    matched_concepts = 0
    for _, aliases in _CLINICAL_CONCEPTS:
        src_pol = _concept_polarity(source_lower, aliases)
        dst_pol = _concept_polarity(content_lower, aliases)
        if src_pol is not None and dst_pol is not None:
            matched_concepts += 1
            if src_pol != dst_pol:
                concept_mismatch = True
                break
    if concept_mismatch:
        violations.append("negation_polarity_rewrite")
    elif matched_concepts == 0:
        src_has_neg = _has_negation(source_lower)
        dst_has_neg = _has_negation(content_lower)
        if src_has_neg != dst_has_neg:
            violations.append("negation_polarity_rewrite")
    else:
        src_neg_clauses = sum(
            1 for seg in re.split(r"[.!?\n؛;]+", source_lower) if seg.strip() and _has_negation(seg)
        )
        dst_neg_clauses = sum(
            1 for seg in re.split(r"[.!?\n؛;]+", content_lower) if seg.strip() and _has_negation(seg)
        )
        if src_neg_clauses > dst_neg_clauses:
            violations.append("negation_polarity_rewrite")

    # 2. Suspicion vs confirmed diagnosis preservation
    src_suspicious = _has_marker(source_lower, _SUSPICION_MARKERS)
    dst_suspicious = _has_marker(content_lower, _SUSPICION_MARKERS)
    dst_certain = _has_marker(content_lower, _CERTAINTY_MARKERS)
    src_certain = _has_marker(source_lower, _CERTAINTY_MARKERS)
    if src_suspicious and (not dst_suspicious or (dst_certain and not src_certain)):
        violations.append("suspicion_promoted_to_confirmed")

    # 3. Numeric values and units preservation (strict bidirectional equality)
    src_measures = _extract_measurements(source_norm)
    dst_measures = _extract_measurements(content_norm)
    if Counter(src_measures) != Counter(dst_measures):
        violations.append("value_or_unit_mismatch")

    # 4. Tooth references preservation
    src_teeth = extract_fdi_tooth_references(source_norm, allow_bare=True)
    dst_teeth = extract_fdi_tooth_references(content_norm, allow_bare=True)
    explicit_tooth = normalize_fdi_tooth_key(params.get("tooth_number"))
    preserved_dst_teeth = set(dst_teeth)
    if explicit_tooth:
        preserved_dst_teeth.add(explicit_tooth)
    if src_teeth and not src_teeth.issubset(preserved_dst_teeth):
        violations.append("tooth_reference_mismatch")
    if explicit_tooth and src_teeth and explicit_tooth not in src_teeth:
        violations.append("tooth_reference_mismatch")

    # 5. Procedure code preservation (when explicit codes appear)
    src_proc_codes = {m.upper() for m in _PROCEDURE_CODES_RE.findall(source_norm)}
    dst_proc_codes = {m.upper() for m in _PROCEDURE_CODES_RE.findall(content_norm)}
    if (src_proc_codes and not src_proc_codes.issubset(dst_proc_codes)) or (
        dst_proc_codes and not dst_proc_codes.issubset(src_proc_codes)
    ):
        violations.append("procedure_reference_mismatch")

    # 6. Prevent invented diagnoses or recommendations not present in user source text
    for marker in _INVENTED_CLAUSE_MARKERS:
        m_low = marker.lower()
        if m_low in content_lower and m_low not in source_lower:
            violations.append("invented_clinical_content")
            break

    deduped = tuple(dict.fromkeys(violations))
    if deduped:
        return ClinicalNoteSemanticCheckResult(
            ok=False,
            violations=deduped,
            reason=(
                "Clinical note draft altered essential clinical meaning ("
                + ", ".join(deduped)
                + ")."
            ),
        )
    return ClinicalNoteSemanticCheckResult(ok=True, violations=())


_EN_HEADER_RE = re.compile(
    r"^((?:please\s+)?(?:(?:record|add|write|save|log)\s+)?(?:(?:a|an|the)\s+)?(?:(?:medical|clinical|dental)\s+)?notes?"
    r"(?:\s+(?:for|to|in|on|regarding|about)\s+(?:the\s+)?(?:(?:patient|session|care\s+session|procedure|work[\s_]*item|tooth|fdi)\s*(?:id\s*)?(?:#?\d+)?|patient\s+file|chart)(?:\s+(?:and\s+)?(?:tooth|fdi)\s*#?\d+)?)*)"
    r"\s*[:：]\s*(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_AR_HEADER_RE = re.compile(
    r"^((?:(?:من\s+فضلك\s+)?(?:سجل|أضف|اضف|اكتب|دوّن|احفظ)(?:\s+لي)?(?:\s+(?:هذه\s+)?(?:الملاحظة|ملاحظة|ملاحظه)(?:\s+(?:طبية|طبيه|سريرية|سريريه))?)?"
    r"(?:\s+(?:للمريض|في\s+ملف\s+المريض|في\s+الجلسة|على\s+(?:السن|الضرس)|للسن|السن|للضرس|الضرس|للإجراء|للأجراء|للاجراء)(?:\s*(?:رقم\s*)?#?\d+)?)*"
    r"|(?:للمريض\s*(?:رقم\s*)?#?\d+|في\s+الجلسة(?:\s*(?:رقم\s*)?#?\d+)?|للإجراء\s*(?:رقم\s*)?#?\d+)\s+(?:من\s+فضلك\s+)?(?:سجل|أضف|اضف|اكتب|دوّن|احفظ)(?:\s+(?:لي|ملاحظة|ملاحظه))?))"
    r"\s*[:：]\s*(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_EN_BARE_CMD_RE = re.compile(
    r"^(?:please\s+)?(?:record|add|write|save|log)(?:\s+(?:a|an|the))?(?:\s+(?:medical|clinical|dental))?\s+notes?"
    r"(?:\s+(?:for|to|in|on)\s+(?:the\s+)?(?:(?:patient|session|care\s+session|procedure|work[\s_]*item|tooth|fdi)\s*(?:id\s*)?(?:#?\d+)?|patient\s+file|chart))*\s*[.!]?$",
    re.IGNORECASE,
)
_AR_BARE_CMD_RE = re.compile(
    r"^(?:من\s+فضلك\s+)?(?:سجل|أضف|اضف|اكتب|دوّن|احفظ)(?:\s+لي)?\s+(?:هذه\s+)?(?:الملاحظة|ملاحظة|ملاحظه)"
    r"(?:\s+(?:طبية|طبيه|سريرية|سريريه))?"
    r"(?:\s+(?:للمريض|في\s+ملف\s+المريض|في\s+الجلسة|على\s+(?:السن|الضرس)|للسن|السن|للضرس|الضرس|للإجراء|للأجراء|للاجراء)(?:\s*(?:رقم\s*)?#?\d+)?)*\s*[.!؟]?$",
    re.IGNORECASE,
)
_PROCEDURE_CMD_TARGET_RE = re.compile(
    r"(?:procedure|work[\s_]*item|للإجراء|للاجراء|للأجراء|الإجراء|إجراء)\s*(?:id\s*)?(?:رقم\s*)?[=:#]?\s*([1-9]\d*)\b"
    r"|work_item_id\s*[:=]\s*([1-9]\d*)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AuthorOriginNoteResult:
    """Result of validating and extracting verbatim author-origin note text."""

    status: str  # "exact" | "unclear" | "rejected"
    authored_content: Optional[str] = None
    reason: Optional[str] = None


def extract_anchored_note_command(
    source_text: Optional[str],
) -> Optional[tuple[str, str]]:
    """Split anchored ``<command header>: <body>`` note directives into ``(header, body)``."""
    clean = (source_text or "").strip()
    if not clean:
        return None
    for pattern in (_EN_HEADER_RE, _AR_HEADER_RE):
        match = pattern.match(clean)
        if match:
            header = (match.group(1) or "").strip()
            body = (match.group(2) or "").strip()
            if header and body:
                return header, body
    return None


_HEADER_TOOTH_PATTERN = re.compile(
    r"(?:tooth|fdi|(?:ال)?سن|(?:ال)?ضرس|(?:ال)?رحى|(?:ال)?ناب|(?:ال)?قاطع)(?:\s+رقم)?\s*[:#\-]?\s*([1-8][1-8])\b",
    re.IGNORECASE,
)


def extract_explicit_procedure_target_ids(source_text: Optional[str]) -> set[int]:
    """Extract procedure work_item_ids only from an explicit anchored command header (never the body)."""
    clean = normalize_clinical_text(source_text or "")
    if not clean:
        return set()
    parts = extract_anchored_note_command(clean)
    if parts is None:
        return set()
    header, _ = parts
    ids: set[int] = set()
    for match in _PROCEDURE_CMD_TARGET_RE.finditer(header):
        raw_id = match.group(1) or match.group(2)
        if raw_id:
            ids.add(int(raw_id))
    return ids


def extract_header_tooth_targets(header: Optional[str]) -> set[str]:
    """Extract FDI tooth keys only from an anchored command header using explicit tooth/Palmer keywords."""
    clean_header = normalize_clinical_text(header or "")
    if not clean_header:
        return set()
    refs: set[str] = set()
    for match in _PALMER_PATTERN.finditer(clean_header):
        mapped = _PALMER_TO_FDI.get(f"{match.group(1).upper()}{match.group(2)}")
        if mapped in FDI_TOOTH_KEYS:
            refs.add(mapped)
    for match in _HEADER_TOOTH_PATTERN.finditer(clean_header):
        cand = match.group(1)
        if cand in FDI_TOOTH_KEYS:
            refs.add(cand)
    return refs


def _is_bare_note_command(source_text: str) -> bool:
    """Return True only when user input matches an anchored command with zero clinical body."""
    clean = normalize_clinical_text(source_text or "").strip()
    if not clean:
        return True
    return bool(_EN_BARE_CMD_RE.match(clean) or _AR_BARE_CMD_RE.match(clean))


def derive_author_origin_clinical_note(
    *,
    source_text: Optional[str],
    params: dict[str, Any],
    allowed_numeric_ids: Optional[set[str]] = None,
) -> AuthorOriginNoteResult:
    """Derive exact author-origin note text via anchored grammar, require PATCH if unclear, or reject rewrites."""
    src_raw = (source_text or "").strip()
    proposed_raw = str(params.get("content") or "").strip()

    if not src_raw or _is_bare_note_command(src_raw):
        return AuthorOriginNoteResult(
            status="unclear",
            authored_content=None,
            reason="authored_note_required",
        )

    sem = verify_clinical_note_semantics(source_text=src_raw, params=params)
    if not sem.ok:
        return AuthorOriginNoteResult(
            status="rejected",
            authored_content=None,
            reason=sem.reason,
        )

    if proposed_raw == src_raw:
        return AuthorOriginNoteResult(status="exact", authored_content=src_raw)

    cmd_parts = extract_anchored_note_command(src_raw)
    if cmd_parts is not None:
        _, body_clean = cmd_parts
        if proposed_raw == body_clean:
            return AuthorOriginNoteResult(status="exact", authored_content=body_clean)

    # Do not strip arbitrary fragments or accept unanchored rewrites/truncations.
    return AuthorOriginNoteResult(
        status="rejected",
        authored_content=None,
        reason="Model output altered or omitted authored clinical wording.",
    )


class ProtectedNoteMergeConflictError(RuntimeError):
    """Raised when overlapping protected note entries exceed safe reconciliation bounds."""


def _optimal_disjoint_block_counts(
    lines: list[str],
    target_counts: Counter[tuple[str, ...]],
) -> Counter[tuple[str, ...]]:
    """Iteratively select disjoint complete line-block occurrences maximizing (covered_lines, sum_len_sq)."""
    positive_blocks = [blk for blk, cnt in target_counts.items() if cnt > 0 and blk]
    if not positive_blocks or not lines:
        return Counter()

    num_blocks = len(positive_blocks)
    cap = tuple(int(target_counts[blk]) for blk in positive_blocks)
    block_lengths = [len(blk) for blk in positive_blocks]
    block_lists = [list(blk) for blk in positive_blocks]

    by_first_line: dict[str, list[int]] = {}
    for b_idx, blk in enumerate(positive_blocks):
        by_first_line.setdefault(blk[0], []).append(b_idx)

    n_lines = len(lines)
    raw_matched: list[tuple[int, list[tuple[int, int]]]] = []
    for pos in range(n_lines):
        first_cands = by_first_line.get(lines[pos])
        if not first_cands:
            continue
        pos_cands: list[tuple[int, int]] = []
        for b_idx in first_cands:
            m = block_lengths[b_idx]
            if pos + m <= n_lines and lines[pos : pos + m] == block_lists[b_idx]:
                pos_cands.append((pos + m, b_idx))
        if pos_cands:
            raw_matched.append((pos, pos_cands))

    if not raw_matched:
        return Counter()

    # An isolated match cannot block another entry. Count it directly, up to its cap.
    overlapping_matches: list[tuple[int, list[tuple[int, int]]]] = []
    isolated_counts = [0] * num_blocks
    prev_max_end = -1
    total_raw = len(raw_matched)
    for idx, (pos, cands) in enumerate(raw_matched):
        next_pos = raw_matched[idx + 1][0] if idx + 1 < total_raw else n_lines
        max_end_here = max(end for end, _ in cands)
        if len(cands) == 1 and pos >= prev_max_end and next_pos >= cands[0][0]:
            b_idx = cands[0][1]
            if isolated_counts[b_idx] < cap[b_idx]:
                isolated_counts[b_idx] += 1
        else:
            overlapping_matches.append((pos, cands))
        if max_end_here > prev_max_end:
            prev_max_end = max_end_here

    max_frontier_states = 4096
    max_work_steps = 50000
    work_steps = 0

    # These counts are shared by every possible solution, so their score is constant.
    initial_counts = tuple(isolated_counts)
    current_states: dict[tuple[int, ...], tuple[int, int]] = {initial_counts: (0, 0)}
    pending_by_end: dict[int, dict[tuple[int, ...], tuple[int, int]]] = {}

    for pos, cands in overlapping_matches:
        ready_ends = [end_l for end_l in pending_by_end if end_l <= pos]
        if ready_ends:
            for end_l in ready_ends:
                bucket = pending_by_end.pop(end_l)
                for cnt_key, score in bucket.items():
                    prev_score = current_states.get(cnt_key)
                    if prev_score is None or score > prev_score:
                        current_states[cnt_key] = score
            if cap in current_states:
                break
            if len(current_states) > max_frontier_states:
                raise ProtectedNoteMergeConflictError(
                    "Concurrent protected clinical notes could not be reconciled safely; please refresh and retry."
                )

        existing_items = list(current_states.items())
        for counts, (s_lines, s_sq) in existing_items:
            for end_pos, b_idx in cands:
                if counts[b_idx] >= cap[b_idx]:
                    continue
                work_steps += 1
                if work_steps > max_work_steps:
                    raise ProtectedNoteMergeConflictError(
                        "Concurrent protected clinical notes could not be reconciled safely; please refresh and retry."
                    )
                m = block_lengths[b_idx]
                nxt_counts = (
                    counts[:b_idx] + (counts[b_idx] + 1,) + counts[b_idx + 1 :]
                )
                nxt_score = (s_lines + m, s_sq + (m * m))
                bucket = pending_by_end.setdefault(end_pos, {})
                prev_pending = bucket.get(nxt_counts)
                if prev_pending is None or nxt_score > prev_pending:
                    bucket[nxt_counts] = nxt_score

    for bucket in pending_by_end.values():
        for cnt_key, score in bucket.items():
            prev_score = current_states.get(cnt_key)
            if prev_score is None or score > prev_score:
                current_states[cnt_key] = score

    best_counts = max(current_states.items(), key=lambda kv: (kv[1], kv[0]))[0]
    out: Counter[tuple[str, ...]] = Counter()
    for b_idx, blk in enumerate(positive_blocks):
        if best_counts[b_idx] > 0:
            out[blk] = best_counts[b_idx]
    return out


def merge_protected_note_entries(
    live_text: Optional[str],
    incoming_text: Optional[str],
    recorded_entries: Sequence[Optional[str]],
) -> tuple[bool, Optional[str]]:
    """Preserve committed note entries present in live_text when an incoming snapshot omits them.

    Returns ``(changed, merged_text)``. When ``changed`` is ``False``, ``merged_text`` is
    returned untouched (preserving ``None`` and original manual whitespace).
    """
    if not live_text or not recorded_entries:
        return False, incoming_text

    parsed_entries: list[tuple[str, tuple[str, ...]]] = []
    event_counts: Counter[tuple[str, ...]] = Counter()
    for raw_entry in recorded_entries:
        clean_entry = (raw_entry or "").strip()
        if not clean_entry:
            continue
        blk = tuple(ln.strip() for ln in clean_entry.splitlines())
        parsed_entries.append((clean_entry, blk))
        event_counts[blk] += 1

    if not parsed_entries:
        return False, incoming_text

    live_lines = [ln.strip() for ln in live_text.splitlines()]
    live_quota = _optimal_disjoint_block_counts(live_lines, event_counts)
    if not any(live_quota.values()):
        return False, incoming_text

    incoming_str = incoming_text if isinstance(incoming_text, str) else ""
    incoming_lines = [ln.strip() for ln in incoming_str.splitlines()]
    incoming_quota = _optimal_disjoint_block_counts(incoming_lines, live_quota)

    missing_entries: list[str] = []
    for clean_entry, blk in parsed_entries:
        if live_quota[blk] <= 0:
            continue
        live_quota[blk] -= 1
        if incoming_quota[blk] > 0:
            incoming_quota[blk] -= 1
        else:
            missing_entries.append(clean_entry)

    if not missing_entries:
        return False, incoming_text

    base = incoming_str.rstrip() if incoming_str.strip() else ""
    appended = "\n".join(missing_entries)
    merged = f"{base}\n{appended}" if base else appended
    return True, merged
