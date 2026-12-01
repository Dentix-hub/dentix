"""Independently invocable T036 assistant retention worker (single bounded batch).

This is a safe, one-shot entry point — it does not start a long-running process,
does not enable live conversation persistence or tombstone purging, and uses only
the existing authorised BYPASSRLS system job scope::

    python -m backend.workers.assistant_retention_worker --once

The automated outbox producer (`system.assistant_retention.requested`) is
disabled by default; this manual entry point exists so an operator can run one
bounded, rerunnable batch under the same contract.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

logger = logging.getLogger("dentix.workers.assistant_retention")


async def run_once(*, batch_size: int | None = None) -> dict:
    """Run exactly one retention batch; return a content-free metric."""
    from backend.services.assistant_retention_service import run_retention_worker_once

    result = await run_retention_worker_once(batch_size=batch_size)
    return result.as_safe_dict()


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one assistant retention batch.")
    parser.add_argument("--once", action="store_true", help="Run exactly one batch and exit.")
    parser.add_argument(
        "--batch-size", type=int, default=None, help="Override bounded batch size."
    )
    args = parser.parse_args(argv)
    if not args.once:
        parser.error("Only --once is supported; the automated producer is disabled by default.")

    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    from backend.services.assistant_retention_service import SAFE_FAILURE_CODE

    try:
        metric = await run_once(batch_size=args.batch_size)
    except Exception:
        # CLI boundary: a fixed sanitized failure and a real nonzero exit code.
        # No exception body or traceback is printed to the operator console.
        logger.error("assistant retention batch failed (%s)", SAFE_FAILURE_CODE)
        return 1
    # Metrics are integer counters only (no content, text or secret).
    logger.info("assistant retention batch outcome: %s", metric)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
