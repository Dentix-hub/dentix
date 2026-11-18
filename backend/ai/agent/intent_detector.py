"""
Intent Detector Module
Pre-processes user input to detect clear intents before LLM.
Bypasses LLM for patient registration intake so patient identity PII never reaches a provider.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import re
from typing import Any, Dict, List, Optional, Tuple

from backend.ai.privacy.scrubber import normalize_digits
from backend.utils.patient_search_normalization import patient_phone_search_hash


def _calculate_age_from_dob(dob: date) -> int:
    today = date.today()
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


@dataclass
class DetectedIntent:
    """Result of intent detection."""

    intent: str
    confidence: float  # 0.0 to 1.0
    extracted_data: Dict[str, Any]
    skip_llm: bool  # If True, skip LLM entirely
    missing_fields: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


_NON_NAME_WORDS = {
    "سجل",
    "سجلي",
    "تسجيل",
    "ضيف",
    "ضيفي",
    "أضف",
    "اضف",
    "إضافة",
    "اضافة",
    "انشئ",
    "أنشئ",
    "إنشاء",
    "انشاء",
    "افتح",
    "فتح",
    "ملف",
    "مريض",
    "مريضة",
    "مريضه",
    "المريض",
    "المريضة",
    "المريضه",
    "جديد",
    "جديدة",
    "جديده",
    "الجديد",
    "الجديدة",
    "الجديده",
    "للمريض",
    "لمريض",
    "لمريضة",
    "لمريضه",
    "بالبيانات",
    "المطلوبة",
    "المطلوبه",
    "بيانات",
    "اسمه",
    "اسمها",
    "الاسم",
    "اسم",
    "باسم",
    "تليفون",
    "تليفونه",
    "تليفونها",
    "وتليفونه",
    "وتليفونها",
    "التليفون",
    "رقم",
    "رقمه",
    "رقمها",
    "ورقمه",
    "ورقمها",
    "ورقم",
    "الرقم",
    "موبايل",
    "موبايله",
    "موبايلها",
    "هاتف",
    "هاتفه",
    "هاتفها",
    "جوال",
    "سن",
    "سنه",
    "سنها",
    "وسنه",
    "وسنها",
    "السن",
    "عمره",
    "عمرها",
    "وعمره",
    "وعمرها",
    "العمر",
    "سنة",
    "عام",
    "مواليد",
    "ميلاد",
    "تاريخ",
    "الميلاد",
    "عنوان",
    "عنوانه",
    "عنوانها",
    "العنوان",
    "ايميل",
    "إيميل",
    "بريد",
    "ذكر",
    "أنثى",
    "انثى",
    "انثي",
    "شكوى",
    "الشكوى",
    "ملاحظات",
    "ملاحظة",
    "طبيب",
    "دكتور",
    "قائمة",
    "قائمه",
    "أسعار",
    "اسعار",
    "register",
    "create",
    "add",
    "new",
    "patient",
    "file",
    "record",
    "name",
    "named",
    "called",
    "phone",
    "tel",
    "mobile",
    "number",
    "age",
    "aged",
    "dob",
    "birth",
    "born",
    "gender",
    "male",
    "female",
    "email",
    "address",
    "notes",
    "note",
    "history",
    "complaint",
    "doctor",
    "price",
    "list",
    "with",
    "and",
    "or",
    "is",
    "a",
    "an",
    "the",
    "for",
}

_NAME_BOUNDARY_RE = re.compile(
    r"(?:\b|\s+)(?:"
    r"عمر[هو]ا?|وعمر[هو]ا?|العمر|سن[هو]ا?|وسن[هو]ا?|السن|(?:عمر|سن)\s*(?:[:=\-]|\d)|"
    r"تاريخ\s*(?:الميلاد|ميلاد[هو]?ا?)|مواليد|ميلاد[هو]?ا?|ولد\s*(?:في|سنة|عام)|مولود(?:ة)?\s*في|"
    r"ورقم[هو]?ا?|رقم[هو]?ا?|الرقم|وتليفون[هو]?ا?|تليفون[هو]?ا?|التليفون|"
    r"وموبايل[هو]?ا?|موبايل[هو]?ا?|وهات[ف]?[هو]?ا?|هاتف[هو]?ا?|جوال[هو]?ا?|"
    r"وعنوان[هو]?ا?|عنوان[هو]?ا?|العنوان|ساكن(?:ة)?\s*في|"
    r"ايميل[هو]?ا?|إيميل[هو]?ا?|البريد|بريد[هو]?ا?|"
    r"الجنس|النوع|ذكر|أنثى|انثى|انثي|"
    r"الشكوى|شكوت[هو]?ا?|يشتكي|تشتكي|بيشتكي|بتشتكي|"
    r"التاريخ\s*المرضي|تاريخ[هو]?ا?\s*المرضي|يعاني|تعاني|"
    r"ملاحظات|ملاحظة|"
    r"معرف\s*الطبيب|رقم\s*الطبيب|دكتور\s*رقم|طبيب\s*رقم|الطبيب\s*المعالج|"
    r"قائمة\s*(?:الأسعار|اسعار)|معرف\s*قائمة|"
    r"phone|tel|mobile|age|aged|dob|date\s+of\s+birth|born|birth|"
    r"gender|sex|male|female|email|address|complaint|medical\s+history|history|notes?|"
    r"assigned_doctor_id|doctor_id|default_price_list_id|price_list_id"
    r")\b",
    re.IGNORECASE,
)

# Matches Egyptian mobile numbers in local (010/011/012/015) or international (+20/0020/20) format
_EGYPTIAN_PHONE_RE = re.compile(
    r"(?<!\d)(\+?\s*(?:(?:00)?20[\s\-\–\—\.\/\(\)]*0?1[0125]|01[0125])(?:[\s\-\–\—\.\/\(\)]*\d){8})(?!\d)"
)

_DOB_LABEL_PREFIX_STR = (
    r"(?:"
    r"تاريخ\s*(?:الميلاد|ميلاد[هو]?ا?)"
    r"|مواليد"
    r"|ميلاد[هو]?ا?"
    r"|ولد(?:ت)?\s*(?:في|سنة|عام|بتاريخ)?"
    r"|مولود(?:ة)?\s*(?:في|بتاريخ)?"
    r"|date\s+of\s+birth"
    r"|birth\s*date"
    r"|birthdate"
    r"|dob"
    r"|born(?:\s+on|\s+in)?"
    r")"
)
_DOB_LABEL_RE = re.compile(
    rf"(?<!\w){_DOB_LABEL_PREFIX_STR}(?!\w)\s*(?:[:=\-]|هو|هي|is)?\s*",
    re.IGNORECASE,
)
_DOB_CLAUSE_STOP_RE = re.compile(
    r"(?<!\w)(?:"
    r"عمر[هو]?ا?|وعمر[هو]?ا?|العمر|سن[هو]?ا?|وسن[هو]?ا?|السن|"
    r"تليفون[هو]?ا?|رقم[هو]?ا?|موبايل[هو]?ا?|هاتف[هو]?ا?|جوال[هو]?ا?|"
    r"عنوان[هو]?ا?|العنوان|ساكن(?:ة)?\s*في|ايميل[هو]?ا?|إيميل[هو]?ا?|البريد|"
    r"الجنس|النوع|الشكوى|شكوت[هو]?ا?|التاريخ\s*المرضي|ملاحظات|ملاحظة|"
    r"موعد[هو]?ا?|تاريخ\s*(?:الموعد|الحجز|الزيارة|الكشف|الجلسة|المتابعة)|"
    r"phone|tel|mobile|age|aged|gender|sex|email|address|complaint|history|notes?|"
    r"appointment|visit|booking|session|checkup|follow[\s\-]?up|doctor_id|assigned_doctor_id|price_list_id|default_price_list_id"
    r")(?!\w)",
    re.IGNORECASE,
)
_NON_BIRTH_DATE_LABEL_RE = re.compile(
    r"(?:"
    r"(?:appointment|visit|booking|session|checkup|follow[\s\-]?up|consult(?:ation)?|exam)\s*(?:date|on|at)?"
    r"|تاريخ\s*(?:الموعد|الحجز|الزيارة|الكشف|الجلسة|المتابعة)"
    r"|موعد(?:[هو]?ا?)?\s*(?:بتاريخ|يوم|في)?"
    r")\s*(?:[:=\-]|هو|هي|is|on)?\s*$",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?!\d)")
_DMY_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})[-/](\d{1,2})[-/](\d{4})(?!\d)")
_PARTIAL_DOB_TOKEN_RE = re.compile(r"(?<!\d)(?:(\d{1,2})[-/])?((?:19|20)\d{2})(?![-/\d])")
_UNKNOWN_DOB_RE = re.compile(
    r"(?:غير\s*معروف|مش\s*عارف|تقريبا|تقريباً|حوالي|unknown|approx\.?|approximately)",
    re.IGNORECASE,
)


class IntentDetector:
    """
    Keyword-based intent detection.
    Runs BEFORE the LLM to catch clear patterns and keep patient registration local.
    """

    PATIENT_REGISTRATION_KEYWORDS = [
        "سجل مريض",
        "سجلي مريض",
        "تسجيل مريض",
        "سجل مريضة",
        "سجلي مريضة",
        "تسجيل مريضة",
        "ضيف مريض",
        "ضيفي مريض",
        "اضف مريض",
        "أضف مريض",
        "اضافة مريض",
        "إضافة مريض",
        "ضيف مريضة",
        "اضف مريضة",
        "أضف مريضة",
        "انشئ مريض",
        "أنشئ مريض",
        "انشاء مريض",
        "إنشاء مريض",
        "افتح ملف جديد",
        "افتح ملف لمريض",
        "افتح ملف مريض جديد",
        "فتح ملف جديد",
        "فتح ملف مريض جديد",
        "مريض جديد",
        "مريضة جديدة",
        "مريضه جديده",
        "مريضه جديدة",
    ]

    ENGLISH_REGISTRATION_PATTERNS = [
        r"\b(?:register|create|add)\s+(?:a\s+)?(?:new\s+)?patient\b",
        r"\bnew\s+patient\s+(?:registration|file|record)\b",
        r"\bopen\s+(?:a\s+)?new\s+patient\s+file\b",
    ]

    PAYMENT_KEYWORDS = ["دفع", "سدد", "المريض دفع", "دفعت", "سددت"]
    APPOINTMENT_KEYWORDS = ["موعد", "حجز", "احجز", "احجزي"]

    def detect(
        self, user_input: str, context: Optional[Dict] = None
    ) -> Optional[DetectedIntent]:
        """
        Analyze user input and detect intent.
        Returns None if no clear intent detected (let LLM decide).
        """
        if not isinstance(user_input, str) or not user_input.strip():
            return None

        patient_intent = self._detect_patient_registration(user_input)
        if patient_intent:
            return patient_intent

        return None

    def _is_registration_trigger(self, raw_text: str, norm_text: str) -> bool:
        """Check whether the text expresses a patient registration intent."""
        for pat in self.ENGLISH_REGISTRATION_PATTERNS:
            if re.search(pat, raw_text, re.IGNORECASE):
                return True

        # Check explicit Arabic triggers
        strong_ar_triggers = (
            "سجل مريض",
            "سجلي مريض",
            "تسجيل مريض",
            "سجل مريضة",
            "سجل مريضه",
            "سجلي مريضة",
            "سجلي مريضه",
            "تسجيل مريضة",
            "تسجيل مريضه",
            "ضيف مريض",
            "ضيفي مريض",
            "اضف مريض",
            "أضف مريض",
            "اضافة مريض",
            "إضافة مريض",
            "ضيف مريضة",
            "ضيف مريضه",
            "اضف مريضة",
            "اضف مريضه",
            "أضف مريضة",
            "أضف مريضه",
            "انشئ مريض",
            "أنشئ مريض",
            "انشاء مريض",
            "إنشاء مريض",
            "افتح ملف جديد",
            "افتح ملف لمريض",
            "افتح ملف مريض",
            "فتح ملف جديد",
            "فتح ملف مريض",
        )
        if any(kw in raw_text or kw in norm_text for kw in strong_ar_triggers):
            return True

        # Indefinite "مريض جديد" / "مريضة جديدة" (not preceded by definite article "ال")
        if re.search(r"(?<![اأإآ]ل)مريض[ةه]?\s+جديد[ةه]?", raw_text):
            return True

        # "افتح ملف" is registration ONLY when paired with registration fields (phone/age/DOB)
        # so "افتح ملف أحمد محمد" remains get_patient_file.
        if "افتح ملف" in raw_text or "افتح ملف" in norm_text:
            norm_digits = normalize_digits(raw_text)
            if "المريض" not in raw_text and (
                self._extract_phone(raw_text) is not None
                or self._extract_age(raw_text) is not None
                or self._extract_dob_info(norm_digits)[0] is not None
            ):
                return True

        # Definite "المريض الجديد" triggers local registration only if user also supplied identity fields
        if re.search(r"المريض[ةه]?\s+الجديد[ةه]?", raw_text):
            norm_digits = normalize_digits(raw_text)
            if (
                self._extract_phone(raw_text) is not None
                or self._extract_age(raw_text) is not None
                or self._extract_dob_info(norm_digits)[0] is not None
                or self._extract_patient_name(raw_text) is not None
            ):
                return True

        return False

    def _detect_patient_registration(self, raw_input: str) -> Optional[DetectedIntent]:
        """Detect patient registration intent with local field extraction."""
        from backend.ai.utils.normalization import normalizer

        norm_text = normalizer.normalize(raw_input)
        if not self._is_registration_trigger(raw_input, norm_text):
            return None

        intake = self.extract_registration_fields(raw_input)
        extracted = intake["extracted_data"]
        missing_fields = intake["missing_fields"]
        warnings = intake["warnings"]

        name = extracted.get("patient_name")
        phone = extracted.get("phone")
        age = extracted.get("age")

        score = 0.60  # Registration intent always stays local (skip_llm=True)
        if name:
            score += 0.20
        if phone:
            score += 0.10
        if age is not None:
            score += 0.10
        if name and len(str(name).split()) >= 3:
            score += 0.05
        if warnings or missing_fields:
            score = min(score, 0.75)
        else:
            score = min(score, 1.0)

        return DetectedIntent(
            intent="patient_registration",
            confidence=score,
            extracted_data=extracted,
            skip_llm=True,
            missing_fields=missing_fields,
            warnings=warnings,
        )

    def extract_registration_fields(
        self,
        raw_input: str,
        *,
        base_data: Optional[Dict[str, Any]] = None,
        allow_bare_dob: bool = False,
        allow_bare_age: bool = False,
    ) -> Dict[str, Any]:
        """Extract supported patient registration fields locally without touching any LLM."""
        text = re.sub(r"\s+", " ", (raw_input or "")).strip()
        digit_norm_text = normalize_digits(text)

        warnings: List[str] = []

        # 1. Phone extraction (preserve supplied format with ASCII digits, strip internal separators)
        phones, phone_warning = self._extract_phones_with_status(digit_norm_text)
        if phone_warning:
            warnings.append(phone_warning)
        phone = phones[0] if len(phones) == 1 else None

        # 2. DOB and Age extraction
        dob_iso, dob_warning, dob_spans = self._extract_dob_info(
            digit_norm_text, allow_bare_dob=allow_bare_dob
        )
        if dob_warning:
            warnings.append(dob_warning)

        # Mask DOB spans, all full date tokens (including non-birth dates), and phone spans before age extraction
        all_date_spans = list(dob_spans)
        for date_re in (_ISO_DATE_RE, _DMY_DATE_RE):
            for m in date_re.finditer(digit_norm_text):
                all_date_spans.append(m.span())
        text_without_phones_and_dob = self._mask_spans(digit_norm_text, all_date_spans)
        for m in _EGYPTIAN_PHONE_RE.finditer(text_without_phones_and_dob):
            s, e = m.span()
            text_without_phones_and_dob = (
                text_without_phones_and_dob[:s]
                + (" " * (e - s))
                + text_without_phones_and_dob[e:]
            )

        explicit_age, age_warning = self._extract_age_with_status(
            text_without_phones_and_dob,
            allow_bare_age=allow_bare_age,
        )
        if age_warning and age_warning not in warnings:
            warnings.append(age_warning)

        # Reconcile DOB and explicit age
        resolved_age: Optional[int] = None
        resolved_dob: Optional[str] = None
        if dob_iso is not None and explicit_age is not None:
            dob_obj = date.fromisoformat(dob_iso)
            computed_age = _calculate_age_from_dob(dob_obj)
            if abs(int(explicit_age) - computed_age) > 0:
                if "inconsistent_age_and_dob" not in warnings:
                    warnings.append("inconsistent_age_and_dob")
                resolved_age = None
                resolved_dob = None
            else:
                resolved_age = computed_age
                resolved_dob = dob_iso
        elif dob_iso is not None:
            if "ambiguous_age_or_dob" not in warnings and "invalid_date_of_birth" not in warnings:
                dob_obj = date.fromisoformat(dob_iso)
                resolved_age = _calculate_age_from_dob(dob_obj)
                resolved_dob = dob_iso
        elif explicit_age is not None:
            if "ambiguous_age_or_dob" not in warnings and "invalid_age" not in warnings:
                resolved_age = explicit_age

        # 3. Name extraction (from original spelling with normalized digits)
        name, name_warning = self._extract_patient_name_with_status(digit_norm_text)
        if name_warning and name_warning not in warnings:
            warnings.append(name_warning)

        # 4. Optional fields (only when explicitly stated by the user)
        gender = self._extract_gender(digit_norm_text)
        email = self._extract_email(digit_norm_text)
        address = self._extract_labeled_field(
            digit_norm_text,
            r"(?:العنوان|عنوان[هو]?ا?|ساكن(?:ة)?\s*في|address)\s*[:=\-]?\s*([^,،\n\r;؛]+)",
        )
        medical_history = self._extract_labeled_field(
            digit_norm_text,
            r"(?:التاريخ\s*المرضي|تاريخ[هو]?ا?\s*المرضي|تاريخ\s*مرضي|يعاني\s*من|تعاني\s*من|medical\s+history|history)\s*[:=\-]?\s*([^,،\n\r;؛]+)",
        )
        chief_complaint = self._extract_labeled_field(
            digit_norm_text,
            r"(?:الشكوى\s*الرئيسية|الشكوى|شكوت[هو]?ا?|يشتكي\s*من|تشتكي\s*من|بيشتكي\s*من|بتشتكي\s*من|chief\s+complaint|complaint)\s*[:=\-]?\s*([^,،\n\r;؛]+)",
        )
        notes = self._extract_labeled_field(
            digit_norm_text,
            r"(?:ملاحظات\s*إضافية|ملاحظات|ملاحظة|notes?)\s*[:=\-]?\s*([^,،\n\r;؛]+)",
        )
        assigned_doctor_id = self._extract_int_field(
            digit_norm_text,
            r"(?:assigned_doctor_id|doctor_id|معرف\s*الطبيب|رقم\s*الطبيب|دكتور\s*رقم|طبيب\s*رقم)\s*[:=#\-]?\s*(\d+)",
        )
        default_price_list_id = self._extract_int_field(
            digit_norm_text,
            r"(?:default_price_list_id|price_list_id|قائمة\s*(?:الأسعار|اسعار)\s*رقم|معرف\s*قائمة\s*(?:الأسعار|اسعار))\s*[:=#\-]?\s*(\d+)",
        )

        merged: Dict[str, Any] = dict(base_data or {})
        if name is not None or "patient_name" not in merged:
            merged["patient_name"] = name if name is not None else merged.get("patient_name")
        if phone is not None or "phone" not in merged:
            merged["phone"] = phone if phone is not None else merged.get("phone")
        if phone_warning in {"ambiguous_phone", "invalid_phone"}:
            merged["phone"] = None

        if resolved_age is not None:
            merged["age"] = resolved_age
        elif "age" not in merged:
            merged["age"] = None

        if resolved_dob is not None:
            merged["date_of_birth"] = resolved_dob
        elif explicit_age is not None and dob_iso is None and not dob_warning:
            # Explicit age correction clears prior DOB if none was given
            merged.pop("date_of_birth", None)

        if any(
            w in warnings
            for w in ("ambiguous_age_or_dob", "inconsistent_age_and_dob", "invalid_date_of_birth", "invalid_age")
        ):
            merged["age"] = None
            merged.pop("date_of_birth", None)

        for opt_key, opt_val in (
            ("gender", gender),
            ("email", email),
            ("address", address),
            ("medical_history", medical_history),
            ("chief_complaint", chief_complaint),
            ("notes", notes),
            ("assigned_doctor_id", assigned_doctor_id),
            ("default_price_list_id", default_price_list_id),
        ):
            if opt_val is not None:
                merged[opt_key] = opt_val

        missing_fields: List[str] = []
        if not merged.get("patient_name"):
            missing_fields.append("patient_name")
        if not merged.get("phone"):
            missing_fields.append("phone")
        if merged.get("age") is None and not merged.get("date_of_birth"):
            missing_fields.append("age")

        return {
            "extracted_data": merged,
            "missing_fields": missing_fields,
            "warnings": warnings,
        }

    @staticmethod
    def _mask_spans(text: str, spans: List[Tuple[int, int]]) -> str:
        out = text
        for s, e in spans:
            out = out[:s] + (" " * (e - s)) + out[e:]
        return out

    def _extract_patient_name(self, text: str) -> Optional[str]:
        """Extract patient name from text."""
        name, _ = self._extract_patient_name_with_status(normalize_digits(text or ""))
        return name

    def _extract_patient_name_with_status(
        self, text: str
    ) -> Tuple[Optional[str], Optional[str]]:
        if "<" in text or ">" in text:
            return None, "invalid_patient_name"

        # 1. Explicit name markers (Arabic & English)
        explicit_patterns = [
            r"(?:اسم[هو]?ا?|باسم|الاسم\s*[:=\-]|patient\s+name\s*[:=\-]?|named|name\s*[:=\-])\s*([^\d,،\.\؟\?!\n\r;؛:]+)",
            r"(?:سجل|سجلي|تسجيل|ضيف|ضيفي|أضف|اضف|إضافة|اضافة|انشئ|أنشئ|افتح\s+ملف)\s+"
            r"(?:لـ?\s*)?(?:مريض[ةه]?|المريض[ةه]?)?\s*(?:جديد[ةه]?|الجديد[ةه]?)?\s*"
            r"(?:اسم[هو]?ا?|باسم)?\s*([^\d,،\.\؟\?!\n\r;؛:]+)",
            r"\b(?:register|create|add)\s+(?:a\s+)?(?:new\s+)?patient\s+(?:named\s+|called\s+|name\s*[:=\-]?\s*)?([^\d,،\.\؟\?!\n\r;؛:]+)",
        ]

        for idx, pattern in enumerate(explicit_patterns):
            match = re.search(pattern, text, re.IGNORECASE)
            if not match:
                continue
            raw_candidate = match.group(1).strip()
            candidate = self._clean_name_candidate(raw_candidate, explicit=(idx == 0))
            if candidate:
                return candidate, None

        return None, None

    def _clean_name_candidate(self, raw_candidate: str, *, explicit: bool = False) -> Optional[str]:
        if not raw_candidate:
            return None
        # Cut at the first field boundary marker
        boundary_match = _NAME_BOUNDARY_RE.search(raw_candidate)
        if boundary_match:
            raw_candidate = raw_candidate[: boundary_match.start()].strip()

        # Cut at email or punctuation
        raw_candidate = re.split(r"[,،;؛\.\؟\?!\(\)\[\]\{\}@/\\|+=]", raw_candidate, maxsplit=1)[0].strip()
        if not raw_candidate:
            return None

        tokens = [t.strip(" -_\"'«»") for t in raw_candidate.split() if t.strip(" -_\"'«»")]
        # Strip leading/trailing non-name keywords
        while tokens and (
            tokens[0].lower() in _NON_NAME_WORDS
            or re.sub(r"^[اأإآ]", "ا", tokens[0]) in _NON_NAME_WORDS
        ):
            tokens.pop(0)
        while tokens and (
            tokens[-1].lower() in _NON_NAME_WORDS
            or re.sub(r"^[اأإآ]", "ا", tokens[-1]) in _NON_NAME_WORDS
        ):
            tokens.pop()

        if not tokens:
            return None

        # Filter out tokens with digits or non-letter characters
        valid_tokens: List[str] = []
        for tok in tokens[:5]:
            if any(ch.isdigit() for ch in tok):
                break
            if tok.lower() in _NON_NAME_WORDS:
                break
            if not re.match(r"^[\u0600-\u06FFa-zA-Z'\-]+$", tok):
                return None
            valid_tokens.append(tok)

        if not valid_tokens:
            return None

        # Require at least 2 name tokens unless explicitly introduced by "اسمه"/"باسم"/"name:"
        if len(valid_tokens) == 1 and not explicit:
            return None

        joined = " ".join(valid_tokens).strip()
        if len(joined) < 3:
            return None
        return joined

    def _extract_phone(self, text: str) -> Optional[str]:
        """Extract phone number from text (supporting ASCII and Arabic-Indic digits)."""
        phones, _ = self._extract_phones_with_status(normalize_digits(text or ""))
        return phones[0] if len(phones) == 1 else None

    def _extract_phones_with_status(
        self, norm_text: str
    ) -> Tuple[List[str], Optional[str]]:
        matches: List[str] = []
        seen_hashes: List[str] = []
        for match in _EGYPTIAN_PHONE_RE.finditer(norm_text):
            raw_phone = match.group(1).strip()
            has_plus = raw_phone.startswith("+")
            digits_only = re.sub(r"\D", "", raw_phone)
            if has_plus:
                # Normalize +20 010... -> +2010...
                if digits_only.startswith("2001") and len(digits_only) == 13:
                    digits_only = "20" + digits_only[3:]
                cleaned = "+" + digits_only
            else:
                if digits_only.startswith("002001") and len(digits_only) == 15:
                    digits_only = "0020" + digits_only[5:]
                elif digits_only.startswith("2001") and len(digits_only) == 13:
                    digits_only = "20" + digits_only[3:]
                cleaned = digits_only

            ph_hash = patient_phone_search_hash(cleaned)
            if ph_hash:
                if ph_hash not in seen_hashes:
                    seen_hashes.append(ph_hash)
                    matches.append(cleaned)

        if len(matches) > 1:
            return matches, "ambiguous_phone"
        if len(matches) == 1:
            return matches, None

        # Check if user explicitly supplied a phone label with an invalid/short number
        if re.search(
            r"(?:تليفون[هو]?ا?|رقم[هو]?ا?|موبايل[هو]?ا?|هاتف[هو]?ا?|phone|tel|mobile)\s*[:=\-]?\s*\+?\d{4,}",
            norm_text,
            re.IGNORECASE,
        ):
            return [], "invalid_phone"

        return [], None

    @staticmethod
    def _spans_overlap(a: Tuple[int, int], b: Tuple[int, int]) -> bool:
        return a[0] < b[1] and b[0] < a[1]

    @staticmethod
    def _parse_dob_candidate(year: int, month: int, day: int) -> Optional[date]:
        try:
            dob = date(year, month, day)
        except ValueError:
            return None
        if dob > date.today() or year < 1900:
            return None
        return dob

    def _collect_dates_in_slice(
        self,
        segment: str,
        offset: int,
        *,
        skip_non_birth_labeled: bool = False,
        full_text: str = "",
    ) -> Tuple[List[str], bool, bool, List[Tuple[int, int]]]:
        """Collect all full and partial DOB candidates in a slice without stopping at the first match."""
        valid_dates: List[str] = []
        has_invalid = False
        has_partial = False
        spans: List[Tuple[int, int]] = []
        full_local_spans: List[Tuple[int, int]] = []

        for is_iso, pattern in ((True, _ISO_DATE_RE), (False, _DMY_DATE_RE)):
            for m in pattern.finditer(segment):
                abs_span = (offset + m.start(), offset + m.end())
                if any(self._spans_overlap(m.span(), fs) for fs in full_local_spans):
                    continue
                if skip_non_birth_labeled and full_text:
                    prefix = full_text[max(0, abs_span[0] - 48) : abs_span[0]]
                    if _NON_BIRTH_DATE_LABEL_RE.search(prefix):
                        continue
                full_local_spans.append(m.span())
                spans.append(abs_span)
                if is_iso:
                    year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
                else:
                    day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
                parsed = self._parse_dob_candidate(year, month, day)
                if parsed is None:
                    has_invalid = True
                else:
                    valid_dates.append(parsed.isoformat())

        for pm in _PARTIAL_DOB_TOKEN_RE.finditer(segment):
            if any(self._spans_overlap(pm.span(), fs) for fs in full_local_spans):
                continue
            abs_span = (offset + pm.start(), offset + pm.end())
            if skip_non_birth_labeled and full_text:
                prefix = full_text[max(0, abs_span[0] - 48) : abs_span[0]]
                if _NON_BIRTH_DATE_LABEL_RE.search(prefix):
                    continue
            spans.append(abs_span)
            has_partial = True

        return valid_dates, has_invalid, has_partial, spans

    def _extract_dob_info(
        self, norm_text: str, *, allow_bare_dob: bool = False
    ) -> Tuple[Optional[str], Optional[str], List[Tuple[int, int]]]:
        """Extract canonical YYYY-MM-DD DOB using authoritative labels (or bare birth reply in bound context)."""
        spans: List[Tuple[int, int]] = []
        all_valid_dates: List[str] = []
        has_invalid = False
        has_ambiguous = False

        label_matches = list(_DOB_LABEL_RE.finditer(norm_text))
        if label_matches:
            for idx, lm in enumerate(label_matches):
                clause_start = lm.end()
                clause_end = (
                    label_matches[idx + 1].start()
                    if idx + 1 < len(label_matches)
                    else len(norm_text)
                )
                stop_match = _DOB_CLAUSE_STOP_RE.search(norm_text, clause_start, clause_end)
                if stop_match:
                    clause_end = min(clause_end, stop_match.start())
                clause = norm_text[clause_start:clause_end]
                spans.append(lm.span())
                valid_dates, inv, part, sub_spans = self._collect_dates_in_slice(
                    clause, clause_start
                )
                spans.extend(sub_spans)
                all_valid_dates.extend(valid_dates)
                has_invalid = has_invalid or inv
                has_ambiguous = has_ambiguous or part
                if _UNKNOWN_DOB_RE.search(clause):
                    has_ambiguous = True
        elif allow_bare_dob:
            # Bound DOB correction context only: accept an unambiguous bare date reply,
            # while still rejecting non-birth dates (e.g. appointment/visit dates).
            masked_phones = norm_text
            for pm in _EGYPTIAN_PHONE_RE.finditer(norm_text):
                s, e = pm.span()
                masked_phones = masked_phones[:s] + (" " * (e - s)) + masked_phones[e:]
            valid_dates, inv, part, sub_spans = self._collect_dates_in_slice(
                masked_phones,
                0,
                skip_non_birth_labeled=True,
                full_text=norm_text,
            )
            spans.extend(sub_spans)
            all_valid_dates.extend(valid_dates)
            has_invalid = has_invalid or inv
            has_ambiguous = has_ambiguous or part
            if _UNKNOWN_DOB_RE.search(norm_text):
                has_ambiguous = True

        distinct_dates = list(dict.fromkeys(all_valid_dates))
        if has_invalid:
            return None, "invalid_date_of_birth", spans
        if has_ambiguous or len(distinct_dates) > 1:
            return None, "ambiguous_age_or_dob", spans
        if len(distinct_dates) == 1:
            return distinct_dates[0], None, spans
        return None, None, spans

    def _extract_age(self, text: str) -> Optional[int]:
        """Extract age from text (supporting ASCII and Arabic-Indic digits)."""
        norm_text = normalize_digits(text or "")
        dob_iso, dob_warn, dob_spans = self._extract_dob_info(norm_text, allow_bare_dob=False)
        all_date_spans = list(dob_spans)
        for date_re in (_ISO_DATE_RE, _DMY_DATE_RE):
            for m in date_re.finditer(norm_text):
                all_date_spans.append(m.span())
        masked = self._mask_spans(norm_text, all_date_spans)
        for m in _EGYPTIAN_PHONE_RE.finditer(masked):
            s, e = m.span()
            masked = masked[:s] + (" " * (e - s)) + masked[e:]
        age, warn = self._extract_age_with_status(masked)
        if warn:
            return None
        if age is not None:
            return age
        if dob_iso and not dob_warn:
            return _calculate_age_from_dob(date.fromisoformat(dob_iso))
        return None

    def _extract_age_with_status(
        self, norm_text: str, *, allow_bare_age: bool = False
    ) -> Tuple[Optional[int], Optional[str]]:
        # 1. Check for ambiguous age ranges first: "عمره 25 أو 30", "25-30 سنة", "age 25 or 30"
        if re.search(
            r"(?:(?:عمر[هو]?ا?|سن[هو]?ا?|السن|العمر|age|aged)\s*(?:هو|هي|is|:|=)?\s*-?\d{1,3}\s*(?:أو|او|إلى|الى|لـ|\-|~|or|to)\s*-?\d{1,3})"
            r"|(?:\b\d{1,3}\s*(?:أو|او|إلى|الى|\-|~|or|to)\s*\d{1,3}\s*(?:سنة|سنه|عام|عاما|عاماً|سنين|سنوات|years?\s*old|yrs?\s*old|yo)\b)",
            norm_text,
            re.IGNORECASE,
        ):
            return None, "ambiguous_age_or_dob"

        # 2. Check for approximate/unknown age words without a concrete number
        if re.search(
            r"(?:عمر[هو]?ا?|سن[هو]?ا?|السن|العمر|age|aged)\s*(?:هو|هي|is|:|=)?\s*(?:غير\s*معروف|مش\s*عارف|تقريبا|تقريباً|حوالي|unknown|approx\.?|approximately|about|around)\b",
            norm_text,
            re.IGNORECASE,
        ):
            return None, "ambiguous_age_or_dob"

        # NOTE: Do NOT include '-' in separator group so signed negative values like 'age -4' preserve their sign!
        patterns = [
            r"(?:عمر[هو]?ا?|سن[هو]?ا?|السن|العمر|age|aged)\s*(?:هو|هي|is|:|=)?\s*(-?\d{1,3})(?!\d)",
            r"(?<!\d)(-?\d{1,3})\s*(?:سنة|سنه|عام|عاما|عاماً|سنين|سنوات|years?\s*old|yrs?\s*old|yo)\b",
        ]

        found_ages: List[int] = []
        has_invalid_age = False
        for pattern in patterns:
            for match in re.finditer(pattern, norm_text, re.IGNORECASE):
                val = int(match.group(1))
                if val <= 0 or val > 120:
                    has_invalid_age = True
                elif val not in found_ages:
                    found_ages.append(val)

        if allow_bare_age and not found_ages and not has_invalid_age:
            bare_m = re.fullmatch(r"\s*(-?\d{1,3})\s*", norm_text)
            if bare_m:
                val = int(bare_m.group(1))
                if val <= 0 or val > 120:
                    has_invalid_age = True
                else:
                    found_ages.append(val)

        if has_invalid_age:
            return None, "invalid_age"
        if len(found_ages) > 1:
            return None, "ambiguous_age_or_dob"
        if len(found_ages) == 1:
            return found_ages[0], None
        return None, None

    @staticmethod
    def _extract_gender(norm_text: str) -> Optional[str]:
        has_male = bool(
            re.search(
                r"(?:(?:الجنس|النوع|gender|sex)\s*[:=\-]?\s*(?:ذكر|male)\b|\b(?:ذكر|male)\b)",
                norm_text,
                re.IGNORECASE,
            )
        )
        has_female = bool(
            re.search(
                r"(?:(?:الجنس|النوع|gender|sex)\s*[:=\-]?\s*(?:أنثى|انثى|انثي|female)\b|\b(?:أنثى|انثى|انثي|female)\b)",
                norm_text,
                re.IGNORECASE,
            )
        )
        if has_male and not has_female:
            return "male"
        if has_female and not has_male:
            return "female"
        return None

    @staticmethod
    def _extract_email(norm_text: str) -> Optional[str]:
        m = re.search(r"([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})", norm_text)
        return m.group(1).strip() if m else None

    @staticmethod
    def _extract_labeled_field(norm_text: str, pattern: str) -> Optional[str]:
        m = re.search(pattern, norm_text, re.IGNORECASE)
        if not m:
            return None
        val = m.group(1).strip()
        boundary = _NAME_BOUNDARY_RE.search(val)
        if boundary:
            val = val[: boundary.start()].strip()
        return val if val else None

    @staticmethod
    def _extract_int_field(norm_text: str, pattern: str) -> Optional[int]:
        m = re.search(pattern, norm_text, re.IGNORECASE)
        if not m:
            return None
        try:
            v = int(m.group(1))
            return v if v > 0 else None
        except ValueError:
            return None


# Singleton
_detector = None


def get_intent_detector() -> IntentDetector:
    global _detector
    if _detector is None:
        _detector = IntentDetector()
    return _detector
