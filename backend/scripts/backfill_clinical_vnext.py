#!/usr/bin/env python3
"""Canonical Phase 2A entry point delegating to scripts.backfill_clinical_work_items."""

from scripts.backfill_clinical_work_items import (
    TenantBackfillReport,
    async_main,
    backfill_tenant,
    discover_active_tenants,
    main,
    mark_tenant_coverage_complete,
    parse_args,
    verify_tenant_clinical_parity,
)

__all__ = [
    "TenantBackfillReport",
    "async_main",
    "backfill_tenant",
    "discover_active_tenants",
    "main",
    "mark_tenant_coverage_complete",
    "parse_args",
    "verify_tenant_clinical_parity",
]

if __name__ == "__main__":
    main()
