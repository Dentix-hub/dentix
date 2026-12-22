"""Cross-check lab-order procedure and tooth against the linked clinical record."""
from sqlalchemy import select

from backend import models
from backend.clinical.legacy_mapping import resolve_lab_work_type_code

_single_code = resolve_lab_work_type_code


def _code(name):
    direct = _single_code(name)
    if direct is not None or not isinstance(name, str):
        return direct
    codes = {c for tok in name.split() if (c := _single_code(tok)) is not None}
    return next(iter(codes)) if len(codes) == 1 else None


def matching_procedure(first, second):
    if first == second:
        return True
    first_code, second_code = _code(first), _code(second)
    return first_code is not None and first_code == second_code


def parse_lab_order_teeth(tooth_number: str | None) -> set[str]:
    """Parse a comma-separated lab order tooth_number string into stripped FDI tokens."""
    if not tooth_number:
        return set()
    return {
        cleaned
        for tok in str(tooth_number).split(",")
        if (cleaned := tok.split("(")[0].strip())
    }


def format_bridge_prescription(
    tooth_keys: list[str] | tuple[str, ...] | set[str] | None,
    target_roles: dict[str, str] | None,
) -> str | None:
    """Format bridge teeth with optional capitalized roles, e.g. '14 (Abutment), 15 (Pontic), 16 (Abutment)'."""
    if not tooth_keys or not target_roles:
        return None
    normalized_roles = {
        str(k).strip(): str(v).strip().lower()
        for k, v in target_roles.items()
        if str(k).strip() and v and str(v).strip()
    }
    if not normalized_roles:
        return None
    ordered = list(tooth_keys)
    parts: list[str] = []
    has_any_role = False
    for raw_tk in ordered:
        tk = str(raw_tk).strip()
        if not tk:
            continue
        role = normalized_roles.get(tk)
        if role:
            has_any_role = True
            parts.append(f"{tk} ({role.capitalize()})")
        else:
            parts.append(tk)
    return ", ".join(parts) if has_any_role and parts else None


def lab_order_matches_tooth(order_tooth_number: str | None, tooth_number: int | str | None) -> bool:
    """Return True when a lab order applies to tooth_number (single or multi-tooth)."""
    order_teeth = parse_lab_order_teeth(order_tooth_number)
    if not order_teeth or tooth_number is None:
        return True
    target = str(tooth_number).strip()
    if not target:
        return True
    return target in order_teeth


async def validate_work_item_lab_link(db, *, tenant_id, work_item, order):
    if work_item.kind != 'procedure' or not matching_procedure(work_item.code, order.work_type):
        raise ValueError('إجراء طلب المعمل لا يطابق العلاج')
    targets = (await db.execute(select(models.ClinicalWorkItemTarget.tooth_key).where(
        models.ClinicalWorkItemTarget.tenant_id == tenant_id,
        models.ClinicalWorkItemTarget.work_item_id == work_item.id,
    ))).scalars().all()
    tooth_targets = {str(tooth).strip() for tooth in targets if tooth and str(tooth).strip()}
    order_teeth = parse_lab_order_teeth(order.tooth_number)
    if tooth_targets and order_teeth and not (order_teeth.issubset(tooth_targets) or tooth_targets.issubset(order_teeth)):
        raise ValueError('سن طلب المعمل لا يطابق العلاج')


def validate_treatment_lab_link(treatment, order):
    if not matching_procedure(treatment.procedure, order.work_type):
        raise ValueError('إجراء طلب المعمل لا يطابق العلاج')
    tx_teeth = set(getattr(treatment, 'tooth_keys', None) or [])
    order_teeth = parse_lab_order_teeth(order.tooth_number)
    if tx_teeth and order_teeth:
        if not (order_teeth.issubset(tx_teeth) or tx_teeth.issubset(order_teeth)):
            raise ValueError('سن طلب المعمل لا يطابق العلاج')
    elif not lab_order_matches_tooth(order.tooth_number, treatment.tooth_number):
        raise ValueError('سن طلب المعمل لا يطابق العلاج')
