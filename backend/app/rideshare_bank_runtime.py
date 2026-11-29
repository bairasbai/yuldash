"""Read-only live access and opt-in test-shop access from application settings."""

import re
from dataclasses import dataclass, field
from hashlib import sha256
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import Fernet
from pydantic import SecretStr

from .config import Settings
from .rideshare_bank_booking import BankRuntime, BankTestWidget
from .rideshare_bank_provider import YooKassaSafeDeal, YooKassaTestShop, configure_yookassa_test_shop


def _receipt_url(booking_id: int) -> str:
    return f"https://app.yulbash.ru/receipt/{booking_id}"


@dataclass(frozen=True)
class RideshareBankConfiguration:
    runtime: BankRuntime
    _secret: SecretStr = field(repr=False)

    def provider(self, client: httpx.Client) -> YooKassaSafeDeal:
        return YooKassaSafeDeal(client, shop_id=self.runtime.provider_account_id or "",
                               secret_key=self._secret.get_secret_value(),
                               test_mode=False)


def configure_rideshare_bank(settings: Settings) -> RideshareBankConfiguration | None:
    if not settings.rideshare_bank_read_enabled:
        return None
    shop_id = settings.rideshare_bank_shop_id
    if not re.fullmatch(r"[0-9]{1,64}", shop_id) or not settings.rideshare_bank_secret.get_secret_value().strip():
        return None
    try:
        cipher = Fernet(settings.rideshare_bank_fernet_key.get_secret_value().encode("ascii"))
    except ValueError:
        return None
    runtime = BankRuntime(False, cipher, _receipt_url, provider_account_id=shop_id)
    return RideshareBankConfiguration(runtime, settings.rideshare_bank_secret)


def configure_rideshare_test_widget(settings: Settings) -> BankRuntime | None:
    if not settings.rideshare_bank_test_widget_enabled:
        return None
    shop = configure_yookassa_test_shop(settings)
    if shop is None:
        return None
    return _configure_test_runtime(settings, shop)


@dataclass(frozen=True)
class RideshareBankTestConfiguration:
    runtime: BankRuntime
    shop: YooKassaTestShop


def _test_return_origin(value: str) -> str | None:
    # YooKassa's redirect contract allows HTTPS on the default port.
    if not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::443)?", value):
        return None
    host = urlsplit(value).hostname or ""
    if len(host) > 253 or any(
        not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in host.split(".")
    ):
        return None
    if f".{host}".endswith((".yulbash.ru", ".yuldash.ru")):
        return None
    return value


def configure_rideshare_test_checkout(settings: Settings) -> RideshareBankTestConfiguration | None:
    if not settings.rideshare_bank_test_payments_enabled or not settings.rideshare_bank_test_widget_enabled:
        return None
    shop = configure_yookassa_test_shop(settings)
    origin = _test_return_origin(settings.rideshare_bank_test_return_origin)
    if shop is None or origin is None:
        return None
    runtime = _configure_test_runtime(settings, shop, return_origin=origin)
    return RideshareBankTestConfiguration(runtime, shop) if runtime is not None else None


def _configure_test_runtime(settings: Settings, shop: YooKassaTestShop, *, return_origin: str | None = None) -> BankRuntime | None:
    try:
        cipher = Fernet(settings.rideshare_bank_test_widget_fernet_key.get_secret_value().encode("ascii"))
    except ValueError:
        return None

    def verify_shop() -> None:
        with httpx.Client(timeout=5.0, follow_redirects=False, trust_env=False) as client:
            shop.provider(client).verify_test_shop()

    scope_id = sha256(f"rideshare-yookassa-test-widget:{shop.shop_id}".encode("ascii")).hexdigest()

    def return_url(booking_id: int) -> str:
        if return_origin is None:
            return _receipt_url(booking_id)
        return f"{return_origin}/receipt/{booking_id}"

    return BankRuntime(True, cipher, return_url, provider_account_id=scope_id,
                       test_widget=BankTestWidget(shop.shop_id, verify_shop))
