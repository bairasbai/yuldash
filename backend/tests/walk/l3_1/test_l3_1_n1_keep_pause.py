"""N1 (P1, независимое ревью): «Подтвердить и оставить паузу такси» не должно ОСЛАБЛЯТЬ наказание.

Было (safety.py, admin_resolve_report, keep_pause=True): `quality.unpause_taxi()` безусловно
стирает ЛЮБУЮ паузу + шлёт «Такси снова доступно», затем `quality.pause_taxi(72ч,
reason="reports")` ставит короткую паузу под ДРУГОЙ причиной. Три беды разом:

1. Курьерская дверь (`quality.under_severe_review`) смотрит ТОЛЬКО на `reason=="review"` —
   смена причины на "reports" открывает платную доставку в ту же минуту, хотя опасное
   вождение только что ПОДТВЕРЖДЕНО админом.
2. `unpause_taxi()` не смотрит, есть ли ДРУГАЯ, ещё не разобранная тяжёлая жалоба (B) или
   более длинная РУЧНАЯ пауза админа — обе слетают к 72 часам вместе с паузой текущей жалобы.
3. `unpause_taxi()` сам шлёт пуш «пауза снята», хотя пауза остаётся — водитель читает «можно
   работать» и упирается в 403.

Правка: причину не меняем (дверь остаётся закрытой весь срок паузы), трогаем только СВОЮ
"review"-паузу, и только если других нерешённых тяжёлых жалоб на цель нет.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from sqlalchemy import text

from sqlmodel import Session, select

from app.db import engine
from app.models import DriverProfile, InstantOrder, InstantOrderStatus as S, Report, User, UserRole
from app.timeutil import utcnow
from app import quality


def _ensure_profile(uid: int) -> None:
    with Session(engine) as s:
        if not s.exec(select(DriverProfile).where(DriverProfile.user_id == uid)).first():
            s.add(DriverProfile(user_id=uid, verified=True))
            s.commit()


def _severe_report_pauses_driver(driver_id: int, reporter_id: int, category="dangerous_driving") -> int:
    """Тяжёлая жалоба, привязанная к настоящей (done) поездке — как в проде ставит паузу «до
    разбора». Возврат: id жалобы."""
    _ensure_profile(driver_id)
    with Session(engine) as s:
        order = InstantOrder(passenger_id=reporter_id, driver_id=driver_id, status=S.done,
                             price_estimate=300, price_final=300)
        s.add(order)
        s.commit()
        s.refresh(order)
        report = Report(reporter_id=reporter_id, target_user_id=driver_id, category=category,
                        order_id=order.id, status="new")
        s.add(report)
        s.commit()
        s.refresh(report)
        rid = report.id
    with Session(engine) as s:
        quality.pause_taxi(s, driver_id, hours=None, reason=quality.PAUSE_REASON_REVIEW)
    return rid


def test_подтвердить_и_оставить_не_открывает_курьерскую_дверь(client, user_factory):
    """Главное: после «подтвердить + оставить» дверь `under_severe_review` остаётся закрытой —
    ровно та проверка, на которой стоит и курьер, и посылка (courier.py:1064, parcels.py:142)."""
    drv = user_factory("N1Drv1", role=UserRole.driver)
    pax = user_factory("N1Pax1")
    admin = user_factory("N1Admin1", role=UserRole.admin)
    rid = _severe_report_pauses_driver(drv["id"], pax["id"])

    with Session(engine) as s:
        assert quality.under_severe_review(s, drv["id"]) is True, "контроль: пауза разбора стоит"

    r = client.post(f"/admin/reports/{rid}/resolve", headers=admin["auth"],
                    json={"resolution": "confirmed", "keep_pause": True})
    assert r.status_code == 200, r.text

    with Session(engine) as s:
        assert quality.under_severe_review(s, drv["id"]) is True, (
            "курьерская/посылочная дверь открылась сразу после ПОДТВЕРЖДЁННОГО опасного "
            "вождения — водитель в ту же минуту может брать платную доставку"
        )


def test_подтвердить_и_оставить_укорачивает_паузу_до_72_часов(client, user_factory):
    """Пауза не снимается вовсе («оставить» значит оставить), но и не остаётся вечной —
    переходит в честные quality_pause_hours (72ч) от момента решения."""
    drv = user_factory("N1Drv2", role=UserRole.driver)
    pax = user_factory("N1Pax2")
    admin = user_factory("N1Admin2", role=UserRole.admin)
    rid = _severe_report_pauses_driver(drv["id"], pax["id"])

    before = utcnow()
    r = client.post(f"/admin/reports/{rid}/resolve", headers=admin["auth"],
                    json={"resolution": "confirmed", "keep_pause": True})
    assert r.status_code == 200, r.text

    with Session(engine) as s:
        prof = s.exec(select(DriverProfile).where(DriverProfile.user_id == drv["id"])).first()
        assert prof.taxi_pause_reason == quality.PAUSE_REASON_REVIEW, (
            "причина паузы не должна меняться на 'reports' — иначе дверь откроется"
        )
        expected = before + timedelta(hours=quality.settings.quality_pause_hours)
        assert abs((prof.taxi_paused_until - expected).total_seconds()) < 30, (
            f"пауза должна стать ~72ч от решения, а не остаться вечной и не обнулиться: "
            f"{prof.taxi_paused_until}"
        )


def test_другая_открытая_тяжёлая_жалоба_не_даёт_укоротить_паузу(client, user_factory):
    """Если на того же водителя висит ВТОРАЯ, ещё не разобранная тяжёлая жалоба (B), «оставить»
    по первой (A) не должно укорачивать общую паузу — B всё ещё ждёт разбора человеком."""
    drv = user_factory("N1Drv3", role=UserRole.driver)
    pax_a = user_factory("N1PaxA3")
    pax_b = user_factory("N1PaxB3")
    admin = user_factory("N1Admin3", role=UserRole.admin)
    rid_a = _severe_report_pauses_driver(drv["id"], pax_a["id"], category="dangerous_driving")
    # Вторая тяжёлая жалоба (B) — ещё не разобрана.
    with Session(engine) as s:
        order_b = InstantOrder(passenger_id=pax_b["id"], driver_id=drv["id"], status=S.done,
                               price_estimate=300, price_final=300)
        s.add(order_b)
        s.commit()
        s.refresh(order_b)
        s.add(Report(reporter_id=pax_b["id"], target_user_id=drv["id"], category="kicked_out",
                    order_id=order_b.id, status="new"))
        s.commit()

    r = client.post(f"/admin/reports/{rid_a}/resolve", headers=admin["auth"],
                    json={"resolution": "confirmed", "keep_pause": True})
    assert r.status_code == 200, r.text

    with Session(engine) as s:
        prof = s.exec(select(DriverProfile).where(DriverProfile.user_id == drv["id"])).first()
        # Пауза «до разбора» (REVIEW_PAUSE_DAYS, т.е. годы вперёд) НЕ должна была укоротиться
        # до 72ч, пока жалоба B открыта.
        far_future = utcnow() + timedelta(days=365)
        assert prof.taxi_paused_until > far_future, (
            "паузу укоротили до 72ч, хотя вторая тяжёлая жалоба ещё не разобрана"
        )
        assert prof.taxi_pause_reason == quality.PAUSE_REASON_REVIEW


def test_подтвердить_и_оставить_не_присылает_ложное_пауза_снята(client, user_factory, monkeypatch):
    """Старый код звал unpause_taxi(), который шлёт «Такси снова доступно» — неправда, пауза
    остаётся.

    Б4 (повторное ревью): подменять ТОЛЬКО `app.routers.safety.push_notification` недостаточно
    — ложный пуш у `unpause_taxi` уходит через ЕГО СОБСТВЕННЫЙ импорт
    `from .services import push_notification` внутри `quality.py` (разные биндинги одного
    имени, `from import` их не связывает). С такой подменой тест прошёл бы и на старом,
    буквально ещё не исправленном коде — молча ничего не проверяя. Патчим оба модуля, которые
    реально умеют слать уведомление по ЭТОМУ пути."""
    import app.routers.safety as safety
    import app.quality as quality_mod

    calls = []

    def _capture(session, uid, kind, t1, t2, b1, b2, **kw):
        calls.append((t1, b1))

    monkeypatch.setattr(safety, "push_notification", _capture)
    monkeypatch.setattr(quality_mod, "push_notification", _capture)
    drv = user_factory("N1Drv4", role=UserRole.driver)
    pax = user_factory("N1Pax4")
    admin = user_factory("N1Admin4", role=UserRole.admin)
    rid = _severe_report_pauses_driver(drv["id"], pax["id"])

    r = client.post(f"/admin/reports/{rid}/resolve", headers=admin["auth"],
                    json={"resolution": "confirmed", "keep_pause": True})
    assert r.status_code == 200, r.text

    assert not any("снята" in (title + body).lower() or "асыҡ" in (title + body).lower()
                  for title, body in calls), (
        f"ушёл ложный пуш «пауза снята», хотя пауза осталась: {calls}"
    )


def test_более_длинную_ручную_паузу_админа_оставить_не_укорачивает(client, user_factory):
    """Контроль: если текущая пауза НЕ 'review' (например ручная 'admin' на год), «оставить»
    по НЕСВЯЗАННОЙ тяжёлой жалобе её вообще не трогает."""
    drv = user_factory("N1Drv5", role=UserRole.driver)
    pax = user_factory("N1Pax5")
    admin = user_factory("N1Admin5", role=UserRole.admin)
    # Админ сперва вручную ставит долгую паузу по совсем другому поводу.
    with Session(engine) as s:
        prof = DriverProfile(user_id=drv["id"], verified=True,
                             taxi_paused_until=utcnow() + timedelta(days=300),
                             taxi_pause_reason=quality.PAUSE_REASON_ADMIN)
        s.add(prof)
        s.commit()
    rid = _severe_report_pauses_driver(drv["id"], pax["id"])
    r = client.post(f"/admin/reports/{rid}/resolve", headers=admin["auth"],
                    json={"resolution": "confirmed", "keep_pause": True})
    assert r.status_code == 200, r.text

    with Session(engine) as s:
        prof = s.exec(select(DriverProfile).where(DriverProfile.user_id == drv["id"])).first()
        assert prof.taxi_pause_reason == quality.PAUSE_REASON_REVIEW
        assert prof.taxi_admin_paused_until > utcnow() + timedelta(days=200)
        assert quality.taxi_pause_until(s, drv["id"]) == prof.taxi_admin_paused_until
        assert quality.under_severe_review(s, drv["id"])
        future = utcnow() + timedelta(days=30)
        assert quality.taxi_pause_until(s, drv["id"], future) == prof.taxi_admin_paused_until
        assert not quality.under_severe_review(s, drv["id"], future)


def test_admin_pause_started_during_review_survives_rejection(client, user_factory, monkeypatch):
    drv = user_factory("NeonPauseDriver", role=UserRole.driver)
    pax = user_factory("NeonPausePassenger")
    admin = user_factory("NeonPauseAdmin", role=UserRole.admin)
    pushes = []
    monkeypatch.setattr(quality, "push_notification", lambda *args, **kwargs: pushes.append(args[3]))
    rid = _severe_report_pauses_driver(drv["id"], pax["id"])
    result = client.post(f"/admin/quality/{drv['id']}/pause", headers=admin["auth"], json={"hours": 720})
    assert result.status_code == 200
    assert result.json()["reason"] == quality.PAUSE_REASON_REVIEW
    with Session(engine) as s:
        prof = s.exec(select(DriverProfile).where(DriverProfile.user_id == drv["id"])).one()
        saved = prof.taxi_admin_paused_until
        assert saved is not None
        assert quality.under_severe_review(s, drv["id"])

    assert client.post(f"/admin/reports/{rid}/reject", headers=admin["auth"]).status_code == 200
    with Session(engine) as s:
        assert not quality.under_severe_review(s, drv["id"])
        assert quality.taxi_pause_until(s, drv["id"]) == saved
        assert quality.taxi_pause_until(s, drv["id"], saved) is None
        item = quality.restrictions_payload(s, s.get(User, drv["id"]))["items"][0]
        assert (item["reason"], item["until"]) == (quality.PAUSE_REASON_ADMIN, saved.isoformat())
    assert "Такси снова доступно" not in pushes

    assert client.post(f"/admin/quality/{drv['id']}/unpause", headers=admin["auth"]).status_code == 200
    with Session(engine) as s:
        assert quality.taxi_pause_until(s, drv["id"]) is None
    assert pushes.count("Такси снова доступно") == 1


def test_повторный_нарушитель_третья_жалоба_не_открывает_дверь(client, user_factory):
    """Б2 (повторное ревью, остаток N1): самый проблемный водитель — тот, у кого это уже
    ТРЕТЬЯ подтверждённая жалоба за 30 дней (`quality_pause_reports`) — не должен получить
    открытую курьерскую/посылочную дверь в ТОМ ЖЕ запросе, где админ его наказывает.

    Было: лестница (`quality.apply_ladder_after_resolve`) звалась ПОСЛЕ блока «оставить» и
    своим, чуть более поздним `now` переставляла reason на "reports" — `under_severe_review`
    (дверь курьера/посылки) в тот же момент становился `False`."""
    drv = user_factory("N1Drv6", role=UserRole.driver)
    pax1 = user_factory("N1Pax6a")
    pax2 = user_factory("N1Pax6b")
    pax3 = user_factory("N1Pax6c")
    admin = user_factory("N1Admin6", role=UserRole.admin)
    _ensure_profile(drv["id"])

    # Две ПРЕЖНИЕ подтверждённые жалобы (любая категория — лестница считает все resolved).
    for pax in (pax1, pax2):
        with Session(engine) as s:
            order = InstantOrder(passenger_id=pax["id"], driver_id=drv["id"],
                                 status=S.done, price_estimate=300, price_final=300)
            s.add(order)
            s.commit()
            s.refresh(order)
            rep = Report(reporter_id=pax["id"], target_user_id=drv["id"], category="rude",
                        order_id=order.id, status="resolved", resolved_at=utcnow())
            s.add(rep)
            s.commit()

    # Третья — ТЯЖЁЛАЯ, разбирается только что.
    rid = _severe_report_pauses_driver(drv["id"], pax3["id"], category="dangerous_driving")

    r = client.post(f"/admin/reports/{rid}/resolve", headers=admin["auth"],
                    json={"resolution": "confirmed", "keep_pause": True})
    assert r.status_code == 200, r.text

    with Session(engine) as s:
        assert quality.under_severe_review(s, drv["id"]) is True, (
            "третья подтверждённая жалоба за 30 дней открыла курьерскую/посылочную дверь "
            "самому проблемному водителю в том же запросе, где его наказали"
        )
        prof = s.exec(select(DriverProfile).where(DriverProfile.user_id == drv["id"])).first()
        assert prof.taxi_pause_reason == quality.PAUSE_REASON_REVIEW


def test_лестница_в_чужом_запросе_не_ослабляет_уже_идущую_review_паузу(
    client, user_factory, monkeypatch
):
    """Б2 (второй круг): лестница считает ЛЮБЫЕ resolved-жалобы за 30 дней, не только тяжёлые,
    и может сработать в запросе, который к текущему "review" вообще не относится. Сценарий:
    тяжёлая жалоба A подтверждена с «оставить» (пауза укорочена до 72ч от t0); позже, когда
    набегают СОВСЕМ ДРУГИЕ, НЕ тяжёлые жалобы (B, C — "rude"), резолв ТРЕТЬЕЙ из них на t1
    триггерит лестницу своим «сейчас+72ч», который к t1 уже обгоняет пока ещё действующую, но
    более старую паузу жалобы A — `pause_taxi` восстанавливает по времени совпадающие даты и
    заодно переписывает reason на "reports". Этот запрос НЕ тяжёлый (category="rude") — старый
    блок «оставить» (который смотрит только на r.category in SEVERE_CATEGORIES) в него даже не
    заходит, значит restore там работать не может: защита обязана жить на уровне самого вызова
    лестницы, а не внутри ветки «тяжёлая жалоба»."""
    drv = user_factory("N1Drv7", role=UserRole.driver)
    pax_a = user_factory("N1Pax7a")
    pax_b = user_factory("N1Pax7b")
    pax_c = user_factory("N1Pax7c")
    admin = user_factory("N1Admin7", role=UserRole.admin)
    _ensure_profile(drv["id"])

    t0 = utcnow()
    monkeypatch.setattr("app.routers.safety.utcnow", lambda: t0)
    monkeypatch.setattr("app.quality.utcnow", lambda: t0)
    rid_a = _severe_report_pauses_driver(drv["id"], pax_a["id"], category="dangerous_driving")
    r = client.post(f"/admin/reports/{rid_a}/resolve", headers=admin["auth"],
                    json={"resolution": "confirmed", "keep_pause": True})
    assert r.status_code == 200, r.text
    with Session(engine) as s:
        prof = s.exec(select(DriverProfile).where(DriverProfile.user_id == drv["id"])).first()
        assert prof.taxi_pause_reason == quality.PAUSE_REASON_REVIEW
        until_after_a = prof.taxi_paused_until

    def _make_report(pax, status="new"):
        with Session(engine) as s:
            order = InstantOrder(passenger_id=pax["id"], driver_id=drv["id"],
                                 status=S.done, price_estimate=300, price_final=300)
            s.add(order)
            s.commit()
            s.refresh(order)
            rep = Report(reporter_id=pax["id"], target_user_id=drv["id"], category="rude",
                        order_id=order.id, status=status,
                        resolved_at=(t0 if status == "resolved" else None))
            s.add(rep)
            s.commit()
            s.refresh(rep)
            return rep.id

    _make_report(pax_b, status="resolved")   # 2-я подтверждённая (не тяжёлая)
    rid_c = _make_report(pax_c, status="new")   # 3-я — разбирается ниже

    # Проходит заметное время: укороченная пауза A формально ещё активна (её until в будущем
    # относительно t0), но лестничные «t1 + 72ч» эту дату уже обгоняют.
    t1 = t0 + timedelta(hours=1)
    monkeypatch.setattr("app.routers.safety.utcnow", lambda: t1)
    monkeypatch.setattr("app.quality.utcnow", lambda: t1)
    r = client.post(f"/admin/reports/{rid_c}/resolve", headers=admin["auth"],
                    json={"resolution": "confirmed"})   # обычная жалоба, keep_pause не при чём
    assert r.status_code == 200, r.text

    with Session(engine) as s:
        assert quality.under_severe_review(s, drv["id"]) is True, (
            "резолв ПОСТОРОННЕЙ, не тяжёлой жалобы (третьей за 30 дней) триггернул лестницу "
            "и переставил причину уже идущей паузы на 'reports' — курьерская/посылочная дверь "
            "открылась самому проблемному водителю, хотя его тяжёлая жалоба всё ещё в силе"
        )
        prof = s.exec(select(DriverProfile).where(DriverProfile.user_id == drv["id"])).first()
        assert prof.taxi_pause_reason == quality.PAUSE_REASON_REVIEW
        assert prof.taxi_paused_until >= until_after_a


def test_третья_тяжёлая_жалоба_обычной_кнопкой_ставит_лестничные_72_часа(client, user_factory):
    """Ревью 12.10 (регрессия круга 3): у водителя уже две подтверждённые жалобы за 30 дней,
    админ подтверждает третью — тяжёлую — ОБЫЧНОЙ кнопкой «Подтвердить» (keep_pause=false,
    `SecondaryScreens.kt`). Лестница обязана поставить паузу такси на 72 часа.

    Было (круг 3): лестница звалась ДО снятия паузы разбора, и `maybe_release_review_pause`
    тут же стирала только что поставленные 72 часа — самый проблемный водитель получал «пауза
    72 ч», а следом «Такси снова доступно». В main (до обхода) лестница шла последней."""
    drv = user_factory("N1Drv8", role=UserRole.driver)
    pax1 = user_factory("N1Pax8a")
    pax2 = user_factory("N1Pax8b")
    pax3 = user_factory("N1Pax8c")
    admin = user_factory("N1Admin8", role=UserRole.admin)
    _ensure_profile(drv["id"])

    for pax in (pax1, pax2):
        with Session(engine) as s:
            order = InstantOrder(passenger_id=pax["id"], driver_id=drv["id"],
                                 status=S.done, price_estimate=300, price_final=300)
            s.add(order)
            s.commit()
            s.refresh(order)
            s.add(Report(reporter_id=pax["id"], target_user_id=drv["id"], category="rude",
                         order_id=order.id, status="resolved", resolved_at=utcnow()))
            s.commit()

    rid = _severe_report_pauses_driver(drv["id"], pax3["id"], category="dangerous_driving")

    r = client.post(f"/admin/reports/{rid}/resolve", headers=admin["auth"],
                    json={"resolution": "confirmed", "keep_pause": False})
    assert r.status_code == 200, r.text

    with Session(engine) as s:
        prof = s.exec(select(DriverProfile).where(DriverProfile.user_id == drv["id"])).first()
        assert prof.taxi_paused_until is not None and \
            prof.taxi_paused_until > utcnow() + timedelta(hours=70), (
                "третья подтверждённая жалоба за 30 дней сняла водителя с паузы вместо 72 часов: "
                f"until={prof.taxi_paused_until} reason={prof.taxi_pause_reason}"
            )


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires isolated PostgreSQL row locks")
@pytest.mark.parametrize("admin_first", [True, False])
def test_manual_pause_survives_parallel_review_release(client, user_factory, monkeypatch, admin_first):
    drv = user_factory("PauseLockDriver", role=UserRole.driver)
    cutoff = utcnow()
    with Session(engine) as s:
        s.add(DriverProfile(user_id=drv["id"], verified=True))
        s.commit()
    monkeypatch.setattr(quality, "push_notification", lambda *args, **kwargs: None)
    with Session(engine) as s:
        quality.pause_taxi(s, drv["id"], reason=quality.PAUSE_REASON_REVIEW, now=cutoff)
    ready = Barrier(2)

    def apply(admin_action, first):
        with Session(engine) as s:
            s.execute(text("SET LOCAL lock_timeout = '5s'"))
            s.execute(text("SET LOCAL statement_timeout = '8s'"))
            if first:
                s.exec(select(DriverProfile).where(DriverProfile.user_id == drv["id"]).with_for_update()).one()
            ready.wait(timeout=5)
            if admin_action:
                quality.pause_taxi(s, drv["id"], hours=720, reason=quality.PAUSE_REASON_ADMIN, now=cutoff)
            else:
                quality.maybe_release_review_pause(s, drv["id"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(apply, admin_first, True)
        second = pool.submit(apply, not admin_first, False)
        first.result(timeout=12)
        second.result(timeout=12)
    with Session(engine) as s:
        assert not quality.under_severe_review(s, drv["id"], now=cutoff)
        assert quality.taxi_pause_until(s, drv["id"], now=cutoff) == cutoff + timedelta(hours=720)
