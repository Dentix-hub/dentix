"""
Treatment Service (Refactored to Async)

Central service for all treatment-related operations:
- Create/update treatments with pricing and stock logic
- Stock validation and consumption
- Price snapshot creation

This removes business logic from the treatments router.
"""

import json
import hashlib
import logging
from decimal import Decimal
from datetime import date, datetime, timezone
from typing import List, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError

from fastapi import HTTPException
from backend import models, schemas
from backend.services.pricing_service import get_pricing_service
from backend.services.inventory_service import inventory_service
from backend.utils.audit_logger import log_admin_action
from backend.core.money import as_decimal, money_json_default, quantize_money
from backend.services.cache_service import invalidate_dashboard_cache

logger = logging.getLogger(__name__)


class LinkedLabDecisionRequiredError(ValueError):
    """Raised when deleting a treatment with active linked lab orders without an explicit decision."""

    status_code = 409


class TreatmentService:
    """Central treatment logic - SINGLE SOURCE OF TRUTH."""

    def __init__(self, db: AsyncSession, tenant_id: int, current_user: models.User):
        self.db = db
        self.tenant_id = tenant_id
        self.current_user = current_user
        self.pricing = get_pricing_service(db, tenant_id)

    # --- Pricing & Snapshot ---

    async def _calculate_price_and_snapshot(
        self,
        treatment_data: schemas.TreatmentCreate,
        price_list_id: Optional[int],
    ) -> tuple[float, Optional[str]]:
        """
        Calculate unit price and create price snapshot.

        Returns:
            (unit_price, price_snapshot_json)
        """
        # Get patient's default price list if not provided
        if not price_list_id:
            stmt_patient = select(models.Patient).where(
                models.Patient.id == treatment_data.patient_id,
                models.Patient.tenant_id == self.tenant_id,
            )
            patient = (await self.db.execute(stmt_patient)).scalars().first()
            price_list_id = patient.default_price_list_id if patient else None

        # Find procedure
        stmt_proc = select(models.Procedure).where(
            models.Procedure.name == treatment_data.procedure,
            or_(
                models.Procedure.tenant_id == self.tenant_id,
                models.Procedure.tenant_id.is_(None),
            ),
        )
        procedure = (await self.db.execute(stmt_proc)).scalars().first()

        unit_price = 0.0
        price_snapshot = None

        if procedure:
            unit_price = await self.pricing.get_procedure_price(procedure.id, price_list_id)

            # Create price snapshot
            price_list = await self.pricing.get_price_list(price_list_id)
            snapshot = {
                "list_id": price_list_id,
                "list_name": price_list.name if price_list else "Standard",
                "unit_price": as_decimal(unit_price),
                "date": date.today().isoformat(),
            }
            # Numeric columns return Decimal under PostgreSQL; plain json.dumps
            # would raise TypeError (HIGH-01 regression guard).
            price_snapshot = json.dumps(snapshot, default=money_json_default)

        return unit_price, price_snapshot

    # --- Stock Operations ---

    async def validate_treatment_stock(
        self, consumed_materials: List[schemas.clinical.ConsumedMaterialItem]
    ) -> None:
        """
        Validate stock availability for all materials.

        Raises HTTPException with detailed message if insufficient stock.
        """
        from fastapi import HTTPException

        if not consumed_materials:
            return

        errors = []
        for item in consumed_materials:
            try:
                is_valid, available, mat_name = await inventory_service.validate_stock(
                    material_id=item.material_id,
                    quantity=item.quantity,
                    tenant_id=self.tenant_id,
                    db=self.db,
                )
                if not is_valid:
                    errors.append(
                        f"{mat_name} (Need: {item.quantity}, Available: {available})"
                    )
            except Exception as e:
                logger.error(f"Stock Validation Error for material {item.material_id}: {e}", exc_info=True)
                raise HTTPException(
                    status_code=500, detail=f"Stock Validation Error: {str(e)}"
                )

        if errors:
            raise HTTPException(
                status_code=400,
                detail="فشل حفظ العلاج بسبب نقص المخزون: " + " | ".join(errors),
            )

    async def consume_treatment_stock(
        self,
        treatment_id: int,
        consumed_materials: List[schemas.clinical.ConsumedMaterialItem],
        patient_id: Optional[int] = None,
    ) -> dict[int, list]:
        """
        Consume stock for treatment materials and return freshly created movements
        keyed by material_id so callers can compute exact cost without re-querying
        reversed historical movements.

        Raises HTTPException (409 for CONFIRM_OPEN_REQUIRED, 500 for other errors).
        """
        from fastapi import HTTPException

        logger.info(f"[STOCK_DEBUG] consume_treatment_stock called for treatment {treatment_id} with {len(consumed_materials or [])} materials")

        movements_by_material: dict[int, list] = {}
        if not consumed_materials:
            logger.info("[STOCK_DEBUG] No consumed materials provided, skipping stock consumption")
            return movements_by_material

        for item in consumed_materials:
            logger.info(f"[STOCK_DEBUG] Processing material_id={item.material_id}, quantity={item.quantity}")
            try:
                created_moves = await inventory_service.consume_stock(
                    material_id=item.material_id,
                    quantity=item.quantity,
                    tenant_id=self.tenant_id,
                    user_id=self.current_user.id,
                    reference_id=f"TREATMENT:{treatment_id}",
                    patient_id=patient_id,
                    db=self.db,
                    commit=False,
                )
                if created_moves:
                    movements_by_material.setdefault(item.material_id, []).extend(created_moves)
            except Exception as e:
                logger.error(f"Stock Consumption Error: {e}", exc_info=True)
                error_msg = str(e)

                if error_msg.startswith("CONFIRM_OPEN_REQUIRED:"):
                    parts = error_msg.split(":", 2)
                    stock_item_id = int(parts[1]) if len(parts) > 1 else None
                    material_info = parts[2] if len(parts) > 2 else "Unknown"
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "CONFIRM_OPEN_REQUIRED",
                            "stock_item_id": stock_item_id,
                            "material_info": material_info,
                            "message": f"يجب فتح عبوة جديدة قبل الاستخدام: {material_info}",
                        },
                    )

                if isinstance(e, ValueError):
                    raise HTTPException(status_code=400, detail=error_msg)

                raise HTTPException(status_code=500, detail=f"Stock Error: {error_msg}")

        return movements_by_material

    # --- Treatment CRUD ---

    async def _resolve_canonical_procedure_code(
        self,
        procedure_name: Optional[str],
        db_procedure: Optional[models.Procedure] = None,
    ) -> Optional[str]:
        """Resolve a procedure's canonical catalog code from DB, allowlist, style, or Arabic keyword."""
        from backend.clinical.catalog import CANONICAL_PROCEDURE_CODES, ProcedureCode
        from backend.clinical.lab_links import _code as resolve_tokenized_code
        from backend.clinical.legacy_mapping import resolve_lab_work_type_code

        if db_procedure is not None:
            proc_code = getattr(db_procedure, "code", None)
            if proc_code and proc_code in CANONICAL_PROCEDURE_CODES:
                return proc_code

        raw_name = str(procedure_name or "").strip()
        if not raw_name:
            return None

        resolved = resolve_lab_work_type_code(raw_name)
        if resolved in CANONICAL_PROCEDURE_CODES:
            return resolved

        resolved = resolve_tokenized_code(raw_name)
        if resolved in CANONICAL_PROCEDURE_CODES:
            return resolved

        if isinstance(self.db, AsyncSession) and self.tenant_id:
            style_row = (
                await self.db.execute(
                    select(models.ProcedureChartStyle).where(
                        models.ProcedureChartStyle.tenant_id == self.tenant_id,
                        models.ProcedureChartStyle.procedure_name == raw_name,
                    )
                )
            ).scalars().first()
            if style_row is not None and getattr(style_row, "template", None) in CANONICAL_PROCEDURE_CODES:
                return style_row.template

        if "جسر" in raw_name or "كوبري" in raw_name:
            return ProcedureCode.PROS_BRIDGE.value
        if "طقم" in raw_name:
            return ProcedureCode.PROS_DENTURE.value
        if "طربوش" in raw_name or "تاج" in raw_name:
            return ProcedureCode.PROS_CROWN.value
        return None

    async def _ensure_multi_tooth_combine_allowed(
        self,
        procedure_name: Optional[str],
        db_procedure: Optional[models.Procedure] = None,
    ) -> None:
        """Enforce backend/clinical/catalog.py allow_multiple_targets for combined treatments."""
        from backend.clinical.catalog import PROCEDURE_DEFINITIONS

        canonical_code = await self._resolve_canonical_procedure_code(procedure_name, db_procedure)
        proc_def = PROCEDURE_DEFINITIONS.get(canonical_code) if canonical_code else None
        if proc_def is None or not proc_def.allow_multiple_targets:
            raise HTTPException(
                status_code=422,
                detail=(
                    "لا يمكن دمج هذا الإجراء في علاج واحد لعدة أسنان؛ "
                    "يُسمح بالدمج فقط للجسور والأطقم (PROS_BRIDGE / PROS_DENTURE). "
                    "استخدم combine_treatment=False لتسجيل علاج منفصل لكل سن أو اختر جسر ثابت (PROS_BRIDGE)."
                ),
            )

    async def _normalize_and_validate_tooth_numbers(
        self,
        data: schemas.TreatmentCreate,
        db_procedure: Optional[models.Procedure] = None,
    ) -> None:
        """Canonicalize treatments.tooth_numbers and enforce allow_multiple_targets when >1 tooth."""
        if not data.tooth_numbers:
            return
        raw_tokens = [tok.strip() for tok in str(data.tooth_numbers).split(",") if tok.strip()]
        unique_tokens = list(dict.fromkeys(raw_tokens))
        if len(unique_tokens) <= 1:
            data.tooth_numbers = None
            return
        await self._ensure_multi_tooth_combine_allowed(data.procedure, db_procedure)
        sorted_tokens = sorted(
            unique_tokens,
            key=lambda tok: (0, int(tok)) if tok.isdigit() else (1, tok),
        )
        data.tooth_numbers = ", ".join(sorted_tokens)
        if sorted_tokens[0].isdigit():
            data.tooth_number = int(sorted_tokens[0])
            data.tooth_key = sorted_tokens[0]

    def _extract_valid_tooth_keys(self, treatment: models.Treatment) -> list[str]:
        """Return deduplicated valid FDI tooth keys covering single or combined treatments."""
        from backend.models.clinical_core import FDI_TOOTH_KEYS

        raw_keys = getattr(treatment, "tooth_keys", None) or []
        valid: list[str] = []
        seen: set[str] = set()
        for tk in raw_keys:
            tk_str = str(tk).strip()
            if tk_str in FDI_TOOTH_KEYS and tk_str not in seen:
                seen.add(tk_str)
                valid.append(tk_str)
        return valid

    def _map_treatment_to_clinical(
        self,
        treatment: models.Treatment,
        surfaces: Optional[List[str]] = None,
    ) -> Optional[tuple[str, str, str, list[str]]]:
        """
        Extract and map legacy treatment attributes to clinical core representations:
        returns (canonical_code, status, tooth_key, valid_surfs) or None if tooth/patient is
        missing/invalid or procedure is not in the canonical catalog or legacy allowlist.
        """
        if not treatment.patient_id:
            return None

        valid_teeth = self._extract_valid_tooth_keys(treatment)
        if not valid_teeth:
            return None
        tooth_key = valid_teeth[0]

        from backend.models.clinical_core import SURFACE_CODES

        from backend.clinical.catalog import CANONICAL_PROCEDURE_CODES, ProcedureCode
        from backend.clinical.legacy_mapping import LEGACY_PROCEDURE_ALLOWLIST

        canonical_code = None
        raw_proc = str(treatment.procedure or "").strip()
        if raw_proc:
            if raw_proc in CANONICAL_PROCEDURE_CODES:
                canonical_code = raw_proc
            elif raw_proc in LEGACY_PROCEDURE_ALLOWLIST:
                canonical_code = LEGACY_PROCEDURE_ALLOWLIST[raw_proc]
            elif treatment.procedure in LEGACY_PROCEDURE_ALLOWLIST:
                canonical_code = LEGACY_PROCEDURE_ALLOWLIST[treatment.procedure]

        if not canonical_code or not str(canonical_code).strip():
            logger.warning(
                "Skipping clinical work item projection for treatment %s: procedure '%s' not in canonical catalog or legacy allowlist",
                getattr(treatment, "id", None),
                treatment.procedure,
            )
            return None

        status_raw = (treatment.status or "Done").lower()
        if status_raw in ("done", "completed"):
            status = "completed"
        elif status_raw in ("pending", "planned"):
            status = "planned"
        else:
            status = "active"

        surfs = surfaces or treatment.surfaces or []
        valid_surfs = [s for s in surfs if s in SURFACE_CODES]

        return canonical_code, status, tooth_key, valid_surfs

    async def _find_linked_clinical_work_item(
        self, treatment_id: int, patient_id: int
    ) -> Optional[models.ClinicalWorkItem]:
        """
        Locate the ClinicalWorkItem linked to a legacy treatment within the current tenant.
        Prefers explicit Treatment.work_item_id FK; falls back to ClinicalEvent.payload scan.
        """
        tx_wi_id = (
            await self.db.execute(
                select(models.Treatment.work_item_id).where(
                    models.Treatment.id == treatment_id,
                    models.Treatment.tenant_id == self.tenant_id,
                    models.Treatment.patient_id == patient_id,
                )
            )
        ).scalar_one_or_none()
        if tx_wi_id is not None:
            wi_res = await self.db.execute(
                select(models.ClinicalWorkItem)
                .options(selectinload(models.ClinicalWorkItem.targets))
                .where(
                    models.ClinicalWorkItem.id == tx_wi_id,
                    models.ClinicalWorkItem.tenant_id == self.tenant_id,
                )
            )
            work_item = wi_res.scalars().first()
            if work_item:
                return work_item

        stmt = (
            select(models.ClinicalEvent)
            .where(
                models.ClinicalEvent.tenant_id == self.tenant_id,
                models.ClinicalEvent.patient_id == patient_id,
                models.ClinicalEvent.work_item_id.is_not(None),
            )
            .order_by(models.ClinicalEvent.id.desc())
        )
        result = await self.db.execute(stmt)
        events = result.scalars().all()
        for ev in events:
            if isinstance(ev.payload, dict) and ev.payload.get("treatment_id") == treatment_id:
                wi_stmt = (
                    select(models.ClinicalWorkItem)
                    .options(selectinload(models.ClinicalWorkItem.targets))
                    .where(
                        models.ClinicalWorkItem.id == ev.work_item_id,
                        models.ClinicalWorkItem.tenant_id == self.tenant_id,
                    )
                )
                wi_res = await self.db.execute(wi_stmt)
                work_item = wi_res.scalars().first()
                if work_item:
                    return work_item
        return None

    async def _sync_clinical_work_item(
        self,
        treatment: models.Treatment,
        surfaces: Optional[List[str]] = None,
        surfaces_by_tooth: Optional[dict[str, List[str]]] = None,
        target_roles: Optional[dict[str, str]] = None,
        provenance: Optional[str] = None,
    ) -> Optional[models.ClinicalWorkItem]:
        """
        Synchronize created treatment to ClinicalWorkItem and ClinicalEvent.
        Supports single-tooth and combined multi-tooth treatments (1 work item with N targets).
        """
        mapping = self._map_treatment_to_clinical(treatment, surfaces=surfaces)
        if mapping is None:
            return None

        from backend.models.clinical_core import SURFACE_CODES

        canonical_code, status, tooth_key, valid_surfs = mapping
        tooth_keys = self._extract_valid_tooth_keys(treatment) or [tooth_key]
        roles_map = {
            str(k).strip(): v
            for k, v in (target_roles if target_roles is not None else (getattr(treatment, "target_roles", None) or {})).items()
            if str(k).strip() in tooth_keys and v
        }

        created_by_user_id = treatment.doctor_id or (self.current_user.id if self.current_user else None)

        work_item = models.ClinicalWorkItem(
            tenant_id=self.tenant_id,
            patient_id=treatment.patient_id,
            kind="procedure",
            code=canonical_code,
            lab_choice=treatment.lab_choice,
            status=status,
            notes=treatment.notes,
            created_by_user_id=created_by_user_id,
        )
        self.db.add(work_item)
        await self.db.flush()
        treatment.work_item_id = work_item.id

        for tk in tooth_keys:
            if surfaces_by_tooth is not None and tk in surfaces_by_tooth:
                tk_surfs = [s for s in (surfaces_by_tooth.get(tk) or []) if s in SURFACE_CODES]
            elif len(tooth_keys) == 1:
                tk_surfs = valid_surfs
            else:
                tk_surfs = []
            if tk_surfs:
                for s in tk_surfs:
                    self.db.add(
                        models.ClinicalWorkItemTarget(
                            tenant_id=self.tenant_id,
                            work_item_id=work_item.id,
                            target_kind="surface",
                            tooth_key=tk,
                            surface_code=s,
                            target_role=roles_map.get(tk),
                        )
                    )
            else:
                self.db.add(
                    models.ClinicalWorkItemTarget(
                        tenant_id=self.tenant_id,
                        work_item_id=work_item.id,
                        target_kind="tooth",
                        tooth_key=tk,
                        target_role=roles_map.get(tk),
                    )
                )

        payload = {
            "kind": "procedure",
            "canonical_code": canonical_code,
            "treatment_id": treatment.id,
            "surfaces": valid_surfs,
            "status": status,
        }
        if len(tooth_keys) > 1:
            payload["tooth_keys"] = tooth_keys
        if roles_map:
            payload["target_roles"] = roles_map
        if provenance:
            payload["provenance"] = provenance
            payload["source"] = "legacy_treatment"

        # Append ClinicalEvent
        event = models.ClinicalEvent(
            tenant_id=self.tenant_id,
            patient_id=treatment.patient_id,
            work_item_id=work_item.id,
            event_type="procedure_recorded",
            occurred_at=treatment.date or datetime.now(timezone.utc).replace(tzinfo=None),
            actor_user_id=treatment.doctor_id or (self.current_user.id if self.current_user else None),
            payload=payload,
            notes=treatment.notes,
        )
        self.db.add(event)
        await self.db.flush()

        for tk in tooth_keys:
            if surfaces_by_tooth is not None and tk in surfaces_by_tooth:
                tk_surfs = [s for s in (surfaces_by_tooth.get(tk) or []) if s in SURFACE_CODES]
            elif len(tooth_keys) == 1:
                tk_surfs = valid_surfs
            else:
                tk_surfs = []
            if tk_surfs:
                for s in tk_surfs:
                    self.db.add(
                        models.clinical_core.ClinicalEventTarget(
                            tenant_id=self.tenant_id,
                            event_id=event.id,
                            target_kind="surface",
                            tooth_key=tk,
                            surface_code=s,
                            target_role=roles_map.get(tk),
                        )
                    )
            else:
                self.db.add(
                    models.clinical_core.ClinicalEventTarget(
                        tenant_id=self.tenant_id,
                        event_id=event.id,
                        target_kind="tooth",
                        tooth_key=tk,
                        target_role=roles_map.get(tk),
                    )
                )

        return work_item

    async def _is_shadow_active(self) -> bool:
        if not self.tenant_id:
            return False
        from backend.services.feature_service import FeatureFlagService
        for flag_key in (
            "clinical_vnext_shadow",
            "clinical_vnext_primary",
            "clinical_vnext_native_writes",
        ):
            if await FeatureFlagService.is_feature_enabled(self.db, flag_key, self.tenant_id):
                return True
        return False

    async def _link_existing_clinical_work_item(
        self,
        treatment: models.Treatment,
        work_item_id: int,
        surfaces: Optional[List[str]] = None,
        provenance: Optional[str] = None,
    ) -> models.ClinicalWorkItem:
        """
        Link a created treatment to an existing ClinicalWorkItem (U2.1).
        Enforces tenant isolation, patient match, open status, code/target validation,
        concurrency row-locks, and duplicate-link prevention.
        """
        from sqlalchemy.orm.exc import StaleDataError
        from sqlalchemy.exc import IntegrityError

        # 1. Shadow gate must be active else 409 CLINICAL_LINK_UNAVAILABLE
        if not await self._is_shadow_active():
            raise HTTPException(status_code=409, detail="CLINICAL_LINK_UNAVAILABLE")

        # 2. Load work item tenant-scoped with row lock (with_for_update)
        stmt = (
            select(models.ClinicalWorkItem)
            .options(selectinload(models.ClinicalWorkItem.targets))
            .where(
                models.ClinicalWorkItem.id == work_item_id,
                models.ClinicalWorkItem.tenant_id == self.tenant_id,
            )
        )
        bind = self.db.get_bind()
        if bind and bind.dialect.name == "postgresql":
            stmt = stmt.with_for_update()

        result = await self.db.execute(stmt)
        work_item = result.scalars().first()

        # Not found / other tenant / other patient -> 404 (do not reveal existence across tenants)
        if not work_item or work_item.patient_id != treatment.patient_id:
            raise HTTPException(status_code=404, detail="Work item not found")

        # 3. Require kind == 'procedure' and status in ('proposed','planned','active'), else 409 CLINICAL_LINK_NOT_OPEN
        if work_item.kind != "procedure" or work_item.status not in ("proposed", "planned", "active"):
            raise HTTPException(status_code=409, detail="CLINICAL_LINK_NOT_OPEN")

        # 4. Require the treatment's mapped canonical code to equal work_item.code, else 422 CLINICAL_LINK_CODE_MISMATCH
        mapping = self._map_treatment_to_clinical(treatment, surfaces=surfaces)
        if mapping is None:
            raise HTTPException(status_code=422, detail="CLINICAL_LINK_CODE_MISMATCH")

        canonical_code, status, tooth_key, valid_surfs = mapping
        if canonical_code != work_item.code:
            raise HTTPException(status_code=422, detail="CLINICAL_LINK_CODE_MISMATCH")

        # 5. Require the same tooth_key; if the work item has surface targets, treatment valid surfaces must equal that set
        wi_teeth = {t.tooth_key for t in work_item.targets if t.tooth_key}
        if len(wi_teeth) != 1 or tooth_key not in wi_teeth:
            raise HTTPException(status_code=422, detail="CLINICAL_LINK_TARGET_MISMATCH")

        wi_surfaces = {t.surface_code for t in work_item.targets if t.target_kind == "surface" and t.surface_code}
        treatment_surfaces = set(valid_surfs)
        if wi_surfaces:
            if treatment_surfaces != wi_surfaces:
                raise HTTPException(status_code=422, detail="CLINICAL_LINK_TARGET_MISMATCH")
        else:
            if treatment_surfaces:
                raise HTTPException(status_code=422, detail="CLINICAL_LINK_TARGET_MISMATCH")

        # 6. Require that work item is not already linked to another existing treatment
        event_stmt = select(models.ClinicalEvent).where(
            models.ClinicalEvent.tenant_id == self.tenant_id,
            models.ClinicalEvent.work_item_id == work_item.id,
        )
        ev_res = await self.db.execute(event_stmt)
        events = ev_res.scalars().all()
        for ev in events:
            if isinstance(ev.payload, dict) and ev.payload.get("treatment_id") is not None:
                linked_t_id = ev.payload.get("treatment_id")
                t_stmt = select(models.Treatment).where(
                    models.Treatment.id == linked_t_id,
                    models.Treatment.tenant_id == self.tenant_id,
                )
                t_res = await self.db.execute(t_stmt)
                linked_t = t_res.scalar_one_or_none()
                if linked_t and not getattr(linked_t, "is_deleted", False):
                    raise HTTPException(status_code=409, detail="CLINICAL_LINK_ALREADY_LINKED")

        # 7. Update work_item.status from the treatment mapping with optimistic concurrency
        work_item.status = status
        treatment.work_item_id = work_item.id
        try:
            await self.db.flush()
        except (IntegrityError, StaleDataError) as exc:
            raise HTTPException(status_code=409, detail="CLINICAL_LINK_CONFLICT") from exc

        # 8. Append ClinicalEvent with linked_existing_work_item: True
        payload = {
            "kind": "procedure",
            "canonical_code": canonical_code,
            "treatment_id": treatment.id,
            "surfaces": valid_surfs,
            "status": status,
            "linked_existing_work_item": True,
        }
        if provenance:
            payload["provenance"] = provenance
            payload["source"] = "legacy_treatment"

        event = models.ClinicalEvent(
            tenant_id=self.tenant_id,
            patient_id=treatment.patient_id,
            work_item_id=work_item.id,
            event_type="procedure_recorded",
            occurred_at=treatment.date or datetime.now(timezone.utc).replace(tzinfo=None),
            actor_user_id=treatment.doctor_id or (self.current_user.id if self.current_user else None),
            payload=payload,
            notes=treatment.notes,
        )
        self.db.add(event)
        await self.db.flush()

        if valid_surfs:
            for s in valid_surfs:
                self.db.add(
                    models.clinical_core.ClinicalEventTarget(
                        tenant_id=self.tenant_id,
                        event_id=event.id,
                        target_kind="surface",
                        tooth_key=tooth_key,
                        surface_code=s,
                    )
                )
        else:
            self.db.add(
                models.clinical_core.ClinicalEventTarget(
                    tenant_id=self.tenant_id,
                    event_id=event.id,
                    target_kind="tooth",
                    tooth_key=tooth_key,
                )
            )

        return work_item

    async def _sync_clinical_work_item_update(
        self,
        treatment: models.Treatment,
        surfaces: Optional[List[str]] = None,
    ) -> Optional[models.ClinicalWorkItem]:
        """
        Synchronize updated treatment to ClinicalWorkItem and ClinicalEvent.
        Updates tooth, surfaces, procedure (canonical code), and status using the same mapping logic.
        """
        work_item = await self._find_linked_clinical_work_item(treatment.id, treatment.patient_id)
        mapping = self._map_treatment_to_clinical(treatment, surfaces=surfaces)

        if not work_item:
            if mapping is not None:
                return await self._sync_clinical_work_item(treatment, surfaces=surfaces)
            return None

        if mapping is None:
            work_item.status = "cancelled"
            # new event type introduced in this PR, free-text, used with payload.action in {"deleted","unmapped"}.
            event = models.ClinicalEvent(
                tenant_id=self.tenant_id,
                patient_id=treatment.patient_id,
                work_item_id=work_item.id,
                event_type="procedure_cancelled",
                occurred_at=treatment.date or datetime.now(timezone.utc).replace(tzinfo=None),
                actor_user_id=treatment.doctor_id or self.current_user.id,
                payload={
                    "kind": "procedure",
                    "canonical_code": work_item.code,
                    "treatment_id": treatment.id,
                    "status": "cancelled",
                    "superseded": True,
                    "action": "unmapped",
                },
                notes=treatment.notes,
            )
            self.db.add(event)
            await self.db.flush()
            return work_item

        canonical_code, status, tooth_key, valid_surfs = mapping
        if not canonical_code or not str(canonical_code).strip():
            logger.warning("Skipping clinical work item projection update: empty code for treatment %s", treatment.id)
            return None

        tooth_keys = self._extract_valid_tooth_keys(treatment) or [tooth_key]
        roles_map = {
            str(k).strip(): v
            for k, v in (getattr(treatment, "target_roles", None) or {}).items()
            if str(k).strip() in tooth_keys and v
        }

        work_item.code = canonical_code
        work_item.lab_choice = treatment.lab_choice
        work_item.status = status
        work_item.notes = treatment.notes

        # Replace targets with updated definitions (preserving all teeth for combined treatments)
        stmt_del_targets = delete(models.ClinicalWorkItemTarget).where(
            models.ClinicalWorkItemTarget.work_item_id == work_item.id,
            models.ClinicalWorkItemTarget.tenant_id == self.tenant_id,
        )
        await self.db.execute(stmt_del_targets)

        for tk in tooth_keys:
            tk_surfs = valid_surfs if len(tooth_keys) == 1 else []
            if tk_surfs:
                for s in tk_surfs:
                    self.db.add(
                        models.ClinicalWorkItemTarget(
                            tenant_id=self.tenant_id,
                            work_item_id=work_item.id,
                            target_kind="surface",
                            tooth_key=tk,
                            surface_code=s,
                            target_role=roles_map.get(tk),
                        )
                    )
            else:
                self.db.add(
                    models.ClinicalWorkItemTarget(
                        tenant_id=self.tenant_id,
                        work_item_id=work_item.id,
                        target_kind="tooth",
                        tooth_key=tk,
                        target_role=roles_map.get(tk),
                    )
                )

        # Append ClinicalEvent for the update
        event_payload = {
            "kind": "procedure",
            "canonical_code": canonical_code,
            "treatment_id": treatment.id,
            "surfaces": valid_surfs,
            "status": status,
            "action": "updated",
        }
        if len(tooth_keys) > 1:
            event_payload["tooth_keys"] = tooth_keys
        if roles_map:
            event_payload["target_roles"] = roles_map

        event = models.ClinicalEvent(
            tenant_id=self.tenant_id,
            patient_id=treatment.patient_id,
            work_item_id=work_item.id,
            event_type="procedure_recorded",
            occurred_at=treatment.date or datetime.now(timezone.utc).replace(tzinfo=None),
            actor_user_id=treatment.doctor_id or self.current_user.id,
            payload=event_payload,
            notes=treatment.notes,
        )
        self.db.add(event)
        await self.db.flush()

        for tk in tooth_keys:
            tk_surfs = valid_surfs if len(tooth_keys) == 1 else []
            if tk_surfs:
                for s in tk_surfs:
                    self.db.add(
                        models.clinical_core.ClinicalEventTarget(
                            tenant_id=self.tenant_id,
                            event_id=event.id,
                            target_kind="surface",
                            tooth_key=tk,
                            surface_code=s,
                            target_role=roles_map.get(tk),
                        )
                    )
            else:
                self.db.add(
                    models.clinical_core.ClinicalEventTarget(
                        tenant_id=self.tenant_id,
                        event_id=event.id,
                        target_kind="tooth",
                        tooth_key=tk,
                        target_role=roles_map.get(tk),
                    )
                )

        return work_item

    async def _sync_clinical_work_item_delete(
        self, treatment: models.Treatment
    ) -> Optional[models.ClinicalWorkItem]:
        """
        Void/cancel ClinicalWorkItem associated with deleted treatment.
        Appends a procedure_cancelled ClinicalEvent; preserves all historical events.
        """
        work_item = await self._find_linked_clinical_work_item(treatment.id, treatment.patient_id)
        if not work_item:
            return None

        work_item.status = "cancelled"

        # new event type introduced in this PR, free-text, used with payload.action in {"deleted","unmapped"}.
        event = models.ClinicalEvent(
            tenant_id=self.tenant_id,
            patient_id=treatment.patient_id,
            work_item_id=work_item.id,
            event_type="procedure_cancelled",
            occurred_at=datetime.now(timezone.utc).replace(tzinfo=None),
            actor_user_id=getattr(self.current_user, 'id', None),
            payload={
                "kind": "procedure",
                "canonical_code": work_item.code,
                "treatment_id": treatment.id,
                "status": "cancelled",
                "superseded": True,
                "action": "deleted",
            },
            notes=f"Treatment #{treatment.id} deleted",
        )
        self.db.add(event)
        await self.db.flush()
        return work_item

    def map_treatment_to_clinical(
        self,
        treatment: models.Treatment,
        surfaces: Optional[List[str]] = None,
    ) -> Optional[tuple[str, str, str, list[str]]]:
        """Public mapping helper returning (canonical_code, status, tooth_key, valid_surfs)."""
        return self._map_treatment_to_clinical(treatment, surfaces=surfaces)

    async def find_linked_clinical_work_item(
        self, treatment_id: int, patient_id: int
    ) -> Optional[models.ClinicalWorkItem]:
        """Public lookup for ClinicalWorkItem linked to a treatment."""
        return await self._find_linked_clinical_work_item(treatment_id, patient_id)

    async def sync_legacy_treatment(
        self,
        treatment: models.Treatment,
        surfaces: Optional[List[str]] = None,
        provenance: Optional[str] = None,
    ) -> Optional[models.ClinicalWorkItem]:
        """Public entrypoint for backfill/synchronization of a legacy treatment."""
        return await self._sync_clinical_work_item(
            treatment, surfaces=surfaces, provenance=provenance
        )

    async def _find_treatment_request(self, key: str, fingerprint: str, patient_id: int):
        existing = (await self.db.execute(select(models.Treatment).where(
            models.Treatment.tenant_id == self.tenant_id,
            models.Treatment.request_key == key,
        ).options(selectinload(models.Treatment.treatment_sessions)))).scalars().first()
        if existing and (existing.patient_id != patient_id or existing.request_fingerprint != fingerprint):
            raise HTTPException(status_code=409, detail="مفتاح الطلب مستخدم لبيانات مختلفة")
        return existing

    async def _validate_lab_selection(self, data: schemas.TreatmentCreate, *, treatment_id: int | None = None):
        """Validate the rollout-gated combined treatment/lab input."""
        from backend.clinical.lab_choice import validate_lab_choice
        from backend.clinical.lab_links import (
            lab_order_matches_tooth,
            matching_procedure,
            parse_lab_order_teeth,
        )
        from backend.clinical.catalog import CANONICAL_PROCEDURE_CODES
        from backend.core.permissions import Permission, has_permission
        from backend.services.feature_service import FeatureFlagService

        is_real_session = isinstance(self.db, AsyncSession)
        flag_fn = FeatureFlagService.is_feature_enabled
        if not is_real_session and getattr(flag_fn, "__module__", "") == "backend.services.feature_service":
            enabled = False
        else:
            enabled = await FeatureFlagService.is_feature_enabled(self.db, "clinical_vnext_native_writes", self.tenant_id)
        if not enabled:
            if data.lab_choice is not None or data.lab_order is not None:
                raise HTTPException(status_code=404, detail="ميزة اختيار المعمل غير مفعلة")
            return None
        existing = None
        if treatment_id is not None:
            existing = (await self.db.execute(select(models.LabOrder).where(
                models.LabOrder.tenant_id == self.tenant_id,
                models.LabOrder.treatment_id == treatment_id,
                or_(models.LabOrder.status.is_(None), models.LabOrder.status != "cancelled"),
            ).with_for_update())).scalars().first()
            if existing is None and data.tooth_number is not None:
                current_treatment = (await self.db.execute(select(models.Treatment).where(
                    models.Treatment.id == treatment_id,
                    models.Treatment.tenant_id == self.tenant_id,
                ))).scalars().first()
                if current_treatment and (
                    current_treatment.lab_choice == "external_lab"
                    or data.lab_choice == "external_lab"
                ):
                    target_tooth = str(data.tooth_number).strip()
                    patient_orders_stmt = select(models.LabOrder).where(
                        models.LabOrder.tenant_id == self.tenant_id,
                        models.LabOrder.patient_id == data.patient_id,
                        or_(models.LabOrder.status.is_(None), models.LabOrder.status != "cancelled"),
                    ).order_by(models.LabOrder.id.desc())
                    bind = self.db.bind or self.db.get_bind() if is_real_session else None
                    if bind and bind.dialect.name == "postgresql":
                        patient_orders_stmt = patient_orders_stmt.with_for_update()
                    candidate_orders = (await self.db.execute(patient_orders_stmt)).scalars().all()
                    for candidate in candidate_orders:
                        teeth_tokens = parse_lab_order_teeth(candidate.tooth_number)
                        if (
                            len(teeth_tokens) > 1
                            and target_tooth in teeth_tokens
                            and matching_procedure(data.procedure, candidate.work_type)
                        ):
                            existing = candidate
                            break
            if existing:
                lab_id = (await self.db.execute(select(models.Laboratory.id).where(
                    models.Laboratory.id == existing.laboratory_id,
                    models.Laboratory.tenant_id == self.tenant_id,
                ))).scalar_one_or_none()
                if lab_id is None:
                    raise HTTPException(status_code=422, detail="المعمل المرتبط بالعلاج غير صالح")
            allow_direct_bridge_tooth_edit = False
            if (
                existing
                and existing.treatment_id == treatment_id
                and "tooth_numbers" in data.model_fields_set
            ):
                proc_check = (await self.db.execute(select(models.Procedure).where(
                    models.Procedure.name == data.procedure,
                    or_(models.Procedure.tenant_id == self.tenant_id, models.Procedure.tenant_id.is_(None)),
                ).order_by(models.Procedure.tenant_id.desc().nullslast()))).scalars().first()
                canonical_code = await self._resolve_canonical_procedure_code(data.procedure, proc_check)
                if canonical_code in ("PROS_BRIDGE", "PROS_DENTURE"):
                    allow_direct_bridge_tooth_edit = True
            if existing and (
                existing.patient_id != data.patient_id
                or (
                    not allow_direct_bridge_tooth_edit
                    and not (
                        (
                            data.tooth_numbers
                            and (
                                not parse_lab_order_teeth(existing.tooth_number)
                                or parse_lab_order_teeth(existing.tooth_number).issubset(parse_lab_order_teeth(data.tooth_numbers))
                                or parse_lab_order_teeth(data.tooth_numbers).issubset(parse_lab_order_teeth(existing.tooth_number))
                            )
                        )
                        or (not data.tooth_numbers and lab_order_matches_tooth(existing.tooth_number, data.tooth_number))
                    )
                )
                or not matching_procedure(data.procedure, existing.work_type)
            ):
                raise HTTPException(status_code=422, detail="بيانات طلب المعمل المرتبط لا تطابق العلاج")
        if existing and data.lab_choice == "in_clinic":
            raise HTTPException(status_code=422, detail="يجب تسوية طلب المعمل القائم قبل تغيير الاختيار")
        if data.lab_order is not None and not has_permission(self.current_user.role, Permission.CLINICAL_WRITE):
            raise HTTPException(status_code=403, detail="لا تملك صلاحية إنشاء طلب معمل")
        procedure = (await self.db.execute(select(models.Procedure).where(
            models.Procedure.name == data.procedure,
            or_(models.Procedure.tenant_id == self.tenant_id, models.Procedure.tenant_id.is_(None)),
        ).order_by(models.Procedure.tenant_id.desc().nullslast()))).scalars().first()
        category = procedure.category if procedure is not None else None
        if category in {"معامل وتركيبات", "معامل وتركيبات خارجية"}:
            category = "prosthodontic"
        order = data.lab_order.model_dump(exclude_unset=True) if data.lab_order is not None else None
        procedure_code = procedure.code if procedure and procedure.code in CANONICAL_PROCEDURE_CODES else data.procedure
        validate_lab_choice(procedure=procedure_code, choice=data.lab_choice, lab_order=order,
                            custom_category=category, has_valid_linked_order=existing is not None)
        if data.lab_order is not None:
            if existing:
                raise HTTPException(status_code=422, detail="يوجد طلب معمل مرتبط بالفعل بهذا العلاج")
            if data.lab_order.patient_id not in (None, data.patient_id) or data.lab_order.treatment_id not in (None, treatment_id):
                raise HTTPException(status_code=422, detail="بيانات طلب المعمل لا تطابق العلاج")
            if data.lab_order.work_item_id is not None or not matching_procedure(data.procedure, data.lab_order.work_type):
                raise HTTPException(status_code=422, detail="إجراء طلب المعمل لا يطابق العلاج")
            if (
                data.tooth_numbers
                and parse_lab_order_teeth(data.lab_order.tooth_number)
                and not (
                    parse_lab_order_teeth(data.lab_order.tooth_number).issubset(parse_lab_order_teeth(data.tooth_numbers))
                    or parse_lab_order_teeth(data.tooth_numbers).issubset(parse_lab_order_teeth(data.lab_order.tooth_number))
                )
            ) or (
                not data.tooth_numbers
                and not lab_order_matches_tooth(data.lab_order.tooth_number, data.tooth_number)
            ):
                raise HTTPException(status_code=422, detail="سن طلب المعمل لا يطابق العلاج")
        return existing

    async def _create_nested_lab_order(self, data: schemas.TreatmentCreate, treatment: models.Treatment):
        if data.lab_order is None:
            return
        from backend.services.lab_service import LabService

        order_data = data.lab_order.model_copy(update={"patient_id": data.patient_id, "treatment_id": treatment.id})
        try:
            await LabService(self.db, self.tenant_id).create_lab_order(order_data, doctor_id=treatment.doctor_id, commit=False)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="تعذر حفظ طلب المعمل، تحقق من بيانات المعمل والدفعة") from exc

    async def create_treatment(
        self,
        treatment_data: schemas.TreatmentCreate,
        commit: bool = True,
    ) -> models.Treatment:
        """
        Create treatment with pricing, stock validation, and consumption.
        Supports single or multi-surface procedure targeting.
        """
        from fastapi import HTTPException
        from backend import crud

        # Surface annotation below must not mutate the caller's retry payload.
        treatment_data = treatment_data.model_copy(deep=True)
        if treatment_data.cost < 0 or treatment_data.discount < 0:
            raise HTTPException(status_code=422, detail="Treatment values cannot be negative")
        if treatment_data.discount > treatment_data.cost:
            raise HTTPException(status_code=422, detail="Discount cannot exceed treatment cost")

        if treatment_data.tooth_numbers:
            proc_for_validation = None
            if isinstance(self.db, AsyncSession):
                proc_for_validation = (await self.db.execute(select(models.Procedure).where(
                    models.Procedure.name == treatment_data.procedure,
                    or_(models.Procedure.tenant_id == self.tenant_id, models.Procedure.tenant_id.is_(None)),
                ).order_by(models.Procedure.tenant_id.desc().nullslast()))).scalars().first()
            await self._normalize_and_validate_tooth_numbers(treatment_data, proc_for_validation)

        await self._validate_lab_selection(treatment_data)

        # 1. Verify patient exists
        patient = await crud.patient.get_patient(self.db, treatment_data.patient_id, self.tenant_id)
        if not patient:
            raise HTTPException(status_code=404, detail="Patient not found")

        request_key = treatment_data.idempotency_key
        request_fingerprint = None
        if request_key:
            raw_payload = treatment_data.model_dump(mode="json", exclude={"idempotency_key"}, exclude_unset=True)
            request_fingerprint = hashlib.sha256(json.dumps(raw_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            existing_request = await self._find_treatment_request(request_key, request_fingerprint, treatment_data.patient_id)
            if existing_request is not None:
                return existing_request

        # 1.5. Embed surfaces in notes if provided
        surfaces = getattr(treatment_data, "surfaces", None)
        surface = getattr(treatment_data, "surface", None)
        if surfaces:
            surf_tag = f"[Surfaces: {', '.join(surfaces)}]"
            if not treatment_data.notes:
                treatment_data.notes = surf_tag
            elif "[Surface" not in treatment_data.notes:
                treatment_data.notes = f"{treatment_data.notes} {surf_tag}"
        elif surface:
            surf_tag = f"[Surface: {surface}]"
            if not treatment_data.notes:
                treatment_data.notes = surf_tag
            elif "[Surface" not in treatment_data.notes:
                treatment_data.notes = f"{treatment_data.notes} {surf_tag}"

        # 2. Validate stock (pre-check) — skip if requested
        skip_stock = getattr(treatment_data, 'skip_stock_check', False)
        if not skip_stock:
            await self.validate_treatment_stock(treatment_data.consumedMaterials or [])
        else:
            logger.info("[TREATMENT] Skipping stock validation (skip_stock_check=True)")

        # 3. Calculate price and snapshot
        price_list_id = getattr(treatment_data, "price_list_id", None)
        unit_price, price_snapshot = await self._calculate_price_and_snapshot(
            treatment_data, price_list_id
        )

        # 4. Auto-assign doctor if not provided
        doctor_id = treatment_data.doctor_id if treatment_data.doctor_id else self.current_user.id

        # SQLite may not start a physical transaction for earlier reads. A
        # first SAVEPOINT would then commit on release, defeating outer rollback.
        if isinstance(self.db, AsyncSession):
            connection = await self.db.connection()
            if connection.dialect.name == "sqlite":
                physical_transaction = await connection.run_sync(
                    lambda sync_connection: sync_connection.connection.driver_connection.in_transaction
                )
                if not physical_transaction:
                    await connection.exec_driver_sql("BEGIN")

        # A savepoint isolates a concurrent unique-key conflict while keeping
        # the outer treatment/order/payment transaction intact.
        try:
            async with self.db.begin_nested():
                created_treatment = await crud.billing.create_treatment(
                    db=self.db,
                    treatment=treatment_data,
                    tenant_id=self.tenant_id,
                    doctor_id=doctor_id,
                    price_list_id=price_list_id,
                    unit_price=unit_price,
                    price_snapshot=price_snapshot,
                    commit=False,
                    request_fingerprint=request_fingerprint,
                )
        except IntegrityError:
            if not request_key:
                raise
            existing_request = await self._find_treatment_request(request_key, request_fingerprint, treatment_data.patient_id)
            if existing_request is None:
                raise
            return existing_request

        await self._create_nested_lab_order(treatment_data, created_treatment)

        # 5.5. Synchronize ClinicalWorkItem / ClinicalEvent for odontogram projection
        clinical_work_item_id = getattr(treatment_data, "clinical_work_item_id", None)
        if clinical_work_item_id is not None:
            # Explicit U2 link — must NOT be swallowed; the 409 conflict is intentional.
            await self._link_existing_clinical_work_item(
                created_treatment,
                work_item_id=clinical_work_item_id,
                surfaces=surfaces,
            )
        else:
            # Shadow projection — wrapped in SAVEPOINT so a DB error (e.g.
            # CheckViolationError on empty code) rolls back only the projection.
            try:
                async with self.db.begin_nested():
                    await self._sync_clinical_work_item(created_treatment, surfaces=surfaces)
            except Exception as exc:
                logger.warning(
                    "Skipping shadow clinical work item creation for treatment %s due to error: %s",
                    created_treatment.id, exc, exc_info=True
                )

        # 6. Consume stock (post-creation) — skip if requested
        consumed_movements_map = {}
        if not skip_stock:
            consumed_movements_map = await self.consume_treatment_stock(
                created_treatment.id,
                treatment_data.consumedMaterials or [],
                patient_id=treatment_data.patient_id
            ) or {}
        else:
            logger.info("[TREATMENT] Skipping stock consumption (skip_stock_check=True)")

        # 6.5. Persist material usage records (for reports/learning)
        await self.persist_treatment_material_usages(
            created_treatment.id,
            treatment_data.consumedMaterials or [],
            doctor_id=doctor_id,
            movements_by_material=consumed_movements_map if not skip_stock else {},
        )

        # 6.55. Post completion-bound commission (models 1 & 2) atomically inside this tx.
        if (
            isinstance(self.db, AsyncSession)
            and created_treatment.doctor_id is not None
            and (created_treatment.status or "Done").strip().lower() in {"done", "completed"}
        ):
            from backend.services.commission_service import CommissionService

            completion_date = (
                created_treatment.date.date()
                if isinstance(created_treatment.date, datetime)
                else date.today()
            )
            await CommissionService(self.db, self.tenant_id).post_completion_commission(
                created_treatment.id,
                completion_date,
                commit=False,
            )

        # 6.6. Log admin action (must be before commit so AuditLog row is committed)
        log_admin_action(
            db=self.db,
            admin_user=self.current_user,
            action="create",
            entity_type="treatment",
            entity_id=created_treatment.id,
            details=f"Treatment '{treatment_data.procedure}' for patient {treatment_data.patient_id}",
        )

        # 7. Commit transaction
        if commit:
            await self.db.commit()
            await self.db.refresh(created_treatment)
            from sqlalchemy.orm import selectinload
            stmt = (
                select(models.Treatment)
                .where(models.Treatment.id == created_treatment.id)
                .options(selectinload(models.Treatment.treatment_sessions))
            )
            result = await self.db.execute(stmt)
            refreshed_treatment = result.scalars().first()
            if refreshed_treatment is not None:
                created_treatment = refreshed_treatment
        else:
            await self.db.flush()

        created_treatment.consumedMaterials = treatment_data.consumedMaterials or []
        if surface:
            created_treatment.surface = surface
        if surfaces:
            created_treatment.surfaces = surfaces

        return created_treatment

    async def _format_lab_order_response(
        self, order: models.LabOrder | None, *, patient_name: str | None = None
    ) -> Optional[schemas.LabOrder]:
        if order is None:
            return None
        from backend.clinical.lab_fsm import resolve_lab_fsm_mode
        from backend.services.lab_service import format_lab_order_dict, get_order_payment_map

        payment_map = await get_order_payment_map(self.db, self.tenant_id, [order.id])
        fsm_mode = await resolve_lab_fsm_mode(self.db, self.tenant_id)
        lab_name = (
            await self.db.execute(
                select(models.Laboratory.name).where(
                    models.Laboratory.id == order.laboratory_id,
                    models.Laboratory.tenant_id == self.tenant_id,
                )
            )
        ).scalar_one_or_none()
        order_dict = format_lab_order_dict(
            order,
            paid_amount=payment_map.get(order.id, Decimal("0.00")),
            patient_name=patient_name,
            laboratory_name=lab_name,
            fsm_mode=fsm_mode,
        )
        return schemas.LabOrder.model_validate(order_dict)

    async def create_multi_tooth_treatment(
        self,
        multi_data: schemas.MultiToothTreatmentCreate,
    ) -> schemas.MultiToothTreatmentResponse:
        """Record one procedure across multiple teeth atomically with an optional combined lab order."""
        from backend import crud
        from backend.clinical.catalog import CANONICAL_PROCEDURE_CODES
        from backend.clinical.lab_choice import validate_lab_choice
        from backend.clinical.lab_links import matching_procedure
        from backend.core.permissions import Permission, has_permission
        from backend.services.feature_service import FeatureFlagService
        from backend.services.lab_service import LabService

        multi_data = multi_data.model_copy(deep=True)
        if multi_data.cost < 0 or multi_data.discount < 0:
            raise HTTPException(status_code=422, detail="Treatment values cannot be negative")
        if multi_data.discount > multi_data.cost:
            raise HTTPException(status_code=422, detail="Discount cannot exceed treatment cost")
        tooth_numbers = [item.tooth_number for item in multi_data.teeth]
        if len(set(tooth_numbers)) != len(tooth_numbers):
            raise HTTPException(status_code=422, detail="لا يمكن تكرار نفس السن في نفس الطلب")

        patient = await crud.patient.get_patient(self.db, multi_data.patient_id, self.tenant_id)
        if not patient:
            raise HTTPException(status_code=404, detail="Patient not found")

        is_real_session = isinstance(self.db, AsyncSession)
        flag_fn = FeatureFlagService.is_feature_enabled
        if not is_real_session and getattr(flag_fn, "__module__", "") == "backend.services.feature_service":
            enabled = False
        else:
            enabled = await FeatureFlagService.is_feature_enabled(
                self.db, "clinical_vnext_native_writes", self.tenant_id
            )
        procedure = None
        if isinstance(self.db, AsyncSession) or is_real_session:
            procedure = (await self.db.execute(select(models.Procedure).where(
                models.Procedure.name == multi_data.procedure,
                or_(models.Procedure.tenant_id == self.tenant_id, models.Procedure.tenant_id.is_(None)),
            ).order_by(models.Procedure.tenant_id.desc().nullslast()))).scalars().first()

        if multi_data.combine_treatment:
            await self._ensure_multi_tooth_combine_allowed(multi_data.procedure, procedure)

        if not enabled:
            if multi_data.lab_choice is not None:
                raise HTTPException(status_code=404, detail="ميزة اختيار المعمل غير مفعلة")
        else:
            category = procedure.category if procedure is not None else None
            if category in {"معامل وتركيبات", "معامل وتركيبات خارجية"}:
                category = "prosthodontic"
            order_dump = multi_data.lab_order.model_dump(exclude_unset=True) if multi_data.lab_order is not None else None
            procedure_code = procedure.code if procedure and procedure.code in CANONICAL_PROCEDURE_CODES else multi_data.procedure
            validate_lab_choice(
                procedure=procedure_code,
                choice=multi_data.lab_choice,
                lab_order=order_dump,
                custom_category=category,
            )

        if multi_data.lab_order is not None:
            if not has_permission(self.current_user.role, Permission.CLINICAL_WRITE):
                raise HTTPException(status_code=403, detail="لا تملك صلاحية إنشاء طلب معمل")
            if (
                multi_data.lab_order.patient_id not in (None, multi_data.patient_id)
                or multi_data.lab_order.treatment_id is not None
                or multi_data.lab_order.work_item_id is not None
            ):
                raise HTTPException(status_code=422, detail="بيانات طلب المعمل لا تطابق العلاج")
            if not matching_procedure(multi_data.procedure, multi_data.lab_order.work_type):
                raise HTTPException(status_code=422, detail="إجراء طلب المعمل لا يطابق العلاج")
            paid_now_d = quantize_money(as_decimal(getattr(multi_data.lab_order, "paid_now", 0)))
            lab_cost_d = quantize_money(as_decimal(multi_data.lab_order.cost))
            if paid_now_d > lab_cost_d:
                raise HTTPException(status_code=422, detail="المبلغ المدفوع لا يمكن أن يتجاوز تكلفة الطلب")

        base_key = multi_data.idempotency_key
        request_fingerprint = None
        sorted_teeth = sorted(set(tooth_numbers))
        combined_teeth_str = ", ".join(str(tn) for tn in sorted_teeth)
        derived_keys: list[Optional[str]] = [item.idempotency_key for item in multi_data.teeth]
        if base_key:
            raw_payload = multi_data.model_dump(mode="json", exclude={"idempotency_key"}, exclude_unset=True)
            request_fingerprint = hashlib.sha256(
                json.dumps(raw_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
            ).hexdigest()
            if multi_data.combine_treatment:
                existing_first = await self._find_treatment_request(base_key, request_fingerprint, multi_data.patient_id)
                if existing_first is not None:
                    existing_order = (
                        await self.db.execute(
                            select(models.LabOrder).where(
                                models.LabOrder.tenant_id == self.tenant_id,
                                models.LabOrder.treatment_id == existing_first.id,
                                or_(models.LabOrder.status.is_(None), models.LabOrder.status != "cancelled"),
                            ).order_by(models.LabOrder.id.desc())
                        )
                    ).scalars().first()
                    existing_wi = await self._find_linked_clinical_work_item(
                        existing_first.id, multi_data.patient_id
                    )
                    if existing_wi is not None:
                        existing_first.work_item_id = existing_wi.id
                        existing_first.work_item_version_id = existing_wi.version_id
                    formatted_existing_order = await self._format_lab_order_response(
                        existing_order, patient_name=patient.name
                    )
                    return schemas.MultiToothTreatmentResponse(
                        patient_id=multi_data.patient_id,
                        teeth=sorted_teeth,
                        treatments=[schemas.Treatment.model_validate(existing_first)],
                        lab_order=formatted_existing_order,
                        message="Multi-tooth treatment recorded successfully",
                    )
            else:
                derived_keys = [
                    base_key if idx == 0 else f"{base_key[:96]}_mt_{item.tooth_number}"
                    for idx, item in enumerate(multi_data.teeth)
                ]
                existing_first = await self._find_treatment_request(base_key, request_fingerprint, multi_data.patient_id)
                if existing_first is not None:
                    existing_rows = (
                        await self.db.execute(
                            select(models.Treatment)
                            .where(
                                models.Treatment.tenant_id == self.tenant_id,
                                models.Treatment.patient_id == multi_data.patient_id,
                                models.Treatment.request_key.in_(derived_keys),
                            )
                            .options(selectinload(models.Treatment.treatment_sessions))
                            .order_by(models.Treatment.id.asc())
                        )
                    ).scalars().all()
                    existing_order = (
                        await self.db.execute(
                            select(models.LabOrder).where(
                                models.LabOrder.tenant_id == self.tenant_id,
                                models.LabOrder.treatment_id == existing_first.id,
                                or_(models.LabOrder.status.is_(None), models.LabOrder.status != "cancelled"),
                            ).order_by(models.LabOrder.id.desc())
                        )
                    ).scalars().first()
                    formatted_existing_order = await self._format_lab_order_response(
                        existing_order, patient_name=patient.name
                    )
                    return schemas.MultiToothTreatmentResponse(
                        patient_id=multi_data.patient_id,
                        teeth=sorted_teeth,
                        treatments=[schemas.Treatment.model_validate(t) for t in existing_rows],
                        lab_order=formatted_existing_order,
                        message="Multi-tooth treatments recorded successfully",
                    )

        # Up-front stock validation across selected teeth
        skip_stock = bool(multi_data.skip_stock_check)
        if not skip_stock and multi_data.consumedMaterials:
            if multi_data.combine_treatment:
                await self.validate_treatment_stock(multi_data.consumedMaterials)
            else:
                totals_by_material: dict[int, float] = {}
                tooth_count = len(multi_data.teeth)
                for mat in multi_data.consumedMaterials:
                    totals_by_material[mat.material_id] = (
                        totals_by_material.get(mat.material_id, 0.0) + (float(mat.quantity) * tooth_count)
                    )
                aggregated = [
                    schemas.clinical.ConsumedMaterialItem(material_id=mat_id, quantity=qty)
                    for mat_id, qty in totals_by_material.items()
                ]
                await self.validate_treatment_stock(aggregated)

        price_list_id = multi_data.price_list_id
        template_for_price = schemas.TreatmentCreate(
            patient_id=multi_data.patient_id,
            tooth_number=sorted_teeth[0],
            procedure=multi_data.procedure,
            cost=multi_data.cost,
            discount=multi_data.discount,
            price_list_id=price_list_id,
        )
        unit_price, price_snapshot = await self._calculate_price_and_snapshot(
            template_for_price, price_list_id
        )
        doctor_id = multi_data.doctor_id if multi_data.doctor_id else self.current_user.id

        if isinstance(self.db, AsyncSession):
            connection = await self.db.connection()
            if connection.dialect.name == "sqlite":
                physical_transaction = await connection.run_sync(
                    lambda sync_connection: sync_connection.connection.driver_connection.in_transaction
                )
                if not physical_transaction:
                    await connection.exec_driver_sql("BEGIN")

        if multi_data.combine_treatment:
            from backend.clinical.lab_links import format_bridge_prescription

            surfaces_by_tooth: dict[str, List[str]] = {
                str(item.tooth_number): item.surfaces
                for item in multi_data.teeth
                if item.surfaces
            }
            sorted_teeth_strs = [str(tk) for tk in sorted_teeth]
            roles_by_tooth: dict[str, str] = {}
            if multi_data.target_roles:
                for k, v in multi_data.target_roles.items():
                    k_str = str(k).strip()
                    if k_str in sorted_teeth_strs and v:
                        roles_by_tooth[k_str] = v
            for item in multi_data.teeth:
                if item.target_role:
                    roles_by_tooth[str(item.tooth_number)] = item.target_role

            single_combined = schemas.TreatmentCreate(
                patient_id=multi_data.patient_id,
                tooth_number=sorted_teeth[0],
                tooth_numbers=combined_teeth_str,
                target_roles=roles_by_tooth or None,
                tooth_key=str(sorted_teeth[0]),
                diagnosis=multi_data.diagnosis or "",
                procedure=multi_data.procedure,
                lab_choice=multi_data.lab_choice,
                lab_order=None,
                doctor_id=doctor_id,
                cost=multi_data.cost,
                discount=multi_data.discount,
                date=multi_data.date,
                canal_count=multi_data.canal_count,
                canal_lengths=multi_data.canal_lengths,
                sessions=multi_data.sessions,
                complications=multi_data.complications,
                notes=multi_data.notes,
                status=multi_data.status,
                target_kind="tooth",
                consumedMaterials=multi_data.consumedMaterials,
                skip_stock_check=skip_stock,
                price_list_id=price_list_id,
                idempotency_key=base_key,
            )
            async with self.db.begin_nested():
                created_t = await crud.billing.create_treatment(
                    db=self.db,
                    treatment=single_combined,
                    tenant_id=self.tenant_id,
                    doctor_id=doctor_id,
                    price_list_id=price_list_id,
                    unit_price=unit_price,
                    price_snapshot=price_snapshot,
                    commit=False,
                    request_fingerprint=request_fingerprint if base_key else None,
                )

            created_wi: Optional[models.ClinicalWorkItem] = None
            try:
                async with self.db.begin_nested():
                    created_wi = await self._sync_clinical_work_item(
                        created_t,
                        surfaces_by_tooth=surfaces_by_tooth,
                        target_roles=roles_by_tooth or None,
                    )
            except Exception as exc:
                logger.warning(
                    "Skipping shadow clinical work item creation for combined treatment %s due to error: %s",
                    created_t.id, exc, exc_info=True
                )

            mt_movements_map = {}
            if not skip_stock and multi_data.consumedMaterials:
                mt_movements_map = await self.consume_treatment_stock(
                    created_t.id,
                    multi_data.consumedMaterials,
                    patient_id=multi_data.patient_id,
                ) or {}
            await self.persist_treatment_material_usages(
                created_t.id,
                multi_data.consumedMaterials or [],
                doctor_id=doctor_id,
                movements_by_material=mt_movements_map if not skip_stock else {},
            )
            log_admin_action(
                db=self.db,
                admin_user=self.current_user,
                action="create",
                entity_type="treatment",
                entity_id=created_t.id,
                details=f"Combined treatment '{multi_data.procedure}' (teeth {combined_teeth_str}) for patient {multi_data.patient_id}",
            )

            created_lab_order: Optional[models.LabOrder] = None
            if multi_data.lab_order is not None:
                order_data = multi_data.lab_order.model_copy(
                    update={
                        "patient_id": multi_data.patient_id,
                        "treatment_id": created_t.id,
                        "work_item_id": created_wi.id if (enabled and created_wi is not None) else None,
                        "tooth_number": combined_teeth_str,
                        "tooth_prescription": format_bridge_prescription(
                            sorted_teeth_strs, roles_by_tooth
                        ),
                        "price_to_patient": Decimal("0.00"),
                    }
                )
                try:
                    created_lab_order = await LabService(self.db, self.tenant_id).create_lab_order(
                        order_data, doctor_id=doctor_id, commit=False
                    )
                except ValueError as exc:
                    raise HTTPException(
                        status_code=422, detail="تعذر حفظ طلب المعمل، تحقق من بيانات المعمل والدفعة"
                    ) from exc

            if (
                isinstance(self.db, AsyncSession)
                and created_t.doctor_id is not None
                and (created_t.status or "Done").strip().lower() in {"done", "completed"}
            ):
                from backend.services.commission_service import CommissionService

                completion_date = (
                    created_t.date.date()
                    if isinstance(created_t.date, datetime)
                    else date.today()
                )
                await CommissionService(self.db, self.tenant_id).post_completion_commission(
                    created_t.id,
                    completion_date,
                    commit=False,
                )

            await self.db.commit()
            invalidate_dashboard_cache(self.tenant_id)

            reloaded_t = (
                await self.db.execute(
                    select(models.Treatment)
                    .where(models.Treatment.id == created_t.id)
                    .options(selectinload(models.Treatment.treatment_sessions))
                )
            ).scalars().first() or created_t
            reloaded_t.consumedMaterials = multi_data.consumedMaterials or []
            if created_wi is not None:
                reloaded_t.work_item_id = created_wi.id
                reloaded_t.work_item_version_id = created_wi.version_id

            formatted_lab_order = None
            if created_lab_order is not None:
                await self.db.refresh(created_lab_order)
                formatted_lab_order = await self._format_lab_order_response(
                    created_lab_order, patient_name=patient.name
                )

            return schemas.MultiToothTreatmentResponse(
                patient_id=multi_data.patient_id,
                teeth=sorted_teeth,
                treatments=[schemas.Treatment.model_validate(reloaded_t)],
                lab_order=formatted_lab_order,
                message="Multi-tooth treatment recorded successfully",
            )

        created_treatments: List[models.Treatment] = []
        per_tooth_meta: list[tuple[Optional[str], Optional[list[str]]]] = []
        for idx, tooth_item in enumerate(multi_data.teeth):
            item_notes = multi_data.notes
            if tooth_item.surfaces:
                surf_tag = f"[Surfaces: {', '.join(tooth_item.surfaces)}]"
                if not item_notes:
                    item_notes = surf_tag
                elif "[Surface" not in item_notes:
                    item_notes = f"{item_notes} {surf_tag}"
            elif tooth_item.surface:
                surf_tag = f"[Surface: {tooth_item.surface}]"
                if not item_notes:
                    item_notes = surf_tag
                elif "[Surface" not in item_notes:
                    item_notes = f"{item_notes} {surf_tag}"

            single_data = schemas.TreatmentCreate(
                patient_id=multi_data.patient_id,
                tooth_number=tooth_item.tooth_number,
                tooth_key=str(tooth_item.tooth_number),
                diagnosis=multi_data.diagnosis or "",
                procedure=multi_data.procedure,
                lab_choice=multi_data.lab_choice,
                lab_order=None,
                doctor_id=doctor_id,
                cost=multi_data.cost,
                discount=multi_data.discount,
                date=multi_data.date,
                canal_count=multi_data.canal_count,
                canal_lengths=multi_data.canal_lengths,
                sessions=multi_data.sessions,
                complications=multi_data.complications,
                notes=item_notes,
                status=multi_data.status,
                surface=tooth_item.surface,
                surfaces=tooth_item.surfaces,
                target_kind=tooth_item.target_kind or ("surface" if tooth_item.surfaces else "tooth"),
                consumedMaterials=multi_data.consumedMaterials,
                skip_stock_check=skip_stock,
                price_list_id=price_list_id,
                idempotency_key=derived_keys[idx],
            )
            async with self.db.begin_nested():
                created_t = await crud.billing.create_treatment(
                    db=self.db,
                    treatment=single_data,
                    tenant_id=self.tenant_id,
                    doctor_id=doctor_id,
                    price_list_id=price_list_id,
                    unit_price=unit_price,
                    price_snapshot=price_snapshot,
                    commit=False,
                    request_fingerprint=request_fingerprint if base_key else None,
                )
            try:
                async with self.db.begin_nested():
                    await self._sync_clinical_work_item(created_t, surfaces=tooth_item.surfaces)
            except Exception as exc:
                logger.warning(
                    "Skipping shadow clinical work item creation for treatment %s due to error: %s",
                    created_t.id, exc, exc_info=True
                )
            mt_movements_map = {}
            if not skip_stock and multi_data.consumedMaterials:
                mt_movements_map = await self.consume_treatment_stock(
                    created_t.id,
                    multi_data.consumedMaterials,
                    patient_id=multi_data.patient_id,
                ) or {}
            await self.persist_treatment_material_usages(
                created_t.id,
                multi_data.consumedMaterials or [],
                doctor_id=doctor_id,
                movements_by_material=mt_movements_map if not skip_stock else {},
            )
            log_admin_action(
                db=self.db,
                admin_user=self.current_user,
                action="create",
                entity_type="treatment",
                entity_id=created_t.id,
                details=f"Treatment '{multi_data.procedure}' (tooth {tooth_item.tooth_number}) for patient {multi_data.patient_id}",
            )
            created_treatments.append(created_t)
            per_tooth_meta.append((tooth_item.surface, tooth_item.surfaces))

        created_lab_order = None
        if multi_data.lab_order is not None:
            order_data = multi_data.lab_order.model_copy(
                update={
                    "patient_id": multi_data.patient_id,
                    "treatment_id": created_treatments[0].id,
                    "tooth_number": combined_teeth_str,
                    "price_to_patient": Decimal("0.00"),
                }
            )
            try:
                created_lab_order = await LabService(self.db, self.tenant_id).create_lab_order(
                    order_data, doctor_id=doctor_id, commit=False
                )
            except ValueError as exc:
                raise HTTPException(
                    status_code=422, detail="تعذر حفظ طلب المعمل، تحقق من بيانات المعمل والدفعة"
                ) from exc

        if isinstance(self.db, AsyncSession):
            from backend.services.commission_service import CommissionService

            comm_svc = CommissionService(self.db, self.tenant_id)
            for created_t in created_treatments:
                if (
                    created_t.doctor_id is not None
                    and (created_t.status or "Done").strip().lower() in {"done", "completed"}
                ):
                    completion_date = (
                        created_t.date.date()
                        if isinstance(created_t.date, datetime)
                        else date.today()
                    )
                    await comm_svc.post_completion_commission(
                        created_t.id,
                        completion_date,
                        commit=False,
                    )

        await self.db.commit()
        invalidate_dashboard_cache(self.tenant_id)

        created_ids = [t.id for t in created_treatments]
        reloaded_treatments = (
            await self.db.execute(
                select(models.Treatment)
                .where(models.Treatment.id.in_(created_ids))
                .options(selectinload(models.Treatment.treatment_sessions))
                .order_by(models.Treatment.id.asc())
            )
        ).scalars().all()
        for idx, t in enumerate(reloaded_treatments):
            t.consumedMaterials = multi_data.consumedMaterials or []
            if idx < len(per_tooth_meta):
                s_str, s_list = per_tooth_meta[idx]
                if s_str:
                    t.surface = s_str
                if s_list:
                    t.surfaces = s_list

        formatted_lab_order = None
        if created_lab_order is not None:
            await self.db.refresh(created_lab_order)
            formatted_lab_order = await self._format_lab_order_response(
                created_lab_order, patient_name=patient.name
            )

        return schemas.MultiToothTreatmentResponse(
            patient_id=multi_data.patient_id,
            teeth=sorted_teeth,
            treatments=[schemas.Treatment.model_validate(t) for t in reloaded_treatments],
            lab_order=formatted_lab_order,
            message="Multi-tooth treatments recorded successfully",
        )

    async def update_treatment(
        self,
        treatment_id: int,
        treatment_data: schemas.TreatmentCreate,
    ) -> models.Treatment:
        """
        Update treatment with stock validation and consumption.
        """
        from backend import crud

        if treatment_data.cost < 0 or treatment_data.discount < 0:
            raise HTTPException(status_code=422, detail="Treatment values cannot be negative")
        if treatment_data.discount > treatment_data.cost:
            raise HTTPException(status_code=422, detail="Discount cannot exceed treatment cost")

        if "tooth_numbers" in treatment_data.model_fields_set and treatment_data.tooth_numbers:
            proc_for_validation = None
            if isinstance(self.db, AsyncSession):
                proc_for_validation = (await self.db.execute(select(models.Procedure).where(
                    models.Procedure.name == treatment_data.procedure,
                    or_(models.Procedure.tenant_id == self.tenant_id, models.Procedure.tenant_id.is_(None)),
                ).order_by(models.Procedure.tenant_id.desc().nullslast()))).scalars().first()
            await self._normalize_and_validate_tooth_numbers(treatment_data, proc_for_validation)

        existing_lab_order = await self._validate_lab_selection(treatment_data, treatment_id=treatment_id)
        prev_treatment_tooth_numbers = None
        if existing_lab_order is not None and existing_lab_order.treatment_id == treatment_id:
            prev_treatment_tooth_numbers = (
                await self.db.execute(
                    select(models.Treatment.tooth_numbers).where(
                        models.Treatment.id == treatment_id,
                        models.Treatment.tenant_id == self.tenant_id,
                    )
                )
            ).scalar_one_or_none()

        # Prune target_roles keys outside the surviving tooth set
        if "target_roles" in treatment_data.model_fields_set and treatment_data.target_roles:
            surviving_teeth: set[str] = set()
            if treatment_data.tooth_numbers:
                surviving_teeth = {
                    tok.strip()
                    for tok in str(treatment_data.tooth_numbers).split(",")
                    if tok.strip()
                }
            elif treatment_data.tooth_number is not None:
                surviving_teeth = {str(treatment_data.tooth_number)}
            pruned = {
                k: v
                for k, v in treatment_data.target_roles.items()
                if str(k).strip() in surviving_teeth and v
            }
            treatment_data.target_roles = pruned or None
        elif (
            "tooth_numbers" in treatment_data.model_fields_set
            and not treatment_data.tooth_numbers
            and "target_roles" not in treatment_data.model_fields_set
        ):
            treatment_data.target_roles = None
            treatment_data.model_fields_set.add("target_roles")

        # Embed surfaces in notes if present
        surfaces = getattr(treatment_data, "surfaces", None)
        surface = getattr(treatment_data, "surface", None)
        if surfaces:
            surf_tag = f"[Surfaces: {', '.join(surfaces)}]"
            if not treatment_data.notes:
                treatment_data.notes = surf_tag
            elif "[Surface" not in treatment_data.notes:
                treatment_data.notes = f"{treatment_data.notes} {surf_tag}"
        elif surface:
            surf_tag = f"[Surface: {surface}]"
            if not treatment_data.notes:
                treatment_data.notes = surf_tag
            elif "[Surface" not in treatment_data.notes:
                treatment_data.notes = f"{treatment_data.notes} {surf_tag}"

        # Determine whether consumedMaterials was explicitly supplied and actually changed.
        from backend.models import inventory as inv_models

        materials_provided = (
            "consumedMaterials" in treatment_data.model_fields_set
            and treatment_data.consumedMaterials is not None
        )
        materials_changed = False
        existing_usages_rows = []
        if isinstance(self.db, AsyncSession):
            existing_usages_rows = (
                await self.db.execute(
                    select(inv_models.TreatmentMaterialUsage).where(
                        inv_models.TreatmentMaterialUsage.treatment_id == treatment_id,
                        inv_models.TreatmentMaterialUsage.tenant_id == self.tenant_id,
                    )
                )
            ).scalars().all()
        if materials_provided:
            if isinstance(self.db, AsyncSession) and existing_usages_rows:
                existing_mat_ids = {u.material_id for u in existing_usages_rows}
                mat_type_rows = await self.db.execute(
                    select(inv_models.Material.id, inv_models.Material.type).where(
                        inv_models.Material.id.in_(existing_mat_ids),
                        inv_models.Material.tenant_id == self.tenant_id,
                    )
                )
                mat_type_map = {
                    mid: str(mtype or "").strip().upper()
                    for mid, mtype in mat_type_rows.all()
                }
                has_untracked_unit_row = any(
                    u.quantity_used is None
                    and mat_type_map.get(u.material_id) not in ("DIVISIBLE", "REUSABLE")
                    for u in existing_usages_rows
                )
                if has_untracked_unit_row:
                    materials_changed = True
                else:
                    existing_sig = sorted(
                        (
                            u.material_id,
                            round(
                                float(
                                    u.quantity_used
                                    if u.quantity_used is not None
                                    else (u.weight_score or 1.0)
                                ),
                                6,
                            ),
                            u.session_id,
                        )
                        for u in existing_usages_rows
                    )
                    incoming_sig = sorted(
                        (
                            m.material_id,
                            round(float(m.quantity), 6),
                            getattr(m, "session_id", None),
                        )
                        for m in treatment_data.consumedMaterials
                    )
                    materials_changed = existing_sig != incoming_sig
            elif isinstance(self.db, AsyncSession) and not existing_usages_rows:
                materials_changed = len(treatment_data.consumedMaterials) > 0
            else:
                materials_changed = True

        should_update_materials = materials_provided and materials_changed
        skip_stock = getattr(treatment_data, 'skip_stock_check', False)

        # 1. Reverse old stock movements (both legacy prefixes) ONLY when materials changed
        if should_update_materials:
            for ref in (f"TREATMENT:{treatment_id}", f"TREATMENT_MATERIALS:{treatment_id}"):
                await inventory_service.reverse_stock_by_reference(
                    reference_id=ref,
                    user_id=self.current_user.id,
                    db=self.db,
                )

            # 2. Validate new stock (pre-check) — skip if requested
            if not skip_stock:
                await self.validate_treatment_stock(treatment_data.consumedMaterials or [])
            else:
                logger.info("[TREATMENT] Skipping stock validation on update (skip_stock_check=True)")

        # 3. Lock patient first (canonical order: Patient -> Treatment -> PaymentAllocation),
        #    then update treatment (deferred commit).
        if isinstance(self.db, AsyncSession) and treatment_data.patient_id is not None:
            from backend.services.billing_service import lock_patients_in_order

            await lock_patients_in_order(
                self.db, self.tenant_id, [int(treatment_data.patient_id)]
            )

        updated_treatment = await crud.billing.update_treatment(
            self.db, treatment_id, treatment_data, self.tenant_id, commit=False
        )

        # 3.5. Keep directly linked lab order teeth and bridge prescription in sync atomically.
        # Do not clobber a shared multi-tooth order when updating a single separate sibling treatment.
        if (
            existing_lab_order is not None
            and existing_lab_order.treatment_id == treatment_id
            and (existing_lab_order.status or "").lower() != "cancelled"
            and (
                "tooth_numbers" in treatment_data.model_fields_set
                or "tooth_number" in treatment_data.model_fields_set
                or "target_roles" in treatment_data.model_fields_set
            )
        ):
            from backend.clinical.lab_links import (
                format_bridge_prescription,
                parse_lab_order_teeth,
            )

            existing_order_teeth_count = len(parse_lab_order_teeth(existing_lab_order.tooth_number))
            is_combined_or_owned = (
                bool(updated_treatment.tooth_numbers)
                or bool(prev_treatment_tooth_numbers)
                or existing_order_teeth_count <= 1
            )
            if is_combined_or_owned:
                updated_tooth_keys = list(getattr(updated_treatment, "tooth_keys", None) or [])
                new_order_teeth = (
                    updated_treatment.tooth_numbers
                    or (
                        str(updated_treatment.tooth_number)
                        if updated_treatment.tooth_number is not None
                        else None
                    )
                )
                if new_order_teeth:
                    existing_lab_order.tooth_number = new_order_teeth
                existing_lab_order.tooth_prescription = format_bridge_prescription(
                    updated_tooth_keys, getattr(updated_treatment, "target_roles", None)
                )

        await self._create_nested_lab_order(treatment_data, updated_treatment)

        # 4. Consume new stock and persist usage records ONLY when materials changed
        if should_update_materials:
            updated_movements_map = {}
            if not skip_stock:
                updated_movements_map = await self.consume_treatment_stock(
                    treatment_id,
                    treatment_data.consumedMaterials or [],
                    patient_id=treatment_data.patient_id
                ) or {}
            else:
                logger.info("[TREATMENT] Skipping stock consumption on update (skip_stock_check=True)")

            # 4.5. Persist material usage records (for reports/learning)
            await self.persist_treatment_material_usages(
                treatment_id,
                treatment_data.consumedMaterials or [],
                doctor_id=updated_treatment.doctor_id or self.current_user.id,
                movements_by_material=updated_movements_map if not skip_stock else {},
            )

        # 4.6. Synchronize updated treatment with shadow ClinicalWorkItem / ClinicalEvent
        # Wrapped in a nested transaction (SAVEPOINT) so that any DB error (e.g. CheckViolationError)
        # rolls back only the shadow projection and does not poison the outer transaction.
        try:
            async with self.db.begin_nested():
                await self._sync_clinical_work_item_update(
                    updated_treatment, surfaces=surfaces
                )
        except Exception as exc:
            logger.warning(
                "Skipping shadow clinical work item update for treatment %s due to error: %s",
                treatment_id, exc, exc_info=True
            )

        # 4.65. Reconcile payment allocations & completion postings after treatment correction.
        if isinstance(self.db, AsyncSession) and updated_treatment is not None:
            from backend.services.commission_service import CommissionService

            comm_svc = CommissionService(self.db, self.tenant_id)
            event_date = await comm_svc._clinic_today()
            await comm_svc.reconcile_treatment_correction(
                updated_treatment,
                event_date=event_date,
                commit=False,
            )
            if (
                updated_treatment.doctor_id is not None
                and (updated_treatment.status or "Done").strip().lower() in {"done", "completed"}
            ):
                completion_date = (
                    updated_treatment.date.date()
                    if isinstance(updated_treatment.date, datetime)
                    else event_date
                )
                await comm_svc.post_completion_commission(
                    updated_treatment.id,
                    completion_date,
                    commit=False,
                )

        # 5. Commit transaction
        await self.db.commit()
        await self.db.refresh(updated_treatment)
        from sqlalchemy.orm import selectinload
        stmt = (
            select(models.Treatment)
            .where(models.Treatment.id == updated_treatment.id)
            .options(selectinload(models.Treatment.treatment_sessions))
        )
        result = await self.db.execute(stmt)
        refreshed_treatment = result.scalars().first()
        if refreshed_treatment is not None:
            updated_treatment = refreshed_treatment
        if materials_provided:
            updated_treatment.consumedMaterials = treatment_data.consumedMaterials
        elif isinstance(self.db, AsyncSession):
            updated_treatment.consumedMaterials = [
                schemas.clinical.ConsumedMaterialItem(
                    material_id=u.material_id,
                    quantity=float(u.quantity_used if u.quantity_used is not None else (u.weight_score or 1.0)),
                    session_id=u.session_id,
                    weight_score=u.weight_score,
                    is_manual_override=bool(u.is_manual_override),
                )
                for u in existing_usages_rows
            ]
        if surfaces:
            updated_treatment.surfaces = surfaces
        if surface:
            updated_treatment.surface = surface

        return updated_treatment

    async def compute_treatment_contribution(self, treatment_id: int) -> dict:
        """Compute net treatment contribution: gross - discount - lab_cost - material_cost."""
        from backend.models import inventory as inv_models

        treatment = (
            await self.db.execute(
                select(models.Treatment).where(
                    models.Treatment.id == treatment_id,
                    models.Treatment.tenant_id == self.tenant_id,
                )
            )
        ).scalars().first()
        if not treatment:
            raise HTTPException(status_code=404, detail="Treatment not found")

        gross = quantize_money(as_decimal(treatment.cost))
        discount = quantize_money(as_decimal(treatment.discount))
        net = quantize_money(gross - discount)

        lab_cost = quantize_money(
            as_decimal(
                (
                    await self.db.execute(
                        select(func.coalesce(func.sum(models.LabOrder.cost), 0)).where(
                            models.LabOrder.tenant_id == self.tenant_id,
                            models.LabOrder.treatment_id == treatment_id,
                            or_(
                                models.LabOrder.status.is_(None),
                                models.LabOrder.status != "cancelled",
                            ),
                        )
                    )
                ).scalar()
                or 0
            )
        )

        mat_row = (
            await self.db.execute(
                select(
                    func.coalesce(func.sum(inv_models.TreatmentMaterialUsage.cost_calculated), 0),
                    func.count(inv_models.TreatmentMaterialUsage.id).filter(
                        inv_models.TreatmentMaterialUsage.cost_calculated.is_(None)
                    ),
                ).where(
                    inv_models.TreatmentMaterialUsage.tenant_id == self.tenant_id,
                    inv_models.TreatmentMaterialUsage.treatment_id == treatment_id,
                )
            )
        ).one()
        material_cost = quantize_money(as_decimal(mat_row[0] or 0))
        pending_material_cost_count = int(mat_row[1] or 0)

        contribution = quantize_money(net - lab_cost - material_cost)
        return {
            "treatment_id": treatment_id,
            "gross": gross,
            "discount": discount,
            "net": net,
            "lab_cost": lab_cost,
            "material_cost": material_cost,
            "pending_material_cost_count": pending_material_cost_count,
            "contribution": contribution,
        }

    async def delete_treatment(
        self,
        treatment_id: int,
        *,
        commit: bool = True,
        linked_lab_decision: Optional[str] = None,
        lab_settlement_decision: Optional[str] = None,
        supplier_credit_amount: Optional[Decimal] = None,
    ) -> dict:
        """Delete and reverse stock; require explicit decision if linked lab orders exist."""
        from backend import crud
        from backend.models import inventory as inv_models

        # 0. Find treatment for clinical work item sync BEFORE it is deleted
        stmt_t = select(models.Treatment).where(
            models.Treatment.id == treatment_id,
            models.Treatment.tenant_id == self.tenant_id,
        )
        treatment = (await self.db.execute(stmt_t)).scalars().first()

        # 0.5. PR-16 / T-051: Protect linked non-cancelled lab orders from silent orphan/cost loss.
        stmt_linked_labs = select(models.LabOrder).where(
            models.LabOrder.tenant_id == self.tenant_id,
            models.LabOrder.treatment_id == treatment_id,
            or_(
                models.LabOrder.status.is_(None),
                models.LabOrder.status != "cancelled",
            ),
        )
        linked_labs = list((await self.db.execute(stmt_linked_labs)).scalars().all())
        if linked_labs:
            decision = (linked_lab_decision or "").strip().lower() or None
            if decision not in ("unlink_lab_order", "cancel_lab_order"):
                raise LinkedLabDecisionRequiredError(
                    "Treatment has linked non-cancelled lab order(s); provide linked_lab_decision "
                    "('unlink_lab_order' or 'cancel_lab_order')."
                )
            if decision == "unlink_lab_order":
                for order in linked_labs:
                    order.treatment_id = None
                await self.db.flush()
            else:
                from backend.services.lab_service import LabService
                lab_svc = LabService(self.db, self.tenant_id)
                for order in linked_labs:
                    await lab_svc.cancel_lab_order(
                        order.id,
                        settlement_decision=lab_settlement_decision,
                        supplier_credit_amount=supplier_credit_amount,
                        reason=f"Linked treatment #{treatment_id} deleted",
                        current_user=self.current_user,
                        source="treatment_delete",
                        commit=False,
                    )

        # 0.75. Reverse active commission allocations & completion postings BEFORE deleting
        #       TreatmentMaterialUsage so cost-first models (4/5) see accurate historical costs.
        preserve_for_commission_history = False
        if isinstance(self.db, AsyncSession) and treatment is not None:
            from backend.models.commission import DoctorCommissionPosting, PaymentAllocation
            from backend.services.commission_service import CommissionService

            comm_svc = CommissionService(self.db, self.tenant_id)
            await comm_svc.reconcile_treatment_correction(
                treatment,
                event_date=await comm_svc._clinic_today(),
                force_zero=True,
                commit=False,
            )
            has_alloc = (
                await self.db.execute(
                    select(PaymentAllocation.id)
                    .where(
                        PaymentAllocation.tenant_id == self.tenant_id,
                        PaymentAllocation.treatment_id == treatment_id,
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            has_posting = (
                await self.db.execute(
                    select(DoctorCommissionPosting.id)
                    .where(
                        DoctorCommissionPosting.tenant_id == self.tenant_id,
                        DoctorCommissionPosting.treatment_id == treatment_id,
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            preserve_for_commission_history = (has_alloc is not None or has_posting is not None)

        # 1. Reverse stock movements for this treatment
        for reference in (f"TREATMENT:{treatment_id}", f"TREATMENT_MATERIALS:{treatment_id}"):
            await inventory_service.reverse_stock_by_reference(
                reference_id=reference, user_id=getattr(self.current_user, 'id', None), db=self.db,
            )

        # 1.5. Clear associated usage records
        stmt_del = delete(inv_models.TreatmentMaterialUsage).where(
            inv_models.TreatmentMaterialUsage.treatment_id == treatment_id,
            inv_models.TreatmentMaterialUsage.tenant_id == self.tenant_id,
        )
        await self.db.execute(stmt_del)

        # 1.6. Void/cancel shadowed ClinicalWorkItem and record ClinicalEvent
        if treatment:
            await self._sync_clinical_work_item_delete(treatment)

        # 2. Log the action
        log_admin_action(
            db=self.db,
            admin_user=self.current_user,
            action="delete",
            entity_type="treatment",
            entity_id=treatment_id,
            details=f"Deleted treatment #{treatment_id} (stock reversed)",
            tenant_id=self.tenant_id,
        )

        # 3. Delete treatment — preserve historical commission/allocation rows via soft-delete.
        if preserve_for_commission_history and treatment is not None:
            from backend.utils.tenant_time import utc_now_naive

            treatment.is_deleted = True
            treatment.deleted_at = utc_now_naive()
            if commit:
                await self.db.commit()
                invalidate_dashboard_cache(self.tenant_id)
                reloaded_tx = (
                    await self.db.execute(
                        select(models.Treatment)
                        .where(
                            models.Treatment.id == treatment.id,
                            models.Treatment.tenant_id == self.tenant_id,
                        )
                        .options(selectinload(models.Treatment.treatment_sessions))
                    )
                ).scalars().first()
                if reloaded_tx is not None:
                    treatment = reloaded_tx
            else:
                await self.db.flush()
                await self.db.refresh(treatment, attribute_names=["treatment_sessions"])
            return treatment

        if not commit:
            if treatment:
                await self.db.delete(treatment)
                await self.db.flush()
            return treatment
        return await crud.billing.delete_treatment(self.db, treatment_id, self.tenant_id)

    async def persist_treatment_material_usages(
        self,
        treatment_id: int,
        consumed_materials: List[schemas.clinical.ConsumedMaterialItem],
        doctor_id: Optional[int] = None,
        movements_by_material: Optional[dict[int, list]] = None,
    ) -> None:
        """
        Create and persist TreatmentMaterialUsage records for a treatment.
        Uses freshly created movements (when supplied) and never falls back to
        ``Material.standard_price`` when batch cost is missing or <= 0.
        """
        from backend.models import inventory as inv_models

        # Clear existing usage records for this treatment
        stmt_del = delete(inv_models.TreatmentMaterialUsage).where(
            inv_models.TreatmentMaterialUsage.treatment_id == treatment_id,
            inv_models.TreatmentMaterialUsage.tenant_id == self.tenant_id,
        )
        await self.db.execute(stmt_del)

        if not consumed_materials:
            return

        # Fetch materials to determine type (DIVISIBLE / NON_DIVISIBLE)
        material_ids = [m.material_id for m in consumed_materials]
        stmt_mat = select(inv_models.Material).where(
            inv_models.Material.id.in_(material_ids),
            inv_models.Material.tenant_id == self.tenant_id,
            inv_models.Material.is_deleted == False,  # noqa: E712
        )
        materials = (await self.db.execute(stmt_mat)).scalars().all()
        material_map = {m.id: m for m in materials}

        for item in consumed_materials:
            mat = material_map.get(item.material_id)
            if not mat:
                continue

            mat_type = str(getattr(item, 'material_type', None) or mat.type or "").strip().upper()
            is_session_tracked = mat_type in ("DIVISIBLE", "REUSABLE")
            session_id = getattr(item, 'session_id', None)

            # Auto-resolve session_id for divisible/reusable materials if not provided
            if is_session_tracked and not session_id:
                # Look for active session in the database
                active_session_query = (
                    select(inv_models.MaterialSession)
                    .join(inv_models.StockItem)
                    .join(inv_models.Batch)
                    .where(
                        inv_models.MaterialSession.status == "ACTIVE",
                        inv_models.StockItem.tenant_id == self.tenant_id,
                        inv_models.Batch.material_id == item.material_id,
                    )
                )
                if doctor_id:
                    # Try to match the doctor first
                    doc_session = (await self.db.execute(
                        active_session_query.where(
                            inv_models.MaterialSession.doctor_id == doctor_id
                        )
                    )).scalars().first()

                    if doc_session:
                        session_id = doc_session.id
                    else:
                        fallback_sess = (await self.db.execute(active_session_query)).scalars().first()
                        session_id = fallback_sess.id if fallback_sess else None
                else:
                    fallback_sess = (await self.db.execute(active_session_query)).scalars().first()
                    session_id = fallback_sess.id if fallback_sess else None

            # Calculate quantities and costs
            quantity_used = None
            cost_calculated = None

            if not is_session_tracked:
                # For non-divisible / indivisible unit-tracked materials, quantity is used immediately
                quantity_used = item.quantity

                if movements_by_material is not None:
                    movements = movements_by_material.get(item.material_id, [])
                else:
                    stmt_moves = (
                        select(inv_models.StockMovement)
                        .join(inv_models.StockItem)
                        .join(inv_models.Batch)
                        .options(
                            joinedload(inv_models.StockMovement.stock_item)
                            .joinedload(inv_models.StockItem.batch)
                        )
                        .where(
                            inv_models.StockMovement.reference_id == f"TREATMENT:{treatment_id}",
                            inv_models.StockMovement.tenant_id == self.tenant_id,
                            inv_models.Batch.material_id == item.material_id,
                        )
                    )
                    movements = (await self.db.execute(stmt_moves)).scalars().all()

                if movements:
                    use_loaded_rel = movements_by_material is None
                    unit_cost_map = {}
                    if not use_loaded_rel:
                        si_ids = {m.stock_item_id for m in movements}
                        cost_rows = await self.db.execute(
                            select(inv_models.StockItem.id, inv_models.Batch.cost_per_unit)
                            .join(inv_models.Batch, inv_models.Batch.id == inv_models.StockItem.batch_id)
                            .where(
                                inv_models.StockItem.id.in_(si_ids),
                                inv_models.StockItem.tenant_id == self.tenant_id,
                                inv_models.Batch.tenant_id == self.tenant_id,
                            )
                        )
                        unit_cost_map = {sid: cost for sid, cost in cost_rows.all()}

                    total_cost = Decimal("0")
                    all_costs_known = True
                    for move in movements:
                        if use_loaded_rel:
                            raw_cost = move.stock_item.batch.cost_per_unit
                        else:
                            raw_cost = unit_cost_map.get(move.stock_item_id)
                        if raw_cost is None or as_decimal(raw_cost) <= 0:
                            all_costs_known = False
                            break
                        total_cost += as_decimal(abs(move.change_amount)) * as_decimal(raw_cost)
                    cost_calculated = quantize_money(total_cost) if all_costs_known else None
                else:
                    # Unknown cost when no movements exist (never fall back to standard_price)
                    cost_calculated = None
            else:
                # For divisible/reusable, quantity_used & cost_calculated will be set upon session close
                quantity_used = None
                cost_calculated = None

            usage = inv_models.TreatmentMaterialUsage(
                treatment_id=treatment_id,
                material_id=item.material_id,
                session_id=session_id,
                weight_score=getattr(item, 'weight_score', None) or 1.0,
                quantity_used=quantity_used,
                cost_calculated=cost_calculated,
                is_manual_override=getattr(item, 'is_manual_override', None) or False,
                tenant_id=self.tenant_id,
            )
            self.db.add(usage)


# Factory function
def get_treatment_service(db: AsyncSession, tenant_id: int, current_user: models.User) -> TreatmentService:
    """Factory function for treatment service."""
    return TreatmentService(db, tenant_id, current_user)
