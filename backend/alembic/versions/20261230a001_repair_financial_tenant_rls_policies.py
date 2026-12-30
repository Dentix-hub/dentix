"""Repair legacy financial tenant RLS policies installed by 20261226a007.

Revision ID: 20261230a001
Revises: 20261229a001
Create Date: 2026-12-30

Replaces legacy ``app.bypass_rls`` / ``app.current_tenant_id`` predicates on the
four named tenant-isolation policies created during upgrades through
``20261226a007`` with the canonical ``rls.tenant_id`` policy expression.
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "20261230a001"
down_revision: Union[str, Sequence[str], None] = "20261229a001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(
        r"""
        DO $$
        DECLARE
            policy_row record;
            tenant_expression text;
            alter_clauses text;
        BEGIN
            FOR policy_row IN
                SELECT tablename, policyname, cmd, qual, with_check
                  FROM pg_policies
                 WHERE schemaname = current_schema()
                   AND tablename IN (
                       'payment_allocations',
                       'commission_period_locks',
                       'doctor_compensation_policies',
                       'doctor_commission_postings'
                   )
                   AND policyname = 'tenant_isolation_' || tablename
                   AND cmd = 'ALL'
                   AND (
                       COALESCE(qual, '') LIKE '%app.current_tenant_id%'
                       OR COALESCE(with_check, '') LIKE '%app.current_tenant_id%'
                       OR COALESCE(qual, '') LIKE '%app.bypass_rls%'
                       OR COALESCE(with_check, '') LIKE '%app.bypass_rls%'
                   )
            LOOP
                tenant_expression :=
                    '(tenant_id = NULLIF(current_setting(''rls.tenant_id'', true), '''')::integer)';

                alter_clauses := '';
                IF policy_row.qual IS NOT NULL THEN
                    alter_clauses := alter_clauses || ' USING (' || tenant_expression || ')';
                END IF;
                IF policy_row.with_check IS NOT NULL THEN
                    alter_clauses := alter_clauses || ' WITH CHECK (' || tenant_expression || ')';
                END IF;

                EXECUTE format(
                    'ALTER POLICY %I ON %I%s',
                    policy_row.policyname,
                    policy_row.tablename,
                    alter_clauses
                );
            END LOOP;
        END
        $$
        """
    )


def downgrade() -> None:
    pass
