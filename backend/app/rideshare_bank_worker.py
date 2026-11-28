"""Verify a test shop or run a bounded read-only bank reconciliation pass."""

import argparse
import logging
import sys
from collections import Counter

import httpx

from .config import settings
from .rideshare_bank_provider import BankOutcomeUnknown, configure_yookassa_test_shop


def _verify_test_shop() -> int:
    logger = logging.getLogger(__name__)
    with httpx.Client(timeout=5.0, follow_redirects=False, trust_env=False) as client:
        provider = configure_yookassa_test_shop(settings, client)
        if provider is None:
            logger.error("Rideshare bank test shop is not configured for dev")
            return 2
        try:
            provider.verify_test_shop()
        except BankOutcomeUnknown:
            logger.error("Rideshare bank test shop could not be verified")
            return 1
    logger.info("Rideshare bank test shop verified")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-test-shop", action="store_true", help="Only read the configured test payment")
    if parser.parse_args([] if argv is None else argv).verify_test_shop:
        return _verify_test_shop()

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
