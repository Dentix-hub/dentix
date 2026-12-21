"""Plain-Python deterministic clinical safety rules (Phase 1B Medical Alerts).

Three narrow rules — no JSON rule engine, no per-clinic rule editing.
Curated keyword/drug-class constants are exported for dentist review (E3)
before enabling the ``medical_alert_confirm`` feature flag for any tenant.

Important limitation (must be shown in UI copy): alerts depend strictly on
what the clinic typed into ``medical_history``; absence of an alert is NOT
clinical clearance.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Sequence

from backend.clinical.catalog import (
    is_radiograph_attachment_purpose,
    is_radiograph_procedure,
    is_surgical_procedure,
)
from backend.utils.medical_alerts import derive_medical_alerts

DISCLAIMER_KEY = "medical_alerts.disclaimer"

ALLOWED_PROCEDURE_REF_RE = re.compile(r"^[A-Za-z0-9:_,-]{1,128}$")

SURGICAL_CATEGORIES: frozenset[str] = frozenset({"oral-surgery", "implantology"})
RADIOGRAPH_CATEGORIES: frozenset[str] = frozenset({"radiology", "imaging"})

# Exported for dentist review (E3) — updated per Dr. Eslam sign-off
SURGICAL_KEYWORDS: tuple[str, ...] = (
    "extraction",
    "exodontia",
    "implant",
    "flap",
    "biopsy",
    "apicoectomy",
    "gingivectomy",
    "incision",
    "bone graft",
    "sinus lift",
    "surgical",
    "abscess",
    "drainage",
    "i&d",
    "incision and drainage",
    "crown lengthening",
    "curettage",
    "root planing",
    "scaling and root planing",
    "subgingival scaling",
    "deep scaling",
    "srp",
    "خلع",
    "جراحة",
    "جراحه",
    "جراحي",
    "زراعة",
    "زراعه",
    "غرسة",
    "غرسه",
    "استئصال",
    "شق جراحي",
    "شق لثوي",
    "تفريغ",
    "خراج",
    "تصريف",
    "إطالة التاج",
    "اطالة التاج",
    "إطالة تاج",
    "كشط",
    "تجريف",
    "تنظيف عميق",
    "تنظيف تحت اللثة",
    "تنظيف اللثة العميق",
    "إزالة جذر",
    "ازالة جذر",
    "جذر متبقي",
    "جدر متبقي",
    "تطعيم عظم",
    "تطعيم عظمي",
    "رفع جيب",
    "قطع لثة",
    "قطع اللثة",
    "قص لثة",
    "قص اللثة",
)

# Exported for dentist review (E3)
RADIOGRAPH_KEYWORDS: tuple[str, ...] = (
    "x-ray",
    "xray",
    "radiograph",
    "periapical",
    "bitewing",
    "opg",
    "panorama",
    "panoramic",
    "cbct",
    "cephalometric",
    "أشعة",
    "أشعه",
    "اشعة",
    "اشعه",
    "بانوراما",
)

# Exported for dentist review (E3) — Egyptian generics, common brands, and Arabic labels
PREGNANCY_RESTRICTED_DRUG_PATTERNS: dict[str, tuple[str, ...]] = {
    "tetracyclines": (
        "tetracycline",
        "doxycycline",
        "minocycline",
        "vibramycin",
        "doxydar",
        "doxymycin",
        "doxycost",
        "tavadon",
        "tetracid",
        "تتراسيكلين",
        "دوكسيسيكلين",
        "فيبراميسين",
        "دوكسيميسين",
        "دوكسيدار",
        "دوكسيكوست",
        "تتراسيد",
    ),
    "nsaids": (
        "ibuprofen",
        "brufen",
        "diclofenac",
        "cataflam",
        "catafast",
        "voltaren",
        "declophen",
        "antiflam",
        "rofenac",
        "flector",
        "olfen",
        "epifenac",
        "ketorolac",
        "ketolac",
        "ketofan",
        "ketoprofen",
        "bi-alcofan",
        "bialcofan",
        "biprofenid",
        "profenid",
        "alcofan",
        "piroxicam",
        "feldene",
        "brexin",
        "marcofen",
        "advil",
        "nurofen",
        "naproxen",
        "aspirin",
        "aspocid",
        "jusprin",
        "rivo",
        "mefenamic",
        "ponstan",
        "meloxicam",
        "mobitil",
        "mobic",
        "anti-cox",
        "anticox",
        "celecoxib",
        "celebrex",
        "etoricoxib",
        "arcoxia",
        "indomethacin",
        "rapidus",
        "diclac",
        "ايبوبروفين",
        "ابوبروفين",
        "بروفين",
        "ديكلوفيناك",
        "كاتافلام",
        "كتافلام",
        "كاتافاست",
        "كتافاست",
        "فولتارين",
        "فولترين",
        "ديكلوفين",
        "انتيفلام",
        "روفيناك",
        "فليكتور",
        "أولفين",
        "كيتورولاك",
        "كيتولاك",
        "كيتوفان",
        "كيتوبروفين",
        "بي الكوفان",
        "باي الكوفان",
        "بايبروفينيد",
        "بروفينيد",
        "الكوفان",
        "بيروكسيكام",
        "فلدين",
        "فيلدين",
        "بريكسين",
        "ماركوفين",
        "أدفيل",
        "نابروكسين",
        "أسبرين",
        "اسبرين",
        "أسبوسيد",
        "جوسبرين",
        "ريفو",
        "بونستان",
        "موبيتيل",
        "موبيك",
        "انتي كوكس",
        "سيليبريكس",
        "أركوكسيا",
        "إندوميثاسين",
        "ميلوكسيكام",
        "سيليكوكسيب",
        "رابيدوس",
        "ديكلاك",
    ),
    "fluoroquinolones": (
        "ciprofloxacin",
        "cipro",
        "ciprobay",
        "ciprofar",
        "ciprocin",
        "serviflox",
        "ranicip",
        "levofloxacin",
        "tavanic",
        "levanic",
        "tavacin",
        "moxifloxacin",
        "avalox",
        "ofloxacin",
        "tarivid",
        "سيبروفلوكساسين",
        "سيبرو",
        "سيبروفار",
        "سيبروسين",
        "ليفوفلوكساسين",
        "تافانيك",
        "ليفانيك",
        "تافاسين",
        "موكسيفلوكساسين",
        "أفيلوكس",
        "أوفلوكساسين",
    ),
    "metronidazole": (
        "metronidazole",
        "flagyl",
        "amrizole",
        "dumozole",
        "fladazole",
        "metrozole",
        "elyzol",
        "rodogyl",
        "birodogyl",
        "spirazole",
        "spiradent",
        "ميترونيدازول",
        "مترونيدازول",
        "فلاجيل",
        "امريزول",
        "أمريزول",
        "دوموزول",
        "فلادازول",
        "ميتروزول",
        "رودوجيل",
        "بيرودوجيل",
        "سبيرزول",
        "سبيرازول",
        "سبيرادنت",
    ),
}

# Exported for dentist review (E3)
ANESTHETIC_KEYWORDS: tuple[str, ...] = (
    "anesthetic",
    "anaesthetic",
    "lidocaine",
    "articaine",
    "mepivacaine",
    "prilocaine",
    "bupivacaine",
    "بنج",
    "تخدير",
    "ليدوكايين",
    "ارتييكايين",
    "ارتيكايين",
)


@dataclass(frozen=True)
class MedicalAlertEvaluationItem:
    alert_key: str
    severity: str  # "CONFIRM" | "BANNER"
    procedure_ref: str
    title_key: str
    message_key: str
    matched_drug_classes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "alert_key": self.alert_key,
            "severity": self.severity,
            "procedure_ref": self.procedure_ref,
            "title_key": self.title_key,
            "message_key": self.message_key,
            "matched_drug_classes": list(self.matched_drug_classes),
        }


def sanitize_procedure_ref(raw_ref: str) -> str:
    """Validate and return a structured, free-text-free procedure reference."""
    clean = str(raw_ref or "").strip()
    if not ALLOWED_PROCEDURE_REF_RE.match(clean):
        raise ValueError(
            "procedure_ref must be a structured identifier matching [A-Za-z0-9:_,-]{1,128}"
        )
    return clean


# Exported for dentist review (E3) — free-text medical_history keywords (Phase 1B only)
FREE_TEXT_BLOOD_THINNER_KEYWORDS: tuple[str, ...] = (
    "marevan",
    "warfarin",
    "plavix",
    "clopidogrel",
    "eliquis",
    "apixaban",
    "xarelto",
    "rivaroxaban",
    "pradaxa",
    "dabigatran",
    "aspocid",
    "aspirin",
    "jusprin",
    "rivo",
    "clexane",
    "heparin",
    "enoxaparin",
    "brilinta",
    "ticagrelor",
    "anticoagulant",
    "antiplatelet",
    "blood thinner",
    "ماريفان",
    "وارفارين",
    "بلافيكس",
    "بلافكس",
    "كلوبيدوجريل",
    "إليكويس",
    "ابيكسابان",
    "زاريلتو",
    "ريفاروكسابان",
    "براداكسا",
    "أسبوسيد",
    "أسبرين",
    "اسبرين اطفال",
    "أسبرين أطفال",
    "جوسبرين",
    "ريفو",
    "كلكسان",
    "كليكسان",
    "هيبارين",
    "بريلينتا",
    "سيولة",
    "مسيل",
    "مسيلات",
    "مضاد تجلط",
    "مضادات التجلط",
    "مميع",
)

FREE_TEXT_PREGNANCY_KEYWORDS: tuple[str, ...] = (
    "pregnant",
    "pregnancy",
    "lactating",
    "lactation",
    "breastfeeding",
    "حامل",
    "حمل",
    "رضاعة",
    "مرضع",
    "ترضع",
)

FREE_TEXT_ALLERGY_KEYWORDS: tuple[str, ...] = (
    "allergy",
    "allergic",
    "hypersensitivity",
    "anaphylaxis",
    "حساسية",
    "تحسس",
)

_FREE_TEXT_CLAUSE_SPLIT_RE = re.compile(r"[,،;\n\r.]+")
_EN_NEGATION_RE = re.compile(
    r"(?<![a-z])(no|none|not|without|denies|denied|negative|nil)(?![a-z])"
)
_EN_NKDA_RE = re.compile(r"(?<![a-z])(nkda|nka)(?![a-z])")
_AR_NEGATION_MARKERS: tuple[str, ...] = (
    "لا يوجد",
    "لايوجد",
    "لا توجد",
    "لا يعاني",
    "لا تعاني",
    "مفيش",
    "مافيش",
    "ما فيش",
    "بدون",
    "غير ",
    "مش ",
    "ليست ",
    "ليس لديه",
    "ليس لديها",
    "لا يتناول",
    "لا تتناول",
    "لا ياخذ",
    "لا تاخذ",
    "لا شيء",
    "لا شئ",
    "سالب",
    "سلبي",
    "مبياخدش",
    "ما بياخدش",
    "مبتاخدش",
    "ما بتاخدش",
    "مبيخدش",
    "مبتخدش",
    "مبيعانيش",
    "مبتعانيش",
    "معندوش",
    "ما عندوش",
    "معندهاش",
    "ما عندهاش",
)


def _normalize_match_text(value: str | None) -> str:
    if not value:
        return ""
    text = str(value).strip().lower()
    text = re.sub(r"[إأآا]", "ا", text)
    text = re.sub(r"ة", "ه", text)
    text = re.sub(r"ى", "ي", text)
    text = re.sub(r"\s+", " ", text)
    return text


def _normalize_keep_edges(value: str) -> str:
    text = str(value).lower()
    text = re.sub(r"[إأآا]", "ا", text)
    text = re.sub(r"ة", "ه", text)
    text = re.sub(r"ى", "ي", text)
    return text


_NORMALIZED_AR_NEGATIONS: tuple[str, ...] = tuple(
    _normalize_keep_edges(marker) for marker in _AR_NEGATION_MARKERS
)


def _iter_keyword_match_starts(norm_text: str, norm_kw: str) -> list[int]:
    if not norm_kw or not norm_text:
        return []
    if norm_kw.isascii() and len(norm_kw) <= 4:
        pattern = rf"(?<![a-z0-9]){re.escape(norm_kw)}(?![a-z0-9])"
        return [m.start() for m in re.finditer(pattern, norm_text)]
    starts: list[int] = []
    pos = norm_text.find(norm_kw)
    while pos != -1:
        starts.append(pos)
        pos = norm_text.find(norm_kw, pos + 1)
    return starts


def _find_keyword_match_start(norm_text: str, norm_kw: str) -> int | None:
    starts = _iter_keyword_match_starts(norm_text, norm_kw)
    return starts[0] if starts else None


def _is_negated_prefix(norm_clause: str, match_start: int) -> bool:
    prefix = norm_clause[max(0, match_start - 32) : match_start]
    if _EN_NEGATION_RE.search(prefix):
        return True
    return any(marker in prefix for marker in _NORMALIZED_AR_NEGATIONS)


def _clause_has_positive_keyword(norm_clause: str, keywords: Sequence[str]) -> bool:
    for kw in keywords:
        norm_kw = _normalize_match_text(kw)
        for start in _iter_keyword_match_starts(norm_clause, norm_kw):
            if not _is_negated_prefix(norm_clause, start):
                return True
    return False


def extract_clinical_condition_kinds(medical_history: str | None) -> set[str]:
    """Return structured + non-negated free-text clinical condition kinds (Phase 1B only).

    Does NOT alter ``backend.utils.medical_alerts.derive_medical_alerts``.
    """
    derived = derive_medical_alerts(medical_history)
    kinds = set(derived.get("kinds") or ())
    if not medical_history or not str(medical_history).strip():
        return kinds

    for raw_clause in _FREE_TEXT_CLAUSE_SPLIT_RE.split(str(medical_history)):
        norm_clause = _normalize_match_text(raw_clause)
        if not norm_clause:
            continue
        if "blood_thinners" not in kinds and _clause_has_positive_keyword(
            norm_clause, FREE_TEXT_BLOOD_THINNER_KEYWORDS
        ):
            kinds.add("blood_thinners")
        if "pregnancy" not in kinds and _clause_has_positive_keyword(
            norm_clause, FREE_TEXT_PREGNANCY_KEYWORDS
        ):
            kinds.add("pregnancy")
        if (
            "allergy" not in kinds
            and not _EN_NKDA_RE.search(norm_clause)
            and _clause_has_positive_keyword(norm_clause, FREE_TEXT_ALLERGY_KEYWORDS)
        ):
            kinds.add("allergy")
    return kinds


def _contains_any_keyword(text: str | None, keywords: Sequence[str]) -> bool:
    norm = _normalize_match_text(text)
    if not norm:
        return False
    for kw in keywords:
        norm_kw = _normalize_match_text(kw)
        if not norm_kw:
            continue
        if _find_keyword_match_start(norm, norm_kw) is not None:
            return True
    return False


_ASCII_WORD_RE = re.compile(r"[a-z]{7,}")


def _is_edit_distance_at_most_one(a: str, b: str) -> bool:
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diffs = 0
        for ca, cb in zip(a, b):
            if ca != cb:
                diffs += 1
                if diffs > 1:
                    return False
        return diffs == 1
    if la > lb:
        a, b = b, a
        la, lb = lb, la
    i = j = diffs = 0
    while i < la and j < lb:
        if a[i] == b[j]:
            i += 1
            j += 1
        else:
            diffs += 1
            if diffs > 1:
                return False
            j += 1
    return True


def match_pregnancy_restricted_drug_classes(drug_names: Sequence[str]) -> tuple[str, ...]:
    """Return sorted unique drug classes restricted during pregnancy matched in ``drug_names``."""
    matched: set[str] = set()
    for raw_name in drug_names:
        norm = _normalize_match_text(raw_name)
        if not norm:
            continue
        ascii_tokens = _ASCII_WORD_RE.findall(norm)
        for drug_class, patterns in PREGNANCY_RESTRICTED_DRUG_PATTERNS.items():
            class_hit = False
            for pattern in patterns:
                norm_pat = _normalize_match_text(pattern)
                if _find_keyword_match_start(norm, norm_pat) is not None:
                    class_hit = True
                    break
            if not class_hit and ascii_tokens:
                for pattern in patterns:
                    norm_pat = _normalize_match_text(pattern)
                    if norm_pat.isascii() and norm_pat.isalpha() and len(norm_pat) >= 7:
                        if any(_is_edit_distance_at_most_one(tok, norm_pat) for tok in ascii_tokens):
                            class_hit = True
                            break
            if class_hit:
                matched.add(drug_class)
    return tuple(sorted(matched))


def _build_procedure_ref(
    *,
    procedure_code: str | None,
    procedure_id: int | None,
    fallback: str,
) -> str:
    if procedure_code:
        clean_code = re.sub(r"[^A-Za-z0-9_-]", "", str(procedure_code).strip().upper())[:64]
        if clean_code:
            return f"code:{clean_code}"
    if procedure_id is not None and int(procedure_id) > 0:
        return f"proc:{int(procedure_id)}"
    return fallback


def evaluate_medical_alert_rules(
    *,
    medical_history: str | None,
    context: str,
    procedure_code: str | None = None,
    procedure_id: int | None = None,
    procedure_category: str | None = None,
    procedure_name: str | None = None,
    attachment_purpose: str | None = None,
    drug_names: Sequence[str] = (),
) -> list[MedicalAlertEvaluationItem]:
    """Evaluate the three Phase 1B deterministic medical-alert safety rules.

    Args:
        medical_history: Decrypted patient ``medical_history`` string (never echoed back).
        context: One of ``"procedure"``, ``"prescription"``, ``"radiograph"``.
        procedure_code: Canonical catalog code if known.
        procedure_id: Tenant ``Procedure.id`` if known.
        procedure_category: Procedure category string if known.
        procedure_name: Procedure display name (inspected locally, never stored in audit).
        attachment_purpose: Canonical ``AttachmentPurposeCode`` for radiograph context.
        drug_names: Prescription drug names (inspected locally, never stored in audit).
    """
    kinds = extract_clinical_condition_kinds(medical_history)
    if not kinds:
        return []

    norm_cat = _normalize_match_text(procedure_category)
    alerts: list[MedicalAlertEvaluationItem] = []

    # Rule 1: Blood thinners + surgical procedure -> CONFIRM
    if "blood_thinners" in kinds and context == "procedure":
        is_surg = (
            is_surgical_procedure(procedure_code)
            or norm_cat in SURGICAL_CATEGORIES
            or _contains_any_keyword(procedure_name, SURGICAL_KEYWORDS)
        )
        if is_surg:
            alerts.append(
                MedicalAlertEvaluationItem(
                    alert_key="blood_thinners_surgical",
                    severity="CONFIRM",
                    procedure_ref=_build_procedure_ref(
                        procedure_code=procedure_code,
                        procedure_id=procedure_id,
                        fallback="cat:surgical",
                    ),
                    title_key="medical_alerts.rules.blood_thinners_surgical.title",
                    message_key="medical_alerts.rules.blood_thinners_surgical.message",
                )
            )

    # Rule 2: Pregnancy + radiograph / restricted drug classes -> CONFIRM (or screening BANNER)
    if "pregnancy" in kinds:
        is_rad_purpose = is_radiograph_attachment_purpose(attachment_purpose) or (
            bool(attachment_purpose)
            and _contains_any_keyword(attachment_purpose, RADIOGRAPH_KEYWORDS)
        )
        is_rad = (
            (context in {"procedure", "radiograph"})
            and (
                is_radiograph_procedure(procedure_code)
                or norm_cat in RADIOGRAPH_CATEGORIES
                or _contains_any_keyword(procedure_name, RADIOGRAPH_KEYWORDS)
                or is_rad_purpose
            )
        )
        if is_rad:
            if is_rad_purpose and attachment_purpose:
                clean_purpose = re.sub(
                    r"[^A-Za-z0-9:_,-]", "", str(attachment_purpose).strip()
                )[:100]
                rad_ref = f"purpose:{clean_purpose}" if clean_purpose else "cat:radiograph"
            else:
                rad_ref = _build_procedure_ref(
                    procedure_code=procedure_code,
                    procedure_id=procedure_id,
                    fallback="cat:radiograph",
                )
            alerts.append(
                MedicalAlertEvaluationItem(
                    alert_key="pregnancy_radiograph",
                    severity="CONFIRM",
                    procedure_ref=sanitize_procedure_ref(rad_ref),
                    title_key="medical_alerts.rules.pregnancy_radiograph.title",
                    message_key="medical_alerts.rules.pregnancy_radiograph.message",
                )
            )

        if context == "prescription":
            matched_classes = match_pregnancy_restricted_drug_classes(drug_names)
            if matched_classes:
                rx_ref = sanitize_procedure_ref(f"rx:{','.join(matched_classes)}")
                alerts.append(
                    MedicalAlertEvaluationItem(
                        alert_key="pregnancy_restricted_drug",
                        severity="CONFIRM",
                        procedure_ref=rx_ref,
                        title_key="medical_alerts.rules.pregnancy_restricted_drug.title",
                        message_key="medical_alerts.rules.pregnancy_restricted_drug.message",
                        matched_drug_classes=matched_classes,
                    )
                )
            else:
                alerts.append(
                    MedicalAlertEvaluationItem(
                        alert_key="pregnancy_restricted_drug",
                        severity="BANNER",
                        procedure_ref="rx:pregnancy_screen",
                        title_key="medical_alerts.rules.pregnancy_screen.title",
                        message_key="medical_alerts.rules.pregnancy_screen.message",
                    )
                )

    # Rule 3: Drug allergy flag -> BANNER on prescribing or procedure/anesthetic selection
    if "allergy" in kinds:
        if context == "prescription":
            alerts.append(
                MedicalAlertEvaluationItem(
                    alert_key="drug_allergy",
                    severity="BANNER",
                    procedure_ref="rx:allergy_screen",
                    title_key="medical_alerts.rules.drug_allergy.title",
                    message_key="medical_alerts.rules.drug_allergy.message",
                )
            )
        elif context == "procedure":
            is_anesthetic = _contains_any_keyword(procedure_name, ANESTHETIC_KEYWORDS)
            fallback = "proc:anesthetic" if is_anesthetic else "proc:clinical_screen"
            alerts.append(
                MedicalAlertEvaluationItem(
                    alert_key="drug_allergy",
                    severity="BANNER",
                    procedure_ref=_build_procedure_ref(
                        procedure_code=procedure_code,
                        procedure_id=procedure_id,
                        fallback=fallback,
                    ),
                    title_key="medical_alerts.rules.drug_allergy.title",
                    message_key="medical_alerts.rules.drug_allergy.message",
                )
            )

    return alerts
