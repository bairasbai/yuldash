"""Read-only bank configuration from trusted application settings."""

import re
from dataclasses import dataclass, field
from hashlib import sha256

import httpx
from cryptography.fernet import Fernet
from pydantic import SecretStr

from .config import Settings
from .rideshare_bank_booking import BankRuntime, BankTestWidget
from .rideshare_bank_provider import YooKassaSafeDeal, configure_yookassa_test_shop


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
    try:
        cipher = Fernet(settings.rideshare_bank_test_widget_fernet_key.get_secret_value().encode("ascii"))
    except ValueError:
        return None

    def verify_shop() -> None:
        with httpx.Client(timeout=5.0, follow_redirects=False, trust_env=False) as client:
            shop.provider(client).verify_test_shop()

    scope_id = sha256(f"rideshare-yookassa-test-widget:{shop.shop_id}".encode("ascii")).hexdigest()
    return BankRuntime(True, cipher, _receipt_url, provider_account_id=scope_id,
                       test_widget=BankTestWidget(shop.shop_id, verify_shop))
