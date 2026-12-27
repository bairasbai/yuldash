"""F20 — статистика кабинета рекламодателя: показы/клики/CTR/срок из AdEvent.

Ключевое:
- CTR считается верно (клики / показы * 100).
- Пустая статистика (без событий) = нули, CTR 0.0.
- IDOR: партнёр видит ТОЛЬКО свою статистику, чужую — 404 / не в списке.
"""
from datetime import datetime, timedelta

import pytest
from sqlmodel import Session

from app.db import engine
from app.models import Ad, AdEvent, Payment
from app.timeutil import utcnow


def _make_ad(owner_id, title="Реклама", status="active", package="city", days=None):
    with Session(engine) as s:
        ad = Ad(owner_id=owner_id, title=title, text="текст", status=status, package=package)
        if days is not None:
            ad.starts_at = utcnow()
            ad.ends_at = utcnow() + timedelta(days=days)
        s.add(ad)
        s.commit()
        s.refresh(ad)
        return ad.id


def _events(ad_id, impressions=0, clicks=0):
    with Session(engine) as s:
        for _ in range(impressions):
            s.add(AdEvent(ad_id=ad_id, event_type="impression"))
        for _ in range(clicks):
            s.add(AdEvent(ad_id=ad_id, event_type="click"))
        s.commit()


def test_stats_requires_auth(client):
    assert client.get("/ads/mine/stats").status_code == 401


def test_stats_empty_for_new_user(client, user_factory):
    u = user_factory(name="Партнёр без реклам")
    r = client.get("/ads/mine/stats", headers=u["auth"])
    assert r.status_code == 200
    assert r.json() == []


def test_stats_ctr_aggregation(client, user_factory):
    """Показы/клики агрегируются из AdEvent, CTR = клики/показы*100."""
    u = user_factory(name="Партнёр")
    ad_id = _make_ad(u["id"], title="Кафе", days=30)
    _events(ad_id, impressions=200, clicks=10)
    r = client.get("/ads/mine/stats", headers=u["auth"])
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 1
    st = rows[0]
    assert st["ad_id"] == str(ad_id)
    assert st["impressions"] == 200
    assert st["clicks"] == 10
    assert st["ctr"] == 5.0                 # 10 / 200 * 100
    assert st["days_left"] in (29, 30)      # срок размещения виден


def test_stats_zero_impressions_no_div_by_zero(client, user_factory):
    """Пустая статистика: 0 показов → CTR 0.0, без падения."""
    u = user_factory(name="Партнёр")
    ad_id = _make_ad(u["id"], title="Новое")
    r = client.get("/ads/mine/stats", headers=u["auth"])
    assert r.status_code == 200
    st = next(x for x in r.json() if x["ad_id"] == str(ad_id))
    assert st["impressions"] == 0 and st["clicks"] == 0 and st["ctr"] == 0.0
    assert st["days_left"] is None          # срок не задан (не запущено/бессрочно)


def test_stats_single_ad_owner_ok(client, user_factory):
    u = user_factory(name="Партнёр")
    ad_id = _make_ad(u["id"], title="Одно")
    _events(ad_id, impressions=50, clicks=5)
    r = client.get(f"/ads/{ad_id}/stats", headers=u["auth"])
    assert r.status_code == 200
    assert r.json()["ctr"] == 10.0


def test_stats_single_ad_idor_404(client, user_factory):
    """IDOR: чужую статистику по id не отдаём — 404 (не раскрываем существование)."""
    a = user_factory(name="Владелец")
    b = user_factory(name="Чужой")
    ad_id = _make_ad(a["id"], title="Секрет А")
    _events(ad_id, impressions=99, clicks=9)
    assert client.get(f"/ads/{ad_id}/stats", headers=b["auth"]).status_code == 404


def test_stats_list_owner_scoped_idor(client, user_factory):
    """IDOR: в списке /ads/mine/stats — только свои объявления, чужие не протекают."""
    a = user_factory(name="Партнёр А")
    b = user_factory(name="Партнёр Б")
    ad_a = _make_ad(a["id"], title="Реклама А")
    _events(ad_a, impressions=30, clicks=3)
    rb = client.get("/ads/mine/stats", headers=b["auth"])
    assert rb.status_code == 200
    assert all(x["ad_id"] != str(ad_a) for x in rb.json())


def test_stats_missing_ad_404(client, user_factory):
    u = user_factory()
    assert client.get("/ads/999999/stats", headers=u["auth"]).status_code == 404


def test_cabinet_page_orders_by_date_and_id_and_scopes_stats_and_paid(client, user_factory):
    owner = user_factory()
    other = user_factory()
    same_date = datetime(2026, 1, 2)
    with Session(engine) as session:
        oldest, tied_first, tied_second, newest_by_date, foreign = (
            Ad(owner_id=user_id, created_at=created_at)
            for user_id, created_at in (
                (owner["id"], same_date - timedelta(days=1)),
                (owner["id"], same_date),
                (owner["id"], same_date),
                (owner["id"], same_date + timedelta(days=1)),
                (other["id"], same_date + timedelta(days=2)),
            )
        )
        session.add_all([newest_by_date, tied_first, tied_second, oldest, foreign])
        session.flush()
        expected_ids = [newest_by_date.id, tied_second.id, tied_first.id, oldest.id]
        foreign_id = foreign.id
        session.add_all([
            Payment(user_id=owner["id"], ad_id=tied_second.id, purpose="ad", status="succeeded"),
            Payment(user_id=owner["id"], ad_id=tied_first.id, purpose="ad", status="pending"),
            Payment(user_id=owner["id"], ad_id=oldest.id, purpose="boost", status="succeeded"),
            Payment(user_id=other["id"], ad_id=foreign.id, purpose="ad", status="succeeded"),
        ])
        session.commit()
    for impressions, ad_id in enumerate([*expected_ids, foreign_id], start=1):
        _events(ad_id, impressions=impressions, clicks=1)

    headers = owner["auth"]
    legacy_items = {row["id"]: row for row in client.get("/ads/mine", headers=headers).json()}
    legacy_stats = {row["ad_id"]: row for row in client.get("/ads/mine/stats", headers=headers).json()}
    assert set(legacy_items) == set(legacy_stats) == set(map(str, expected_ids))
    before_id = None
    for index, ad_id in enumerate(expected_ids):
        params = {"limit": 1}
        if before_id is not None:
            params["before_id"] = before_id
        response = client.get("/ads/mine/page", headers=headers, params=params)
        assert response.status_code == 200
        page = response.json()
        ad_key = str(ad_id)
        assert page["items"] == [legacy_items[ad_key]]
        assert page["items"][0]["paid"] is (index == 1)
        assert page["stats"] == [legacy_stats[ad_key]]
        assert page["stats"][0]["impressions"] == index + 1
        before_id = ad_id if index < len(expected_ids) - 1 else None
        assert page["next_before_id"] == before_id

    empty = client.get("/ads/mine/page", headers=headers, params={"before_id": expected_ids[-1]})
    assert empty.status_code == 200
    assert empty.json() == {"items": [], "stats": [], "next_before_id": None}

    foreign_response = client.get("/ads/mine/page", headers=headers, params={"before_id": foreign_id})
    assert foreign_response.status_code == 404
    for missing_id in (foreign_id + 1, 2**63):
        unknown = client.get("/ads/mine/page", headers=headers, params={"before_id": missing_id})
        assert unknown.status_code == 404
        assert unknown.json() == foreign_response.json()


def test_cabinet_page_requires_auth(client):
    assert client.get("/ads/mine/page").status_code == 401


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 21}, {"before_id": 0}])
def test_cabinet_page_validates_query(client, user_factory, params):
    response = client.get("/ads/mine/page", headers=user_factory()["auth"], params=params)
    assert response.status_code == 422


def test_cabinet_page_empty_for_new_user(client, user_factory):
    response = client.get("/ads/mine/page", headers=user_factory()["auth"], params={"limit": 20})
    assert response.status_code == 200
    assert response.json() == {"items": [], "stats": [], "next_before_id": None}
