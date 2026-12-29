"""⚖️ Разбор жалобы не может зависеть от того, ответит ли обвинённый (волна 175).

Как устроен спор: человек жалуется, обвинённому уходит приглашение объясниться, дело ждёт
его версию (`awaiting_response`), и только потом попадает к человеку-разбирающему.

Право на защиту — правильная и сознательная часть протокола: односторонний разбор в райцентре,
где все знают друг друга, ломает жизнь быстрее, чем сама жалоба. Но у ожидания не было конца.

Проба: женщина пожаловалась на водителя, тот просто не отвечает — через месяц дело всё ещё
висит в «ждём объяснения». Никакой робот его не двигает, админ в очереди разбора его не видит,
«Надёжность» водителя не меняется. Молчание оказалось лучшей стратегией для того, на кого
пожаловались, а заявительница ждёт разбора, которого не будет.

Теперь у ожидания есть срок. Дело, где обвинённый молчит дольше `RESPONSE_DAYS`, само уходит
к человеку — с пометкой, что версия второй стороны не поступила. Право на защиту при этом
не отнимается: ответить можно и на разборе (`under_review` открыт для объяснений), просто
теперь молчание больше не останавливает дело.

Живёт рядом с зимним протоколом и эскалацией непринятого SOS, в общем ночном роботе
(`taxi_worker.run_once`): то, от чего зависит справедливость, не должно зависеть от того,
открыл ли кто-то экран.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import case, update
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from .models import Incident
from .rideshare_child_restraint import INCIDENT_TYPE as CHILD_RESTRAINT_INCIDENT
from .timeutil import utcnow

log = logging.getLogger("yuldash")

#: Сколько ждём версию обвинённого. Три дня — человек успевает увидеть уведомление, подумать
#: и написать спокойно, даже если он в дороге или в вахте. Больше — заявитель начинает думать,
#: что его жалобу просто выбросили.
RESPONSE_DAYS = 3


def escalate_silent_incidents(session: Session, dry_run: bool = False) -> list[int]:
    """Перевести просроченные жалобы на разбор и записать уведомления в той же транзакции."""
    from .services import send_recorded_notification, stage_notification

    threshold = utcnow() - timedelta(days=RESPONSE_DAYS)
    eligible = (Incident.status == "awaiting_response", Incident.created_at <= threshold)
    candidates = list(session.exec(select(Incident.id).where(*eligible)).all())
    if dry_run:
        return candidates

    escalated: list[int] = []
    for incident_id in candidates:
        try:
            changed = session.execute(
                update(Incident).where(Incident.id == incident_id, *eligible)
                .values(
                    status="under_review",
                    child_restraint_revision=Incident.child_restraint_revision + case(
                        (Incident.type == CHILD_RESTRAINT_INCIDENT, 1), else_=0,
                    ),
                ).returning(Incident.reporter_id, Incident.respondent_id)
                .execution_options(synchronize_session=False)
            ).one_or_none()
            if changed is None:
                session.rollback()
                continue

            reporter_id, respondent_id = changed
            notices = []
            if reporter_id is not None:
                notices.append(stage_notification(
                    session, reporter_id, "safety",
                    "Разбор начался", "Тикшереү башланды",
                    "Вторая сторона не ответила за три дня — дело ушло на разбор к человеку.",
                    "Икенсе яҡ өс көн эсендә яуап бирмәне — эш кеше ҡарауына китте.",
                    ref_kind="incident", ref_id=incident_id,
                ))
            if respondent_id is not None:
                notices.append(stage_notification(
                    session, respondent_id, "safety",
                    "Дело ушло на разбор", "Эш ҡарауға китте",
                    "Твоя версия не поступила за три дня. Разбор начался, но объясниться ещё можно — это учтут.",
                    "Һинең версияң өс көн эсендә килмәне. Тикшереү башланды, әммә аңлатырға әле мөмкин — быны иҫәпкә алалар.",
                    ref_kind="incident", ref_id=incident_id,
                ))
            session.commit()
        except SQLAlchemyError as error:
            session.rollback()
            log.warning("[incident_escalate] transaction failed inc=%s: %s", incident_id, type(error).__name__)
            continue

        escalated.append(incident_id)
        for note in notices:
            send_recorded_notification(session, note)
            # Закрыть транзакцию доставки, в том числе после сбоя чтения, до второго адресата.
            session.rollback()

    if escalated:
        log.info("[incident_escalate] на разбор ушло дел: %s", len(escalated))
    return escalated
