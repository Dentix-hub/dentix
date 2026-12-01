"""Exact monetary types shared by API validation and domain services."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import math
import re
from typing import Annotated, Any, Optional

from pydantic import Field, PlainSerializer, TypeAdapter, ValidationError


MONEY_QUANTUM = Decimal("0.01")
_MONEY_DIGIT_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬", "01234567890123456789.,")
_NON_EGP_CURRENCY_SYMBOLS_RE = re.compile(r"[$€£¥₹₩₽₺₪₫฿₦₱₡₲₴₸₼₾]")
_NON_EGP_CURRENCY_WORD_RE = re.compile(
    r"(?:^|[\s\d.,/+-])(?:"
    r"usd|eur|gbp|sar|aed|kwd|qar|bhd|omr|jod|lbp|syp|iqd|mad|tnd|dzd|lyd|sdg|"
    r"cad|aud|nzd|chf|jpy|cny|rmb|inr|try|rub|zar|sek|nok|dkk|pln|hkd|sgd|mxn|brl|krw|"
    r"dollars?|euros?|sterling|riyals?|rials?|dirhams?|dinars?|francs?|liras?|yen|yuan|rupees?|pesos?|kron[ae]s?|rubles?|shekels?|franc|"
    r"دولار(?:ات)?|يورو|ريال(?:ات)?|درهم|دراهم|دينار(?:ات)?|استرليني|فرنك|ليرة|ين|روبية|بيزو|روبل|شيكل"
    r")(?=$|[\s.,;!؟?])",
    re.IGNORECASE,
)
_EGYPTIAN_POUND_TEXT_RE = re.compile(r"\begyptian\s+pounds?\b", re.IGNORECASE)
_POUND_WITHOUT_EGYPTIAN_RE = re.compile(r"\bpounds?\b", re.IGNORECASE)
_EGP_TOKEN_RE = re.compile(
    r"(?<![A-Za-z\u0600-\u06FF])(?:جنيه\s+مصري|جنيهاً|جنيها|جنيه|ج\.م\.?|جم|egyptian\s+pounds?|l\.e\.?|egp)(?![A-Za-z\u0600-\u06FF])",
    re.IGNORECASE,
)
_STRICT_MONEY_NUMBER_RE = re.compile(
    r"^[+-]?(?:\d+(?:\.\d+)?|[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?)$"
)
_NON_PAYMENT_REF_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?<!\d)(?:\+?\s*(?:00)?20[\s\-.]*0?1[0125](?:[\s\-.]*\d){8}|01[0125](?:[\s\-.]*\d){8})(?!\d)"
    ),
    re.compile(
        r"(?:patient_id|patient\s+(?:id|no\.?|number)|patient\s*#|file_number|file\s*#|mrn|receipt\s*(?:id|no\.?|number|#)?|ref(?:erence)?\s*(?:id|no\.?|number|#)?)"
        r"\s*[:=#-]?\s*\d+",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:(?:ل?المريض(?:ة)?|مريض(?:ة)?|ملف|الملف|إيصال|ايصال|رقم\s+إيصال)"
        r"\s*(?:نقدي\s*)?(?:رقم|كود|#)?\s*[:=#-]?\s*\d+|(?:رقم|كود)\s+(?:ل?المريض(?:ة)?|الملف)\s*[:=#-]?\s*\d+)"
    ),
    re.compile(r"(?:age|عمر(?:ه|ها)?)\s*[:=#-]?\s*\d+", re.IGNORECASE),
    re.compile(
        r"\b\d+\s*(?:years?(?:\s+old)?|yrs?|y/o|months?|weeks?|days?|hours?|minutes?|mins?|sessions?|visits?|teeth)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b\d+\s*(?:سنة|سنين|سنوات|عام|أعوام|اعوام|أشهر|شهور|شهر|أسابيع|أسبوع|أيام|ايام|يوم|ساعات|دقائق|دقيقة|جلسات|جلسة|زيارات|سن|ضرس)\b"
    ),
    re.compile(r"#\d+"),
)
_AUTHOR_MONEY_CANDIDATE_RE = re.compile(
    r"(?<![A-Za-z0-9_])([+-]?\d+(?:[.,]\d+)*(?:[eE][+-]?\d+)?)(?![A-Za-z0-9_])"
)


def quantize_money(value: Decimal | int | float | str) -> Decimal:
    return Decimal(str(value)).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def as_decimal(value: Decimal | int | float | str | None) -> Decimal:
    """Convert persisted/request numeric values without introducing binary float error."""
    if value is None:
        return Decimal("0")
    return value if isinstance(value, Decimal) else Decimal(str(value))


_json_number = PlainSerializer(lambda value: float(value), return_type=float, when_used="json")

Money = Annotated[
    Decimal,
    Field(max_digits=14, decimal_places=2),
    _json_number,
]
PositiveMoney = Annotated[
    Decimal,
    Field(gt=0, max_digits=14, decimal_places=2),
    _json_number,
]
NonNegativeMoney = Annotated[
    Decimal,
    Field(ge=0, max_digits=14, decimal_places=2),
    _json_number,
]
Percentage = Annotated[
    Decimal,
    Field(ge=0, le=100, max_digits=7, decimal_places=4),
    _json_number,
]
NonNegativeUnitMoney = Annotated[
    Decimal,
    Field(ge=0, max_digits=18, decimal_places=6),
    _json_number,
]


def money_json_default(value):
    """``json.dumps(default=...)`` handler that renders Decimal as JSON number.

    PostgreSQL ``Numeric`` columns return ``Decimal``; financial snapshots
    serialized with plain ``json.dumps`` raise ``TypeError``. This keeps the
    established numeric (float) representation used by existing consumers.
    """
    if isinstance(value, Decimal):
        return float(quantize_money(value))
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


_APPROXIMATE_MONEY_RE = re.compile(
    r"(?:حوالي|تقريبا|تقريبًا|تقريباً|approx(?:imately)?|around|roughly|maybe)",
    re.IGNORECASE,
)
_NON_AFFIRMATIVE_EN_RE = re.compile(
    r"\b(?:no(?!\s*(?:\.|#|:|\d))|not|never|neither|nor|none|nothing|without|"
    r"[a-z]+n['’]t|cannot|refuse(?:d|s)?|declined?|reject(?:ed)?|cancel(?:led|ed)?|"
    r"void(?:ed)?|reverse(?:d)?|refund(?:ed)?|undo|skip|omit|avoid|stop|against|"
    r"instead\s+of|rather\s+than|hold\s+off|forget\s+about|"
    r"if|unless|whether|suppose|assuming|would|could|might|should|unlikely)\b",
    re.IGNORECASE,
)
_NON_AFFIRMATIVE_AR_RE = re.compile(
    r"(?:^|[\s،,.])(?:"
    r"لا|لم|لن|ليس|ليست|ليسوا|غير|بدون|بلا|دون|ما(?=\s)|مش|مفيش|مافيش|بلاش|"
    r"متسجلش|ماتسجلش|متعملش|ماتعملش|لاتسجل|امتنع|رفض|اوعى|أوعى|"
    r"إلغاء|الغاء|ألغ|الغي|إلغ|امسح|احذف|توقف|ممنوع|تجنب|بدلا\s+من|بدلاً\s+من|"
    r"استرداد|مرتجع|عكس|لو|إذا|اذا|إن(?=\s)|في\s+حال|بشرط|"
    r"عدم(?:\s+تسجيل|\s+دفع|\s+إدخال)?"
    r")(?=$|[\s،,.!؟?])"
)
_READ_OR_HISTORICAL_EN_RE = re.compile(
    r"\b(?:show|display|view|list|print|get|fetch|find|search|lookup|look\s+up|read|"
    r"check|verify|explain|summarize|summary|tell|what|which|when|where|who|how|"
    r"was|were|had|has\s+been|last|previous|prior|earlier|former|past|"
    r"already|history|historical|statement|old\s+(?:payment|receipt|balance|record|invoice)s?)\b",
    re.IGNORECASE,
)
_READ_OR_HISTORICAL_AR_RE = re.compile(
    r"(?:^|[\s،,.])(?:"
    r"اعرض|عرض|وريني|ورّيني|اظهر|أظهر|هات|احضر|استعلام|تفاصيل|ملخص|"
    r"سجل\s+المدفوعات|تاريخ\s+الدفعات|كشف\s+حساب|كانت|كان|"
    r"الدفعة\s+(?:الأخيرة|الاخيرة|السابقة|الماضية)|آخر\s+دفعة|اخر\s+دفعة|"
    r"سابقا|سابقاً|قبل\s+كده|زمان|بالفعل|مدفوعة\s+سابقا|إجمالي\s+المدفوعات"
    r")(?=$|[\s،,.!؟?])"
)
_REPORTED_OR_QUOTED_RE = re.compile(
    r'(?:["“”«»]|\A\s*(?:patient|client|doctor|dr\.?|staff|receptionist|he|she|they|someone|المريض|المريضة|الدكتور|الطبيب|هو|هي)\s+'
    r'(?:said|told|asked|wrote|noted|mentioned|claimed|reported|quoted|قال|قالت|كتب|كتبت|ذكر|ذكرت|طلب|طلبت)\b)',
    re.IGNORECASE,
)
_POLITE_PREFIX_RE = re.compile(
    r"\A(?:please\s+|kindly\s+|i(?:'d|\s+would)\s+like\s+to\s+|i\s+(?:want|need)\s+to\s+|"
    r"(?:عايز|عاوز|محتاج|أريد|اريد|من\s+فضلك|لو\s+سمحت|برجاء)\s+)+",
    re.IGNORECASE,
)
_HEAD_CLAUSE_END_RE = re.compile(
    r"(?:(?<![A-Za-z0-9])\.(?=\s|$)|(?<=[0-9A-Za-z\u0600-\u06FF])\.(?=\s+[A-Za-z\u0600-\u06FF]|\s*$)|[;!؟?\n\r])"
)
_AMT_SLOT_CORE = (
    r"(?P<pre_unit>[$€£¥₹₩₽₺₪₫฿₦₱₡₲₴₸₼₾]|(?!(?:of|in|amount|مبلغ|بمبلغ|قيمة|بقيمة|قدره|قدرها)\b)[A-Za-z]{2,8}(?=\s*[+-]?[\d٠-٩]))?"
    r"\s*(?P<amount>[+-]?\d+(?:[.,]\d+)*(?:[eE][+-]?\d+)?)"
    r"(?:\s*(?P<unit>(?:[$€£¥₹₩₽₺₪₫฿₦₱₡₲₴₸₼₾]|egyptian\s+pounds?|جنيه\s+مصري|l\.?e\.?|ج\.م\.?|[A-Za-z\u0600-\u06FF]+)))?"
)
_EN_PAYMENT_CMD_P1_RE = re.compile(
    r"\A(?:record|log|create|add|post|enter|save|register|submit|collect|receive|process)\s+"
    r"(?:(?:a|an|the|new|this|another)\s+)*(?:(?:cash|card|visa|bank|patient)\s+)*payment\s+"
    r"(?:(?:in\s+(?:the\s+)?amount\s+of|amount\s+(?:of\s+)?|of)\s+|:?\s*)?"
    + _AMT_SLOT_CORE,
    re.IGNORECASE,
)
_EN_PAYMENT_CMD_P2_RE = re.compile(
    r"\A(?P<verb>record|log|create|add|post|enter|save|register|collect|receive|pay)\s+"
    r"(?:(?:in\s+(?:the\s+)?amount\s+of|amount\s+(?:of\s+)?|of)\s+)?"
    + _AMT_SLOT_CORE,
    re.IGNORECASE,
)
_AR_PAYMENT_CMD_P1_RE = re.compile(
    r"\A(?:أ?سجل|سجّل|تسجيل|أ?ضف|إضافة|اضافة|أ?دخل|إدخال|ادخال|احفظ|حفظ|قيد|ثبت|تثبيت|أ?عمل|استلم|استلام|حصل|تحصيل|قم\s+بتسجيل)\s+"
    r"(?:عملية\s+|قيد\s+)?(?:دفعة(?:\s+(?:جديدة|مالية|نقدية))?|سداد|مبلغ(?:\s+مدفوع)?)\s+"
    r"(?:(?:بمبلغ|مبلغ|بقيمة|قيمة|قدره|قدرها|مقداره|مقدارها)\s+)?"
    + _AMT_SLOT_CORE
)
_AR_PAYMENT_CMD_P2_RE = re.compile(
    r"\A(?:(?:سدد|تسديد|سداد)\s+(?:مبلغ\s+)?|"
    r"(?:أ?سجل|سجّل|أ?ضف|احفظ|قيد)\s+(?:دفعة(?:\s+(?:جديدة|مالية|نقدية))?|سداد)\s+"
    r"(?:للمريض(?:ة)?|باسم)\s+(?:رقم\s+\d+|#\d+|[^\d\s،,.]+(?:\s+[^\d\s،,.]+){0,3})\s+"
    r"(?:بمبلغ|بقيمة|قدره|قدرها|مقداره)\s+)"
    + _AMT_SLOT_CORE
)
_UNSUPPORTED_PAYMENT_INSTRUCTION_RE = re.compile(
    r"(?:"
    r"\b(?:allocat(?:e|ed|ion)|apply\s+to|applied\s+to|towards?|against)\s+(?:the\s+)?(?:invoice|bill|treatment|session|procedure|item|installment)\b|"
    r"\b(?:invoice|bill|treatment|work_item_id)\s*(?:#|no\.?|number|id)?\s*[:=#-]?\s*\d+\b|"
    r"\b(?:dated|effective\s+(?:date|on)|value\s+date|backdate(?:d)?|postdate(?:d)?|yesterday|tomorrow)\b|"
    r"\b(?:commission|split|attribute\s+to\s+dr\.?)\b|"
    r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b|\b\d{1,2}[-/]\d{1,2}[-/]\d{2,4}\b|"
    r"(?:توزيع|تخصيص|سداد\s+(?:جزء\s+من\s+)?فاتورة|على\s+الفاتورة|للفاتورة|عن\s+الفاتورة|"
    r"فاتورة\s*(?:رقم|كود|#)?\s*[:=#-]?\s*\d+|ل?لعلاج\s*(?:رقم|#)\s*\d+|ل?لجلسة\s*(?:رقم|#)\s*\d+|"
    r"بتاريخ|تاريخ\s+(?:الدفع|الدفعة|السداد|سابق|أمس|امس)|بأثر\s+رجعي|"
    r"أمس|امس|غدا|غداً|بكرة|عمولة|نسبة\s+(?:الدكتور|الطبيب)|لصالح\s+(?:الدكتور|الطبيب))"
    r")",
    re.IGNORECASE,
)


def format_canonical_money(value: Decimal | int | str) -> str:
    """Format a finite positive monetary value as an exact 2-decimal string without float round trips."""
    parsed = parse_exact_egp_money(value)
    return f"{quantize_money(parsed):.2f}"


def format_canonical_nonnegative_money(value: Decimal | int | float | str) -> str:
    """Format a finite non-negative monetary value as an exact 2-decimal string."""
    parsed = parse_nonnegative_egp_money(value)
    return f"{quantize_money(parsed):.2f}"


def _parse_egp_money_decimal(value: Any, *, allow_zero: bool) -> Decimal:
    """Parse an exact EGP Decimal(14, 2) value without binary float precision drift."""
    if isinstance(value, bool) or value is None:
        raise ValueError("Invalid payment amount.")

    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Non-finite payment amount is not allowed.")
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Non-finite payment amount is not allowed.")
        dec = Decimal(str(value))
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise ValueError("Payment amount is required.")
        if len(raw) > 64:
            raise ValueError("Payment amount exceeds allowed length or bounds.")
        if _NON_EGP_CURRENCY_SYMBOLS_RE.search(raw) or _NON_EGP_CURRENCY_WORD_RE.search(raw):
            raise ValueError("Unsupported currency; only EGP is supported.")
        if _POUND_WITHOUT_EGYPTIAN_RE.search(_EGYPTIAN_POUND_TEXT_RE.sub(" ", raw)):
            raise ValueError("Unsupported currency; only EGP is supported.")
        without_currency = _EGP_TOKEN_RE.sub(" ", raw).strip()
        normalized = without_currency.translate(_MONEY_DIGIT_TRANS).strip()
        if not normalized or not _STRICT_MONEY_NUMBER_RE.fullmatch(normalized):
            raise ValueError("Invalid payment amount format.")
        if "," in normalized:
            normalized = normalized.replace(",", "")
        try:
            dec = Decimal(normalized)
        except (InvalidOperation, ArithmeticError) as exc:
            raise ValueError("Invalid payment amount.") from exc
    else:
        raise ValueError("Unsupported payment amount type.")

    sign, digits, exponent = dec.as_tuple()
    if not dec.is_finite() or sign != 0 or not isinstance(exponent, int):
        raise ValueError("Amount must be non-negative." if allow_zero else "Payment amount must be greater than zero.")

    if all(d == 0 for d in digits):
        if allow_zero:
            return Decimal("0.00")
        raise ValueError("Payment amount must be greater than zero.")

    d_len = len(digits)
    first_nz = next(i for i, d in enumerate(digits) if d != 0)
    last_nz = d_len - 1 - next(i for i, d in enumerate(reversed(digits)) if d != 0)

    eff_lsb_exp = exponent + (d_len - 1 - last_nz)
    if eff_lsb_exp < -2:
        raise ValueError("Payment amount cannot have more than 2 decimal places.")

    eff_msb_exp = exponent + (d_len - 1 - first_nz)
    if eff_msb_exp > 11:
        raise ValueError("Payment amount exceeds allowed precision or bounds.")

    sig_digits = digits[first_nz : last_nz + 1]
    exact_minimal = Decimal((0, sig_digits, eff_lsb_exp))
    quantized = exact_minimal.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)

    target_type = NonNegativeMoney if allow_zero else PositiveMoney
    try:
        TypeAdapter(target_type).validate_python(quantized)
    except ValidationError as exc:
        raise ValueError("Payment amount exceeds allowed precision or bounds.") from exc

    return quantized


def parse_exact_egp_money(value: Any) -> Decimal:
    """Parse an exact positive EGP payment amount using PaymentCreate Decimal conventions.

    Rejects booleans, non-finite values, scientific notation, unsupported currency
    markers, non-positive values, >2 non-zero decimal places, malformed grouping,
    and >14 total digits completely independent of Decimal context precision.
    Supports Arabic-Indic / Persian numerals and distinct Arabic decimal (٫) / grouping (٬) separators.
    """
    return _parse_egp_money_decimal(value, allow_zero=False)


def parse_nonnegative_egp_money(value: Any) -> Decimal:
    """Parse an exact non-negative EGP amount using TreatmentCreate NonNegativeMoney conventions."""
    return _parse_egp_money_decimal(value, allow_zero=True)


_EGP_UNIT_WORDS = frozenset(
    {
        "egp",
        "le",
        "l.e",
        "egyptian pound",
        "egyptian pounds",
        "جنيه",
        "جنيه مصري",
        "جنيها",
        "جنيهاً",
        "ج.م",
        "جم",
        "جنيهات",
    }
)
_ALLOWED_TRAILING_WORDS = frozenset(
    {
        "for",
        "to",
        "on",
        "from",
        "by",
        "via",
        "with",
        "in",
        "as",
        "and",
        "only",
        "cash",
        "card",
        "visa",
        "transfer",
        "payment",
        "payments",
        "paid",
        "note",
        "notes",
        "receipt",
        "ref",
        "reference",
        "patient",
        "please",
        "ل",
        "لـ",
        "للمريض",
        "للمريضة",
        "مريض",
        "مريضة",
        "باسم",
        "مع",
        "من",
        "على",
        "في",
        "نقدا",
        "نقداً",
        "كاش",
        "فيزا",
        "تحويل",
        "بواسطة",
        "ملاحظة",
        "بملاحظة",
        "إيصال",
        "ايصال",
        "فقط",
    }
)
_ALT_OR_RANGE_NEXT_RE = re.compile(
    r"^(?:or|to|and|أو|او|إلى|الى|و|-|–|—|/)\s*[+-]?\d",
    re.IGNORECASE,
)


def _is_egp_unit_token(token: Optional[str]) -> bool:
    if not token:
        return False
    norm = " ".join(token.strip().rstrip(".").lower().split())
    return norm in _EGP_UNIT_WORDS


def _is_explicit_non_egp_text(text: str) -> bool:
    if _NON_EGP_CURRENCY_SYMBOLS_RE.search(text) or _NON_EGP_CURRENCY_WORD_RE.search(text):
        return True
    if _POUND_WITHOUT_EGYPTIAN_RE.search(_EGYPTIAN_POUND_TEXT_RE.sub(" ", text)):
        return True
    return False


def _is_read_or_historical_payment_statement(
    source_text: str, translated_text: str
) -> bool:
    if not (
        _READ_OR_HISTORICAL_EN_RE.search(source_text)
        or _READ_OR_HISTORICAL_AR_RE.search(translated_text)
    ):
        return False
    return bool(
        re.search(r"\b(?:pay(?:ment|ing|s)?|paid|remit|settle|deposit)\b", source_text, re.IGNORECASE)
        or re.search(r"(?:دفع(?:ة|ات)?|سداد|سدد|تسديد|تحصيل)", translated_text)
    )


def _is_non_affirmative_payment_text(source_text: str, translated_text: str) -> bool:
    if "?" in source_text or "؟" in source_text:
        return True
    if _NON_AFFIRMATIVE_EN_RE.search(source_text):
        return True
    if _NON_AFFIRMATIVE_AR_RE.search(translated_text):
        return True
    return False


def _normalize_single_payment_command(translated_text: str) -> Optional[str]:
    """Return one direct clause or require a typed amount for multi-clause requests."""
    dot_safe = re.sub(r"(?<![A-Za-z])l\.e\.?(?![A-Za-z])", "EGP", translated_text, flags=re.IGNORECASE)
    dot_safe = re.sub(r"ج\.م\.?", "جنيه", dot_safe)
    head_clause, *following_clauses = _HEAD_CLAUSE_END_RE.split(dot_safe, maxsplit=1)
    if following_clauses and following_clauses[0].strip(" \t\r\n.;!؟?"):
        return None
    return _POLITE_PREFIX_RE.sub("", head_clause.strip()).strip()


def _match_top_level_payment_command(command_head: str) -> Optional[re.Match[str]]:
    for pattern in (_EN_PAYMENT_CMD_P1_RE, _AR_PAYMENT_CMD_P1_RE, _AR_PAYMENT_CMD_P2_RE):
        match = pattern.match(command_head)
        if match is not None:
            return match

    p2_match = _EN_PAYMENT_CMD_P2_RE.match(command_head)
    if p2_match is None:
        return None
    verb = (p2_match.group("verb") or "").lower()
    pre_unit = p2_match.group("pre_unit")
    unit = p2_match.group("unit")
    tail = command_head[p2_match.end() :].strip()
    # Require explicit payment semantics for generic English verbs followed directly by a number.
    if verb == "pay" or pre_unit or _is_egp_unit_token(unit) or re.match(
        r"^(?:payment|payments|paid)\b", tail, re.IGNORECASE
    ):
        return p2_match
    return None


_AMT_SLOT_HEAD_RE = re.compile(r"\A" + _AMT_SLOT_CORE, re.IGNORECASE)


def _validate_matched_money_components(
    *,
    full_text: str,
    pre_unit: str,
    raw_amount: str,
    unit: str,
    tail: str,
    allow_zero: bool,
) -> tuple[str, Optional[Decimal]]:
    """Apply T026 bounded ambiguity, trailing-token, non-EGP, and exact decimal checks."""
    rest_from_unit = f"{unit} {tail}".strip()

    if _APPROXIMATE_MONEY_RE.search(full_text) or _ALT_OR_RANGE_NEXT_RE.match(rest_from_unit):
        return ("ambiguous", None)

    if re.match(r"^[.,]+\d", tail):
        return ("invalid", None)

    scrubbed_tail = rest_from_unit
    for pattern in _NON_PAYMENT_REF_PATTERNS:
        scrubbed_tail = pattern.sub(" ", scrubbed_tail)
    if _AUTHOR_MONEY_CANDIDATE_RE.search(scrubbed_tail):
        return ("ambiguous", None)

    if pre_unit and not _is_egp_unit_token(pre_unit):
        return ("unsupported_currency", None)

    if unit and not _is_egp_unit_token(unit):
        unit_norm = " ".join(unit.rstrip(".").lower().split())
        if _is_explicit_non_egp_text(unit) or unit_norm not in _ALLOWED_TRAILING_WORDS:
            return ("unsupported_currency", None)

    if _is_explicit_non_egp_text(full_text):
        return ("unsupported_currency", None)

    try:
        parsed = (
            parse_nonnegative_egp_money(raw_amount)
            if allow_zero
            else parse_exact_egp_money(raw_amount)
        )
    except ValueError:
        return ("invalid", None)
    return ("exact", parsed)


def parse_bounded_egp_money_slot(
    slot_body: str,
    *,
    allow_zero: bool,
) -> tuple[str, Optional[Decimal]]:
    """Validate an entire bounded money slot value (not just a leading numeric prefix)."""
    if not isinstance(slot_body, str) or not slot_body.strip():
        return ("none", None)
    translated = slot_body.strip().translate(_MONEY_DIGIT_TRANS)
    if _is_explicit_non_egp_text(translated):
        return ("unsupported_currency", None)
    if _APPROXIMATE_MONEY_RE.search(translated):
        return ("ambiguous", None)

    match = _AMT_SLOT_HEAD_RE.match(translated)
    if match is None:
        return ("invalid", None) if _AUTHOR_MONEY_CANDIDATE_RE.search(translated) else ("none", None)

    pre_unit = (match.group("pre_unit") or "").strip()
    raw_amount = (match.group("amount") or "").strip()
    unit = (match.group("unit") or "").strip()
    tail = translated[match.end() :].strip()
    return _validate_matched_money_components(
        full_text=translated,
        pre_unit=pre_unit,
        raw_amount=raw_amount,
        unit=unit,
        tail=tail,
        allow_zero=allow_zero,
    )


def extract_author_payment_amount(source_text: str) -> tuple[str, Optional[Decimal]]:
    """Extract an unambiguous exact EGP amount from a direct top-level clinician payment command.

    Returns ``(status, amount)`` where ``status`` is one of:
    - ``"exact"``: single valid positive EGP amount in a direct affirmative payment command slot
    - ``"none"``: no direct top-level payment command with a clear amount slot
    - ``"non_affirmative"``: negated, conditional, hypothetical, or interrogative framing
    - ``"non_write_instruction"``: quoted/reported directive, read-only inquiry, or historical statement
    - ``"unsupported_instruction"``: explicit allocation, effective date, or commission target
    - ``"unsupported_currency"``: user specified an explicit or unrecognized non-EGP currency
    - ``"ambiguous"``: multiple or approximate monetary amounts present
    - ``"invalid"``: single malformed/non-positive/over-precision/oversized amount present
    """
    if not isinstance(source_text, str) or not source_text.strip():
        return ("none", None)

    translated = source_text.translate(_MONEY_DIGIT_TRANS)

    if _REPORTED_OR_QUOTED_RE.search(translated):
        return ("non_write_instruction", None)

    if _is_non_affirmative_payment_text(source_text, translated):
        return ("non_affirmative", None)

    if _UNSUPPORTED_PAYMENT_INSTRUCTION_RE.search(translated):
        return ("unsupported_instruction", None)

    if _is_read_or_historical_payment_statement(source_text, translated):
        return ("non_write_instruction", None)

    command_head = _normalize_single_payment_command(translated)
    if command_head is None:
        return ("none", None)
    match = _match_top_level_payment_command(command_head)
    if match is None:
        return ("none", None)

    pre_unit = (match.group("pre_unit") or "").strip()
    raw_amount = (match.group("amount") or "").strip()
    unit = (match.group("unit") or "").strip()
    tail = command_head[match.end() :].strip()
    return _validate_matched_money_components(
        full_text=command_head,
        pre_unit=pre_unit,
        raw_amount=raw_amount,
        unit=unit,
        tail=tail,
        allow_zero=False,
    )
