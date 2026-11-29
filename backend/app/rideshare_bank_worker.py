"""Observe live bank receipts or explicitly process a verified test-shop queue."""

import argparse
import logging
import sys
from collections import Counter

import httpx

from .config import settings
from .rideshare_bank_provider import BankOutcomeUnknown, configure_yookassa_test_shop


def _verify_test_shop() -> int:
    logger = logging.getLogger(__name__)
    shop = configure_yookassa_test_shop(settings)
    if shop is None:
        logger.error("Rideshare bank test shop is not configured for dev")
        return 2
    with httpx.Client(timeout=5.0, follow_redirects=False, trust_env=False) as client:
        try:
            shop.provider(client).verify_test_shop()
        except BankOutcomeUnknown:
            logger.error("Rideshare bank test shop could not be verified")
            return 1
    logger.info("Rideshare bank test shop verified")
    return 0


def _run_test_shop() -> int:
    from .rideshare_bank_runtime import configure_rideshare_test_checkout

    logger = logging.getLogger(__name__)
    configuration = configure_rideshare_test_checkout(settings)
    if configuration is None:
        logger.error("Rideshare test checkout is not configured for dev")
        return 2
    with httpx.Client(timeout=5.0, follow_redirects=False, trust_env=False) as client:
        provider = configuration.shop.provider(client)
        try:
            provider.verify_test_shop()
        except BankOutcomeUnknown:
            logger.error("Rideshare bank test shop could not be verified")
            return 1

        from .db import engine
        from .rideshare_bank_queue import run_bank_queue
        try:
            results = run_bank_queue(engine, runtime=configuration.runtime, provider=provider)
        finally:
            engine.dispose()
    totals = Counter(result.state or "skipped" for result in results)
    logger.info("Rideshare test bank queue: %s", dict(totals))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--verify-test-shop", action="store_true", help="Only read the configured test payment")
    modes.add_argument("--run-test-shop", action="store_true", help="Process one bounded batch in the verified dev shop")
    args = parser.parse_args([] if argv is None else argv)
    if args.verify_test_shop:
        return _verify_test_shop()
    if args.run_test_shop:
        return _run_test_shop()

    from .rideshare_bank_runtime import configure_rideshare_bank

    configuration = configure_rideshare_bank(settings)
    if configuration is None:
        return 0

    from .db import engine
    from .rideshare_bank_queue import run_bank_reconciliation
    try:
        with httpx.Client(timeout=5.0, follow_redirects=False, trust_env=False) as client:
            results = run_bank_reconciliation(engine, runtime=configuration.runtime,
                                              provider=configuration.provider(client))
        totals = Counter(result.state or "skipped" for result in results)
        logging.getLogger(__name__).info("Rideshare bank reconciliation: %s", dict(totals))
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main(sys.argv[1:]))
