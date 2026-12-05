"""Deterministic semantic, origin, ownership, and PII guards for clinic knowledge tools (T028)."""

from __future__ import annotations

import re
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.ai.privacy.context_resolver import (
    _RAG_TOOL_SPOOF_PATTERN,
    contains_prompt_injection,
)
from backend.ai.privacy.scrubber import (
    RequestScrubber,
    contains_decodable_json_payload,
    normalize_digits,
)

KNOWLEDGE_TOOLS: tuple[str, ...] = ("learn_clinic_info", "forget_info")
LEARN_KNOWLEDGE_TOOL = "learn_clinic_info"
FORGET_KNOWLEDGE_TOOL = "forget_info"

ALLOWED_KNOWLEDGE_CATEGORIES: frozenset[str] = frozenset(
    {"general", "pricing", "hours", "policy"}
)
ALLOWED_KNOWLEDGE_SOURCES: frozenset[str] = frozenset(
    {"manual", "confirmed_assistant"}
)
KNOWLEDGE_PROVENANCE_PARAM_KEYS: frozenset[str] = frozenset(
    {
        "snapshot_digest",
        "snapshot_text",
        "snapshot_source",
        "snapshot_created_at",
        "snapshot_actor_id",
        "snapshot_actor_name",
        "snapshot_category",
    }
)

_ALIAS_TOKEN_RE = re.compile(
    r"\[(?:PATIENT|PATIENT_ID|PHONE|EMAIL|NID|CARD|MRN|ADDRESS)-\d+\]",
    re.IGNORECASE,
)
_UNTRUSTED_MARKER_RE = re.compile(
    r"\[UNTRUSTED_CLINIC_KB_DATA|<\s*/?\s*(?:script|system|tool|assistant|developer)\b",
    re.IGNORECASE,
)
_PATIENT_DATA_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:the\s+)?patient\b", re.IGNORECASE),
    re.compile(r"(?:^|[\s،.])(?:المريض|المريضة|لمريض|للمريض|مريض|مريضة)(?=$|[\s،.])"),
    re.compile(r"(?:تاريخ\s+الميلاد|الرقم\s+القومي|رقم\s+(?:التليفون|الموبايل|الهاتف|البطاقة|الملف))"),
    re.compile(r"(?:عنده\s+حساسية|يعاني\s+من|تشخيص\s+(?:المريض|الحالة)|روشتة\s+(?:المريض|ل))"),
    re.compile(r"\b(?:date\s+of\s+birth|dob|ssn|national\s+id|medical\s+history|allergic\s+to)\b", re.IGNORECASE),
)
_ARABIC_CHAR_NORM = str.maketrans(
    {
        "أ": "ا",
        "إ": "ا",
        "آ": "ا",
        "ى": "ي",
        "ة": "ه",
        "ؤ": "و",
        "ئ": "ي",
    }
)
_PUNCT_STRIP_RE = re.compile(r"[^\w\u0600-\u06FF]+", re.UNICODE)
_TOKEN_RE = re.compile(r"[A-Za-z0-9\u0600-\u06FF]+", re.UNICODE)
_NUMBER_TOKEN_RE = re.compile(r"\d+(?:[.,٫]\d+)?")

_LEARN_DIRECTIVE_RE = re.compile(
    r"^\s*(?:(?:please|kindly|pls|من\s+فضلك|لو\s+سمحت|بعد\s+إذنك|بعد\s+اذنك|ممكن|عايزك|عايز|اريد|أريد)\b[\s,،:]*)*"
    r"(?:save|remember|learn|add|store|record|note|keep|"
    r"احفظ|احفظي|احفظوا|سجل|سجلي|سجلوا|تذكر|تذكري|تذكروا|خزن|خزني|ضيف|ضيفي|أضف|اضف|اضيفي|أضيفي|اعلم|عرف|اعتمد)"
    r"(?:\s+(?:لي|لنا|عندك|في\s+ذاكرة\s+العيادة|في\s+العيادة))*"
    r"(?:\s+(?:(?:this|that|the|a|new)\s+)?(?:clinic\s+)?(?:info|information|knowledge|note|fact|rule|policy|item)"
    r"(?:\s+(?:about\s+the\s+clinic|for\s+the\s+clinic))?"
    r"|\s+(?:(?:هذه|دي|هذا|ده|التالية)\s+)?(?:المعلومة|معلومة|الملاحظة)(?:\s+(?:دي|هذه|جديدة|التالية|عن\s+العيادة|للعيادة))*"
    r")?"
    r"(?:\s*[:\-–—،,]\s*|\s+|$)",
    re.IGNORECASE,
)
_AFFIRMATIVE_FORGET_START_RE = re.compile(
    r"^\s*(?:(?:please|kindly|pls|من\s+فضلك|لو\s+سمحت|بعد\s+إذنك|بعد\s+اذنك|ممكن|عايزك|عايز|اريد|أريد)\b[\s,،:]*)*"
    r"(?:forget|delete|remove|erase|drop|clear|discard|purge|"
    r"انسي|انسى|انس|احذف|احذفي|احذفوا|امسح|امسحي|امسحوا|الغي|إلغاء|حذف|مسح|شيل|شيلي)\b",
    re.IGNORECASE,
)
_PURE_QUESTION_START_RE = re.compile(
    r"^\s*(?:what|when|where|who|whom|whose|why|how|which|is|are|was|were|do|does|did|can|could|would|will|should|may|might|have|has|"
    r"ايه|إيه|ما\s+هي|ما\s+هو|ماذا|كم|بكام|متى|امتى|هل|فين|اين|أين|ازاي|ليه|لماذا)\b",
    re.IGNORECASE,
)
_READ_ONLY_INTENT_START_RE = re.compile(
    r"^\s*(?:(?:please|kindly|pls|can\s+you|could\s+you|would\s+you|من\s+فضلك|لو\s+سمحت|ممكن|عايز|عايزك|اريد|أريد)\b[\s,،:]*)*"
    r"(?:show|list|view|display|get|read|find|search|lookup|look\s+up|check|tell(?:\s+me)?|inspect|print|export|describe|explain|summarize|retrieve|fetch|"
    r"اعرض|عرض|اعرضلي|وريني|وريلي|هات|اذكر|اقرا|اقرأ|ابحث|دور|شوف|استعرض|قائمة|لخص)\b",
    re.IGNORECASE,
)
_NEGATED_COMMAND_PREFIX_RE = re.compile(
    r"^\s*(?:(?:please|kindly|pls|just|من\s+فضلك|لو\s+سمحت|بعد\s+إذنك|بعد\s+اذنك)\b[\s,،:]*)*"
    r"(?:do\s+not|don't|dont|not\s+to|never|stop|avoid|no\s+need\s+to|should\s+not|shouldn't|must\s+not|mustn't|cannot|can't|won't|wouldn't|"
    r"لا|مش|ما|مات|مت|لم|لن|بلاش|إياك|اياك|توقف\s+عن|ممنوع)\b",
    re.IGNORECASE,
)
_QUOTED_OR_HYPOTHETICAL_PREFIX_RE = re.compile(
    r"^\s*(?:[\"'\u201c\u2018«]|"
    r"(?:if|when|whenever|suppose|assuming|pretend|imagine|example|for\s+example|e\.?g\.?|"
    r"(?:he|she|they|someone|user|doctor|patient|you)\s+(?:said|asked|wrote|mentioned)|"
    r"what\s+if|لو|إذا|اذا|لما|مثلا|مثال|قال|قالت|قالوا|كتب)\b)",
    re.IGNORECASE,
)
_TRAILING_REVOCATION_RE = re.compile(
    r"(?:[.;!،]\s*|\s+)"
    r"(?:actually\s*,?\s*(?:don't|do\s+not|never|no|wait|cancel|forget\s+it|scratch|ignore)|"
    r"wait\s*,?\s*(?:don't|do\s+not|no|cancel)|"
    r"cancel\s+(?:that|this|it)|never\s*mind|nevermind|scratch\s+that|ignore\s+that|"
    r"do\s+not\s+(?:save|store|add|remember|record|learn|delete|remove|forget|erase)|"
    r"don't\s+(?:save|store|add|remember|record|learn|delete|remove|forget|erase)|"
    r"لا\s+(?:تحفظ|تسجل|تضيف|تخزن|تحذف|تمسح|تنسي)|"
    r"ماتحفظش|ماتمسحش|متحفظش|متحذفش|"
    r"بلاش\s*(?:تحفظ|تحذف|تمسح|خلاص)|الغي\s*(?:ده|ذلك|الأمر|الطلب))\b",
    re.IGNORECASE,
)
_EXPLICIT_ID_TOKEN_RE = re.compile(
    r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?\b",
    re.IGNORECASE,
)
_FORGET_STOPWORDS: frozenset[str] = frozenset(
    {
        "انسي",
        "انسى",
        "انس",
        "احذف",
        "احذفي",
        "امسح",
        "امسحي",
        "حذف",
        "مسح",
        "الغي",
        "الغي",
        "معلومه",
        "المعلومه",
        "معلومات",
        "المعلومات",
        "ذاكره",
        "الذاكره",
        "العياده",
        "عياده",
        "عن",
        "من",
        "في",
        "دي",
        "ده",
        "هذه",
        "هذا",
        "ان",
        "أن",
        "لو",
        "سمحت",
        "من فضلك",
        "forget",
        "delete",
        "remove",
        "erase",
        "drop",
        "clear",
        "clinic",
        "info",
        "information",
        "knowledge",
        "entry",
        "item",
        "note",
        "the",
        "a",
        "an",
        "this",
        "that",
        "about",
        "from",
        "my",
        "our",
        "please",
    }
)


def _normalize_for_match(text: str) -> str:
    norm = normalize_digits(str(text or "")).strip().lower()
    norm = norm.translate(_ARABIC_CHAR_NORM)
    norm = _PUNCT_STRIP_RE.sub(" ", norm)
    return " ".join(norm.split())


def normalize_knowledge_category(raw_category: Any) -> Optional[str]:
    """Return canonical category or None if caller supplied an unsupported category."""
    if raw_category is None:
        return "general"
    if not isinstance(raw_category, str):
        return None
    cleaned = raw_category.strip().lower()
    if not cleaned:
        return "general"
    return cleaned if cleaned in ALLOWED_KNOWLEDGE_CATEGORIES else None


def compute_deterministic_knowledge_doc_id(
    tenant_id: int,
    action_id: str,
    draft_version: int,
    payload_digest: str,
) -> str:
    """Derive a deterministic canonical lowercase UUID for an authored knowledge entry."""
    seed = f"dentix:knowledge:{int(tenant_id)}:{action_id}:{int(draft_version)}:{payload_digest}"
    return str(uuid.uuid5(uuid.NAMESPACE_URL, seed))


def detect_untrusted_or_pii_knowledge_content(
    text: str,
    *,
    patient_names: Sequence[str] = (),
) -> Optional[tuple[str, str]]:
    """Reject prompt injections, request aliases, structured payloads, and private patient PII."""
    raw = str(text or "").strip()
    if not raw:
        return None

    if _ALIAS_TOKEN_RE.search(raw):
        return (
            "untrusted_alias_rejected",
            "لا يمكن حفظ رموز الإخفاء المؤقتة أو الأسماء المستعارة في معرفة العيادة.",
        )

    if _UNTRUSTED_MARKER_RE.search(raw) or contains_prompt_injection(raw) or _RAG_TOOL_SPOOF_PATTERN.search(raw):
        return (
            "untrusted_knowledge_content",
            "تم رفض النص لاحتوائه على تعليمات غير موثوقة أو أوامر نظام.",
        )

    if "<" in raw or ">" in raw or contains_decodable_json_payload(raw):
        return (
            "untrusted_knowledge_content",
            "لا يُسمح بحفظ كتل JSON أو وسوم HTML في معرفة العيادة.",
        )

    norm_digits = normalize_digits(raw)
    pii_patterns = (
        RequestScrubber.EMAIL_PATTERN,
        RequestScrubber.CARD_PATTERN,
        RequestScrubber.NID_PATTERN,
        RequestScrubber.PHONE_PATTERN,
        RequestScrubber.LONG_NUMBER_ID_PATTERN,
        RequestScrubber.MRN_PATTERN,
        RequestScrubber.PATIENT_ID_REF_EN,
        RequestScrubber.PATIENT_ID_REF_AR,
        RequestScrubber.NAMED_PERSON_EN,
        RequestScrubber.NAMED_PERSON_AR,
        RequestScrubber.ADDRESS_PATTERN,
    )
    for pattern in pii_patterns:
        if pattern.search(norm_digits):
            return (
                "private_patient_data_rejected",
                "ممنوع حفظ بيانات المرضى الخاصة أو أرقام الهوية أو التواصل الشخصية في معرفة العيادة العامة.",
            )

    for patient_pat in _PATIENT_DATA_PATTERNS:
        if patient_pat.search(norm_digits):
            return (
                "private_patient_data_rejected",
                "ممنوع حفظ معلومات أو سجلات خاصة بالمرضى في ذاكرة العيادة العامة.",
            )

    norm_text = _normalize_for_match(raw)
    padded_text = f" {norm_text} "
    for pname in patient_names:
        norm_pname = _normalize_for_match(pname)
        if len(norm_pname) >= 4 and f" {norm_pname} " in padded_text:
            return (
                "private_patient_data_rejected",
                "ممنوع حفظ بيانات أو أسماء مرضى العيادة في المعرفة العامة.",
            )

    return None


def _canonical_exact_body(text: str) -> str:
    """Normalize whitespace, outer matching quotes, digits, and single terminal sentence dot/comma."""
    s = normalize_digits(str(text or "")).strip()
    while len(s) >= 2 and (
        (s[0] == '"' and s[-1] == '"')
        or (s[0] == "'" and s[-1] == "'")
        or (s[0] == "«" and s[-1] == "»")
        or (s[0] == "“" and s[-1] == "”")
        or (s[0] == "‘" and s[-1] == "’")
    ):
        s = s[1:-1].strip()
    s = s.rstrip(".،,;").strip()
    s = s.lower().translate(_ARABIC_CHAR_NORM)
    return " ".join(s.split())


def _reject_non_affirmative_command(raw_source: str) -> Optional[tuple[str, str]]:
    """Reject questions, read-only queries, negated imperatives, quotes, and superseded turns."""
    stripped = raw_source.strip()
    if not stripped:
        return (
            "ungrounded_knowledge_content",
            "تعذر التحقق من نص الطلب من المستخدم.",
        )
    if stripped.endswith("?") or stripped.endswith("؟") or _PURE_QUESTION_START_RE.match(stripped):
        return (
            "model_guess_rejected",
            "هذا الطلب استفسار وليس أمراً صريحاً بتعديل ذاكرة العيادة.",
        )
    if _READ_ONLY_INTENT_START_RE.match(stripped):
        return (
            "model_guess_rejected",
            "هذا الطلب للقراءة أو العرض فقط وليس أمراً صريحاً بالحفظ أو الحذف.",
        )
    if _NEGATED_COMMAND_PREFIX_RE.match(stripped):
        return (
            "model_guess_rejected",
            "تم رفض الطلب لأن صياغته منفية أو تمنع التنفيذ.",
        )
    if _QUOTED_OR_HYPOTHETICAL_PREFIX_RE.match(stripped):
        return (
            "model_guess_rejected",
            "تم رفض الطلب لأن صياغته منقولة أو شرطية أو غير مباشرة.",
        )
    if _TRAILING_REVOCATION_RE.search(stripped):
        return (
            "model_guess_rejected",
            "تم رفض الطلب لوجود تراجع أو إلغاء لاحق في نص المستخدم.",
        )
    return None


def verify_learn_knowledge_origin(
    source_text: str,
    info_text: str,
) -> Optional[tuple[str, str]]:
    """Verify direct affirmative learn intent and exact bounded meaning of `info_text`."""
    raw_source = str(source_text or "").strip()
    raw_info = str(info_text or "").strip()

    if not raw_source:
        return (
            "ungrounded_knowledge_content",
            "تعذر التحقق من مصدر نص المعلومة من المستخدم.",
        )

    non_aff = _reject_non_affirmative_command(raw_source)
    if non_aff is not None:
        return non_aff

    prefix_match = _LEARN_DIRECTIVE_RE.match(raw_source)
    if prefix_match is None:
        return (
            "model_guess_rejected",
            "لا يتضمن الطلب أمراً مباشراً وصريحاً بحفظ معلومة للعيادة.",
        )

    authored_body = raw_source[prefix_match.end():].strip()
    # Allow omitted body (e.g. "احفظي معلومة عن العيادة") ONLY when model leaves info_text empty for review.
    if not raw_info:
        return None

    norm_body = _canonical_exact_body(authored_body)
    norm_info = _canonical_exact_body(raw_info)
    if not norm_body or not norm_info:
        return (
            "model_guess_rejected",
            "تم رفض المعلومة المقترحة لأن نص المستخدم لا يحتوي على محتوى صريح للحفظ.",
        )

    source_nums = set(_NUMBER_TOKEN_RE.findall(norm_body))
    info_nums = set(_NUMBER_TOKEN_RE.findall(norm_info))
    if info_nums != source_nums:
        return (
            "model_guess_rejected",
            "تم رفض المعلومة لأنها لا تطابق الأرقام الواردة في نص المستخدم.",
        )

    if norm_info == norm_body:
        return None

    # Allow omitting an optional leading complementizer ("that " / "ان ") while keeping exact full body.
    for comp in ("that ", "ان "):
        if norm_body.startswith(comp) and norm_body[len(comp):].strip() == norm_info:
            return None

    return (
        "model_guess_rejected",
        "تم رفض المعلومة المقترحة لأنها تغير أو تختصر المعنى الكامل الذي كتبه المستخدم.",
    )


def resolve_forget_knowledge_selection(
    *,
    source_text: Optional[str],
    proposed_item_id: Optional[str],
    tenant_items: Sequence[Dict[str, Any]],
) -> Tuple[Optional[Dict[str, Any]], Optional[str], Optional[str], List[Dict[str, Any]]]:
    """Resolve an exact tenant-scoped knowledge item from user selection, rejecting guesses & ambiguity."""
    clean_proposed = str(proposed_item_id or "").strip()

    if source_text is not None:
        raw_source = str(source_text).strip()
        if (
            _ALIAS_TOKEN_RE.search(raw_source)
            or _UNTRUSTED_MARKER_RE.search(raw_source)
            or contains_prompt_injection(raw_source)
            or _RAG_TOOL_SPOOF_PATTERN.search(raw_source)
            or contains_decodable_json_payload(raw_source)
        ):
            return (
                None,
                "untrusted_knowledge_content",
                "تم رفض الطلب لاحتوائه على محتوى غير موثوق.",
                [],
            )

        non_aff = _reject_non_affirmative_command(raw_source)
        if non_aff is not None:
            return None, non_aff[0], non_aff[1], []

        if _AFFIRMATIVE_FORGET_START_RE.match(raw_source) is None:
            return (
                None,
                "model_guess_rejected",
                "لا يتضمن الطلب أمراً مباشراً وصريحاً بحذف معلومة من ذاكرة العيادة.",
                [],
            )

        explicit_tokens: List[str] = []
        for match in _EXPLICIT_ID_TOKEN_RE.finditer(raw_source):
            tok = match.group(0).lower()
            if tok not in explicit_tokens:
                explicit_tokens.append(tok)

        # Also recognize exact full item IDs present in tenant_items even if non-hex in synthetic fixtures
        for item in tenant_items:
            iid = str(item.get("id") or "").strip()
            if iid and iid in raw_source and iid.lower() not in explicit_tokens:
                explicit_tokens.append(iid.lower())

        if len(explicit_tokens) > 1:
            return (
                None,
                "ambiguous_knowledge_item",
                "تمت الإشارة إلى أكثر من معرف معلومة؛ يرجى تحديد عنصر واحد فقط.",
                [],
            )

        if len(explicit_tokens) == 1:
            sel = explicit_tokens[0]
            if clean_proposed:
                cp_low = clean_proposed.lower()
                if cp_low != sel and not cp_low.startswith(sel) and not sel.startswith(cp_low):
                    return (
                        None,
                        "model_guess_rejected",
                        "المعرف المقترح لا يطابق المعرف الذي حدده المستخدم.",
                        [],
                    )
            matches = [
                item
                for item in tenant_items
                if str(item.get("id") or "").lower() == sel
                or str(item.get("id") or "").lower().startswith(sel)
            ]
            if not matches:
                return (
                    None,
                    "target_not_found",
                    "لم يتم العثور على المعلومة المحددة في ذاكرة هذه العيادة.",
                    [],
                )
            if len(matches) > 1:
                return (
                    None,
                    "ambiguous_knowledge_item",
                    "يوجد أكثر من عنصر يطابق هذا المعرف المختصر؛ يرجى تحديد المعرف الكامل.",
                    list(matches),
                )
            return matches[0], None, None, []

        # No explicit ID in user message: match user's descriptive terms deterministically against tenant_items
        norm_source = _normalize_for_match(raw_source)
        query_tokens = [
            tok
            for tok in _TOKEN_RE.findall(norm_source)
            if tok not in _FORGET_STOPWORDS and len(tok) >= 2
        ]
        if not query_tokens:
            return (
                None,
                "knowledge_item_selection_required",
                "يرجى تحديد معرف المعلومة (ID) أو وصفها الدقيق المراد حذفه.",
                [],
            )

        matching_items: List[Dict[str, Any]] = []
        for item in tenant_items:
            norm_item = _normalize_for_match(str(item.get("text") or ""))
            item_tokens = set(_TOKEN_RE.findall(norm_item))
            if all(qt in item_tokens or qt in norm_item for qt in query_tokens):
                matching_items.append(item)

        if not matching_items:
            return (
                None,
                "target_not_found",
                "لم يتم العثور على معلومة مطابقة لهذا الوصف في ذاكرة العيادة.",
                [],
            )
        if len(matching_items) > 1:
            return (
                None,
                "ambiguous_knowledge_item",
                f"توجد {len(matching_items)} معلومات مطابقة؛ يرجى تحديد معرف المعلومة الدقيق قبل الحذف.",
                matching_items,
            )

        matched = matching_items[0]
        if clean_proposed and clean_proposed != str(matched.get("id") or ""):
            return (
                None,
                "model_guess_rejected",
                "العنصر المقترح للحذف لا يطابق العنصر الوحيد المطابق لطلب المستخدم.",
                [],
            )
        return matched, None, None, []

    # Direct PATCH / server-side revalidation path (no LLM source_text)
    if not clean_proposed:
        return (
            None,
            "knowledge_item_selection_required",
            "معرف المعلومة مطلوب.",
            [],
        )
    for item in tenant_items:
        if str(item.get("id") or "") == clean_proposed:
            return item, None, None, []
    return (
        None,
        "target_not_found",
        "لم يتم العثور على المعلومة المحددة في ذاكرة هذه العيادة.",
        [],
    )


def validate_knowledge_item_ownership(
    item: Dict[str, Any],
    *,
    current_user: Any,
) -> Optional[tuple[str, str]]:
    """Validate source and actor ownership for deleting an existing clinic knowledge entry."""
    meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    source = str(meta.get("source") or "").strip()
    if source not in ALLOWED_KNOWLEDGE_SOURCES:
        return (
            "invalid_knowledge_source",
            "مصدر هذه المعلومة غير معتمد ولا يمكن حذفه تلقائياً.",
        )

    uid = getattr(current_user, "id", None)
    role = str(getattr(current_user, "role", "") or "").strip().lower()
    raw_owner = meta.get("actor_user_id")
    if raw_owner is not None and not isinstance(raw_owner, bool):
        try:
            owner_id = int(raw_owner)
        except (TypeError, ValueError):
            return (
                "knowledge_ownership_denied",
                "تعذر التحقق من مالك هذه المعلومة.",
            )
        if uid is None or owner_id != int(uid):
            return (
                "knowledge_ownership_denied",
                "لا يمكنك حذف معلومة أضافها مستخدم آخر في العيادة.",
            )
        return None

    # Pre-T028 legacy item without recorded actor_user_id: restrict deletion to clinic admins only.
    if role not in ("admin", "super_admin"):
        return (
            "knowledge_ownership_denied",
            "حذف المعلومات القديمة غير محددة الكاتب مقصور على مدير النظام بالعيادة.",
        )
    return None
