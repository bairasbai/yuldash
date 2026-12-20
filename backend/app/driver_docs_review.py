"""Связь ручного решения с той карточкой водителя, которую видел модератор."""
import hashlib
import json

from sqlmodel import Session, select

from .errors import herr
from .models import DriverProfile, User
from .services import driver_docs_complete


def driver_review_version(user: User, profile: DriverProfile, *, gender_verified: bool | None = None) -> str:
    review = profile.model_dump(mode="json", include={
        "license_url", "car_photo_url", "verify_submitted_at",
        "car_make", "car_model", "car_color", "car_plate", "seats",
        "autocheck_result", "autocheck_score", "autocheck_data",
    })
    confirmed = profile.gender_verified if gender_verified is None else gender_verified
    facts = json.dumps([user.id, user.gender or "", confirmed, review], sort_keys=True, separators=(",", ":"))
    # 32 символа вместе с командой и ID помещаются в callback_data Telegram.
    return hashlib.sha256(facts.encode()).hexdigest()[:32]


def require_driver_review(
    session: Session, user_id: int, version: str | None, *,
    approve: bool, gender_verified: bool | None = None,
) -> tuple[User, DriverProfile, bool]:
    """Вернуть заблокированную подачу и признак, что решение нужно сохранить."""
    target = session.exec(select(User).where(User.id == user_id)
                          .with_for_update(key_share=True)
                          .execution_options(populate_existing=True)).first()
    if not target:
        raise herr(404, "Пользователь не найден", "Ҡулланыусы табылманы")
    profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == user_id)
                           .with_for_update().execution_options(populate_existing=True)).first()
    if profile and profile.docs_status == "car_changed":
        raise herr(409, "Дождись нового фото машины", "Машинаның яңы фотоһын көт")
    if not version:
        raise herr(409, "Открой актуальную очередь в обновлённом Юлдаше.",
                   "Яңыртылған Юлдашта ағымдағы сиратты ас.", code="driver_review_version_required")
    if not profile:
        raise herr(409, "Заявки больше нет. Обнови список.", "Ғариза юҡ инде. Исемлекте яңырт.",
                   code="driver_review_stale")
    current_version = driver_review_version(target, profile)
    if version != current_version:
        # После решения отметка могла поменяться. Снимок с её прежним значением
        # годится только для проверки точного повтора уже записанного вердикта.
        previous_version = None if profile.docs_status == "pending" else driver_review_version(
            target, profile, gender_verified=not profile.gender_verified,
        )
        if version != previous_version:
            raise herr(409, "Заявка изменилась. Обнови список и проверь документы снова.",
                       "Ғариза үҙгәрҙе. Исемлекте яңырт һәм документтарҙы ҡабат тикшер.",
                       code="driver_review_stale")
    if approve and not driver_docs_complete(profile):
        raise herr(409, "Дождись фото прав и машины", "Права һәм машина фотоһын көт")
    if profile.docs_status == "pending":
        return target, profile, True
    matching_verdict = profile.docs_status == ("verified" if approve else "rejected") and target.verified == approve
    expected_gender = profile.gender_verified
    if not approve:
        expected_gender = False
    elif gender_verified is not None:
        expected_gender = gender_verified and (target.gender or "") in ("female", "male")
    if matching_verdict and profile.gender_verified == expected_gender:
        return target, profile, False
    raise herr(409, "По этой заявке уже приняли решение. Обнови список.",
               "Был ғариза буйынса ҡарар ҡабул ителгән. Исемлекте яңырт.",
               code="driver_review_closed")
