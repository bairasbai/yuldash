import hashlib
import hmac
import re
import secrets
import string
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import jwt, JWTError
from sqlalchemy import delete, update
from sqlmodel import Session, select

from .config import settings
from .db import get_session
from .errors import herr
from .logs import log
from .models import AuthSession, RefreshToken, User, UserRole, WebPushSubscription
from .timeutil import utcnow

# Человеку всё равно, какое именно поле протухло, — результат один: «войди заново». Один текст
# на разные внутренние причины экономит черновые башкирские переводы и не плодит жаргон вроде
# «Refresh-токен» на экране (независимое ревью leaf-2.1, правило тона §9 CLAUDE.md: человеческий
# язык, не термины реализации).
_SESSION_STALE_RU = "Сессия устарела. Войди заново."
_SESSION_STALE_BA = "Сессия иҫкергән. Яңынан ин."


def telegram_login_required(*, code: str = "telegram_step_up_required") -> HTTPException:
    return herr(403, "Для доступа администратора войди через Telegram.",
                "Администратор булараҡ инеү өсөн Telegram аша ин.",
                code=code)


class _BilingualBearer(HTTPBearer):
    """401 с двуязычным detail и `WWW-Authenticate: Bearer` НЕЗАВИСИМО от версии FastAPI.

    Независимое ревью (пункт «в», leaf-2.1): установленный `HTTPBearer(auto_error=True)` сам
    бросает исключение, когда заголовка нет или схема не Bearer, — на одних версиях FastAPI это
    401 "Not authenticated" (англ., без `herr`), на старых 403. `bearer` объявлен здесь же, в
    зоне этого листа, — чинить можно и нужно тут, а не заводить задачу «на потом».

    Для клиентов (Android/PWA) ничего не меняется по смыслу: оба решают, что делать, по КОДУ
    ответа и при 401 не читают `detail` (см. карточку) — 401 для них уже значит «нет сессии».
    Фиксируем именно 401 и добавляем стандартный заголовок (RFC 7235), чтобы это не зависело
    от установленной на сервере версии пакета.
    """

    async def __call__(self, request: Request) -> Optional[HTTPAuthorizationCredentials]:
        try:
            return await super().__call__(request)
        except HTTPException:
            raise HTTPException(
                status_code=401,
                detail={"ru": _SESSION_STALE_RU, "ba": _SESSION_STALE_BA},
                headers={"WWW-Authenticate": "Bearer"},
            )


bearer = _BilingualBearer(auto_error=True)
bearer_optional = HTTPBearer(auto_error=False)   # для публичных списков: токен есть → знаем юзера, нет → аноним

# Telegram-плейсхолдер tg<id>: ставится при входе, пока юзер не поделился реальным
# номером. Реальный номер обязателен (безопасность / защита от мошенников).
_TG_PLACEHOLDER_RE = re.compile(r"^tg\d+$")


def is_placeholder_phone(phone) -> bool:
    """True, если номер ещё не задан или это Telegram-плейсхолдер tg<id> (не реальный)."""
    return not phone or bool(_TG_PLACEHOLDER_RE.match(phone))


SMS_PHONE_RE = re.compile(r"^\+?\d{10,15}$")  # 10–15 цифр и необязательный ведущий плюс
_FORMATTED_PHONE_RE = re.compile(r"\+?[0-9() .\u00a0\u202f-]+")


def normalize_phone(raw) -> str:
    """Один номер — одна запись, как бы человек его ни набрал.

    Зачем. Вход искал пользователя по строке ТОЧНО как введено: `User.phone == body.phone`.
    Значит «+79991234567», «79991234567», «89991234567» и «+7 999 123-45-67» — четыре РАЗНЫХ
    аккаунта одного человека. У каждого своя история поездок, свой рейтинг, свои документы
    водителя, свой кошелёк и свои доверенные контакты. Заметить это человек может только по
    тому, что «всё пропало», а восстановить — никак: он не знает, каким написанием заходил.

    Хуже того, это обходило наказания: водителю поставили паузу в «Справедливости» — он
    заходит с восьмёрки вместо плюс-семи и получает чистый аккаунт. Барьер по устройству
    (`guard_device_not_banned`) остаётся, но он про устройство, а не про человека.

    Правила (Россия/Башкортостан — наши номера):
      8XXXXXXXXXX и 7XXXXXXXXXX → +7XXXXXXXXXX,  9XXXXXXXXX → +79XXXXXXXXX.
    Иностранные номера не трогаем сверх очистки: угадывать чужой план нумерации нельзя.
    Telegram-плейсхолдер `tg<id>` и пустое значение возвращаем как есть — это не телефон.
    """
    s = (raw or "").strip()
    if not s or _TG_PLACEHOLDER_RE.match(s):
        return s
    plus = s.startswith("+")
    digits = re.sub(r"\D", "", s)
    if not digits:
        return s
    if len(digits) == 11 and digits[0] in ("7", "8"):
        return "+7" + digits[1:]
    if len(digits) == 10 and digits[0] == "9":
        return "+7" + digits
    # Всё остальное — только чистим разделители, форму сохраняем.
    return ("+" if plus else "") + digits


def normalize_guardian_phone(raw: str) -> str | None:
    """Проверяет номер взрослого и сохраняет явно введённый международный код."""
    raw = raw.strip()
    if not _FORMATTED_PHONE_RE.fullmatch(raw):
        return None
    phone = "+" + re.sub(r"\D", "", raw) if raw.startswith("+") else normalize_phone(raw)
    return phone if SMS_PHONE_RE.fullmatch(phone) else None


def _validate_auth_proof(method: str, auth_time: Optional[datetime], review_session: bool) -> None:
    if method == "legacy" and auth_time is None:
        return
    if (review_session or method not in ("sms", "telegram") or auth_time is None
            or auth_time.tzinfo is not None or auth_time > utcnow()):
        raise herr(401, _SESSION_STALE_RU, _SESSION_STALE_BA)


def make_token(user_id: int, *, issued_after=None, review_session: bool = False,
               auth_session: Optional[AuthSession] = None, auth_method: str = "legacy",
               auth_time: Optional[datetime] = None, auth_epoch: int = 0) -> str:
    """Короткоживущий access-токен (JWT)."""
    _validate_auth_proof(auth_method, auth_time, review_session)
    now = utcnow()
    if issued_after is not None and now <= issued_after:
        # Logout отзывает всё с iat <= tokens_valid_from. Часы могут вернуть тот же момент
        # при немедленном повторном входе, поэтому новый токен ставим строго за границей.
        now = issued_after + timedelta(microseconds=1)
    exp = now + timedelta(minutes=settings.access_expire_min)
    # iat — момент выпуска (с дробными секундами). По нему отсекаем токены, выпущенные
    # ≤ tokens_valid_from (logout). От гонки login→logout→login в одной миллисекунде
    # (часы Windows дают одинаковое значение соседним вызовам) защищает явная выдача
    # строго после сохранённой границы + нестрогое сравнение в _token_revoked.
    payload = {"sub": str(user_id), "iat": now.timestamp(), "exp": exp, "auth_epoch": auth_epoch}
    if auth_time is not None:
        payload["amr"] = auth_method
        payload["auth_time"] = int(auth_time.replace(tzinfo=timezone.utc).timestamp())
    if auth_session is not None:
        payload["sid"] = auth_session.id
        auth_session.access_expires_at = max(auth_session.access_expires_at, exp)
    if review_session:
        # Фикс-код стора подтверждает только пассажирскую сессию, не будущую роль.
        payload["review_session"] = True
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def _hash_refresh(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


_REVIEW_REFRESH_PREFIX = "review."


def _new_auth_session(session: Session, user_id: int) -> AuthSession:
    login = AuthSession(id=secrets.token_hex(32), user_id=user_id)
    session.add(login)
    session.flush()
    return login


def _active_auth_session(session: Session, user_id: int, session_id: str) -> Optional[AuthSession]:
    login = session.get(AuthSession, session_id, populate_existing=True)
    if login and login.user_id == user_id and login.revoked_at is None:
        return login
    return None


def _session_pair(session: Session, user: User, login: AuthSession, refresh: str, review_session: bool,
                  *, auth_method: str, auth_time: Optional[datetime]) -> dict:
    # A stable ticket is reproducible after a lost rotation reply. Persist its hash so
    # already issued tickets keep working if the JWT signing key is changed later.
    mac = hmac.new(settings.jwt_secret.encode(), b"auth-session-logout-v1\x00" + login.id.encode(),
                   hashlib.sha256).hexdigest()
    ticket = f"{login.id}.{mac}"
    digest = hashlib.sha256(ticket.encode()).hexdigest()
    if digest not in login.logout_hashes:
        login.logout_hashes = [*login.logout_hashes, digest]
    access = make_token(user.id, issued_after=user.tokens_valid_from, review_session=review_session,
                        auth_session=login, auth_method=auth_method, auth_time=auth_time, auth_epoch=user.auth_epoch)
    session.add(login)
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "bearer",
        "session_id": login.id,
        "logout_token": ticket,
    }


def issue_tokens(session: Session, user_id: int, *, refresh_raw: Optional[str] = None,
                 review_session: bool = False, auth_session_id: Optional[str] = None,
                 auth_method: str = "legacy", auth_time: Optional[datetime] = None) -> dict:
    """Выдать пару access+refresh. Refresh — непрозрачный, в БД лежит ХЕШ.

    Граница последнего logout остаётся навсегда: иначе новый вход оживит все старые
    access-токены. Новую пару выпускаем строго после этой границы."""
    _validate_auth_proof(auth_method, auth_time, review_session)
    user = lock_refresh_user(session, user_id)
    if user is None or (review_session and user.role != UserRole.passenger):
        raise herr(401, "Не получилось продлить вход. Войди заново.",
                   "Инеүҙе оҙайтып булманы. Яңынан ин.")
    if user.role == UserRole.admin and auth_method != "telegram":
        raise telegram_login_required(code="admin_login_telegram_only")
    login = (_active_auth_session(session, user_id, auth_session_id) if auth_session_id
             else _new_auth_session(session, user_id))
    if login is None:
        raise herr(401, _SESSION_STALE_RU, _SESSION_STALE_BA)
    user.last_seen_at = utcnow()
    session.add(user)
    raw = refresh_raw if refresh_raw is not None else secrets.token_urlsafe(48)
    if review_session and not raw.startswith(_REVIEW_REFRESH_PREFIX):
        # Полный непрозрачный raw, включая scope, хэшируется ниже. Удаление/добавление
        # префикса клиентом не найдёт исходную запись; отдельная колонка не нужна.
        raw = _REVIEW_REFRESH_PREFIX + raw
    session.add(RefreshToken(
        user_id=user_id, token_hash=_hash_refresh(raw), auth_session_id=login.id,
        auth_method=auth_method, auth_time=auth_time, auth_epoch=user.auth_epoch,
        expires_at=utcnow() + timedelta(days=settings.refresh_expire_days),
    ))
    pair = _session_pair(session, user, login, raw, review_session,
                         auth_method=auth_method, auth_time=auth_time)
    session.commit()
    return pair


REFRESH_RECOVERY_SECONDS = 120


def lock_refresh_user(session: Session, user_id: int, *, no_key_update: bool = False) -> Optional[User]:
    """One lock order for rotation/recovery/logout: User, then RefreshToken.

    SQLite ignores FOR UPDATE. A no-op write obtains its writer lock before any
    authorization state is read; PostgreSQL uses the row lock instead.
    """
    if session.get_bind().dialect.name == 'sqlite':
        session.execute(update(User).where(User.id == user_id).values(last_seen_at=User.last_seen_at))
    return session.exec(select(User).where(User.id == user_id).with_for_update(key_share=no_key_update)
                        .execution_options(populate_existing=True)).first()


def _recovery_token(raw: str, rotation_id: str) -> str:
    message = b'refresh-recovery-v1\0' + raw.encode() + b'\0' + rotation_id.encode()
    child = hmac.new(settings.jwt_secret.encode(), message, hashlib.sha256).hexdigest()
    return _REVIEW_REFRESH_PREFIX + child if raw.startswith(_REVIEW_REFRESH_PREFIX) else child


def rotate_refresh(session: Session, raw: str, rotation_id: Optional[str] = None) -> dict:
    """Ротация одноразовая; тот же секрет попытки восстанавливает её результат 120с."""
    if rotation_id is not None and (
        not isinstance(rotation_id, str) or re.fullmatch(r'[0-9a-f]{64}', rotation_id) is None
    ):
        raise herr(422, "Не получилось продлить вход. Войди заново.",
                   "Инеүҙе оҙайтып булманы. Яңынан ин.")
    owner_id = session.exec(select(RefreshToken.user_id).where(
        RefreshToken.token_hash == _hash_refresh(raw))).first()
    if owner_id is None:
        raise herr(401, "Не получилось продлить вход. Войди заново.",
                   "Инеүҙе оҙайтып булманы. Яңынан ин.")
    owner = lock_refresh_user(session, owner_id)
    rt = session.exec(
        select(RefreshToken).where(RefreshToken.token_hash == _hash_refresh(raw)).with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    now = utcnow()
    # Scope берём только после поиска по хэшу ПОЛНОГО предъявленного токена.
    review_session = raw.startswith(_REVIEW_REFRESH_PREFIX)
    if (not owner or not rt or rt.expires_at <= now
            or (review_session and owner.role != UserRole.passenger)):
        raise herr(401, "Не получилось продлить вход. Войди заново.",
                   "Инеүҙе оҙайтып булманы. Яңынан ин.")
    if rt.auth_epoch != owner.auth_epoch or (owner.role == UserRole.admin and rt.auth_method != "telegram"):
        raise herr(401, _SESSION_STALE_RU, _SESSION_STALE_BA)
    _validate_auth_proof(rt.auth_method, rt.auth_time, review_session)
    if rt.auth_time is not None and rt.auth_session_id is None:
        raise herr(401, _SESSION_STALE_RU, _SESSION_STALE_BA)
    # Бан устройства — вторая половина проверки (волна 204). Первая стоит в роутере и читает
    # заголовок `X-Device-Id`; но заголовок шлёт КЛИЕНТ, и забаненному достаточно перестать
    # его слать. Поэтому смотрим ещё и на аппарат, который сервер запомнил сам при входе
    # (`User.last_device_id` — по нему же он предупреждает о входе с нового устройства).
    #
    # Бан остаётся баном АППАРАТА, а не человека: пересел на чистый телефон, вошёл заново —
    # запомненное устройство сменилось, и продление снова работает. Пожизненной блокировки
    # человека тут никто не вводил.
    from .antifraud import guard_device_not_banned   # локальный импорт: без цикла на старте
    guard_device_not_banned(session, owner.last_device_id)
    if rt.revoked:
        # has_rotation_history: ТОЛЬКО токен, сожжённый НАСТОЯЩЕЙ ротацией (его кто-то успешно
        # продлил), несёт rotated_at. Logout/revoke_all_refresh его НЕ ставит (повторное
        # независимое ревью leaf-2.1, Н-1) — значит простой «вышел → вошёл заново на этом же
        # устройстве → продление СОВСЕМ ДРУГОГО, honest-устройства тем же (ещё не ротированным)
        # токеном» раньше ошибочно считался кражей: у такого токена rotated_at всегда None,
        # а предыдущая версия трактовала None как «окно давно закрыто». Итог — чужая НОВАЯ сессия
        # гасла, человеку уходили push+SMS «подозрительная попытка» на пустом месте.
        has_rotation_history = rt.rotated_at is not None
        outside_window = (has_rotation_history
                          and not 0 <= (now - rt.rotated_at).total_seconds() <= REFRESH_RECOVERY_SECONDS)
        nonce_mismatch = (rotation_id is None or rt.rotation_id_hash is None
                          or not hmac.compare_digest(rt.rotation_id_hash, _hash_refresh(rotation_id)))
        if nonce_mismatch or outside_window:
            # Б-3 (независимое ревью leaf-2.1, уточнено повторным ревью Н-1). Сигнал кражи —
            # ТОЛЬКО когда ОДНОВРЕМЕННО: токен имеет историю настоящей ротации; предъявленный
            # rotation_id НЕ совпадает с тем, что сохранён при этой ротации; и мы уже вне
            # 120-секундного окна. Три условия вместе исключают:
            #   • logout/обычный повтор без истории ротации (has_rotation_history=False) —
            #     самый частый случай, не кража;
            #   • честную гонку двух запросов ОДНОГО клиента ВНУТРИ окна (nonce не совпал, но
            #     outside_window=False — см. `test_parallel_recovery_intents_have_one_child[False]`,
            #     реальная параллельная гонка на PostgreSQL);
            #   • потерянный ответ с повтором ТЕМ ЖЕ (верным) нонсом ПОЗЖЕ окна (nonce_mismatch=
            #     False — просто разрешения ждать было уже недостаточно, не чужая попытка).
            # Только когда нонс ЧУЖОЙ и окно уже закрыто — это RFC 9700 §4.14.2: кто-то предъявляет
            # токен, рождённый не в этом запросе, спустя заметное время. Раньше это просто
            # отвечало 401 — а украденный токен-наследник, если вор продлил его раньше хозяина,
            # жил дальше все REFRESH_EXPIRE_DAYS (90 дней). Гасим ВСЮ семью сессий человека.
            #
            # already_alarmed: та же кража, предъявленная ПОВТОРНО (тем же самым, уже учтённым
            # токеном), не шлёт тревогу снова — иначе любой старый сожжённый токен становится
            # бесплатным рубильником «вынести человека отовсюду» на бесконечном повторе (DoS,
            # Н-1). Семейный отзыв уже двигает tokens_valid_from ВПЕРЁД этого rotated_at — если
            # к моменту повтора граница уже там или позже, инцидент этим же отзывом уже закрыт
            # (в том числе более поздним обычным logout, не только нашей же тревогой).
            already_alarmed = (has_rotation_history and owner.tokens_valid_from is not None
                               and owner.tokens_valid_from >= rt.rotated_at)
            if has_rotation_history and nonce_mismatch and outside_window and not already_alarmed:
                _revoke_family_on_reuse(session, owner)
            raise herr(401, "Не получилось продлить вход. Войди заново.",
                   "Инеүҙе оҙайтып булманы. Яңынан ин.")
        child_raw = _recovery_token(raw, rotation_id)
        child = session.exec(select(RefreshToken).where(
            RefreshToken.token_hash == _hash_refresh(child_raw)).with_for_update()
            .execution_options(populate_existing=True)).first()
        if (not child or child.user_id != owner.id or child.revoked or child.expires_at <= now
                or (owner.tokens_valid_from is not None and rt.rotated_at <= owner.tokens_valid_from)):
            raise herr(401, "Не получилось продлить вход. Войди заново.",
                   "Инеүҙе оҙайтып булманы. Яңынан ин.")
        if (child.auth_epoch != owner.auth_epoch
                or (rt.auth_session_id and rt.auth_session_id != child.auth_session_id)
                or (rt.auth_method, rt.auth_time) != (child.auth_method, child.auth_time)):
            raise herr(401, _SESSION_STALE_RU, _SESSION_STALE_BA)
        try:
            login = (_active_auth_session(session, owner.id, child.auth_session_id) if child.auth_session_id
                     else _new_auth_session(session, owner.id))
            if login is None:
                raise herr(401, _SESSION_STALE_RU, _SESSION_STALE_BA)
            # A valid replay of a pair issued before migration may bind the old rows.
            # Token expiry and the original rotation timestamp stay intact.
            if rt.auth_session_id is None:
                rt.auth_session_id = child.auth_session_id = login.id
                session.add(rt)
                session.add(child)
            pair = _session_pair(session, owner, login, child_raw, review_session,
                                 auth_method=child.auth_method, auth_time=child.auth_time)
            session.commit()
            return pair
        except Exception:
            session.rollback()
            raise
    # Гасим токен АТОМАРНО: условие «он ещё не погашен» живёт внутри UPDATE.
    #
    # Блокировка строки выше закрывает гонку на PostgreSQL, но SQLite её игнорирует — а на нём
    # тесты, локальная разработка и демо-база. Там два параллельных /auth/refresh с ОДНИМ
    # токеном проходили проверку оба и получали по свежей паре. Смысл одноразового refresh
    # ровно в обратном: если токен утёк, второе его использование должно провалиться — по этому
    # признаку и ловят кражу. Пока условие проверялось отдельно от записи, укравший работал
    # наравне с хозяином, и следа не оставалось.
    #
    # И как везде: саму защиту не проверял ни один тест — на SQLite блокировка пустая операция.
    try:
        login_id = rt.auth_session_id or _new_auth_session(session, owner.id).id
        burned = session.execute(
            update(RefreshToken)
            .where(RefreshToken.id == rt.id, RefreshToken.revoked == False)  # noqa: E712
            .values(revoked=True, auth_session_id=login_id,
                    rotation_id_hash=_hash_refresh(rotation_id) if rotation_id else None,
                    rotated_at=now if rotation_id else None)
        )
        if burned.rowcount == 0:
            raise herr(401, _SESSION_STALE_RU, _SESSION_STALE_BA)
        successor = _recovery_token(raw, rotation_id) if rotation_id else None
        return issue_tokens(session, rt.user_id, refresh_raw=successor,
                            review_session=review_session, auth_session_id=login_id,
                            auth_method=rt.auth_method, auth_time=rt.auth_time)
    except Exception:
        session.rollback()
        raise


def revoke_auth_session(session: Session, ticket: str) -> bool:
    """A revocation-only ticket never authenticates a user or renews a pair."""
    if re.fullmatch(r"[0-9a-f]{64}\.[0-9a-f]{64}", ticket) is None:
        return False
    session_id = ticket.partition(".")[0]
    owner_id = session.exec(select(AuthSession.user_id).where(AuthSession.id == session_id)).first()
    if owner_id is None or lock_refresh_user(session, owner_id) is None:
        return False
    login = session.get(AuthSession, session_id, populate_existing=True)
    digest = hashlib.sha256(ticket.encode()).hexdigest()
    if not login or login.user_id != owner_id or not any(
        hmac.compare_digest(digest, stored) for stored in login.logout_hashes
    ):
        return False
    if login.revoked_at is None:
        login.revoked_at = utcnow()
        session.add(login)
        session.execute(update(RefreshToken).where(
            RefreshToken.user_id == owner_id, RefreshToken.auth_session_id == session_id,
            RefreshToken.revoked == False,  # noqa: E712
        ).values(revoked=True))
        session.execute(delete(WebPushSubscription).where(
            WebPushSubscription.user_id == owner_id, WebPushSubscription.auth_session_id == session_id,
        ))
    session.commit()
    return True


def revoke_all_refresh(session: Session, user_id: int, *, commit: bool = True) -> None:
    """Отозвать все входы и ключи продления пользователя."""
    session.execute(update(AuthSession).where(
        AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None),
    ).values(revoked_at=utcnow()))
    for rt in session.exec(select(RefreshToken).where(
        RefreshToken.user_id == user_id, RefreshToken.revoked == False  # noqa: E712
    )).all():
        rt.revoked = True
        session.add(rt)
    if commit:
        session.commit()


def _revoke_family_on_reuse(session: Session, owner: User) -> None:
    """Б-3 (независимое ревью leaf-2.1): повтор уже сожжённого refresh-токена вне окна
    восстановления гасит ВСЮ семью сессий этого человека — как обычный logout, — а не только
    отвечает 401 текущей попытке. Коммитит сам, до вызывающего `raise`: отказ этого запроса
    не должен зависеть от того, дойдёт ли побочное уведомление."""
    owner.tokens_valid_from = utcnow()
    session.add(owner)
    revoke_all_refresh(session, owner.id, commit=False)
    session.commit()
    log.warning("[AUTH] refresh reuse: сессии user_id=%s отозваны целиком", owner.id)
    try:
        from .services import push_notification, send_text
        # Повторное независимое ревью leaf-2.1: башкирский текст был на «вы» (инегеҙ) вместо
        # тона проекта «ты», и «Иҫәнлек өсөн» на деле значит «ради здоровья», не «для
        # безопасности» — убрано совсем, а не заменено похожим по звучанию словом. Текст ниже —
        # по-прежнему черновой перевод модели, на проверку Александру как носителю (см. карточку).
        ru = ("Заметили подозрительную попытку продлить твой вход. Вышли тебя со всех устройств "
              "— зайди заново, это недолго.")
        ba = ("Һиңә ингәндә шикле һынау күрҙек. Барлыҡ ҡоролмаларҙан сығарҙыҡ — "
              "яңынан ин, был оҙаҡ бармай.")
        push_notification(session, owner.id, "safety",
                          "Подозрительная попытка входа", "Шикле инеү һынауы", ru, ba)
        if owner.phone and not is_placeholder_phone(owner.phone):
            send_text(owner.phone, f"Юлдаш: {ru} · {ba}")
    except Exception as exc:  # noqa: BLE001 — уведомление вторично, отказ текущей сессии важнее
        log.warning("[AUTH] refresh reuse notify failed: %s", type(exc).__name__)


# Требования к КАЖДОМУ входящему токену. Одна точка на все четыре двери: REST (`current_user`,
# `current_user_optional`), вебсокеты (`authenticate_ws`) и служебная `verify_token`.
#
# `require: exp` — не формальность. Токен без срока жизни сервер принимал как ВЕЧНЫЙ (проба
# волны 42): подделать такой нельзя, секрет у нас, но обещание «токен протухнет» переставало
# действовать для любого токена, который однажды утёк — из бэкапа, из лога, со скриншота
# поддержки. Просроченный `exp` библиотека проверяет сама, отсутствующий раньше не проверял
# никто.
# Имена опций — от `python-jose` (не PyJWT): там это `require_exp`, а `require: [...]`
# библиотека молча игнорирует. Первая версия правки именно так и не сработала, и поймала это
# та же проба, а не тесты: правка выглядела рабочей.
_JWT_OPTIONS = {"require_exp": True, "require_sub": True}


def _decode(token: str) -> dict:
    """Разобрать и проверить токен по общим правилам. Бросает `JWTError` на любом изъяне."""
    return jwt.decode(token, settings.jwt_secret, algorithms=["HS256"], options=_JWT_OPTIONS)


def verify_token(token: str) -> int:
    """Декодирует JWT, возвращает user_id. Бросает исключение при невалидном токене.
    ВНИМАНИЕ: не проверяет ревокацию/существование юзера — для авторизации соединений
    используй `authenticate_ws` (ниже)."""
    payload = _decode(token)
    return int(payload["sub"])


def authenticate_ws(token: str, session: Session) -> User:
    """Аутентификация для WebSocket (там нет Depends/HTTPBearer).
    В отличие от `verify_token`, ПРОВЕРЯЕТ существование юзера и ревокацию сессии
    (`tokens_valid_from`/logout) — той же логикой, что REST `current_user`. Иначе токен,
    отозванный через logout, продолжал бы открывать чат до самого истечения JWT."""
    payload = _decode(token)
    user = session.get(User, int(payload["sub"]))
    if (not user or _token_revoked(payload, user) or _session_claim_revoked(payload, user, session)
            or _admin_requires_telegram(user, payload)):
        raise JWTError("token revoked or user missing")
    return user


def _session_claim_revoked(payload: dict, user: User, session: Session) -> bool:
    if "sid" not in payload:
        return False
    sid = payload["sid"]
    return not isinstance(sid, str) or _active_auth_session(session, user.id, sid) is None


def _admin_requires_telegram(user: User, payload: dict) -> bool:
    if user.role != UserRole.admin:
        return False
    auth_time = payload.get("auth_time")
    return not (
        payload.get("amr") == "telegram"
        and type(auth_time) is int
        and 0 <= auth_time <= datetime.now(timezone.utc).timestamp()
        and payload.get("sid")
    )


def _token_revoked(payload: dict, user: User) -> bool:
    """Токен недействителен, если выпущен В МОМЕНТ `user.tokens_valid_from` или ДО него
    (logout/ревокация). Сравнение нестрогое (`<=`): токен, выпущенный в ту же
    миллисекунду, что и logout (часы дают одинаковое значение для соседних вызовов),
    тоже гасится. Свежий вход выпускает токен строго после сохранённой границы.
    Старый токен без `iat` после появления границы нельзя безопасно отнести к новой
    сессии, поэтому он тоже считается отозванным."""
    token_epoch = payload.get("auth_epoch", 0)
    if type(token_epoch) is not int or token_epoch < 0 or token_epoch != user.auth_epoch:
        return True
    if payload.get("review_session") and user.role != UserRole.passenger:
        return True
    if not user.tokens_valid_from:
        return False
    iat = payload.get("iat")
    if iat is None:
        return True
    return float(iat) <= user.tokens_valid_from.timestamp()


def gen_otp() -> str:
    """6-значный код (SMS/Telegram-вход, посадочный код брони). 6 цифр — стандарт,
    10^6 комбинаций против 10^4 → перебор на порядки дороже.
    `secrets`, не `random`: код входа нельзя восстановить по выборке (Mersenne предсказуем)."""
    return "".join(secrets.choice(string.digits) for _ in range(6))


def gen_referral_code() -> str:
    """Короткий реферальный код (буквы+цифры, без 0/O/1/I — чтобы не путать при наборе)."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(6))


def _authenticated_user(
    cred: HTTPAuthorizationCredentials, session: Session, *, locked=False, no_key_update=False,
) -> tuple[User, dict]:
    try:
        payload = _decode(cred.credentials)
        user_id = int(payload["sub"])
    except (JWTError, KeyError, ValueError):
        raise herr(401, _SESSION_STALE_RU, _SESSION_STALE_BA)
    if no_key_update:
        user = lock_refresh_user(session, user_id, no_key_update=True)
    elif locked:
        user = lock_refresh_user(session, user_id)
    else:
        user = session.get(User, user_id)
    if not user:
        raise herr(401, "Пользователь не найден", "Ҡулланыусы табылманы")
    if _token_revoked(payload, user) or _session_claim_revoked(payload, user, session):
        raise herr(401, "Сессия завершена. Войди заново.", "Сессия тамамланды. Яңынан ин.")
    if _admin_requires_telegram(user, payload):
        raise telegram_login_required()
    # Номер обязателен: без реального номера приложение не работает (защита от мошенников).
    if is_placeholder_phone(user.phone):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "phone_required")
    return user, payload


def current_user(
    cred: HTTPAuthorizationCredentials = Depends(bearer),
    session: Session = Depends(get_session),
) -> User:
    return _authenticated_user(cred, session)[0]


def require_telegram_admin(user: User = Depends(current_user)) -> User:
    """current_user has already checked the signed proof and active session."""
    if user.role != UserRole.admin:
        raise herr(403, "Нужны права администратора.", "Администратор хоҡуҡтары кәрәк.")
    return user


def lock_authenticated_user(
    cred: HTTPAuthorizationCredentials, session: Session, *, no_key_update: bool = False,
) -> tuple[User, Optional[str]]:
    user, payload = _authenticated_user(cred, session, locked=True, no_key_update=no_key_update)
    return user, payload.get("sid")


def current_user_optional(
    cred: Optional[HTTPAuthorizationCredentials] = Depends(bearer_optional),
    session: Session = Depends(get_session),
) -> Optional[User]:
    """Как current_user, но без токена/при невалидном — None (не падает).
    Для публичных списков (/rides, /rides/near): залогиненному прячем заблокированных, аноним видит всё."""
    if cred is None:
        return None
    try:
        return _authenticated_user(cred, session)[0]
    except HTTPException:
        return None
