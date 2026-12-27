"""Ставка комиссии водителя фиксируется в ОДИН момент во всех денежных путях.

Путей два, и раньше они расходились:
  * долг Модели А (debt.accrue_for_order) — ставка на момент СОЗДАНИЯ заказа;
  * онлайн-оплата (ledger.settle_instant_order) — ставка была на момент ЗАВЕРШЕНИЯ (done_at).

Пока заказ короткий, оба момента дают одну ступень, и расхождения не видно. Но заказ,
пересёкший границу ступени (или конец промо), давал при оплате картой один процент,
а в долге — другой: водителю в оффере обещали net по одной ставке, а удержали по другой.

Здесь фиксируем инвариант: обе ветки берут ставку на момент создания заказа.
"""
from datetime import timedelta

from sqlmodel import Session, select

from app import debt as debt_mod
from app import ledger as ledger_mod
from app.config import settings
from app.db import engine
from app.models import (InstantOrder, InstantOrderStatus, LedgerEntry, LedgerKind, UserRole)
from app.timeutil import utcnow


def _mk_order(driver_id: int, pax_id: int, *, created_at, done_at, price: int) -> int:
    """Заказ прямо в БД: нужен точный контроль created_at/done_at, через API их не задать."""
    with Session(engine) as s:
        o = InstantOrder(
            passenger_id=pax_id, driver_id=driver_id,
            from_lat=52.59, from_lng=58.31, to_lat=52.71, to_lng=58.66,
            from_text="Баймак", to_text="Сибай",
            price_estimate=price, price_final=price,
            status=InstantOrderStatus.done, created_at=created_at, done_at=done_at,
        )
        s.add(o)
        s.commit()
        s.refresh(o)
        return o.id


def test_cashless_fee_matches_debt_fee_when_order_crosses_tier_boundary(user_factory, monkeypatch):
    """Заказ взят на последней поездке 1-й ступени, а пока он ехал — ступень поднялась.

    Обе ветки должны применить ставку, показанную при создании поездки.
    """
    monkeypatch.setattr(settings, "fee_tier1_percent", 2.5)
    monkeypatch.setattr(settings, "fee_tier2_percent", 8.0)
    drv = user_factory(name="ГраницаВодитель", role=UserRole.driver)["id"]
    pax = user_factory(name="ГраницаПассажир")["id"]
    now = utcnow()
    created_at = now - timedelta(hours=2)
    done_at = now - timedelta(hours=1)
    # Ступень считается по завершённым поездкам. Кладём столько, чтобы граница прошла
    # МЕЖДУ созданием и завершением нашего заказа.
    old = created_at - timedelta(days=2)
    for i in range(settings.fee_tier1_trips - 1):                  # 29 поездок позади
        _mk_order(drv, pax, created_at=old, done_at=old + timedelta(seconds=i), price=100)
    # 30-я закрылась, пока наш заказ был в пути → на момент done ступень уже вторая.
    _mk_order(drv, pax, created_at=created_at, done_at=created_at + timedelta(minutes=1), price=100)

    price_rub = 1001
    paid_kop = 100_100
    expected_fee_kop = 2503  # 1001 ₽ × 2,5% = 2502,5 копейки, округление вверх.
    order_id = _mk_order(drv, pax, created_at=created_at, done_at=done_at, price=price_rub)

    with Session(engine) as s:
        pct_created = debt_mod.driver_fee_percent(s, drv, created_at)
        pct_done = debt_mod.driver_fee_percent(s, drv, done_at)
    assert (pct_created, pct_done) == (2.5, 8.0)

    with Session(engine) as s:
        debt = debt_mod.accrue_for_order(s, s.get(InstantOrder, order_id))
        assert debt is not None
        assert debt.amount_kop == expected_fee_kop

    with Session(engine) as s:
        assert ledger_mod.settle_instant_order(s, order_id, "card", paid_kop) == "settled"
        assert ledger_mod.settle_instant_order(s, order_id, "card", paid_kop) == "already"

    with Session(engine) as s:
        entries = s.exec(select(LedgerEntry).where(LedgerEntry.order_id == order_id)).all()
    assert len(entries) == 2
    assert {entry.driver_id for entry in entries} == {drv}
    assert {entry.kind: entry.amount_kop for entry in entries} == {
        LedgerKind.earn: paid_kop,
        LedgerKind.fee: -expected_fee_kop,
    }
    fee = next(entry for entry in entries if entry.kind == LedgerKind.fee)
    assert fee.note == "Комиссия сервиса 2.5%"


# --------------------------------------------------------------------------------------
# Лесенка комиссии у такси и у курьера — одно обещание, одни цифры
# --------------------------------------------------------------------------------------
def test_courier_never_pays_more_than_a_taxi_driver():
    """Курьер не может платить платформе больше таксиста.

    До аудита 2026-08-03 лесенка курьера была захардкожена: правка ставки в .env меняла
    такси и НЕ трогала курьера, хотя комментарий обещал одинаковые правила. Тогда сторож
    требовал полного совпадения — и это было верно, пока ставки были равны.

    21.08.2026 они разошлись осознанно: такси подняли до 15% (рынок 10–20%, даже
    некоммерческий кооператив берёт 15%), а доставку оставили на 8%. Причина — разный
    рынок: в курьерке открытый процент почти никто не берёт вовсе. Ozon, WB и Яндекс Маркет
    не берут с курьера ничего, Самокат платит почасово, парки-посредники Яндекса берут 4–10%.
    Наши 8% там уже у нижней границы, поднимать их не за чем.

    Поэтому сторож теперь проверяет не равенство, а границу: курьер платит НЕ БОЛЬШЕ
    таксиста. У него меньше чек и та же своя машина — обратное было бы несправедливо
    и мы бы этого не заметили.
    """
    assert settings.courier_service_fee_percent <= settings.service_fee_percent, (
        f"курьер платит {settings.courier_service_fee_percent}% против "
        f"{settings.service_fee_percent}% у таксиста — при меньшем чеке это несправедливо"
    )
    assert settings.courier_fee_tier1_percent <= settings.fee_tier1_percent
    assert settings.courier_fee_tier2_percent <= settings.fee_tier2_percent
    # Границы ступеней с 2026-08-23 меряются РАЗНЫМ: у таксиста — поездками (лесенка по
    # календарю доставалась спящему водителю даром), у курьера — днями с одобрения заявки.
    # Сравнивать их числа между собой больше нельзя, поэтому сторожим только сами ступени:
    # у обоих их три и они растут, а не прыгают.
    assert settings.fee_tier1_percent <= settings.fee_tier2_percent <= settings.service_fee_percent
    assert (settings.courier_fee_tier1_percent <= settings.courier_fee_tier2_percent
            <= settings.courier_service_fee_percent)
    assert settings.fee_tier1_trips < settings.fee_tier2_trips, (
        "первая ступень должна кончаться раньше второй — иначе лесенка не лесенка"
    )


def test_courier_ladder_reads_config_not_hardcode(client, user_factory, monkeypatch):
    """Ставка курьера берётся из конфига на КАЖДЫЙ расчёт: поправил .env — поменялось сразу."""
    from app import models as M
    from app.routers import courier as cr

    cour = user_factory("КурьерСтупень")
    with Session(engine) as s:
        s.add(M.CourierApplication(user_id=cour["id"], transport="car", status="approved",
                                   reviewed_at=utcnow() - timedelta(days=10)))
        s.commit()

    with Session(engine) as s:
        assert cr.courier_fee_tier(s, cour["id"])[0] == settings.courier_fee_tier1_percent
        monkeypatch.setattr(settings, "courier_fee_tier1_percent", 1.5)
        assert cr.courier_fee_tier(s, cour["id"])[0] == 1.5, "ставка не читается из конфига"
        # Граница ступени тоже из конфига: сузили окно 1-й ступени → тот же курьер уже на 2-й.
        monkeypatch.setattr(settings, "courier_fee_tier1_deliveries", 0)
        assert cr.courier_fee_tier(s, cour["id"])[1] == "tier2"
