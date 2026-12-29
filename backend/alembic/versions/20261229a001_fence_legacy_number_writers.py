"""Fence legacy MAX+1 patient file and payment receipt writers (PR-05 / T-016).

Revision ID: 20261229a001
Revises: 20261228a001
Create Date: 2026-12-29 10:15:00.000000

Installs SECURITY INVOKER PostgreSQL trigger guards on ``patients`` and
``payments`` so any non-superuser write to ``clinic_file_number`` or
``receipt_number`` for a tenant counter managed by ``tenant_number_counters``
must either:

1. Hold a single-use transaction-local reservation token issued by
   ``number_counter_service.reserve_next_number`` alongside the corresponding
   exclusive advisory transaction lock, and not exceed ``last_issued``, or
2. Run inside the historical archive restore transaction holding the exclusive
   ``GATE_NAMESPACE`` advisory lock with ``dentix.number_fence_restore_tenant``
   bound to the exact target tenant.

Ordinary app writers need a reservation even before the first counter exists.
Legacy NULL numbers and unchanged-number updates remain supported. Superusers
and pre-counter system-role imports without concurrent reservations are exempt.
Downgrade drops only the fence triggers and functions while preserving
``tenant_number_counters`` rows, high-water marks, and RLS policies.
"""

from __future__ import annotations

import textwrap

from alembic import op

revision = "20261229a001"
down_revision = "20261228a001"
branch_labels = None
depends_on = None

_LOCK_NS_FILE = 1346784835  # 0x50464E43 ("PFNC")
_LOCK_NS_RECEIPT = 1347571267  # 0x50524E43 ("PRNC")
_RESTORE_GATE_NS = 1146377304


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute(
        textwrap.dedent(
            f"""
            CREATE OR REPLACE FUNCTION public.dentix_assert_managed_number_write(
                p_table text,
                p_column text,
                p_kind text,
                p_lock_ns integer,
                p_tenant_id integer,
                p_number integer
            ) RETURNS void
            LANGUAGE plpgsql
            SECURITY INVOKER
            SET search_path = pg_catalog, public
            AS $$
            DECLARE
                v_is_super boolean := false;
                v_is_bypassrls boolean := false;
                v_counter_found boolean := false;
                v_counter_last_issued integer;
                v_any_counter_lock_held boolean := false;
                v_restore_tenant text;
                v_restore_lock_held boolean := false;
                v_guc_name text;
                v_reserved text;
                v_token text;
                v_pos integer;
                v_remaining text;
                v_counter_lock_held boolean := false;
            BEGIN
                -- Guard 1: NULL legacy / NULL tenant writes are allowed.
                IF p_number IS NULL OR p_tenant_id IS NULL THEN
                    RETURN;
                END IF;

                -- Guard 2: PostgreSQL superuser DBA/fixture seeding bypasses the fence.
                -- Runtime app (NOBYPASSRLS) and system (BYPASSRLS) roles are NOSUPERUSER
                -- and remain strictly fenced.
                SELECT r.rolsuper, r.rolbypassrls
                  INTO v_is_super, v_is_bypassrls
                  FROM pg_catalog.pg_roles r
                 WHERE r.rolname = current_user;
                IF COALESCE(v_is_super, false) THEN
                    RETURN;
                END IF;

                -- Guard 3: Authorized historical archive restore path holding GATE_NAMESPACE.
                -- Evaluated BEFORE counter lookup so fresh restores into tenants without
                -- a counter row yet always pass explicitly through the restore gate.
                v_restore_tenant := NULLIF(current_setting('dentix.number_fence_restore_tenant', true), '');
                IF v_restore_tenant IS NOT NULL
                   AND v_restore_tenant = p_tenant_id::text
                   AND p_tenant_id >= 0 THEN
                    SELECT EXISTS (
                        SELECT 1
                          FROM pg_catalog.pg_locks l
                          JOIN pg_catalog.pg_database d ON d.oid = l.database
                         WHERE d.datname = current_database()
                           AND l.pid = pg_backend_pid()
                           AND l.locktype = 'advisory'
                           AND l.classid = {_RESTORE_GATE_NS}::oid
                           AND l.objid = p_tenant_id::oid
                           AND l.objsubid = 2
                           AND l.mode = 'ExclusiveLock'
                           AND l.granted = true
                    ) INTO v_restore_lock_held;
                    IF v_restore_lock_held THEN
                        RETURN;
                    END IF;
                END IF;

                -- Guard 4: Lookup counter row under SECURITY INVOKER (FORCE RLS preserved).
                -- Runtime NOBYPASSRLS roles fail closed even when no counter row is visible
                -- yet, closing both uninitialized-tenant bypass and first-issuance MVCC races.
                -- BYPASSRLS system role may seed pre-counter fixtures ONLY when no backend
                -- holds an exclusive counter lock for (p_lock_ns, p_tenant_id).
                SELECT tnc.last_issued
                  INTO v_counter_last_issued
                  FROM public.tenant_number_counters tnc
                 WHERE tnc.tenant_id = p_tenant_id
                   AND tnc.kind = p_kind;
                v_counter_found := FOUND;

                IF NOT v_counter_found THEN
                    IF COALESCE(v_is_bypassrls, false) AND p_tenant_id >= 0 THEN
                        SELECT EXISTS (
                            SELECT 1
                              FROM pg_catalog.pg_locks l
                              JOIN pg_catalog.pg_database d ON d.oid = l.database
                             WHERE d.datname = current_database()
                               AND l.locktype = 'advisory'
                               AND l.classid = p_lock_ns::oid
                               AND l.objid = p_tenant_id::oid
                               AND l.objsubid = 2
                               AND l.mode = 'ExclusiveLock'
                               AND l.granted = true
                        ) INTO v_any_counter_lock_held;
                        IF NOT v_any_counter_lock_held THEN
                            RETURN;
                        END IF;
                    END IF;
                END IF;

                -- Guard 5: Authorized modern issuance via number_counter_service.reserve_next_number.
                IF p_kind = 'patient_file' THEN
                    v_guc_name := 'dentix.reserved_patient_files';
                ELSIF p_kind = 'payment_receipt' THEN
                    v_guc_name := 'dentix.reserved_payment_receipts';
                ELSE
                    RAISE EXCEPTION
                        'DENTIX_LEGACY_NUMBER_WRITER_FENCED: unsupported counter kind % for %.%',
                        p_kind,
                        p_table,
                        p_column
                        USING ERRCODE = 'P0001';
                END IF;

                IF v_counter_found AND p_number <= v_counter_last_issued AND p_tenant_id >= 0 THEN
                    v_reserved := COALESCE(current_setting(v_guc_name, true), '');
                    v_token := ',' || p_tenant_id::text || ':' || p_number::text || ',';
                    v_pos := strpos(v_reserved, v_token);
                    IF v_pos > 0 THEN
                        SELECT EXISTS (
                            SELECT 1
                              FROM pg_catalog.pg_locks l
                              JOIN pg_catalog.pg_database d ON d.oid = l.database
                             WHERE d.datname = current_database()
                               AND l.pid = pg_backend_pid()
                               AND l.locktype = 'advisory'
                               AND l.classid = p_lock_ns::oid
                               AND l.objid = p_tenant_id::oid
                               AND l.objsubid = 2
                               AND l.mode = 'ExclusiveLock'
                               AND l.granted = true
                        ) INTO v_counter_lock_held;
                        IF v_counter_lock_held THEN
                            v_remaining := left(v_reserved, v_pos - 1) || ',' || substr(v_reserved, v_pos + char_length(v_token));
                            IF v_remaining = ',' THEN
                                v_remaining := '';
                            END IF;
                            PERFORM set_config(v_guc_name, v_remaining, true);
                            RETURN;
                        END IF;
                    END IF;
                END IF;

                RAISE EXCEPTION
                    'DENTIX_LEGACY_NUMBER_WRITER_FENCED: unauthorized write to %.% (value=%, tenant_id=%, kind=%, counter_last_issued=%)',
                    p_table,
                    p_column,
                    p_number,
                    p_tenant_id,
                    p_kind,
                    COALESCE(v_counter_last_issued::text, 'uninitialized')
                    USING ERRCODE = 'P0001',
                          DETAIL = 'Legacy MAX+1 number writes are fenced for clinic file and receipt numbering.',
                          HINT = 'Reserve numbers via number_counter_service.reserve_next_number within the same transaction.';
            END;
            $$
            """
        )
    )

    op.execute(
        textwrap.dedent(
            f"""
            CREATE OR REPLACE FUNCTION public.dentix_fence_patient_file_number_writer()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY INVOKER
            SET search_path = pg_catalog, public
            AS $$
            BEGIN
                IF TG_OP = 'UPDATE'
                   AND NEW.clinic_file_number IS NOT DISTINCT FROM OLD.clinic_file_number
                   AND NEW.tenant_id IS NOT DISTINCT FROM OLD.tenant_id THEN
                    RETURN NEW;
                END IF;
                IF NEW.clinic_file_number IS NULL THEN
                    IF TG_OP = 'INSERT' OR OLD.clinic_file_number IS NULL THEN
                        RETURN NEW;
                    END IF;
                    IF NOT COALESCE(
                        (SELECT r.rolsuper FROM pg_catalog.pg_roles r WHERE r.rolname = current_user),
                        false
                    ) THEN
                        RAISE EXCEPTION
                            'DENTIX_LEGACY_NUMBER_WRITER_FENCED: cannot clear immutable patients.clinic_file_number (old_value=%, tenant_id=%)',
                            OLD.clinic_file_number,
                            OLD.tenant_id
                            USING ERRCODE = 'P0001',
                                  DETAIL = 'Issued clinic file numbers are immutable and cannot be cleared to NULL.',
                                  HINT = 'Preserve the issued number; only legacy NULL records may remain unassigned.';
                    END IF;
                    RETURN NEW;
                END IF;
                PERFORM public.dentix_assert_managed_number_write(
                    'patients',
                    'clinic_file_number',
                    'patient_file',
                    {_LOCK_NS_FILE},
                    NEW.tenant_id,
                    NEW.clinic_file_number
                );
                RETURN NEW;
            END;
            $$
            """
        )
    )

    op.execute(
        textwrap.dedent(
            f"""
            CREATE OR REPLACE FUNCTION public.dentix_fence_payment_receipt_number_writer()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY INVOKER
            SET search_path = pg_catalog, public
            AS $$
            BEGIN
                IF TG_OP = 'UPDATE'
                   AND NEW.receipt_number IS NOT DISTINCT FROM OLD.receipt_number
                   AND NEW.tenant_id IS NOT DISTINCT FROM OLD.tenant_id THEN
                    RETURN NEW;
                END IF;
                IF NEW.receipt_number IS NULL THEN
                    IF TG_OP = 'INSERT' OR OLD.receipt_number IS NULL THEN
                        RETURN NEW;
                    END IF;
                    IF NOT COALESCE(
                        (SELECT r.rolsuper FROM pg_catalog.pg_roles r WHERE r.rolname = current_user),
                        false
                    ) THEN
                        RAISE EXCEPTION
                            'DENTIX_LEGACY_NUMBER_WRITER_FENCED: cannot clear immutable payments.receipt_number (old_value=%, tenant_id=%)',
                            OLD.receipt_number,
                            OLD.tenant_id
                            USING ERRCODE = 'P0001',
                                  DETAIL = 'Issued payment receipt numbers are immutable and cannot be cleared to NULL.',
                                  HINT = 'Preserve the issued number; only legacy NULL records may remain unassigned.';
                    END IF;
                    RETURN NEW;
                END IF;
                PERFORM public.dentix_assert_managed_number_write(
                    'payments',
                    'receipt_number',
                    'payment_receipt',
                    {_LOCK_NS_RECEIPT},
                    NEW.tenant_id,
                    NEW.receipt_number
                );
                RETURN NEW;
            END;
            $$
            """
        )
    )

    op.execute("DROP TRIGGER IF EXISTS trg_patients_fence_legacy_file_number ON patients")
    op.execute(
        """
        CREATE TRIGGER trg_patients_fence_legacy_file_number
        BEFORE INSERT OR UPDATE OF tenant_id, clinic_file_number ON patients
        FOR EACH ROW
        EXECUTE FUNCTION public.dentix_fence_patient_file_number_writer()
        """
    )

    op.execute("DROP TRIGGER IF EXISTS trg_payments_fence_legacy_receipt_number ON payments")
    op.execute(
        """
        CREATE TRIGGER trg_payments_fence_legacy_receipt_number
        BEFORE INSERT OR UPDATE OF tenant_id, receipt_number ON payments
        FOR EACH ROW
        EXECUTE FUNCTION public.dentix_fence_payment_receipt_number_writer()
        """
    )


def downgrade() -> None:
    """Drop only legacy writer fence triggers/functions; preserve counter rows and RLS."""
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute("DROP TRIGGER IF EXISTS trg_patients_fence_legacy_file_number ON patients")
    op.execute("DROP TRIGGER IF EXISTS trg_payments_fence_legacy_receipt_number ON payments")
    op.execute("DROP FUNCTION IF EXISTS public.dentix_fence_patient_file_number_writer()")
    op.execute("DROP FUNCTION IF EXISTS public.dentix_fence_payment_receipt_number_writer()")
    op.execute(
        "DROP FUNCTION IF EXISTS public.dentix_assert_managed_number_write(text, text, text, integer, integer, integer)"
    )
