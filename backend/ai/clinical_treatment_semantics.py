"""Deterministic clinical semantics, tooth notation, and payment-separation checks (T027)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import re
from typing import Any, Optional

from backend.ai.clinical_note_semantics import (
    _has_marker,
    _SUSPICION_MARKERS,
    normalize_clinical_text,
    verify_clinical_note_semantics,
)
from backend.clinical.legacy_mapping import (
    TOOTH_STATUS_FINDING_ALLOWLIST,
    TOOTH_STATUS_LIFECYCLE_ALLOWLIST,
    TOOTH_STATUS_PROCEDURE_ALLOWLIST,
    map_legacy_tooth_notation,
)
from backend.core.money import (
    _EGP_TOKEN_RE,
    _EGYPTIAN_POUND_TEXT_RE,
    _HEAD_CLAUSE_END_RE,
    _MONEY_DIGIT_TRANS,
    _NON_AFFIRMATIVE_AR_RE,
    _NON_AFFIRMATIVE_EN_RE,
    _NON_EGP_CURRENCY_SYMBOLS_RE,
    _NON_EGP_CURRENCY_WORD_RE,
    _NON_PAYMENT_REF_PATTERNS,
    _POLITE_PREFIX_RE,
    _POUND_WITHOUT_EGYPTIAN_RE,
    _READ_OR_HISTORICAL_AR_RE,
    _READ_OR_HISTORICAL_EN_RE,
    _REPORTED_OR_QUOTED_RE,
    _UNSUPPORTED_PAYMENT_INSTRUCTION_RE,
    _match_top_level_payment_command,
    extract_author_payment_amount,
    parse_bounded_egp_money_slot,
    parse_exact_egp_money,
    parse_nonnegative_egp_money,
)
from backend.models.clinical_core import FDI_TOOTH_KEYS

ALLOWED_TREATMENT_STATUSES: frozenset[str] = frozenset({"Done", "Pending", "In Progress"})

_ALL_ALLOWLISTED_TOOTH_CONDITIONS: dict[str, str] = {
    **TOOTH_STATUS_LIFECYCLE_ALLOWLIST,
    **TOOTH_STATUS_FINDING_ALLOWLIST,
    **TOOTH_STATUS_PROCEDURE_ALLOWLIST,
}

_CASE_FOLDED_TOOTH_CONDITIONS: dict[str, str] = {
    k.lower(): k for k in _ALL_ALLOWLISTED_TOOTH_CONDITIONS
}
# Prefer canonical PascalCase legacy keys when normalizing case-only / alias spellings
_CANONICAL_CONDITION_SYNONYMS: dict[str, str] = {
    "healthy": "Healthy",
    "present": "Healthy",
    "normal": "Healthy",
    "sound": "Healthy",
    "سليم": "Healthy",
    "سليمة": "Healthy",
    "طبيعي": "Healthy",
    "missing": "Missing",
    "absent": "Missing",
    "مفقود": "Missing",
    "مفقودة": "Missing",
    "extracted": "Extracted",
    "مخلوع": "Extracted",
    "مخلوعة": "Extracted",
    "impacted": "Impacted",
    "مطمور": "Impacted",
    "مطمورة": "Impacted",
    "unerupted": "Unerupted",
    "غير بازغ": "Unerupted",
    "غير بازغة": "Unerupted",
    "decayed": "Decayed",
    "caries": "Decayed",
    "decay": "Decayed",
    "carious": "Decayed",
    "تسوس": "Decayed",
    "مسوس": "Decayed",
    "مسوسة": "Decayed",
    "نخر": "Decayed",
    "fractured": "Fractured",
    "fracture": "Fractured",
    "cracked": "Fractured",
    "مكسور": "Fractured",
    "مكسورة": "Fractured",
    "كسر": "Fractured",
    "pain": "Pain",
    "ألم": "Pain",
    "الم": "Pain",
    "وجع": "Pain",
    "filled": "Filled",
    "composite": "Filled",
    "restoration": "Filled",
    "محشو": "Filled",
    "محشوة": "Filled",
    "حشو": "Filled",
    "rootcanal": "RootCanal",
    "root canal": "RootCanal",
    "root_canal": "RootCanal",
    "rct": "RootCanal",
    "endodontic": "RootCanal",
    "endo": "RootCanal",
    "حشو عصب": "RootCanal",
    "عصب": "RootCanal",
    "معالج عصب": "RootCanal",
    "crown": "Crown",
    "تاج": "Crown",
    "تلبيسة": "Crown",
    "طربوش": "Crown",
}

_PALMER_WORD_NUMBERS: dict[str, str] = {
    "وان": "1",
    "تو": "2",
    "ثري": "3",
    "فور": "4",
    "فايف": "5",
    "سكس": "6",
    "سفن": "7",
    "ايت": "8",
    "واحد": "1",
    "اتنين": "2",
    "اثنين": "2",
    "تلاتة": "3",
    "ثلاثة": "3",
    "اربعة": "4",
    "أربعة": "4",
    "خمسة": "5",
    "ستة": "6",
    "سبعة": "7",
    "تمانية": "8",
    "ثمانية": "8",
}

_PALMER_QUAD_BASE: dict[str, int] = {"UR": 10, "UL": 20, "LL": 30, "LR": 40}
_PALMER_PRIMARY_MAP: dict[str, dict[str, str]] = {
    "UR": {"A": "51", "B": "52", "C": "53", "D": "54", "E": "55"},
    "UL": {"A": "61", "B": "62", "C": "63", "D": "64", "E": "65"},
    "LL": {"A": "71", "B": "72", "C": "73", "D": "74", "E": "75"},
    "LR": {"A": "81", "B": "82", "C": "83", "D": "84", "E": "85"},
}
_PALMER_QUAD_PHRASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("UR", ("UPPERRIGHT", "UPPER RIGHT", "علوي يمين", "علوي أيمن", "علوي ايمن", "فوق يمين", "ابر رايت", "أبر رايت", "أبر يمين", "ابر يمين", "فوق رايت", "UR")),
    ("UL", ("UPPERLEFT", "UPPER LEFT", "علوي شمال", "علوي يسار", "علوي أيسر", "علوي ايسر", "فوق شمال", "فوق يسار", "فوق لفت", "ابر لفت", "أبر لفت", "أبر شمال", "ابر شمال", "UL")),
    ("LL", ("LOWERLEFT", "LOWER LEFT", "سفلي شمال", "سفلي يسار", "سفلي أيسر", "سفلي ايسر", "تحت شمال", "تحت يسار", "تحت لفت", "لور لفت", "لور شمال", "LL")),
    ("LR", ("LOWERRIGHT", "LOWER RIGHT", "سفلي يمين", "سفلي أيمن", "سفلي ايمن", "تحت يمين", "تحت رايت", "لور رايت", "لور يمين", "LR")),
)
_PALMER_EN_IN_TEXT_RE = re.compile(
    r"\b(?P<quad>UR|UL|LL|LR|upper\s+right|upper\s+left|lower\s+left|lower\s+right)\s*[-:#]?\s*(?P<pos>[1-8]|[A-E])\b",
    re.IGNORECASE,
)
_PALMER_AR_QUADS = (
    r"(?:فك\s+)?(?:علوي\s+يمين|علوي\s+أيمن|علوي\s+ايمن|فوق\s+يمين|ابر\s+رايت|أبر\s+رايت|أبر\s+يمين|ابر\s+يمين|فوق\s+رايت|"
    r"علوي\s+شمال|علوي\s+يسار|علوي\s+أيسر|علوي\s+ايسر|فوق\s+شمال|فوق\s+يسار|فوق\s+لفت|ابر\s+لفت|أبر\s+لفت|أبر\s+شمال|ابر\s+شمال|"
    r"سفلي\s+شمال|سفلي\s+يسار|سفلي\s+أيسر|سفلي\s+ايسر|تحت\s+شمال|تحت\s+يسار|تحت\s+لفت|لور\s+لفت|لور\s+شمال|"
    r"سفلي\s+يمين|سفلي\s+أيمن|سفلي\s+ايمن|تحت\s+يمين|تحت\s+رايت|لور\s+رايت|لور\s+يمين)"
)
_PALMER_AR_POS = (
    r"(?:[1-8]|وان|تو|ثري|فور|فايف|سكس|سفن|ايت|واحد|اتنين|اثنين|تلاتة|ثلاثة|اربعة|أربعة|خمسة|ستة|سبعة|تمانية|ثمانية)"
)
_PALMER_AR_IN_TEXT_RE = re.compile(
    rf"(?:(?P<quad_a>{_PALMER_AR_QUADS})\s*[-:#]?\s*(?P<pos_a>{_PALMER_AR_POS})|"
    rf"(?P<pos_b>{_PALMER_AR_POS})\s+(?:ال)?(?P<quad_b>{_PALMER_AR_QUADS}))"
)
_UNIVERSAL_EXPLICIT_RE = re.compile(
    r"\buniversal\s*(?:tooth|number|no\.?)?\s*[:#\-]?\s*(\d{1,2})\b",
    re.IGNORECASE,
)
_TOOTH_CTX_NUM_RE = re.compile(
    r"(?:tooth|fdi|(?:ال)?سن|(?:ال)?ضرس|(?:ال)?رحى|(?:ال)?ناب|(?:ال)?قاطع)"
    r"(?:\s+(?:number|no\.?|رقم))?\s*[:#\-]?\s*(\d{1,3})\b",
    re.IGNORECASE,
)
_HASH_TOOTH_RE = re.compile(
    r"(?<![A-Za-z0-9_\u0600-\u06FF])#\s*(\d{1,3})\b"
)
_NON_TOOTH_HASH_PREFIX_RE = re.compile(
    r"(?:patient|file|receipt|invoice|bill|room|visit|order|case|work_item|item|proc(?:edure)?|"
    r"مريض|ملف|إيصال|ايصال|فاتورة|غرفة|زيارة|طلب|عملية|بند|إجراء)\s*$",
    re.IGNORECASE,
)

# Bounded clause-level classification (replaces whole-message heuristic scans)
_NON_AFFIRMATIVE_ACTION_EN_RE = re.compile(
    r"\b(?:not\s+(?:performed|done|completed|recorded|added|updated|treated|extracted|filled)|"
    r"never\s+(?:performed|done|recorded|added|updated)|"
    r"did(?:n't|\s+not)\s+(?:do|perform|record|add|update|extract|fill|treat)|"
    r"was(?:n't|\s+not)\s+(?:done|performed|recorded|treated|extracted|filled)|"
    r"no\s+(?:treatment|procedure|extraction|filling|root\s+canal|crown|tooth\s+update|change)\b|"
    r"do(?:n't|\s+not)\s+(?:record|add|save|update|change|mark)|"
    r"refuse(?:d|s)?|declined?|cancel(?:led|ed)?|void(?:ed)?|undo|skip|avoid|"
    r"if|unless|whether|suppose|assuming|would|could|might|should)\b",
    re.IGNORECASE,
)
_NON_AFFIRMATIVE_ACTION_AR_RE = re.compile(
    r"(?:^|[\s،,.])(?:"
    r"لم\s+(?:يتم|تتم|نعمل|نقم|نجر|يجر|تُجر|نسجل|نضف|نغير|نحدث)|"
    r"ما\s*(?:عملناش|عملتش|اتعملش|سجلناش|غيرناش)|"
    r"معملناش|ماتعملش|متعملش|متسجلش|ماتسجلش|ماتغيرش|متغيرش|بلاش|"
    r"لا\s+(?:تسجل|تضف|تضيف|تعمل|تغير|تحدث|يوجد\s+علاج|توجد\s+معالجة)|"
    r"عدم\s+(?:تنفيذ|إجراء|تسجيل|تغيير|تحديث)|"
    r"امتنع|رفض(?:ت)?|إلغاء|الغاء|ألغ|تجنب|لو|إذا|اذا|في\s+حال|بشرط"
    r")(?=$|[\s،,.!؟?])"
)
_QUESTION_HEAD_RE = re.compile(
    r"^\s*(?:what|which|who|whom|whose|when|where|why|how|did|do|does|is|are|was|were|can|could|should|would|may|might|will|have|has|"
    r"هل|ما(?=\s)|ماذا|متى|أين|اين|كم|كيف|ليه|ايه|إيه)\b",
    re.IGNORECASE,
)
_REPORTED_SPEECH_CLINICAL_RE = re.compile(
    r'(?:["“”«»]|'
    r'\b(?:the\s+|a\s+|an\s+|our\s+|this\s+|his\s+|her\s+)?'
    r'(?:patient|client|mother|father|parent|spouse|husband|wife|son|daughter|family|doctor|dr\.?|dentist|nurse|assistant|receptionist|staff|colleague|someone|he|she|they)\s+'
    r'(?:said|told|asked|requested|wanted|suggested|mentioned|wrote|noted|claimed|reported|quoted|wished|hoped|prefers?|would\s+like)\b|'
    r'\b(?:according\s+to|as\s+per|requested\s+by|asked\s+me\s+to|told\s+me\s+to)\b|'
    r'(?:^|[\s،,.])(?:ال)?(?:مريض(?:ة)?|عميل|أهل|والد(?:ة)?|زوج(?:ة)?|دكتور|طبيب(?:ة)?|ممرض(?:ة)?|أحد|هو|هي|هم)\s+'
    r'(?:قال(?:ت)?|ذكر(?:ت)?|كتب(?:ت)?|أخبر(?:ت)?|سأل(?:ت)?|طلب(?:ت)?|عايز(?:ة)?|عاوز(?:ة)?|يريد|تريد)\b)',
    re.IGNORECASE,
)
_REFERENCE_FRAMING_RE = re.compile(
    r"^\s*(?:for\s+(?:your\s+)?reference|for\s+context|fyi|by\s+the\s+way|btw|as\s+a\s+reminder|reminder|just\s+(?:noting|sharing)|note\s+that|observing\s+that|"
    r"للعلم|للمعلومية|كمعلومة|للتذكير|بالمناسبة|ملاحظة\s+أن|علماً\s+بأن|علما\s+بأن)\b",
    re.IGNORECASE,
)
_READ_LOOKUP_HEAD_RE = re.compile(
    r"^\s*(?:please\s+|kindly\s+|لو\s+سمحت\s+|من\s+فضلك\s+)?(?:"
    r"show|display|view|list|print|get|fetch|find|search|look\s*up|read|check|verify|explain|summarize|review|inspect|"
    r"اعرض|عرض|وريني|ورّيني|اظهر|أظهر|هات|احضر|استعلام|راجع|تفاصيل|ملخص)\b",
    re.IGNORECASE,
)
_HISTORICAL_OR_NARRATIVE_CLINICAL_RE = re.compile(
    r"(?:\b(?:prior|previous|previously|earlier|former|formerly|past|old|already|"
    r"last\s+(?:visit|time|session|appointment|receipt|invoice|filling|treatment|scaling|extraction|crown)|"
    r"(?:previous\s+)?receipt\s+(?:shows?|showed|states?|stated)|invoice\s+(?:shows?|showed)|history\s+of)\b|"
    r"\b(?:the\s+patient|patient|tooth\s*#?\d+|she|he)\s+(?:brought|has|had|carried|paid|came\s+with|complained(?:\s+of)?|felt|experienced|was|were)\b|"
    r"\b(?:was|were)\s+(?:done|completed|performed|recorded|filled|extracted|treated|sensitive|painful|tender|sore|bleeding|swollen|aching|uncomfortable)\b|"
    r"(?:سابقاً|سابقا|سابق|قبل\s+كده|زمان|المرة\s+(?:اللي\s+فاتت|السابقة)|الزيارة\s+السابقة|إيصال\s+سابق|ايصال\s+سابق|الدفعة\s+السابقة|بالفعل)|"
    r"(?:كان|كانت)\s+(?:حساس|مؤلم|يؤلم|ملتهب|مكتمل|مسجل|مدفوع)|(?:المريض(?:ة)?)\s+(?:أحضر|احضر|معاه|كان\s+معاه|دفع\s+قبل|اشتكى))",
    re.IGNORECASE,
)
_NOTE_COMMAND_CLAUSE_RE = re.compile(
    r"^\s*(?:please\s+|kindly\s+|من\s+فضلك\s+|لو\s+سمحت\s+)?"
    r"(?:(?:add|write|record|log|save|document|enter|create|put)\s+(?:a\s+|an\s+|the\s+)?(?:clinical\s+|chart\s+|tooth\s+|follow[-\s]?up\s+|quick\s+)?notes?\b|"
    r"(?:أ?سجل|سجّل|اكتب|أ?ضف|ضف|وثق)\s+(?:ال)?ملاحظ(?:ة|ات)\b)"
    r"|\bas\s+(?:a\s+)?(?:clinical\s+)?note\b",
    re.IGNORECASE,
)
_PAYMENT_OBJECT_COMMAND_RE = re.compile(
    r"^\s*(?:please\s+|kindly\s+|من\s+فضلك\s+|لو\s+سمحت\s+)?"
    r"(?:(?:record|log|create|add|post|enter|save|register|submit|collect|receive|process|pay|settle|remit)\s+"
    r"(?:(?:a|an|the|new|partial|full|advance|cash|card|visa|bank|patient)\s+)*"
    r"(?:payment|payments|deposit|advance|settlement|receipt)\b|"
    r"(?:أ?سجل|سجّل|أ?ضف|ضف|احفظ|قيد|استلم|حصل|سدد|دفع)\s+(?:عملية\s+|قيد\s+)?(?:دفعة|سداد|مبلغ)\b)",
    re.IGNORECASE,
)
_CHART_STATUS_DIRECTIVE_RE = re.compile(
    r"(?:^\s*(?:please\s+|kindly\s+|confirmed\s*:\s*)?"
    r"(?:(?:update|set|mark|change|record|chart)\s+(?:the\s+)?(?:(?:status|condition)\s+of\s+)?(?:tooth|fdi)\s*(?:#?\d{1,3}|(?:UR|UL|LL|LR|upper\s+right|upper\s+left|lower\s+left|lower\s+right)\s*[-:#]?\s*(?:[1-8]|[A-E])|universal\s*(?:tooth|number|no\.?)?\s*[:#\-]?\s*\d{1,2})\b|"
    r"(?:tooth|fdi)\s*(?:#?\d{1,3}|(?:UR|UL|LL|LR|upper\s+right|upper\s+left|lower\s+left|lower\s+right)\s*[-:#]?\s*(?:[1-8]|[A-E]))\s+(?:status|condition)\b)|"
    r"^\s*(?:من\s+فضلك\s+|لو\s+سمحت\s+)?(?:حدث|غيّر|غير|سجل|عدّل|عدل)\s+(?:حالة\s+)?(?:ال)?(?:سن|ضرس)\b|"
    r"^\s*(?:ال)?(?:سن|ضرس)\s+[^\n،,.?!؟]{1,40}?\s+(?:حالته|حالتها|مسوس(?:ة)?|مكسور(?:ة)?|مفقود(?:ة)?|مخلوع(?:ة)?|محشو(?:ة)?|مطمور(?:ة)?|سليم(?:ة)?|حشو\s+عصب|طربوش|تاج)\b)",
    re.IGNORECASE,
)
_TREATMENT_WRITE_CLAUSE_RE = re.compile(
    r"^\s*(?:please\s+|kindly\s+|confirmed\s*:\s*|من\s+فضلك\s+|لو\s+سمحت\s+)?"
    r"(?:(?:record|log|add|create|save|enter|plan|schedule|perform(?:ed)?|complet(?:e|ed)|finish(?:ed)?|start(?:ed)?)\b|"
    r"we\s+(?:did|performed|completed|started|planned)\b|"
    r"(?:planned|in[-\s]+progress)\s+(?:procedure|treatment|scaling|filling|composite|amalgam|extraction|root\s+canal|rct|crown|bridge|implant|denture|exam|checkup|consultation)\b|"
    r"procedure\s*[:\-]|"
    r"(?:أ?سجل|سجّل|أ?ضف|ضف|خطة\s+(?:علاج(?:ية)?)|نخطط|مخطط|تم\s+(?:عمل|إجراء|تنفيذ|خلع|حشو|تنظيف|تركيب)|عملنا|عملت|خلصنا|بدأنا|بدأت|جاري|سنقوم|هنعمل|الإجراء\s*[:\-]))",
    re.IGNORECASE,
)
_METADATA_ONLY_CLAUSE_RE = re.compile(
    r"^\s*(?:tooth\s*#?\d+|fdi\s*#?\d+|(?:procedure|diagnosis|notes?|status|cost|price|fee|paid(?:_amount)?|التشخيص|تشخيص|ملاحظات|ملاحظة|الإجراء|تكلفة|سعر|ودفع|دفع|مدفوع)\s*[:\-=])",
    re.IGNORECASE,
)
_INLINE_PAID_SLOT_CMD_RE = re.compile(
    r"^\s*(?:paid_amount|paid|collected|received|و?دفع(?:ت)?|تم\s+دفع|سدد(?:ت)?|استلمنا)\s*(?:مبلغ|بمبلغ|بقيمة|قيمة|قدره|of|:|=|#|-)?\s*[+-]?[\d٠-٩]",
    re.IGNORECASE,
)
_HISTORICAL_PAYMENT_CLAUSE_RE = re.compile(
    r"(?:\b(?:previous|prior|earlier|former|past|old|last|shows?|showed|stated|remaining|balance|statement|about\s+a\s+payment|mention(?:ed)?\s+(?:a\s+)?payment)\b|"
    r"\b(?:receipt|invoice)\b|"
    r"(?:سابق(?:ة|اً|ا)?|إيصال\s+سابق|ايصال\s+سابق|الدفعة\s+السابقة|الرصيد\s+المتبقي|قبل\s+كده))",
    re.IGNORECASE,
)
_SUSPECTED_ACTION_EN_RE = re.compile(
    r"\b(?:possible|possibly|probable|probably|likely|may\s+need|might\s+need|suspected\s+(?:need|treatment|procedure|extraction|root\s+canal|fracture|caries))\b",
    re.IGNORECASE,
)
_SUSPECTED_ACTION_AR_RE = re.compile(
    r"(?:^|[\s،,.])(?:ممكن\s+نعمل|ربما\s+نحتاج|قد\s+نحتاج|احتمال(?:\s+نعمل|\s+كسر|\s+تسوس)?|يحتمل|غير\s+مؤكد\s+(?:العلاج|الإجراء))(?=$|[\s،,.!؟?])"
)

_TOOTH_STATUS_NEGATION_RE = re.compile(
    r"(?:\b(?:no|not|never|without|negative|absent|ruled\s+out|rule\s+out|do(?:n't|\s+not)|did(?:n't|\s+not))\b|"
    r"(?:^|[\s،,.])(?:لا|لم|لن|ليس|ليست|غير|بدون|بلا|ما|مش|مفيش|مافيش|عدم|مستبعد|منفي|لا\s+تغير|متغيرش|ماتغيرش)(?=$|[\s،,.!؟?]))",
    re.IGNORECASE,
)

_PLANNED_STATUS_RE = re.compile(
    r"(?:\b(?:planned|plan\s+to|plan\s+for|treatment\s+plan|proposed|to\s+be\s+done|scheduled\s+for|will\s+do|future|pending)\b|"
    r"(?:نخطط|مخطط(?:\s+له)?|خطة(?:\s+علاجية)?|سيتم\s+(?:عمل|إجراء)|هنعمل|لسه\s+هنعمل|مؤجل|مقترح))",
    re.IGNORECASE,
)
_IN_PROGRESS_STATUS_RE = re.compile(
    r"(?:\b(?:in[-\s]+progress|started|first\s+session|ongoing|partially\s+done)\b|"
    r"(?:جاري|بدأنا|بدأت|أول\s+جلسة|جلسة\s+أولى|تحت\s+العلاج))",
    re.IGNORECASE,
)
_COMPLETED_STATUS_RE = re.compile(
    r"(?:\b(?:done|completed|performed|finished|we\s+did|extracted|filled|treated)\b|"
    r"(?:عملنا|عملت|تم\s+(?:عمل|إجراء|تنفيذ|خلع|حشو|تنظيف|تركيب)|خلصنا))",
    re.IGNORECASE,
)

_COST_SLOT_BOUNDED_RE = re.compile(
    r"(?:^|[\s،,;])(?:cost|price|fee|charge|و?(?:بـ|ب(?=\s*[+-]?[0-9])|بسعر|بتكلفة|تكلفة|تكلفته|سعر|حسابه|قيمته|مبلغ\s+العلاج)|for(?=\s*[+-]?[0-9]+\s*(?:[A-Za-z$€£¥₹₩₽₺₪\u0600-\u06FF])))"
    r"\s*(?:مبلغ|بمبلغ|بقيمة|قيمة|قدره|of|:|=|#|-)?\s*"
    r"(?P<body>.+?)(?=(?:\s*[,;\n]|\s+(?:(?:and|&|و)\s+)?(?:paid(?:_amount)?|collected|received|ودفع|دفع|سدد|diagnosis|notes?|status|procedure|patient|on\s+(?:tooth|fdi)|tooth|fdi|ملاحظات|التشخيص|الإجراء|للضرس|للسن|السن|الضرس|للمريض)\b|$))",
    re.IGNORECASE,
)
_PAID_SLOT_BOUNDED_RE = re.compile(
    r"(?:^|[\s،,;])(?:paid_amount|paid|collected|received|و?(?:دفع(?:ت)?|مدفوع|تم\s+دفع|سدد(?:ت)?|استلمنا|تحت\s+الحساب))"
    r"\s*(?:مبلغ|بمبلغ|بقيمة|قيمة|قدره|of|:|=|#|-)?\s*"
    r"(?P<body>.+?)(?=(?:\s*[,;\n]|\s+(?:(?:and|&|و)\s+)?(?:cost|price|fee|charge|for\s+(?!today\b|cash\b)|تكلفة|سعر|diagnosis|notes?|status|procedure|on\s+(?:tooth|fdi)|tooth|fdi|ملاحظات|التشخيص|الإجراء|للضرس|للسن|للمريض)\b|$))",
    re.IGNORECASE,
)
_PAYMENT_NUMERIC_TARGET_RE = re.compile(
    r"(?:\b(?:for|from|to|patient|client)\s+(?:patient\s+)?(?:#|id\s*[:=#]?\s*|no\.?\s*[:=#]?\s*|number\s*[:=#]?\s*)(\d+)\b|"
    r"(?:ل?المريض(?:ة)?|مريض(?:ة)?)\s*(?:رقم|#)?\s*[:=#\-]?\s*(\d+)|"
    r"\bpatient_id\s*[:=#\-]?\s*(\d+)\b)",
    re.IGNORECASE,
)
_PAYMENT_RECIPIENT_DETAIL_END_RE = re.compile(
    r"(?:^|\s)(?:in\s+cash|by\s+(?:card|transfer)|with\s+a\s+card|"
    r"cash|today|now|please|for\s+(?=\d)|بمبلغ|بقيمة|قدره|نقداً|نقدا|كاش|فيزا|اليوم)(?:\b|$)",
    re.IGNORECASE,
)
_PAYMENT_NAMED_TARGET_EN_RE = re.compile(
    r"\b(?:for|from|to|on\s+behalf\s+of|patient|client|account\s+of)\s+"
    r"(?!(?:(?:a|an|the)\s+)?(?:payment|payments|treatment|scaling|filling|composite|amalgam|extraction|root\s+canal|crown|tooth|teeth|cash|card|visa|transfer|bank|today|now|this|that|me|us|here|only|completed|planned|in[-\s]?progress|receipt|invoice|balance|in|on|at|with|of|by|via|room|bed|floor)\b)"
    r"(?!the\s+patient\b|patient\b)"
    r"(?P<name>[A-Za-z][A-Za-z'\-]+(?:\s+[A-Za-z][A-Za-z'\-]+){0,3})",
    re.IGNORECASE,
)
_PAYMENT_NAMED_TARGET_AR_RE = re.compile(
    r"(?:للمريض(?:ة)?|باسم|عن\s+المريض(?:ة)?|من\s+(?:حساب\s+)?(?:ال)?مريض(?:ة)?)\s+"
    r"(?!(?:رقم\b|#|\d+|نقدا|نقداً|كاش|فيزا|تحويل|اليوم|هذا|هذه|العلاج))"
    r"(?P<name>[\u0600-\u06FF][A-Za-z\u0600-\u06FF'\-]+(?:\s+[\u0600-\u06FF][A-Za-z\u0600-\u06FF'\-]+){0,3})"
)
_PAYMENT_TARGET_TRAIL_WORDS = frozenset(
    {"cash", "card", "visa", "transfer", "today", "now", "only", "please", "egp", "in", "on", "via", "by", "with", "نقدا", "نقداً", "كاش", "اليوم", "فقط"}
)
_ACTION_REVOCATION_EN_RE = re.compile(
    r"(?:\b(?:cancel|undo|revert|void|rescind|retract)(?:\s+(?:that|this|it|the\s+(?:change|update|treatment|procedure|entry|action|record|request)|last))?\b|"
    r"\b(?:never\s*mind|scratch\s+that|disregard(?:\s+that)?|forget\s+(?:it|that)|hold\s+off|abort)\b|"
    r"\bactually\b[^.?!؟\n]{0,60}\b(?:not|no|never|wasn't|didn't|cancel|skip|instead|only\s+planned|wrong|mistake)\b|"
    r"\b(?:it|that|this|the\s+(?:treatment|procedure|scaling|filling|extraction|change|update))\s+(?:was(?:n't|\s+not)|is(?:n't|\s+not)|did(?:n't|\s+not))\s+(?:performed|done|completed|recorded|applied|needed|right|accurate|correct)\b|"
    r"\b(?:do(?:n't|\s+not)|did(?:n't|\s+not))\s+(?:save|record|log|add|apply|make|update|change)\s+(?:it|that|this|the\s+(?:change|update|treatment|procedure|entry))\b)",
    re.IGNORECASE,
)
_ACTION_REVOCATION_AR_RE = re.compile(
    r"(?:^|[\s،,.])(?:"
    r"إلغاء\s+(?:هذا|ذلك|التغيير|التعديل|الإجراء|العلاج)|"
    r"ألغِ|ألغ|الغِ|تراجع\s+عن|بلاش(?:\s+هذا|\s+التغيير|\s+التعديل)?|"
    r"لم\s+(?:يتم|تتم|نقم|يجر|يحدث)(?:\s+في\s+الواقع|\s+فعلاً)?|"
    r"لا\s+(?:تسجل|تغير|تعدل|تحفظ|تنفذ)\s+(?:هذا|ذلك|التغيير|التعديل|الإجراء)"
    r")(?=$|[\s،,.!؟?])"
)
_PRE_CURRENCY_BEFORE_NUM_RE = re.compile(
    r"(?:[$€£¥₹₩₽₺₪]|\b(?:usd|eur|gbp|sar|aed|kwd|qar)\b)\s*[+-]?\d+",
    re.IGNORECASE,
)

# Strictly fine-grained canonical equivalents (separate distinct materials & modalities!)
_PROCEDURE_SYNONYM_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("root_canal", ("root canal", "rct", "endo", "endodontic", "حشو عصب", "عصب", "جذور", "لب")),
    ("composite", ("composite", "كومبوزيت", "كمبوزيت")),
    ("amalgam", ("amalgam", "أملغم", "امالجم")),
    ("temporary_filling", ("temporary filling", "temp filling", "حشو مؤقت")),
    ("glass_ionomer", ("glass ionomer", "gic")),
    ("filling", ("filling", "restoration", "حشو", "حشوة", "ترميم")),
    ("surgical", ("surgical", "جراحي", "جراحة")),
    ("extraction", ("extraction", "extract", "exo", "خلع")),
    ("zirconia", ("zirconia", "زركون", "زيركون")),
    ("ceramic", ("ceramic", "porcelain", "emax", "بورسلين", "سيراميك", "ايماكس")),
    ("crown", ("crown", "تاج", "تلبيسة", "طربوش")),
    ("bridge", ("bridge", "جسر", "كوبري")),
    ("implant", ("implant", "زراعة", "غرسة", "زرعة")),
    ("denture", ("denture", "طقم")),
    ("deep_scaling", ("subgingival", "deep", "تحت اللثة", "عميق")),
    ("scaling", ("scaling", "cleaning", "polishing", "تنظيف جير", "تنظيف", "جير")),
    ("checkup", ("exam", "examination", "checkup", "consultation", "كشف", "فحص", "استشارة")),
)
# Distinguishing qualifiers/materials that must NEVER be silently substituted or dropped.
_REQUIRED_QUALIFIER_CONCEPTS: frozenset[str] = frozenset(
    {"composite", "amalgam", "temporary_filling", "glass_ionomer", "surgical", "zirconia", "ceramic", "deep_scaling"}
)

_PROCEDURE_FILLER_TOKENS: frozenset[str] = frozenset(
    {"treatment", "procedure", "dental", "therapy", "care", "علاج", "إجراء", "علاجي"}
)
_CLINICAL_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "an", "the", "on", "in", "at", "of", "to", "for", "with", "by", "from",
        "and", "or", "is", "was", "are", "were", "tooth", "teeth", "status", "condition",
        "السن", "سن", "الضرس", "ضرس", "في", "على", "من", "عن", "مع", "الى", "إلى", "و", "أو", "حالة",
    }
)
# Labeled metadata slots only terminate on `;`, `\n`, explicit `<field>:` / `<field>-`, or inline AR marker!
# Plain prose words like "tooth", "status", "cost" without a trailing `:` or `-` NEVER truncate notes/diagnosis.
_FIELD_STOP_LOOKAHEAD = (
    r"(?=(?:"
    r"\s*[;\n]|"
    r"\s+(?:procedure|diagnosis|notes?|tooth|status|cost|price|fee|paid(?:_amount)?|الإجراء|إجراء|التشخيص|تشخيص|ملاحظات|ملاحظة|تكلفة|بتكلفة|سعر|ودفع|دفع|مدفوع)\s*[:\-]|"
    r"\s+(?:تكلفة|بتكلفة|سعر|بسعر|ودفع|دفع|مدفوع)\s+(?:بمبلغ|بقيمة|قدره)?\s*[+-]?[\d٠-٩]|"
    r"\s+(?:ملاحظات|التشخيص|الإجراء)(?=\s*[:\-]|\s+[A-Za-z\u0600-\u06FF])|"
    r"$))"
)
_LABELED_FIELD_PATTERNS: dict[str, re.Pattern[str]] = {
    "procedure": re.compile(
        rf"(?:^|[\s;،.\n])(?:procedure|الإجراء|إجراء)\s*[:\-]\s*(?P<val>.+?){_FIELD_STOP_LOOKAHEAD}",
        re.IGNORECASE,
    ),
    "diagnosis": re.compile(
        rf"(?:^|[\s;،.\n])(?:diagnosis|التشخيص|تشخيص)\s*[:\-]\s*(?P<val>.+?){_FIELD_STOP_LOOKAHEAD}",
        re.IGNORECASE,
    ),
    "notes": re.compile(
        rf"(?:^|[\s;،.\n])(?:notes?\s*[:\-]\s*|(?:ملاحظات|ملاحظة)\s*(?:[:\-]\s*|\s+))(?P<val>.+?){_FIELD_STOP_LOOKAHEAD}",
        re.IGNORECASE,
    ),
    "status": re.compile(
        rf"(?:^|[\s;،.\n])(?:status|الحالة)\s*[:\-]\s*(?P<val>.+?){_FIELD_STOP_LOOKAHEAD}",
        re.IGNORECASE,
    ),
}


def _is_non_egp_unit(unit: str) -> bool:
    u = (unit or "").strip()
    if not u:
        return False
    if _NON_EGP_CURRENCY_SYMBOLS_RE.search(u) or _NON_EGP_CURRENCY_WORD_RE.search(f" {u}"):
        return True
    if _POUND_WITHOUT_EGYPTIAN_RE.search(_EGYPTIAN_POUND_TEXT_RE.sub(" ", u)):
        return True
    cleaned = _EGP_TOKEN_RE.sub("", u).strip()
    if not cleaned:
        return False
    # Trailing preposition/conjunction like "و", "for", "cash" is not a foreign currency;
    # explicit 3-letter ISO-like currency codes not matching EGP are rejected.
    return bool(re.fullmatch(r"[A-Za-z]{3}", cleaned) and cleaned.upper() != "EGP")


def normalize_clinical_tooth_key(
    value: Any,
    *,
    allow_universal: bool = True,
) -> Optional[str]:
    """Normalize FDI, Palmer (EN/AR), or optional Universal 1..32 into a canonical FDI_TOOTH_KEYS string."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        raw_str = str(value)
    elif isinstance(value, str):
        raw_str = normalize_clinical_text(value).strip()
    else:
        return None

    if not raw_str:
        return None

    # Strip explicit prefix labels like "FDI 36", "tooth #36", "#36"
    stripped = re.sub(
        r"^(?:tooth|fdi|السن|سن|الضرس|ضرس)(?:\s+(?:number|no\.?|رقم))?\s*[:#\-]?\s*",
        "",
        raw_str,
        flags=re.IGNORECASE,
    ).lstrip("#").strip()

    if stripped in FDI_TOOTH_KEYS:
        return stripped

    # Arabic or English Palmer notation
    upper = stripped.upper()
    for quad_code, phrases in _PALMER_QUAD_PHRASES:
        matched_phrase = next((p for p in phrases if p in upper), None)
        if matched_phrase is not None:
            rest = upper.replace(matched_phrase, " ").strip()
            for word, digit in _PALMER_WORD_NUMBERS.items():
                rest = rest.replace(word, digit)
            pos_match = re.fullmatch(r"[-:#\s]*([1-8]|[A-E])[-:#\s]*", rest)
            if pos_match:
                pos = pos_match.group(1)
                if pos in "12345678":
                    cand = str(_PALMER_QUAD_BASE[quad_code] + int(pos))
                    return cand if cand in FDI_TOOTH_KEYS else None
                cand = _PALMER_PRIMARY_MAP[quad_code].get(pos)
                return cand if cand in FDI_TOOTH_KEYS else None

    if allow_universal:
        mapped, _ = map_legacy_tooth_notation(stripped)
        if mapped in FDI_TOOTH_KEYS:
            return mapped

    return None


def extract_author_tooth_targets(source_text: str) -> tuple[set[str], bool, bool]:
    """Extract only explicitly tooth-scoped FDI/Palmer references from authored text.

    Returns ``(explicit_fdi_keys, has_ambiguous_single_digit_tooth, has_invalid_tooth)``.
    Never promotes bare incidental numbers (money, ages, room/receipt IDs, dosages) to teeth.
    """
    normalized = normalize_clinical_text(source_text or "")
    if not normalized:
        return set(), False, False

    refs: set[str] = set()
    has_ambiguous = False
    has_invalid = False
    remaining = normalized

    for match in _UNIVERSAL_EXPLICIT_RE.finditer(normalized):
        mapped, _ = map_legacy_tooth_notation(match.group(1))
        if mapped in FDI_TOOTH_KEYS:
            refs.add(mapped)
        else:
            has_invalid = True
        remaining = remaining.replace(match.group(0), " ")

    for match in _PALMER_EN_IN_TEXT_RE.finditer(remaining):
        quad_raw = re.sub(r"\s+", "", match.group("quad").upper())
        quad = {
            "UPPERRIGHT": "UR",
            "UPPERLEFT": "UL",
            "LOWERLEFT": "LL",
            "LOWERRIGHT": "LR",
        }.get(quad_raw, quad_raw)
        pos = match.group("pos").upper()
        key = normalize_clinical_tooth_key(f"{quad}{pos}", allow_universal=False)
        if key:
            refs.add(key)
        remaining = remaining.replace(match.group(0), " ")

    for match in _PALMER_AR_IN_TEXT_RE.finditer(remaining):
        quad_ar = match.group("quad_a") or match.group("quad_b") or ""
        pos_ar = match.group("pos_a") or match.group("pos_b") or ""
        key = normalize_clinical_tooth_key(
            f"{quad_ar} {pos_ar}", allow_universal=False
        )
        if key:
            refs.add(key)
        remaining = remaining.replace(match.group(0), " ")

    for match in _TOOTH_CTX_NUM_RE.finditer(remaining):
        digits = match.group(1)
        if digits in FDI_TOOTH_KEYS:
            refs.add(digits)
        elif len(digits) == 1 and "1" <= digits <= "8":
            # Bare single digit in Arabic/English ("الضرس 6" / "tooth 6") without quadrant is ambiguous
            has_ambiguous = True
        else:
            has_invalid = True

    for match in _HASH_TOOTH_RE.finditer(remaining):
        prefix_window = remaining[max(0, match.start() - 32) : match.start()]
        if _NON_TOOTH_HASH_PREFIX_RE.search(prefix_window):
            continue
        digits = match.group(1)
        if digits in FDI_TOOTH_KEYS:
            refs.add(digits)
        elif len(digits) == 1 and "1" <= digits <= "8":
            has_ambiguous = True
        else:
            has_invalid = True

    return refs, has_ambiguous, has_invalid


def normalize_tooth_status_condition(raw_condition: Any) -> Optional[str]:
    """Validate and normalize a ToothStatus condition against canonical clinical allowlists."""
    if not isinstance(raw_condition, str):
        return None
    cleaned = " ".join(raw_condition.strip().split())
    if not cleaned:
        return None
    if cleaned in _ALL_ALLOWLISTED_TOOTH_CONDITIONS:
        return cleaned
    folded = cleaned.lower()
    if folded in _CANONICAL_CONDITION_SYNONYMS:
        return _CANONICAL_CONDITION_SYNONYMS[folded]
    if folded in _CASE_FOLDED_TOOTH_CONDITIONS:
        return _CASE_FOLDED_TOOTH_CONDITIONS[folded]
    return None


@dataclass(frozen=True)
class ToothStatusAuthorIntent:
    non_affirmative: bool
    non_write: bool
    suspected: bool
    tooth_keys: frozenset[str]
    has_ambiguous_tooth: bool
    has_invalid_tooth: bool
    explicit_condition: Optional[str]
    authored_notes: Optional[str] = None
    has_conflicting_fields: bool = False


def _split_clinical_clauses(text: str) -> list[str]:
    dot_safe = re.sub(r"(?<![A-Za-z])l\.e\.?(?![A-Za-z])", "EGP", text or "", flags=re.IGNORECASE)
    dot_safe = re.sub(r"ج\.م\.?", "جنيه", dot_safe)
    return [c.strip() for c in _HEAD_CLAUSE_END_RE.split(dot_safe) if c and c.strip()]


def extract_authored_clinical_slot_spans(
    clause_text: str, field_name: str
) -> list[tuple[int, int, str]]:
    """Return all ``(start, end, cleaned_value)`` occurrences for a labeled field strictly within one clause."""
    pat = _LABELED_FIELD_PATTERNS.get(field_name)
    if pat is None:
        return []
    norm = normalize_clinical_text(clause_text or "")
    out: list[tuple[int, int, str]] = []
    for m in pat.finditer(norm):
        val = m.group("val").strip(" .،;")
        if val:
            out.append((m.start("val"), m.end("val"), val))
    return out


def extract_authored_clinical_slot_span(
    clause_text: str, field_name: str
) -> Optional[tuple[int, int, str]]:
    """Return ``(start, end, cleaned_value)`` for the first labeled field strictly within one clause."""
    spans = extract_authored_clinical_slot_spans(clause_text, field_name)
    return spans[0] if spans else None


def extract_authored_clinical_slot(source_text: str, field_name: str) -> Optional[str]:
    """Deterministically extract an owned labeled field from a clause."""
    span = extract_authored_clinical_slot_span(source_text, field_name)
    return span[2] if span is not None else None


def _mask_labeled_text_slots(norm_text: str, field_names: tuple[str, ...] = ("diagnosis", "notes")) -> str:
    """Replace all labeled diagnosis/notes value spans within one clause with spaces before classification."""
    spans: list[tuple[int, int]] = []
    for fname in field_names:
        for res in extract_authored_clinical_slot_spans(norm_text, fname):
            spans.append((res[0], res[1]))
    if not spans:
        return norm_text
    chars = list(norm_text)
    for start, end in spans:
        for i in range(max(0, start), min(len(chars), end)):
            chars[i] = " "
    return "".join(chars)


def _is_non_authoritative_clause(clause: str) -> bool:
    """Return True if a clause is interrogative, quoted, reported, reference-only, or historical."""
    stripped = (clause or "").strip()
    if not stripped:
        return True
    if "?" in stripped or "؟" in stripped or _QUESTION_HEAD_RE.search(stripped):
        return True
    if _REPORTED_SPEECH_CLINICAL_RE.search(stripped):
        return True
    if _REFERENCE_FRAMING_RE.search(stripped) or _READ_LOOKUP_HEAD_RE.search(stripped):
        return True
    if _HISTORICAL_OR_NARRATIVE_CLINICAL_RE.search(stripped):
        return True
    return False


def _classify_clinical_clause(clause: str) -> str:
    """Classify a single masked clause into a bounded operation authority role."""
    stripped = (clause or "").strip()
    if not stripped:
        return "other"
    if _is_non_authoritative_clause(stripped):
        return "non_authoritative"
    if _NOTE_COMMAND_CLAUSE_RE.search(stripped):
        return "note_command"
    if _PAYMENT_OBJECT_COMMAND_RE.search(stripped):
        return "payment_command"
    head_stripped = _POLITE_PREFIX_RE.sub("", stripped).strip()
    if _match_top_level_payment_command(head_stripped) is not None:
        return "payment_command"
    if _CHART_STATUS_DIRECTIVE_RE.search(stripped):
        return "chart_status_command"
    if _TREATMENT_WRITE_CLAUSE_RE.search(stripped):
        return "treatment_command"
    if _METADATA_ONLY_CLAUSE_RE.search(stripped) or _INLINE_PAID_SLOT_CMD_RE.search(stripped):
        return "metadata_slot"
    return "other"


def _is_conflicting_trailing_amendment(clause: str) -> bool:
    """Detect later unmasked clauses that cancel, negate, retract, or make conditional the prior write."""
    stripped = (clause or "").strip()
    if not stripped:
        return False
    # Payment-only negation revokes payment, not the clinical treatment itself
    if _PAYMENT_REVOCATION_OR_AMENDMENT_RE.search(stripped) and not re.search(
        r"(?:\b(?:treatment|procedure|scaling|filling|tooth|change|update|that|it)\b|(?:العلاج|علاج|الإجراء|إجراء|السن|سن|الضرس|تغيير|تعديل))",
        stripped,
        re.IGNORECASE,
    ):
        return False
    return bool(
        _ACTION_REVOCATION_EN_RE.search(stripped)
        or _ACTION_REVOCATION_AR_RE.search(stripped)
        or _NON_AFFIRMATIVE_ACTION_EN_RE.search(stripped)
        or _NON_AFFIRMATIVE_ACTION_AR_RE.search(stripped)
    )


def _find_named_payment_recipient(text: str) -> Optional[str]:
    for pattern in (_PAYMENT_NAMED_TARGET_AR_RE, _PAYMENT_NAMED_TARGET_EN_RE):
        match = pattern.search(text)
        if match:
            words = [word for word in match.group("name").split() if word.lower() not in _PAYMENT_TARGET_TRAIL_WORDS]
            if words:
                return " ".join(words)
    return None


def extract_payment_recipient_ref(clause_text: str) -> tuple[Optional[int], Optional[str]]:
    """Retain each stated recipient identifier so the chart must match both ID and name."""
    norm = normalize_clinical_text(clause_text or "")
    if not norm:
        return None, None
    # Strip tooth #NN so "#36" is never read as a patient ID
    no_tooth = re.sub(
        r"\b(?:tooth|fdi)\s*(?:number|no\.?|#)?\s*\d{1,3}\b",
        " ",
        norm,
        flags=re.IGNORECASE,
    )
    m_num = _PAYMENT_NUMERIC_TARGET_RE.search(no_tooth)
    if m_num:
        raw_id = next(value for value in m_num.groups() if value)
        stated_details = no_tooth[m_num.end():].strip(" \t.,،:;()[]-")
        stated_name = _PAYMENT_RECIPIENT_DETAIL_END_RE.split(stated_details, maxsplit=1)[0].strip(" \t,.،")
        preceding_name = _find_named_payment_recipient(no_tooth[:m_num.start()])
        names = " ".join(name for name in (preceding_name, stated_name) if name)
        return int(raw_id), names or None

    return None, _find_named_payment_recipient(no_tooth)


@dataclass
class _OwnedClauseGroup:
    owner_kind: str  # "treatment_command", "chart_status_command", "note_command", "payment_command", "non_authoritative", "other"
    primary_idx: int
    clauses: list[str]  # masked clauses belonging to this operation
    fields: dict[str, str]
    conflicting_fields: set[str]


def _parse_owned_clinical_clauses(
    norm_text: str,
) -> tuple[list[tuple[int, str, str]], list[_OwnedClauseGroup], dict[int, _OwnedClauseGroup]]:
    """Parse normalized text into clause roles + strict contiguous field ownership per operation."""
    raw_clauses = _split_clinical_clauses(norm_text)
    parsed_clauses: list[tuple[int, str, str]] = []  # (idx, masked_clause, role)
    groups: list[_OwnedClauseGroup] = []
    clause_to_group: dict[int, _OwnedClauseGroup] = {}
    current_group: Optional[_OwnedClauseGroup] = None

    def _merge_fields(grp: _OwnedClauseGroup, inline_fields: list[tuple[str, str]]) -> None:
        for k, v in inline_fields:
            existing = grp.fields.get(k)
            if existing is not None:
                if existing.strip().lower() != v.strip().lower() or k in ("status", "procedure", "diagnosis"):
                    grp.conflicting_fields.add(k)
            else:
                grp.fields[k] = v

    for idx, raw_c in enumerate(raw_clauses):
        inline_fields: list[tuple[str, str]] = []
        inline_conflicts: set[str] = set()
        for fname in ("procedure", "diagnosis", "notes", "status"):
            spans = extract_authored_clinical_slot_spans(raw_c, fname)
            if len(spans) > 1:
                inline_conflicts.add(fname)
            for _, _, val in spans:
                inline_fields.append((fname, val))

        masked_c = _mask_labeled_text_slots(raw_c, ("diagnosis", "notes"))
        role = _classify_clinical_clause(masked_c)
        parsed_clauses.append((idx, masked_c, role))

        if role == "metadata_slot":
            if current_group is not None:
                current_group.clauses.append(masked_c)
                current_group.conflicting_fields.update(inline_conflicts)
                _merge_fields(current_group, inline_fields)
                clause_to_group[idx] = current_group
        else:
            grp = _OwnedClauseGroup(
                owner_kind=role,
                primary_idx=idx,
                clauses=[masked_c],
                fields={},
                conflicting_fields=set(inline_conflicts),
            )
            _merge_fields(grp, inline_fields)
            groups.append(grp)
            current_group = grp
            clause_to_group[idx] = grp

    return parsed_clauses, groups, clause_to_group


def extract_author_tooth_status_intent(source_text: str) -> ToothStatusAuthorIntent:
    """Deterministically parse bounded active chart-update author intent with field ownership & revocation."""
    norm = normalize_clinical_text(source_text or "")
    parsed_clauses, groups, _ = _parse_owned_clinical_clauses(norm)

    chart_groups = [g for g in groups if g.owner_kind == "chart_status_command"]
    non_write = len(chart_groups) != 1 or "?" in norm or "؟" in norm

    active_group = chart_groups[0] if len(chart_groups) == 1 else None
    active_clause = active_group.clauses[0] if active_group is not None else ""
    active_scope = " ; ".join(active_group.clauses) if active_group is not None else ""
    active_lower = active_clause.lower()

    revoked_later = False
    if active_group is not None:
        for idx, masked_c, role in parsed_clauses:
            if idx <= active_group.primary_idx or role == "metadata_slot":
                continue
            if role in ("non_authoritative", "other", "treatment_command", "chart_status_command") and _is_conflicting_trailing_amendment(masked_c):
                revoked_later = True
                break

    fallback_unmasked = " ; ".join(
        masked_c for _, masked_c, role in parsed_clauses if role != "metadata_slot"
    )
    neg_target = active_scope or fallback_unmasked
    non_affirmative = bool(
        revoked_later
        or _NON_AFFIRMATIVE_ACTION_EN_RE.search(neg_target)
        or _NON_AFFIRMATIVE_ACTION_AR_RE.search(neg_target)
        or _TOOTH_STATUS_NEGATION_RE.search(neg_target)
    )
    suspected = _has_marker(neg_target.lower(), _SUSPICION_MARKERS)

    tooth_keys, has_ambig, has_invalid = extract_author_tooth_targets(active_scope)

    found_conditions: list[str] = []
    if active_lower:
        sorted_terms = sorted(_CANONICAL_CONDITION_SYNONYMS.keys(), key=len, reverse=True)
        for term in sorted_terms:
            has_ar = any("\u0600" <= ch <= "\u06ff" for ch in term)
            if has_ar:
                pat = re.compile(rf"(?:(?<!\w)[وفب]?){re.escape(term)}(?!\w)")
            else:
                pat = re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE)
            if pat.search(active_lower):
                mapped = _CANONICAL_CONDITION_SYNONYMS[term]
                if mapped not in found_conditions:
                    found_conditions.append(mapped)

        if "RootCanal" in found_conditions and "Filled" in found_conditions and "عصب" in active_lower:
            found_conditions = [c for c in found_conditions if c != "Filled"]
        if "Unerupted" in found_conditions:
            stripped_unerupted = re.sub(r"غير\s+بازغ(?:ة)?", " ", active_clause)
            non_affirmative = bool(
                revoked_later
                or _NON_AFFIRMATIVE_ACTION_EN_RE.search(stripped_unerupted)
                or _NON_AFFIRMATIVE_ACTION_AR_RE.search(stripped_unerupted)
                or _TOOTH_STATUS_NEGATION_RE.search(stripped_unerupted)
            )

    explicit_condition = found_conditions[0] if len(found_conditions) == 1 else None
    owned_notes = active_group.fields.get("notes") if active_group is not None else None
    has_conflicts = bool(active_group is not None and active_group.conflicting_fields)
    return ToothStatusAuthorIntent(
        non_affirmative=non_affirmative,
        non_write=non_write,
        suspected=suspected,
        tooth_keys=frozenset(tooth_keys),
        has_ambiguous_tooth=has_ambig,
        has_invalid_tooth=has_invalid,
        explicit_condition=explicit_condition,
        authored_notes=owned_notes,
        has_conflicting_fields=has_conflicts,
    )


@dataclass(frozen=True)
class TreatmentAuthorIntent:
    non_affirmative: bool
    non_write: bool
    is_note_request: bool
    suspected_action: bool
    status: Optional[str]  # "Done", "Pending", "In Progress", "ambiguous", or None
    tooth_keys: frozenset[str]
    has_ambiguous_tooth: bool
    has_invalid_tooth: bool
    cost_status: str  # "none", "exact", "ambiguous", "invalid", "unsupported_currency"
    cost_decimal: Optional[Decimal]
    paid_status: str  # "none", "exact", "ambiguous", "invalid", "unsupported_currency", "unsupported_instruction"
    paid_decimal: Optional[Decimal]
    active_treatment_text: str = ""
    authored_procedure: Optional[str] = None
    authored_diagnosis: Optional[str] = None
    authored_notes: Optional[str] = None
    has_conflicting_fields: bool = False
    paid_target_patient_id: Optional[int] = None
    paid_target_patient_name: Optional[str] = None


def _extract_bounded_money_matches(
    pattern: re.Pattern[str],
    translated_text: str,
    *,
    allow_zero: bool,
) -> tuple[str, Optional[Decimal]]:
    matches = list(pattern.finditer(translated_text))
    if not matches:
        return "none", None

    parsed_vals: list[Decimal] = []
    for m in matches:
        body = (m.group("body") or "").strip()
        status, dec = parse_bounded_egp_money_slot(body, allow_zero=allow_zero)
        if status in ("unsupported_currency", "ambiguous", "invalid"):
            return status, None
        if status == "exact" and dec is not None:
            parsed_vals.append(dec)
        elif body:
            return "invalid", None

    if not parsed_vals:
        return "none", None
    if len(set(parsed_vals)) > 1:
        return "ambiguous", None
    return "exact", parsed_vals[0]


_PAYMENT_REVOCATION_OR_AMENDMENT_RE = re.compile(
    r"(?:\b(?:payment|paid(?:_amount)?|deposit|advance|settlement)\b|"
    r"(?:دفعة|الدفعة|مدفوع|سداد|السداد|دفع))",
    re.IGNORECASE,
)


def _is_payment_revocation_or_amendment_clause(clause: str, *, has_prior_payment: bool) -> bool:
    """Detect trailing clauses that cancel, negate, retract, or supersede a companion payment."""
    stripped = (clause or "").strip()
    if not stripped:
        return False
    has_payment_term = bool(_PAYMENT_REVOCATION_OR_AMENDMENT_RE.search(stripped))
    has_neg_or_cancel = bool(
        _NON_AFFIRMATIVE_EN_RE.search(stripped)
        or _NON_AFFIRMATIVE_AR_RE.search(stripped)
        or _ACTION_REVOCATION_EN_RE.search(stripped)
        or _ACTION_REVOCATION_AR_RE.search(stripped)
    )
    if has_payment_term and has_neg_or_cancel:
        return True
    # Any trailing clause mentioning payment or superseding monetary correction after a payment instruction
    if has_payment_term and re.search(
        r"(?:\b(?:actually|instead|should\s+be|change|correct|update|make\s+it|make\s+the)\b|"
        r"(?:في\s+الواقع|المفروض|بدلاً|بدلا|عدل|غيّر|غير|صحح))",
        stripped,
        re.IGNORECASE,
    ):
        return True
    if has_prior_payment and has_payment_term:
        return True
    if has_prior_payment and re.search(
        r"\b(?:actually|instead|make\s+it|cancel|never\s*mind|المفروض|بلاش)\b",
        stripped,
        re.IGNORECASE,
    ):
        return True
    return False


def _extract_compound_payment_from_clauses(
    parsed_clauses: list[tuple[int, str, str]],
    active_treatment_group: Optional[_OwnedClauseGroup],
) -> tuple[str, Optional[Decimal], list[str], Optional[int], Optional[str]]:
    """Extract at most ONE unambiguous present compound payment instruction across bounded clauses.

    - Multiple separate/inline payment candidates are NEVER collapsed (even when amounts match).
    - Subsequent payment cancellations or superseding monetary amendments revoke the companion
      while leaving the independently authorized treatment intact for separate review.
    """
    cost_clauses: list[str] = []
    # Each entry: (amount, target_id, target_name)
    payment_candidates: list[tuple[Decimal, Optional[int], Optional[str]]] = []
    saw_superseding_or_multi_payment = False
    owned_indices: set[int] = set()
    if active_treatment_group is not None:
        owned_indices.add(active_treatment_group.primary_idx)
        for idx, _, role in parsed_clauses:
            if idx > active_treatment_group.primary_idx and role == "metadata_slot" and idx < (
                next(
                    (
                        j
                        for j, _, r in parsed_clauses
                        if j > active_treatment_group.primary_idx and r != "metadata_slot"
                    ),
                    len(parsed_clauses),
                )
            ):
                owned_indices.add(idx)

    for idx, clause, role in parsed_clauses:
        translated = clause.translate(_MONEY_DIGIT_TRANS)

        if idx in owned_indices:
            is_paid_meta = role == "metadata_slot" and _INLINE_PAID_SLOT_CMD_RE.search(clause)
            if not is_paid_meta:
                if not _HISTORICAL_PAYMENT_CLAUSE_RE.search(clause) and not _NON_AFFIRMATIVE_EN_RE.search(clause) and not _NON_AFFIRMATIVE_AR_RE.search(clause):
                    cost_clauses.append(clause)
                    paid_matches = list(_PAID_SLOT_BOUNDED_RE.finditer(translated))
                    if len(paid_matches) > 1:
                        saw_superseding_or_multi_payment = True
                    elif len(paid_matches) == 1:
                        scrubbed = translated
                        for ref_pat in _NON_PAYMENT_REF_PATTERNS:
                            scrubbed = ref_pat.sub(" ", scrubbed)
                        if _UNSUPPORTED_PAYMENT_INSTRUCTION_RE.search(scrubbed):
                            return "unsupported_instruction", None, cost_clauses, None, None
                        p_status, p_dec = _extract_bounded_money_matches(
                            _PAID_SLOT_BOUNDED_RE, translated, allow_zero=False
                        )
                        if p_status in ("unsupported_currency", "ambiguous", "invalid"):
                            return p_status, None, cost_clauses, None, None
                        if p_status == "exact" and p_dec is not None:
                            t_id, t_name = extract_payment_recipient_ref(clause)
                            payment_candidates.append((p_dec, t_id, t_name))
                continue

            if _HISTORICAL_PAYMENT_CLAUSE_RE.search(clause) or _NON_AFFIRMATIVE_EN_RE.search(clause) or _NON_AFFIRMATIVE_AR_RE.search(clause):
                saw_superseding_or_multi_payment = True
                continue
            scrubbed = translated
            for ref_pat in _NON_PAYMENT_REF_PATTERNS:
                scrubbed = ref_pat.sub(" ", scrubbed)
            if _UNSUPPORTED_PAYMENT_INSTRUCTION_RE.search(scrubbed):
                return "unsupported_instruction", None, cost_clauses, None, None
            paid_meta_matches = list(_PAID_SLOT_BOUNDED_RE.finditer(translated))
            if len(paid_meta_matches) > 1:
                saw_superseding_or_multi_payment = True
                continue
            p_status, p_dec = _extract_bounded_money_matches(
                _PAID_SLOT_BOUNDED_RE, translated, allow_zero=False
            )
            if p_status in ("unsupported_currency", "ambiguous", "invalid"):
                return p_status, None, cost_clauses, None, None
            if p_status == "exact" and p_dec is not None:
                t_id, t_name = extract_payment_recipient_ref(clause)
                payment_candidates.append((p_dec, t_id, t_name))
            continue

        if role == "payment_command":
            pay_status, pay_dec = extract_author_payment_amount(clause)
            if pay_status == "exact" and pay_dec is not None:
                t_id, t_name = extract_payment_recipient_ref(clause)
                payment_candidates.append((pay_dec, t_id, t_name))
            elif pay_status in ("unsupported_currency", "unsupported_instruction", "ambiguous", "invalid"):
                return pay_status, None, cost_clauses, None, None
            else:
                saw_superseding_or_multi_payment = True
            continue

        # Ignore pure metadata slots owned by a non-treatment operation (e.g. a separate note's fields),
        # but catch any unmasked payment cancellation/amendment/supersedence in other clauses!
        if role not in ("metadata_slot", "note_command") and _is_payment_revocation_or_amendment_clause(
            clause, has_prior_payment=bool(payment_candidates)
        ):
            saw_superseding_or_multi_payment = True

    if saw_superseding_or_multi_payment or len(payment_candidates) > 1:
        return "unsupported_instruction", None, cost_clauses, None, None
    if not payment_candidates:
        return "none", None, cost_clauses, None, None
    amt, t_id, t_name = payment_candidates[0]
    return "exact", amt, cost_clauses, t_id, t_name


def extract_author_treatment_intent(source_text: str) -> TreatmentAuthorIntent:
    """Deterministically parse clause-bound treatment authority, owned metadata, revocations, and T026 payment scope."""
    norm = normalize_clinical_text(source_text or "")
    parsed_clauses, groups, _ = _parse_owned_clinical_clauses(norm)

    treatment_groups = [g for g in groups if g.owner_kind == "treatment_command"]
    active_group = treatment_groups[0] if len(treatment_groups) == 1 else None

    active_scope_text = ""
    active_primary_text = ""
    if active_group is not None:
        active_primary_text = active_group.clauses[0]
        non_paid_clauses = [
            c for c in active_group.clauses if not _INLINE_PAID_SLOT_CMD_RE.search(c)
        ]
        active_scope_text = " ; ".join(non_paid_clauses).strip()

    is_note_request = bool(parsed_clauses) and all(
        role in ("note_command", "metadata_slot") for _, _, role in parsed_clauses
    ) and any(role == "note_command" for _, _, role in parsed_clauses)
    non_write = bool(
        "?" in norm
        or "؟" in norm
        or len(treatment_groups) != 1
    )

    revoked_later = False
    if active_group is not None:
        last_owned_idx = active_group.primary_idx + len(active_group.clauses) - 1
        for idx, masked_c, role in parsed_clauses:
            if idx <= last_owned_idx or role == "metadata_slot":
                continue
            if role in ("non_authoritative", "other", "treatment_command", "chart_status_command") and _is_conflicting_trailing_amendment(masked_c):
                revoked_later = True
                break

    fallback_unmasked = " ; ".join(
        masked_c for _, masked_c, role in parsed_clauses if role != "metadata_slot"
    )
    neg_target = active_scope_text or fallback_unmasked
    non_affirmative = bool(
        revoked_later
        or _NON_AFFIRMATIVE_ACTION_EN_RE.search(neg_target)
        or _NON_AFFIRMATIVE_ACTION_AR_RE.search(neg_target)
    )
    suspected_action = bool(
        _SUSPECTED_ACTION_EN_RE.search(neg_target)
        or _SUSPECTED_ACTION_AR_RE.search(neg_target)
    )

    # Lifecycle MUST come exclusively from active treatment group + its own `status:` metadata slot!
    explicit_status_slot = active_group.fields.get("status") if active_group is not None else None
    status_search_text = " ; ".join(
        part for part in [active_primary_text, explicit_status_slot or ""] if part
    )
    is_planned = bool(_PLANNED_STATUS_RE.search(status_search_text))
    is_in_progress = bool(_IN_PROGRESS_STATUS_RE.search(status_search_text))
    is_completed = bool(_COMPLETED_STATUS_RE.search(status_search_text))

    status_flags = sum((is_planned, is_in_progress, is_completed))
    if status_flags > 1:
        status: Optional[str] = "ambiguous"
    elif is_planned:
        status = "Pending"
    elif is_in_progress:
        status = "In Progress"
    elif is_completed:
        status = "Done"
    else:
        status = None

    tooth_keys, has_ambig, has_invalid = extract_author_tooth_targets(active_scope_text)

    if (
        _PRE_CURRENCY_BEFORE_NUM_RE.search(active_scope_text.translate(_MONEY_DIGIT_TRANS))
        or _NON_EGP_CURRENCY_SYMBOLS_RE.search(active_scope_text)
        or _NON_EGP_CURRENCY_WORD_RE.search(active_scope_text)
    ):
        cost_status, cost_dec = "unsupported_currency", None
        paid_status, paid_dec = "unsupported_currency", None
        paid_target_id, paid_target_name = None, None
    else:
        paid_status, paid_dec, cost_clauses, paid_target_id, paid_target_name = _extract_compound_payment_from_clauses(
            parsed_clauses, active_group
        )
        cost_scope_translated = " ; ".join(cost_clauses).translate(_MONEY_DIGIT_TRANS)
        text_for_cost = _PAID_SLOT_BOUNDED_RE.sub(" ", cost_scope_translated)
        cost_status, cost_dec = _extract_bounded_money_matches(
            _COST_SLOT_BOUNDED_RE, text_for_cost, allow_zero=True
        )

    return TreatmentAuthorIntent(
        non_affirmative=non_affirmative,
        non_write=non_write,
        is_note_request=is_note_request,
        suspected_action=suspected_action,
        status=status,
        tooth_keys=frozenset(tooth_keys),
        has_ambiguous_tooth=has_ambig,
        has_invalid_tooth=has_invalid,
        cost_status=cost_status,
        cost_decimal=cost_dec,
        paid_status=paid_status,
        paid_decimal=paid_dec,
        active_treatment_text=active_primary_text.strip(),
        authored_procedure=active_group.fields.get("procedure") if active_group is not None else None,
        authored_diagnosis=active_group.fields.get("diagnosis") if active_group is not None else None,
        authored_notes=active_group.fields.get("notes") if active_group is not None else None,
        has_conflicting_fields=bool(active_group is not None and active_group.conflicting_fields),
        paid_target_patient_id=paid_target_id,
        paid_target_patient_name=paid_target_name,
    )


def _match_procedure_synonym_concepts(text_lower: str) -> tuple[set[str], set[str]]:
    """Match canonical synonym groups longest-phrase-first to prevent substring collisions (e.g. حشو عصب vs حشو)."""
    matched: set[str] = set()
    matched_tokens: set[str] = set()
    working = text_lower
    # Collect (phrase_len, concept_name, phrase) sorted descending by length so compound phrases win first
    all_entries: list[tuple[int, str, str]] = []
    for cname, keywords in _PROCEDURE_SYNONYM_GROUPS:
        for kw in keywords:
            all_entries.append((len(kw), cname, kw))
    all_entries.sort(key=lambda item: item[0], reverse=True)

    for _, cname, kw in all_entries:
        pat = re.compile(rf"(?<!\w){re.escape(kw)}(?!\w)", re.IGNORECASE)
        if pat.search(working):
            matched.add(cname)
            matched_tokens.update(re.findall(r"[A-Za-z\u0600-\u06FF0-9_]{2,}", kw.lower()))
            working = pat.sub(" ", working)
    return matched, matched_tokens


def verify_procedure_grounding(source_text: str, procedure: Optional[str]) -> Optional[str]:
    """Ensure model-proposed procedure preserves canonical equivalents without substituting materials or adding qualifiers."""
    src_norm = normalize_clinical_text(source_text or "").lower()
    proc_norm = normalize_clinical_text(procedure or "").lower().strip()
    if not src_norm or not proc_norm:
        return None

    src_concepts, _ = _match_procedure_synonym_concepts(src_norm)
    proc_concepts, _ = _match_procedure_synonym_concepts(proc_norm)

    if src_concepts and proc_concepts:
        if not (src_concepts & proc_concepts):
            return "procedure_concept_mismatch"
        if proc_concepts - src_concepts:
            return "unauthored_procedure_added"
        missing_qualifiers = (src_concepts & _REQUIRED_QUALIFIER_CONCEPTS) - proc_concepts
        if missing_qualifiers:
            return "unauthored_procedure_qualifier"
    elif proc_concepts and not src_concepts:
        return "unauthored_procedure_fabricated"

    src_tokens = {t for t in re.findall(r"[A-Za-z\u0600-\u06FF0-9_]{2,}", src_norm)}
    proc_tokens = [t for t in re.findall(r"[A-Za-z\u0600-\u06FF0-9_]{2,}", proc_norm)]
    matched_concepts = src_concepts & proc_concepts
    concept_equiv_tokens: set[str] = set()
    for cname, keywords in _PROCEDURE_SYNONYM_GROUPS:
        if cname in matched_concepts:
            for kw in keywords:
                concept_equiv_tokens.update(re.findall(r"[A-Za-z\u0600-\u06FF0-9_]{2,}", kw.lower()))

    for tok in proc_tokens:
        if tok in src_tokens or tok in _PROCEDURE_FILLER_TOKENS or tok in concept_equiv_tokens:
            continue
        return "unauthored_procedure_qualifier"

    if not src_concepts and proc_tokens:
        meaningful = [t for t in proc_tokens if t not in _PROCEDURE_FILLER_TOKENS and t not in _CLINICAL_STOPWORDS]
        if meaningful and not any(t in src_tokens for t in meaningful):
            return "unauthored_procedure_fabricated"

    return None


def verify_authored_clinical_field(
    authored_slot: Optional[str],
    proposed_value: Optional[str],
    *,
    field_name: str,
) -> Optional[str]:
    """Verify proposed diagnosis/notes comes strictly from an explicit contiguous authored slot (no whole-message token bags)."""
    if not isinstance(proposed_value, str) or not proposed_value.strip():
        return None
    if not authored_slot or not authored_slot.strip():
        return f"unauthored_{field_name}_added"

    slot_norm = " ".join(normalize_clinical_text(authored_slot).lower().split())
    val_norm = " ".join(normalize_clinical_text(proposed_value).lower().split())
    if not val_norm:
        return f"unauthored_{field_name}_empty"

    # Reject any added tokens or stitched non-contiguous text outside the explicitly labeled authored slot.
    if val_norm not in slot_norm:
        return f"unauthored_{field_name}_added"

    return None


def verify_treatment_text_semantics(
    *,
    source_text: str,
    diagnosis: Optional[str] = None,
    notes: Optional[str] = None,
    tooth_number: Optional[str] = None,
    authored_diagnosis: Optional[str] = None,
    authored_notes: Optional[str] = None,
) -> Optional[str]:
    """Verify diagnosis/notes preserve clinical meaning against their authored text (without false cross-clause failures)."""
    pairs: list[tuple[str, str]] = []
    if isinstance(diagnosis, str) and diagnosis.strip():
        pairs.append((authored_diagnosis or source_text, diagnosis.strip()))
    if isinstance(notes, str) and notes.strip():
        pairs.append((authored_notes or source_text, notes.strip()))
    for src_piece, dst_piece in pairs:
        check_params: dict[str, Any] = {"content": dst_piece}
        if tooth_number:
            check_params["tooth_number"] = tooth_number
        check = verify_clinical_note_semantics(source_text=src_piece, params=check_params)
        if not check.ok:
            return check.violations[0] if check.violations else "semantic_rewrite_detected"
    return None
