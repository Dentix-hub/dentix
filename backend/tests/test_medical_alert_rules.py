"""Tests for Phase 1B Medical Alerts rules, API, confirmation audit, and PG RLS."""

from __future__ import annotations

import uuid
from pathlib import Path

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend import models
from backend.clinical.catalog import (
    ProcedureCode,
    is_radiograph_attachment_purpose,
    is_radiograph_procedure,
    is_surgical_procedure,
)
from backend.clinical.medical_alert_rules import (
    ANESTHETIC_KEYWORDS,
    DISCLAIMER_KEY,
    PREGNANCY_RESTRICTED_DRUG_PATTERNS,
    RADIOGRAPH_KEYWORDS,
    SURGICAL_KEYWORDS,
    evaluate_medical_alert_rules,
    sanitize_procedure_ref,
)
from backend.schemas.medical_alerts import MedicalAlertConfirmRequest
from backend.scripts import preflight_migrations as preflight
from backend.services.medical_alert_flags import (
    FEATURE_FLAG_MEDICAL_ALERT_CONFIRM,
)


def test_catalog_surgical_and_radiograph_helpers():
    assert is_surgical_procedure(ProcedureCode.SURG_EXTRACTION.value) is True
    assert is_surgical_procedure(ProcedureCode.IMPLANT_FIXTURE.value) is True
    assert is_surgical_procedure(ProcedureCode.REST_COMPOSITE.value) is False
    assert is_surgical_procedure(None) is False
    assert is_radiograph_procedure(ProcedureCode.REST_COMPOSITE.value) is False
    assert is_radiograph_attachment_purpose("PRE_OP_XRAY") is True
    assert is_radiograph_attachment_purpose("POST_OP_XRAY") is True
    assert is_radiograph_attachment_purpose("WORKING_LENGTH_XRAY") is True
    assert is_radiograph_attachment_purpose("INTRAORAL_PHOTO") is False
    assert is_radiograph_attachment_purpose(None) is False
    assert "tetracyclines" in PREGNANCY_RESTRICTED_DRUG_PATTERNS
    assert "nsaids" in PREGNANCY_RESTRICTED_DRUG_PATTERNS
    assert "fluoroquinolones" in PREGNANCY_RESTRICTED_DRUG_PATTERNS
    assert "metronidazole" in PREGNANCY_RESTRICTED_DRUG_PATTERNS
    assert SURGICAL_KEYWORDS and RADIOGRAPH_KEYWORDS and ANESTHETIC_KEYWORDS


def test_rule1_blood_thinners_surgical_confirm():
    alerts = evaluate_medical_alert_rules(
        medical_history="Blood thinners",
        context="procedure",
        procedure_code=ProcedureCode.SURG_EXTRACTION.value,
    )
    assert len(alerts) == 1
    assert alerts[0].alert_key == "blood_thinners_surgical"
    assert alerts[0].severity == "CONFIRM"
    assert alerts[0].procedure_ref == "code:SURG_EXTRACTION"

    # Arabic custom procedure name without canonical code
    ar_alerts = evaluate_medical_alert_rules(
        medical_history="سيولة الدم",
        context="procedure",
        procedure_id=42,
        procedure_name="خلع جراحي لضرس العقل",
    )
    assert len(ar_alerts) == 1
    assert ar_alerts[0].alert_key == "blood_thinners_surgical"
    assert ar_alerts[0].procedure_ref == "proc:42"

    # Non-surgical procedure should not trigger
    clean = evaluate_medical_alert_rules(
        medical_history="blood thinners",
        context="procedure",
        procedure_code=ProcedureCode.REST_COMPOSITE.value,
        procedure_name="Composite filling",
    )
    assert clean == []


def test_rule2_pregnancy_radiograph_and_drug_classes():
    rad_alerts = evaluate_medical_alert_rules(
        medical_history="حمل",
        context="radiograph",
        attachment_purpose="PRE_OP_XRAY",
    )
    assert len(rad_alerts) == 1
    assert rad_alerts[0].alert_key == "pregnancy_radiograph"
    assert rad_alerts[0].severity == "CONFIRM"
    assert rad_alerts[0].procedure_ref == "purpose:PRE_OP_XRAY"

    proc_rad = evaluate_medical_alert_rules(
        medical_history="Pregnancy",
        context="procedure",
        procedure_name="أشعة بانوراما",
    )
    assert any(a.alert_key == "pregnancy_radiograph" and a.severity == "CONFIRM" for a in proc_rad)

    rx_restricted = evaluate_medical_alert_rules(
        medical_history="Pregnancy/Lactation",
        context="prescription",
        drug_names=["Brufen 400mg", "Flagyl 500mg", "Paracetamol 500mg"],
    )
    assert len(rx_restricted) == 1
    assert rx_restricted[0].alert_key == "pregnancy_restricted_drug"
    assert rx_restricted[0].severity == "CONFIRM"
    assert set(rx_restricted[0].matched_drug_classes) == {"metronidazole", "nsaids"}
    assert rx_restricted[0].procedure_ref == "rx:metronidazole,nsaids"

    # Safe drugs yield screening BANNER only (no CONFIRM block)
    rx_safe = evaluate_medical_alert_rules(
        medical_history="pregnancy",
        context="prescription",
        drug_names=["Paracetamol 500mg", "Amoxicillin 500mg"],
    )
    assert len(rx_safe) == 1
    assert rx_safe[0].alert_key == "pregnancy_restricted_drug"
    assert rx_safe[0].severity == "BANNER"
    assert rx_safe[0].procedure_ref == "rx:pregnancy_screen"


def test_rule3_drug_allergy_banner_only():
    rx_alerts = evaluate_medical_alert_rules(
        medical_history="Allergy",
        context="prescription",
        drug_names=["Amoxicillin"],
    )
    assert len(rx_alerts) == 1
    assert rx_alerts[0].alert_key == "drug_allergy"
    assert rx_alerts[0].severity == "BANNER"

    anest_alerts = evaluate_medical_alert_rules(
        medical_history="حساسية",
        context="procedure",
        procedure_name="تخدير ليدوكايين",
    )
    assert len(anest_alerts) == 1
    assert anest_alerts[0].alert_key == "drug_allergy"
    assert anest_alerts[0].severity == "BANNER"
    assert anest_alerts[0].procedure_ref == "proc:anesthetic"


def test_e3_a1_surgical_keywords_and_cracked_tooth_negative():
    for proc_name in (
        "Abscess drainage",
        "تفريغ خراج",
        "Crown lengthening",
        "إطالة التاج",
        "SRP",
        "Scaling and root planing",
        "تنظيف عميق تحت اللثة",
    ):
        alerts = evaluate_medical_alert_rules(
            medical_history="Blood thinners",
            context="procedure",
            procedure_name=proc_name,
        )
        assert any(a.alert_key == "blood_thinners_surgical" and a.severity == "CONFIRM" for a in alerts), (
            f"Expected CONFIRM for {proc_name}"
        )

    # Replacing bare "شق" with "شق جراحي"/"شق لثوي" avoids false positives on cracked tooth.
    cracked = evaluate_medical_alert_rules(
        medical_history="Blood thinners",
        context="procedure",
        procedure_name="تشقق السن",
    )
    assert cracked == []


def test_e3_a2_egyptian_brands_in_four_pregnancy_drug_classes():
    brand_cases = [
        ("Catafast 50mg", "nsaids"),
        ("Ketofan 50mg", "nsaids"),
        ("Bi-Alcofan", "nsaids"),
        ("Declophen", "nsaids"),
        ("Rivo 75mg", "nsaids"),
        ("Doxymycin 100mg", "tetracyclines"),
        ("Ciprofar 500mg", "fluoroquinolones"),
        ("Levanic 500mg", "fluoroquinolones"),
        ("Dumozole 500mg", "metronidazole"),
        ("Fladazole 500mg", "metronidazole"),
        ("كاتافاست", "nsaids"),
        ("كيتوفان", "nsaids"),
        ("دوكسيميسين", "tetracyclines"),
        ("سيبروفار", "fluoroquinolones"),
        ("دوموزول", "metronidazole"),
    ]
    for drug_name, expected_class in brand_cases:
        alerts = evaluate_medical_alert_rules(
            medical_history="Pregnancy",
            context="prescription",
            drug_names=[drug_name],
        )
        assert len(alerts) == 1, f"Expected 1 alert for {drug_name}"
        assert alerts[0].alert_key == "pregnancy_restricted_drug"
        assert alerts[0].severity == "CONFIRM", f"Expected CONFIRM for {drug_name}"
        assert expected_class in alerts[0].matched_drug_classes, (
            f"Expected class {expected_class} for {drug_name}, got {alerts[0].matched_drug_classes}"
        )

    # Other drug classes remain screening BANNER only per E3 decision A2.
    for banner_drug in ("Clarithromycin 500mg", "Dexamethasone 4mg"):
        alerts = evaluate_medical_alert_rules(
            medical_history="Pregnancy",
            context="prescription",
            drug_names=[banner_drug],
        )
        assert len(alerts) == 1
        assert alerts[0].severity == "BANNER"
        assert alerts[0].procedure_ref == "rx:pregnancy_screen"


def test_e3_a5_free_text_detection_and_negation_guards():
    for history in (
        "بياخد ماريفان 5مجم",
        "Takes Plavix daily",
        "Eliquis 5mg",
        "Xarelto",
        "Aspocid 75",
        "Clexane",
    ):
        alerts = evaluate_medical_alert_rules(
            medical_history=history,
            context="procedure",
            procedure_code=ProcedureCode.SURG_EXTRACTION.value,
        )
        assert any(a.alert_key == "blood_thinners_surgical" and a.severity == "CONFIRM" for a in alerts), (
            f"Expected blood_thinners CONFIRM for '{history}'"
        )

    for history in (
        "حامل في الشهر السادس",
        "حامل بدون مضاعفات",
        "pregnant without complications",
    ):
        alerts = evaluate_medical_alert_rules(
            medical_history=history,
            context="radiograph",
            attachment_purpose="PRE_OP_XRAY",
        )
        assert any(a.alert_key == "pregnancy_radiograph" and a.severity == "CONFIRM" for a in alerts), (
            f"Expected pregnancy CONFIRM for '{history}'"
        )

    allergy_alerts = evaluate_medical_alert_rules(
        medical_history="مريض يعاني من حساسية البنسلين",
        context="prescription",
        drug_names=["Amoxicillin 500mg"],
    )
    assert any(a.alert_key == "drug_allergy" and a.severity == "BANNER" for a in allergy_alerts)

    negated_cases = (
        ("لا يوجد حساسية", "prescription", {"drug_names": ["Amoxicillin"]}),
        ("بدون سيولة", "procedure", {"procedure_code": ProcedureCode.SURG_EXTRACTION.value}),
        ("غير حامل", "radiograph", {"attachment_purpose": "PRE_OP_XRAY"}),
        ("not pregnant", "radiograph", {"attachment_purpose": "PRE_OP_XRAY"}),
        ("no blood thinners", "procedure", {"procedure_code": ProcedureCode.SURG_EXTRACTION.value}),
        ("NKDA", "prescription", {"drug_names": ["Amoxicillin"]}),
        ("لا يأخذ ماريفان", "procedure", {"procedure_code": ProcedureCode.SURG_EXTRACTION.value}),
    )
    for history, ctx, kwargs in negated_cases:
        assert evaluate_medical_alert_rules(medical_history=history, context=ctx, **kwargs) == [], (
            f"Expected no alert for negated history '{history}'"
        )

    mixed = evaluate_medical_alert_rules(
        medical_history="حامل ولا تتناول ماريفان",
        context="procedure",
        procedure_name="خلع وأشعة بانوراما",
    )
    alert_keys = {a.alert_key for a in mixed}
    assert "pregnancy_radiograph" in alert_keys
    assert "blood_thinners_surgical" not in alert_keys


def test_procedure_ref_rejects_free_text():
    assert sanitize_procedure_ref("code:SURG_EXTRACTION") == "code:SURG_EXTRACTION"
    assert sanitize_procedure_ref("rx:metronidazole,nsaids") == "rx:metronidazole,nsaids"
    with pytest.raises(ValueError):
        sanitize_procedure_ref("patient has severe allergy to penicillin!")
    with pytest.raises(Exception):
        MedicalAlertConfirmRequest(
            patient_id=1,
            alert_key="blood_thinners_surgical",
            procedure_ref="free text note with spaces",
        )


def test_api_flag_off_noop_and_confirm_audit_lifecycle(
    client,
    db_session,
    test_tenant,
    admin_headers,
):
    other_tenant = models.Tenant(name="Alert Clinic B", subscription_status="active", plan="professional", is_active=True)
    db_session.add(other_tenant)
    db_session.flush()

    patient_a = models.Patient(
        tenant_id=test_tenant.id,
        name="Patient A",
        phone="01011112222",
        medical_history="Blood thinners, Allergy",
    )
    patient_b = models.Patient(
        tenant_id=other_tenant.id,
        name="Patient B",
        phone="01033334444",
        medical_history="Blood thinners",
    )
    db_session.add_all([patient_a, patient_b])
    db_session.commit()

    # Flag OFF: evaluate returns disabled noop, confirm returns 404.
    r_off = client.post(
        "/api/v1/medical-alerts/evaluate",
        json={"patient_id": patient_a.id, "context": "procedure", "procedure_code": "SURG_EXTRACTION"},
        headers=admin_headers,
    )
    assert r_off.status_code == 200
    assert r_off.json()["data"] == {
        "enabled": False,
        "alerts": [],
        "requires_confirmation": False,
        "disclaimer_key": DISCLAIMER_KEY,
    }

    r_confirm_off = client.post(
        "/api/v1/medical-alerts/confirm",
        json={
            "patient_id": patient_a.id,
            "alert_key": "blood_thinners_surgical",
            "procedure_ref": "code:SURG_EXTRACTION",
        },
        headers=admin_headers,
    )
    assert r_confirm_off.status_code == 404

    # Ensure flag row exists globally (default off) and enable for test_tenant only.
    if not db_session.query(models.FeatureFlag).filter_by(key=FEATURE_FLAG_MEDICAL_ALERT_CONFIRM).first():
        db_session.add(
            models.FeatureFlag(
                key=FEATURE_FLAG_MEDICAL_ALERT_CONFIRM,
                description="test flag",
                is_global_enabled=False,
                rollout_percentage=0,
            )
        )
    db_session.add(
        models.TenantFeature(
            tenant_id=test_tenant.id,
            feature_key=FEATURE_FLAG_MEDICAL_ALERT_CONFIRM,
            is_enabled=True,
        )
    )
    db_session.commit()

    r_on = client.post(
        "/api/v1/medical-alerts/evaluate",
        json={"patient_id": patient_a.id, "context": "procedure", "procedure_code": "SURG_EXTRACTION"},
        headers=admin_headers,
    )
    assert r_on.status_code == 200
    data = r_on.json()["data"]
    assert data["enabled"] is True
    assert data["requires_confirmation"] is True
    assert {a["alert_key"] for a in data["alerts"]} == {"blood_thinners_surgical", "drug_allergy"}

    # Confirm records structured audit row.
    r_conf = client.post(
        "/api/v1/medical-alerts/confirm",
        json={
            "patient_id": patient_a.id,
            "alert_key": "blood_thinners_surgical",
            "procedure_ref": "code:SURG_EXTRACTION",
        },
        headers=admin_headers,
    )
    assert r_conf.status_code == 200
    conf_data = r_conf.json()["data"]
    assert conf_data["patient_id"] == patient_a.id
    assert conf_data["alert_key"] == "blood_thinners_surgical"
    assert conf_data["procedure_ref"] == "code:SURG_EXTRACTION"

    r_list = client.get(
        f"/api/v1/medical-alerts/patients/{patient_a.id}/confirmations",
        headers=admin_headers,
    )
    assert r_list.status_code == 200
    assert len(r_list.json()["data"]) == 1

    # Cross-tenant isolation: tenant A cannot evaluate tenant B's patient.
    r_cross = client.post(
        "/api/v1/medical-alerts/evaluate",
        json={"patient_id": patient_b.id, "context": "procedure", "procedure_code": "SURG_EXTRACTION"},
        headers=admin_headers,
    )
    assert r_cross.status_code == 404


def test_postgres_medical_alert_confirmations_rls_append_only(monkeypatch):
    import os

    admin_url = os.getenv("TEST_DATABASE_URL")
    if not admin_url or not admin_url.startswith("postgresql"):
        pytest.skip("TEST_DATABASE_URL PostgreSQL not configured")

    suffix = uuid.uuid4().hex[:8]
    db_name = f"dentix_mac_{suffix}"
    app_role = f"mac_app_{suffix}"
    base_url, _ = admin_url.rsplit("/", 1)
    target_url = f"{base_url}/{db_name}"

    root_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with root_engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        conn.execute(text(f'CREATE ROLE "{app_role}" LOGIN PASSWORD \'testpass\' NOSUPERUSER NOBYPASSRLS NOINHERIT'))

    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", target_url)

    monkeypatch.setenv("DATABASE_URL", target_url)
    try:
        assert preflight.run_alembic_upgrade() is True
        assert preflight.run_migration_health_check() is True

        command.downgrade(cfg, "d5e6f7a8b9c0")
        command.upgrade(cfg, "f8a9b0c1d2e3")
        assert preflight.run_migration_health_check() is True

        su_engine = create_engine(target_url, isolation_level="AUTOCOMMIT")
        with su_engine.connect() as conn:
            rls_row = conn.execute(
                text(
                    "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                    "WHERE relname = 'medical_alert_confirmations'"
                )
            ).one()
            assert rls_row == (True, True)

            cmds = conn.execute(
                text(
                    "SELECT cmd FROM pg_policies "
                    "WHERE schemaname = current_schema() AND tablename = 'medical_alert_confirmations' "
                    "ORDER BY cmd"
                )
            ).scalars().all()
            assert cmds == ["INSERT", "SELECT"]

            flag_row = conn.execute(
                text(
                    "SELECT is_global_enabled, rollout_percentage "
                    "FROM feature_flags WHERE key = 'medical_alert_confirm'"
                )
            ).one()
            assert flag_row == (False, 0)

            conn.execute(
                text(
                    "INSERT INTO tenants (id, name, subscription_status, payment_failed_count, plan, is_active, created_at, total_revenue, backup_frequency, is_deleted) "
                    "VALUES (1, 'Clinic A', 'active', 0, 'professional', true, NOW(), 0.00, 'off', false), "
                    "       (2, 'Clinic B', 'active', 0, 'professional', true, NOW(), 0.00, 'off', false)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO patients (id, name, phone, tenant_id, created_at, is_deleted) "
                    "VALUES (1, 'P1', '01000000001', 1, NOW(), false), "
                    "       (2, 'P2', '01000000002', 2, NOW(), false)"
                )
            )
            conn.execute(text(f'GRANT SELECT, INSERT, UPDATE, DELETE ON medical_alert_confirmations TO "{app_role}"'))
            conn.execute(text(f'GRANT USAGE, SELECT ON SEQUENCE medical_alert_confirmations_id_seq TO "{app_role}"'))
        su_engine.dispose()

        app_url = make_url(target_url).set(username=app_role, password="testpass").render_as_string(hide_password=False)
        app_engine = create_engine(app_url)
        with app_engine.begin() as conn:
            assert conn.execute(text("SELECT current_user")).scalar_one() == app_role
            conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
            conn.execute(
                text(
                    "INSERT INTO medical_alert_confirmations (tenant_id, patient_id, alert_key, procedure_ref) "
                    "VALUES (1, 1, 'blood_thinners_surgical', 'code:SURG_EXTRACTION')"
                )
            )
            # Append-only: UPDATE and DELETE affect 0 rows under SELECT+INSERT-only policies.
            upd = conn.execute(
                text("UPDATE medical_alert_confirmations SET procedure_ref = 'code:OTHER' WHERE tenant_id = 1")
            )
            assert upd.rowcount == 0
            dele = conn.execute(
                text("DELETE FROM medical_alert_confirmations WHERE tenant_id = 1")
            )
            assert dele.rowcount == 0

        # Cross-tenant insert blocked by WITH CHECK.
        with pytest.raises(Exception):
            with app_engine.begin() as conn:
                conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
                conn.execute(
                    text(
                        "INSERT INTO medical_alert_confirmations (tenant_id, patient_id, alert_key, procedure_ref) "
                        "VALUES (2, 2, 'blood_thinners_surgical', 'code:SURG_EXTRACTION')"
                    )
                )

        # Tenant 2 sees 0 rows.
        with app_engine.begin() as conn:
            conn.execute(text("SELECT set_config('rls.tenant_id', '2', true)"))
            assert conn.execute(text("SELECT count(*) FROM medical_alert_confirmations")).scalar_one() == 0
        app_engine.dispose()
    finally:
        with root_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    f"WHERE datname = '{db_name}' AND pid <> pg_backend_pid()"
                )
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
            conn.execute(text(f'DROP ROLE IF EXISTS "{app_role}"'))
        root_engine.dispose()


def test_egyptian_dental_golden_dataset_50_cases():
    cases = [
        ("BT1: Marevan AR + extraction", "بياخد ماريفان يومياً", "procedure", {"procedure_name": "خلع عادي"}, {"blood_thinners_surgical"}, set()),
        ("BT2: Warfarin EN + implant", "On warfarin 5mg", "procedure", {"procedure_name": "Dental Implant"}, {"blood_thinners_surgical"}, set()),
        ("BT3: Plavix AR + wisdom surgical", "مريض قلب وماشي على بلافيكس", "procedure", {"procedure_name": "خلع جراحي لضرس العقل"}, {"blood_thinners_surgical"}, set()),
        ("BT4: Aspocid AR + root extraction", "بياخد أسبوسيد 75 للوقاية", "procedure", {"procedure_name": "خلع جدر متبقي"}, {"blood_thinners_surgical"}, set()),
        ("BT5: Rivo AR + surgical", "باخد ريفو كل يوم", "procedure", {"procedure_name": "Surgical Extraction"}, {"blood_thinners_surgical"}, set()),
        ("BT6: Eliquis + apicoectomy", "takes eliquis 5mg bid", "procedure", {"procedure_name": "Apicoectomy"}, {"blood_thinners_surgical"}, set()),
        ("BT7: Clexane injection + extraction", "بتاخد حقن كلكسان يوميا", "procedure", {"procedure_name": "Extraction"}, {"blood_thinners_surgical"}, set()),
        ("BT8: Colloquial Egyptian 'برشام سيولة'", "بياخد برشام سيولة بعد دعامة", "procedure", {"procedure_name": "خلع ضرس"}, {"blood_thinners_surgical"}, set()),
        ("BT9: 'كونكور وماريفان' + simple extraction", "ضغط وبياخد كونكور وماريفان", "procedure", {"procedure_name": "خلع بسيط"}, {"blood_thinners_surgical"}, set()),
        ("BT10: Common Egyptian spelling 'بلافكس' (no ي)", "ماشي على بلافكس 75", "procedure", {"procedure_name": "خلع عادي"}, {"blood_thinners_surgical"}, set()),
        ("BT11: 'جوسبرين' + 'إزالة جذر'", "بياخد جوسبرين 81", "procedure", {"procedure_name": "إزالة جذر متبقي"}, {"blood_thinners_surgical"}, set()),
        ("BT12: 'ريفو' + 'تطعيم عظمي' (bone graft)", "بياخد ريفو", "procedure", {"procedure_name": "تطعيم عظمي"}, {"blood_thinners_surgical"}, set()),
        ("BT13: 'اسبرين اطفال' + 'قطع لثة' (gingivectomy)", "بتاخد اسبرين اطفال", "procedure", {"procedure_name": "قطع لثة"}, {"blood_thinners_surgical"}, set()),
        ("BT14: 'مسيلات دم' plural + extraction", "يتناول مسيلات دم", "procedure", {"procedure_name": "خلع"}, {"blood_thinners_surgical"}, set()),
        ("BT15: 'عنده سيولة في الدم' + extraction", "عنده سيولة في الدم", "procedure", {"procedure_name": "خلع عادي"}, {"blood_thinners_surgical"}, set()),
        ("BT_NEG1: Marevan + composite filling", "بياخد ماريفان", "procedure", {"procedure_name": "حشو كومبوزيت"}, set(), set()),
        ("BT_NEG2: Negated blood thinner + extraction", "لا يتناول أي أدوية سيولة ولا ماريفان", "procedure", {"procedure_name": "خلع عادي"}, set(), set()),
        ("BT_NEG3: Negated English + extraction", "Denies blood thinners, no warfarin or aspirin", "procedure", {"procedure_name": "Simple Extraction"}, set(), set()),
        ("BT_NEG4: 'مبياخدش أدوية سيولة' Egyptian colloquial", "مبياخدش أدوية سيولة", "procedure", {"procedure_name": "خلع عادي"}, set(), set()),
        ("BT_NEG5: 'مش بياخد ماريفان'", "مش بياخد ماريفان", "procedure", {"procedure_name": "خلع عادي"}, set(), set()),
        ("PR1: Pregnant AR + Brufen 600", "حامل في الشهر الخامس", "prescription", {"drug_names": ["بروفين 600"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR2: Pregnant AR + Cataflam 50", "حامل - الأسبوع 20", "prescription", {"drug_names": ["كاتافلام 50"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR3: Pregnant AR + Catafast", "حامل", "prescription", {"drug_names": ["Catafast 50mg"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR4: Pregnant AR + Flagyl", "حامل شهر تالت", "prescription", {"drug_names": ["فلاجيل 500"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR5: Pregnant AR + Amrizole", "حامل", "prescription", {"drug_names": ["امريزول 500"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR6: Pregnant AR + Ciprobay", "حامل", "prescription", {"drug_names": ["Ciprobay 500"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR7: Pregnant AR + Vibramycin", "حامل", "prescription", {"drug_names": ["Vibramycin 100"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR8: Pregnant AR + Ketolac", "حامل", "prescription", {"drug_names": ["كيتولاك"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR9: Pregnant AR + Bi-Alcofan", "حامل", "prescription", {"drug_names": ["باي الكوفان"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR10: Pregnant AR + Doxycost (Egyptian doxy brand)", "حامل", "prescription", {"drug_names": ["Doxycost 100"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR11: Pregnant AR + typo 'iboprofen 400'", "حامل", "prescription", {"drug_names": ["iboprofen 400"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR12: Pregnant AR + Spirazole Forte", "حامل", "prescription", {"drug_names": ["Spirazole Forte"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR13: Pregnant AR + Rodogyl", "حامل", "prescription", {"drug_names": ["Rodogyl"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR14: Pregnant AR + 'رودوجيل' AR", "حامل", "prescription", {"drug_names": ["رودوجيل"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR15: Pregnant AR + 'كتافلام' (no ا)", "حامل", "prescription", {"drug_names": ["كتافلام 50"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR16: Lactating AR 'بترضع' + Cipro", "بترضع طفل 4 شهور", "prescription", {"drug_names": ["سيبرو 500"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR17: 'حامل فى الرابع' + Brufen", "حامل فى الرابع", "prescription", {"drug_names": ["بروفين 400"]}, {"pregnancy_restricted_drug"}, set()),
        ("PR_SAFE1: Pregnant + Panadol & Augmentin", "حامل في الشهر السادس", "prescription", {"drug_names": ["Panadol 500", "Augmentin 1g"]}, set(), {"pregnancy_restricted_drug"}),
        ("PR_SAFE2: Pregnant + Amoxicillin AR", "حامل", "prescription", {"drug_names": ["أموكسيسيلين 500"]}, set(), {"pregnancy_restricted_drug"}),
        ("PR_RAD1: Pregnant + Periapical X-ray", "حامل", "procedure", {"procedure_name": "أشعة سينية periapical"}, {"pregnancy_radiograph"}, set()),
        ("PR_RAD2: Pregnant + Panorama", "حامل", "procedure", {"procedure_name": "أشعة بانوراما"}, {"pregnancy_radiograph"}, set()),
        ("PR_RAD3: Pregnant + CBCT attachment", "حامل", "radiograph", {"attachment_purpose": "radiograph_cbct"}, {"pregnancy_radiograph"}, set()),
        ("PR_NEG1: Not pregnant AR + Brufen", "غير حامل - لا يوجد حساسية", "prescription", {"drug_names": ["بروفين 600"]}, set(), set()),
        ("PR_NEG2: 'مش حامل' + Brufen", "مش حامل ومفيش حساسية", "prescription", {"drug_names": ["بروفين 600"]}, set(), set()),
        ("PR_NEG3: 'لا يوجد حمل' + Panorama", "لا يوجد حمل", "procedure", {"procedure_name": "بانوراما"}, set(), set()),
        ("PR_NEG4: 'مفيش حمل ولا رضاعة'", "مفيش حمل ولا رضاعة", "prescription", {"drug_names": ["كاتافلام 50"]}, set(), set()),
        ("AL1: Penicillin allergy + Rx", "حساسية بنسلين", "prescription", {"drug_names": ["Augmentin 1g"]}, set(), {"drug_allergy"}),
        ("AL2: NKDA EN + Rx", "NKDA, healthy", "prescription", {"drug_names": ["Augmentin 1g"]}, set(), set()),
        ("AL3: Negated allergy AR long clause", "المريض لا يعاني إطلاقاً من أي نوع من حساسية البنسلين", "prescription", {"drug_names": ["Augmentin 1g"]}, set(), set()),
        ("AL4: Compound mixed: 'غير حامل، بس عندها حساسية بنسلين'", "غير حامل، بس عندها حساسية بنسلين", "prescription", {"drug_names": ["بروفين 600"]}, set(), {"drug_allergy"}),
    ]
    assert len(cases) == 50

    failures = []
    for name, mh, ctx, kw, exp_c, exp_b in cases:
        res = evaluate_medical_alert_rules(medical_history=mh, context=ctx, **kw)
        got_c = {a.alert_key for a in res if a.severity == "CONFIRM"}
        got_b = {a.alert_key for a in res if a.severity == "BANNER"}
        if got_c != exp_c or got_b != exp_b:
            failures.append((name, exp_c, got_c, exp_b, got_b))

    assert not failures, f"Golden dataset misses: {failures}"


def test_safe_dental_drugs_zero_false_positive_confirm_in_pregnancy():
    safe_drugs = [
        "Panadol",
        "Paracetamol",
        "Augmentin",
        "Amoxicillin",
        "Hibiotic",
        "Curam",
        "Clindamycin",
        "Dalacin",
        "Azithromycin",
        "Zithromax",
        "Spiramycin",
        "Erythromycin",
        "Cephalexin",
        "Cefadroxil",
        "Omeprazole",
    ]
    for drug in safe_drugs:
        alerts = evaluate_medical_alert_rules(
            medical_history="حامل",
            context="prescription",
            drug_names=[drug],
        )
        assert not any(a.severity == "CONFIRM" for a in alerts), f"False CONFIRM for safe drug {drug}: {alerts}"
        assert any(a.severity == "BANNER" and a.alert_key == "pregnancy_restricted_drug" for a in alerts)


def test_remaining_root_restoration_does_not_trigger_surgical_alert():
    non_surgical = evaluate_medical_alert_rules(
        medical_history="بياخد ماريفان",
        context="procedure",
        procedure_name="بناء جذر متبقي (Post & Core)",
    )
    assert not any(a.alert_key == "blood_thinners_surgical" and a.severity == "CONFIRM" for a in non_surgical)

    for surgical_name in ("إزالة جذر متبقي", "خلع جدر متبقي"):
        alerts = evaluate_medical_alert_rules(
            medical_history="بياخد ماريفان",
            context="procedure",
            procedure_name=surgical_name,
        )
        assert any(a.alert_key == "blood_thinners_surgical" and a.severity == "CONFIRM" for a in alerts)


