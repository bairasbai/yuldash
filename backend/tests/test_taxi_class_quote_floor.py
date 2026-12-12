"""Карточки классов используют тот же нижний предел цены, что расчёт после выбора."""
import pytest
from sqlmodel import Session, select

from app import instant_service as isv
from app import pricing
from app.config import settings
from app.db import engine
from app.models import Tariff


@pytest.fixture
def tariffs_at_edge(client):
    overrides = {
        ("city", "standard"): (100, 20),
        ("city", "comfort"): (150, 25),
        ("intercity", "standard"): (100, 10),
        ("intercity", "comfort"): (150, 12),
    }
    originals = {}
    with Session(engine) as session:
        rows = session.exec(select(Tariff).where(Tariff.active == True)).all()  # noqa: E712
        for row in rows:
            key = (row.zone, row.category)
            if key not in overrides:
                continue
            originals[row.id] = {k: getattr(row, k) for k in (
                "base", "per_km", "per_min", "min_price", "k", "night_k",
            )}
            row.base, row.per_km = overrides[key]
            row.per_min = row.min_price = 0
            row.k = row.night_k = 1
        assert len(originals) == len(overrides)
        session.commit()
    yield
    with Session(engine) as session:
        for tariff_id, values in originals.items():
            row = session.get(Tariff, tariff_id)
            for key, value in values.items():
                setattr(row, key, value)
        session.commit()


@pytest.mark.parametrize(("km", "round_trip", "prices"), [
    (39.99, False, (900, 1150)),
    (40.0, False, (900, 1150)),
    (40.01, False, (900, 1150)),
    (40.01, True, (1530, 1960)),
    (85.0, False, (950, 1170)),
])
def test_taxi_class_cards_match_quotes_at_intercity_edge(
    client, user_factory, monkeypatch, tariffs_at_edge, km, round_trip, prices,
):
    monkeypatch.setattr(settings, "instant_intercity_km", 40.0)
    monkeypatch.setattr(settings, "round_trip_discount_percent", 30.0)
    monkeypatch.setattr(pricing, "route_metrics", lambda *_: pricing.RouteMetrics(km, 60.0))
    monkeypatch.setattr(pricing, "weather_metrics", lambda *_: pricing.WeatherMetrics())
    monkeypatch.setattr(isv, "winter_road_kind", lambda *_: "")
    monkeypatch.setattr(isv, "nearby_drivers", lambda *a, **kw: [])
    monkeypatch.setattr(isv, "surge_k_for", lambda *_: 1.0)
    pax = user_factory("TariffEdge")
    body = {"from_lat": 52.591, "from_lng": 58.317, "to_lat": 52.716, "to_lng": 58.664,
            "round_trip": round_trip}

    quotes = []
    categories = ("standard", "comfort")
    for category, total in zip(categories, prices, strict=True):
        r = client.post("/instant/estimate", headers=pax["auth"],
                        json={**body, "category": category})
        assert r.status_code == 200, r.text
        quote = r.json()
        assert quote["price"] == total
        quotes.append(quote)

    for quote in quotes:
        options = {o["category"]: o for o in quote["options"]}
        for other in quotes:
            card = options[other["category"]]
            assert card["price"] == other["price"]
            assert card["base_price"] == other["base_price"]
