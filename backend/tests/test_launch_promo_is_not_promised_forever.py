"""«0% комиссии первым водителям» обещаем, только пока набор реально идёт.

Экран зазыва водителей писал «0% комиссии первые 3 месяца» безусловно, а промо запуска
по умолчанию ВЫКЛЮЧЕНО (`launch_promo_until` пуста) и в любом случае кончается датой.
Обещание, которого сервер не выполнит, — обман, а не маркетинг. Теперь состояние набора
приходит с сервера, и приложение показывает строку только когда она правда.
"""
from datetime import datetime

import pytest

from app import taxi
from app.config import settings


@pytest.fixture(autouse=True)
def fixed_local_day(monkeypatch):
    monkeypatch.setattr(taxi, "local_now", lambda: datetime(2030, 8, 15))


@pytest.mark.parametrize("until", ["", "2030-08-14", "не-дата"])
def test_promo_is_off_without_a_valid_current_date(monkeypatch, until):
    monkeypatch.setattr(settings, "launch_promo_until", until)
    assert taxi.launch_promo_state()["on"] is False


@pytest.mark.parametrize("until", ["2030-08-15", "2030-08-16"])
def test_promo_is_active_through_its_last_local_day(monkeypatch, until):
    monkeypatch.setattr(settings, "launch_promo_until", until)
    assert taxi.launch_promo_state()["on"] is True


@pytest.mark.parametrize(
    ("until", "expected"),
    [("", False), ("2030-08-14", False), ("не-дата", False), ("2030-08-15", True), ("2030-08-16", True)],
)
def test_availability_reports_the_promo_state(client, user_factory, monkeypatch, until, expected):
    monkeypatch.setattr(settings, "launch_promo_until", until)
    user = user_factory("ПромоТакси")
    response = client.get(
        "/instant/availability", params={"lat": 52.6, "lng": 58.3}, headers=user["auth"],
    )
    assert response.status_code == 200, response.text
    state = response.json()["launch_promo"]
    assert state["on"] is expected
    assert state["days"] == settings.launch_promo_days
    assert state["percent"] == settings.launch_promo_percent
