"""Файлы в docs/ могут одновременно использоваться в нескольких заявках владельца."""

import os
from collections.abc import Iterable

from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from .errors import herr
from .logs import log
from .models import CourierApplication, DriverProfile, TaxiApplication
from .security import lock_refresh_user
from .storage import StorageError, get_storage


def doc_name_from_url(url: str | None) -> str:
    value = (url or "").strip().split("?", 1)[0].split("#", 1)[0].rstrip("/")
    return os.path.basename(value)


def lock_doc_owner(session: Session, user_id: int) -> None:
    if lock_refresh_user(session, user_id, no_key_update=True) is None:
        raise herr(401, "Сессия устарела. Войди заново.", "Сессия иҫкергән. Яңынан ин.")


def _application_doc_names(session: Session, user_id: int) -> set[str]:
    taxi_docs = session.exec(select(
        TaxiApplication.permit_photo_url, TaxiApplication.osago_url, TaxiApplication.osgop_url,
        TaxiApplication.selfie_url, TaxiApplication.criminal_record_url,
    ).where(TaxiApplication.user_id == user_id)).all()
    courier_selfies = session.exec(select(CourierApplication.selfie_url)
                                   .where(CourierApplication.user_id == user_id)).all()
    names = {doc_name_from_url(url).casefold() for row in taxi_docs for url in row if url}
    names.update(doc_name_from_url(url).casefold() for url in courier_selfies if url)
    return names


def require_driver_docs_removable(session: Session, user_id: int, urls: Iterable[str | None]) -> None:
    """Явный отзыв документов не отнимает файлы у другой заявки."""
    used = _application_doc_names(session, user_id)
    storage = get_storage()
    prefix = f"{user_id}_"
    try:
        for url in urls:
            name = doc_name_from_url(url)
            if not name or name in (".", ".."):
                continue
            # Старое имя могло указывать на объект в корне хранилища.
            stored_as_doc = storage.exists(f"docs/{name}")
            if not stored_as_doc and not storage.exists(name):
                continue
            if name.casefold() in used:
                raise herr(409, "Фото используется в другой заявке. Сначала замени его там.",
                           "Фото башҡа ғаризала ҡулланыла. Тәүҙә уны шунда алмаштыр.")
            if not (stored_as_doc and name.startswith(prefix)):
                raise herr(409, "Не удалось подтвердить, что старое фото принадлежит тебе. Обратись в поддержку.",
                           "Иҫке фотоның һиңә ҡарағанын раҫлап булманы. Ярҙәм хеҙмәтенә мөрәжәғәт ит.")
    except (OSError, StorageError):
        raise herr(503, "Хранилище документов временно недоступно. Попробуй позже.",
                   "Документтар һаҡлағысы ваҡытлыса эшләмәй. Һуңыраҡ ҡабатлап ҡара.") from None


def drop_unreferenced_docs(session: Session, user_id: int, previous_urls: Iterable[str | None]) -> None:
    """После commit перечитываем ссылки под тем же замком, что держат при привязке."""
    prefix = f"{user_id}_"
    previous = {name.casefold(): name for url in previous_urls
                if (name := doc_name_from_url(url)).startswith(prefix)}
    if not previous:
        return
    try:
        if lock_refresh_user(session, user_id, no_key_update=True) is None:
            return
        driver_docs = session.exec(select(DriverProfile.license_url, DriverProfile.car_photo_url)
                                   .where(DriverProfile.user_id == user_id)).all()
        used = _application_doc_names(session, user_id)
        used.update(doc_name_from_url(url).casefold() for row in driver_docs for url in row if url)
        for name, original in previous.items():
            if name not in used:
                try:
                    get_storage().delete(f"docs/{original}")
                except Exception:  # noqa: BLE001 — документы уже сохранены
                    log.warning("Не удалось удалить заменённый файл документа")
    except SQLAlchemyError:
        # При недоступной проверке файл безопаснее сохранить.
        pass
    finally:
        session.rollback()
