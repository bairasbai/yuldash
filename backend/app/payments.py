"""Платежи Юлдаша — ЮKassa v3 (самозанятый: монетизация СВОИХ услуг — Boost/реклама).

Юр.рамка: самозанятый принимает оплату за собственные услуги платформы (поднятие
объявления, платное размещение рекламы), а НЕ деньги пассажиров за проезд. Оплата
проезда между людьми идёт мимо приложения.

Безопасность вебхука: телу запроса от ЮKassa НЕ доверяем (его может подделать любой) —
по `id` из вебхука перепроверяем статус через API ЮKassa (`fetch_payment`). Это
рекомендованный ЮKassa паттерн, не требует разбора подписей/IP-allowlist.

Без ключей (`PAYMENTS_PROVIDER=mock`) — dev-режим: платёж сразу «succeeded» (без денег).
В проде фиктивного «succeeded» нет вообще: mock там = оплата выключена (эндпоинты отвечают
503 «скоро», см. `payments_closed`), а адаптер ниже вместо выдуманного успеха бросает
`PaymentsUnavailable`. Реальные деньги — только yookassa с ключами.
"""
import uuid

from .config import PAYMENTS_PROVIDERS, settings


class PaymentsUnavailable(RuntimeError):
    """Принять деньги сейчас нечем. Ответить «оплачено» здесь значило бы отдать услугу даром."""


def payments_closed() -> bool:
    """Кнопки оплаты должны отвечать «Оплата скоро будет доступна» (503), не создавая счёт.

    Два случая: прод на mock (приём денег ещё не включён) и провайдер, которого мы не знаем.
    Второго при живом сервере не бывает — с таким значением он не стартует (`config.py`), —
    но если настройку подменили на ходу, отказ должен случиться здесь, а не «оплачено» дальше.
    """
    provider = settings.payments_provider
    return provider not in PAYMENTS_PROVIDERS or (settings.is_prod and provider == "mock")


def _yookassa_credentials_present() -> bool:
    return bool(settings.yookassa_shop_id and settings.yookassa_secret_key)


def _yookassa_live() -> bool:
    """Настоящий приём денег: провайдер yookassa и оба ключа на месте."""
    return settings.payments_provider == "yookassa" and _yookassa_credentials_present()


def _fake_success_allowed() -> bool:
    """Можно ли ответить фиктивным «оплачено» без денег: только вне прода и только при
    известном провайдере. Раньше сюда вело «всё, что не yookassa с ключами», и пустой или
    опечатанный PAYMENTS_PROVIDER на проде превращал любую оплату в подарок (13.10.2026)."""
    return not settings.is_prod and settings.payments_provider in PAYMENTS_PROVIDERS

# Тарифы Boost — на бэкенде (CLAUDE.md: цены Boost → не хардкод на клиенте).
# tier → (название, цена в копейках, длительность буста в часах).
BOOST_PLANS: dict[str, tuple[str, int, int]] = {
    "quick":  ("Быстрое поднятие", 2000, 2),    # 20 ₽ / 2 ч
    "day":    ("День вверху",      5000, 24),    # 50 ₽ / 24 ч
    "urgent": ("Срочная поездка",  7000, 6),     # 70 ₽ / 6 ч
}

# Насколько «заметный» каждый уровень поднятия — по цене. Нужен, чтобы докупка дешёвого
# не понижала уже оплаченный дорогой уровень (волна 151): человек, взявший «Срочную поездку»
# и добавивший два часа «Быстрым», должен остаться срочным, а не наоборот.
BOOST_WEIGHT: dict[str, int] = {tier: kop for tier, (_t, kop, _h) in BOOST_PLANS.items()}

YOOKASSA_API = "https://api.yookassa.ru/v3/payments"
YOOKASSA_PAYOUT_API = "https://api.yookassa.ru/v3/payouts"


def _rub(amount_kop: int) -> str:
    """Копейки → строка «20.00» (формат ЮKassa)."""
    return f"{amount_kop // 100}.{amount_kop % 100:02d}"


def _receipt(amount_kop: int, description: str, customer_phone: str) -> dict | None:
    """Чек для самозанятого (54-ФЗ): ЮKassa передаёт его в «Мой налог» автоматически.
    Без контакта покупателя чек не сформировать → возвращаем None (платёж без авто-чека)."""
    digits = "".join(c for c in (customer_phone or "") if c.isdigit())
    if not digits:
        return None
    return {
        "customer": {"phone": digits},          # ЮKassa отправит чек на этот номер
        "items": [{
            "description": description[:128],
            "quantity": "1.00",
            "amount": {"value": _rub(amount_kop), "currency": "RUB"},
            "vat_code": 1,                       # 1 = без НДС (самозанятый/НПД)
            "payment_subject": "service",        # услуга
            "payment_mode": "full_payment",      # полная предоплата
        }],
    }


def create_payment(amount_kop: int, description: str, metadata: dict, customer_phone: str = "",
                   idempotence_key: str = "") -> dict:
    """Создать платёж. Возврат: {provider_id, confirmation_url, status, mock}.

    mock-режим (dev, известный провайдер без ключей): фиктивный платёж со status='succeeded'.
    В проде и при неизвестном провайдере — `PaymentsUnavailable`, а не выдуманный успех
    (эндпоинты до этого и не доходят — `payments_closed`). yookassa: реальный POST
    с redirect-URL и чеком для самозанятого (авто-фискализация через «Мой налог»).

    `idempotence_key` — защита ЮKassa от повторной отправки ОДНОГО И ТОГО ЖЕ запроса.
    Раньше сюда шёл свежий uuid на каждый вызов, то есть защита была выключена: оборвалась
    сеть на ответе, повторили запрос — у ЮKassa два платежа на один наш счёт. Ключ должен
    быть привязан к нашей строке Payment, тогда повтор попадает в тот же платёж.
    Пусто → случайный (для вызовов, где своей строки нет)."""
    if not _yookassa_live():
        if not _fake_success_allowed():
            raise PaymentsUnavailable(f"онлайн-оплата недоступна (PAYMENTS_PROVIDER={settings.payments_provider!r})")
        return {"provider_id": f"mock_{uuid.uuid4().hex}", "confirmation_url": "", "status": "succeeded", "mock": True}
    import httpx
    body = {
        "amount": {"value": _rub(amount_kop), "currency": "RUB"},
        "capture": True,
        "confirmation": {"type": "redirect", "return_url": settings.payment_return_url},
        "description": description[:128],
        "metadata": metadata,
    }
    receipt = _receipt(amount_kop, description, customer_phone)
    if receipt:
        body["receipt"] = receipt
    r = httpx.post(
        YOOKASSA_API, json=body,
        auth=(settings.yookassa_shop_id, settings.yookassa_secret_key),
        headers={"Idempotence-Key": idempotence_key or uuid.uuid4().hex},
        timeout=15,
    )
    r.raise_for_status()
    data = r.json()
    if settings.is_prod and not _matches_created_payment(data, body):
        raise PaymentsUnavailable("ЮKassa returned inconsistent payment details")
    return {
        "provider_id": data.get("id", ""),
        "confirmation_url": (data.get("confirmation") or {}).get("confirmation_url", ""),
        "status": data.get("status", "pending"),
        "mock": False,
    }


def _has_consistent_yookassa_status(info: dict) -> bool:
    status = info.get("status")
    if status == "succeeded":
        return info.get("paid") is True
    return status in ("pending", "canceled") and info.get("paid") is False


def _matches_created_payment(info: dict, request: dict) -> bool:
    provider_id = info.get("id")
    return (
        isinstance(provider_id, str)
        and bool(provider_id)
        and info.get("test") is False
        and info.get("amount") == request["amount"]
        and info.get("metadata", {}) == request["metadata"]
        and _has_consistent_yookassa_status(info)
    )


def fetch_payment(provider_id: str) -> dict:
    """Получить статус и ссылку, сохраняя прежние транспортные ошибки и dev/mock."""
    if not _yookassa_live():
        if not _fake_success_allowed():
            raise PaymentsUnavailable(f"онлайн-оплата недоступна (PAYMENTS_PROVIDER={settings.payments_provider!r})")
        return {"status": "succeeded", "metadata": {}, "confirmation_url": ""}
    info = _read_yookassa_payment(provider_id)
    if info.get("id") not in (None, provider_id) or (settings.is_prod and info.get("id") != provider_id):
        raise PaymentsUnavailable("ЮKassa returned another payment")
    return {
        "status": info.get("status", "pending"),
        "metadata": info["metadata"],
        "confirmation_url": info["confirmation_url"],
    }


def fetch_yookassa_payment(provider_id: str) -> dict:
    """Read a provider payment even if new invoices use manual SBP."""
    if settings.payments_provider not in {"yookassa", "sbp_manual"} or not _yookassa_credentials_present():
        raise PaymentsUnavailable("Сверка реального платежа ЮKassa недоступна")
    import httpx
    try:
        return _read_yookassa_payment(provider_id)
    except (httpx.HTTPError, ValueError):
        raise PaymentsUnavailable("Не удалось получить данные платежа ЮKassa") from None


def _read_yookassa_payment(provider_id: str) -> dict:
    import httpx
    response = httpx.get(
        f"{YOOKASSA_API}/{provider_id}",
        auth=(settings.yookassa_shop_id, settings.yookassa_secret_key),
        timeout=15,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise PaymentsUnavailable("Не удалось получить данные платежа ЮKassa")

    return {
        "id": data.get("id"),
        **({"status": data["status"]} if "status" in data else {}),
        "metadata": data.get("metadata") or {},
        "amount": data.get("amount"),
        "paid": data.get("paid"),
        "test": data.get("test"),
        # Если платёж ещё ждёт оплаты — URL страницы ЮKassa, чтобы повторно открыть (дедуп pending).
        "confirmation_url": (data.get("confirmation") or {}).get("confirmation_url", ""),
    }


def matches_yookassa_payment(info: dict, provider_id: str, payment_id: int, amount_kop: int) -> bool:
    amount, metadata = info.get("amount"), info.get("metadata")
    return (
        info.get("id") == provider_id
        and info.get("test") is False
        and isinstance(metadata, dict)
        and metadata.get("payment_id") == str(payment_id)
        and isinstance(amount, dict)
        and amount.get("currency") == "RUB"
        and amount.get("value") == _rub(amount_kop)
        and _has_consistent_yookassa_status(info)
    )


# ============================ Выплаты водителям (Модель Б, Фаза 3 v2) ============================
# ГОТОВНОСТЬ: обёртка над ЮKassa Payout API рядом с create/fetch платежей. Реальные выплаты
# идут только когда Александр оформит ИП + бизнес-ЮKassa + ключи выплат (payouts_ready=True).
# Без ключей выплат — mock: фиктивная успешная выплата (для dev/готовности; денег не двигает).
def payout_keys_present() -> bool:
    """Есть ли реальные ключи выплат ЮKassa? Нет → работаем в mock (dev/готовность)."""
    return bool(settings.yookassa_payout_agent_id and settings.yookassa_payout_secret_key)


def create_payout(amount_kop: int, payout_token: str, description: str, metadata: dict,
                  idempotence_key: str = "") -> dict:
    """Отправить выплату водителю на привязанную карту. Возврат: {payout_id, status, mock}.

    Полного номера карты у нас НЕТ — платим по `payout_token` (токен карты у провайдера,
    получен через виджет привязки). mock-режим (нет ключей выплат): status='succeeded' без
    реальных денег. Idempotence-Key передаём в ЮKassa → повторная отправка не задваивает выплату."""
    if not payout_keys_present():
        return {"payout_id": f"mock_payout_{uuid.uuid4().hex}", "status": "succeeded", "mock": True}
    import httpx
    body = {
        "amount": {"value": _rub(amount_kop), "currency": "RUB"},
        "payout_token": payout_token,          # токен карты (НЕ PAN) — полный номер у ЮKassa, не у нас
        "description": description[:128],
        "metadata": metadata,
    }
    r = httpx.post(
        YOOKASSA_PAYOUT_API, json=body,
        auth=(settings.yookassa_payout_agent_id, settings.yookassa_payout_secret_key),
        headers={"Idempotence-Key": idempotence_key or uuid.uuid4().hex},
        timeout=30,
    )
    r.raise_for_status()
    data = r.json()
    return {"payout_id": data.get("id", ""), "status": data.get("status", "pending"), "mock": False}
