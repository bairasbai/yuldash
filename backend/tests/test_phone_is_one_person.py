"""Один номер — один человек, как бы он его ни набрал.

Что было. Вход искал пользователя по строке ТОЧНО как введено:

    user = session.exec(select(User).where(User.phone == body.phone)).first()

Значит «+79991234567», «79991234567», «89991234567» и «+7 999 123-45-67» — это ЧЕТЫРЕ разных
аккаунта одного человека. У каждого своя история поездок, свой рейтинг, свои документы водителя,
свой кошелёк, свои доверенные контакты. Поймано вживую (2026-08-13): вход по «70000000000»
завёл новую запись рядом с уже существующей «+70000000000».

Как это выглядит у человека. Он заходил с плюсом, потом набрал с восьмёрки — и попал в пустое
приложение: ни поездок, ни рейтинга, ни подтверждённых прав. Вернуться некуда: он не помнит,
каким написанием заходил в прошлый раз, а поддержке предъявить нечего — «номер тот же».

Отдельно про безопасность: водителю поставили паузу в «Справедливости» — он заходит с другого
написания и получает чистый аккаунт без наказания. Барьер по устройству остаётся, но он про
устройство, а не про человека.

Тесты держат оба конца: приведение номера к одному виду и то, что старая запись НАХОДИТСЯ
(а не дублируется) и выправляется на месте.
"""
from __future__ import annotations

import ast
import itertools
from pathlib import Path

import pytest
from sqlmodel import Session

from app.db import engine
from app.models import User
from app.security import normalize_phone
from app.services import find_user_by_phone

# База у тестов одна на всю сессию, поэтому номера берём уникальные на каждый тест: иначе
# «+79991234567», оставленный предыдущим тестом, ломал бы следующий.
_seq = itertools.count(1)


@pytest.fixture
def phones():
    # Префикс 9401 не занят ни одним другим тестом (остальные живут на 9990/9170/9991/9995).
    # База у тестов ОДНА на сессию, а порядок файлов случайный (pytest-randomly): пересечение
    # номеров даёт «UNIQUE constraint failed» в чужом тесте — то есть падение не там, где
    # ошибка. Один раз уже поймал себя на этом (2026-08-13).
    # Шаг 10, а не 1: один тест заводит «соседний» номер (+1), и с шагом 1 он занял бы номер
    # следующего теста.
    base = f"9401{next(_seq) * 10:06d}"[:10]
    return {
        "plus": "+7" + base,
        "seven": "7" + base,
        "eight": "8" + base,
        "spaced": f"+7 {base[:3]} {base[3:6]}-{base[6:8]}-{base[8:]}",
        "bare": base,
    }


@pytest.fixture
def db(client):   # client поднимает приложение → init_db создаёт таблицы
    with Session(engine) as s:
        yield s


# ---------- приведение к одному виду ----------

@pytest.mark.parametrize(
    "raw",
    ["+79991234567", "79991234567", "89991234567", "+7 999 123-45-67",
     "8 (999) 123 45 67", "9991234567", "+7-999-123-45-67"],
)
def test_любое_написание_российского_номера_даёт_один_вид(raw):
    assert normalize_phone(raw) == "+79991234567"


def test_иностранный_номер_не_переделываем():
    # Угадывать чужой план нумерации нельзя: «+380…» — Украина, а не наша восьмёрка.
    assert normalize_phone("+380 50 123 45 67") == "+380501234567"


def test_телеграм_заглушка_и_пустое_остаются_как_есть():
    # `tg<id>` — не телефон, а метка «номер ещё не сообщён». По ней отличают «нет номера»
    # от настоящего, портить её нельзя.
    assert normalize_phone("tg12345") == "tg12345"
    assert normalize_phone("") == ""
    assert normalize_phone(None) == ""


@pytest.mark.parametrize("raw", [" \t\n", "\u00a0\u202f"], ids=["ascii", "unicode"])
def test_пробельный_номер_становится_пустым(raw):
    assert normalize_phone(raw) == ""


# ---------- поиск человека ----------

def test_человек_находится_по_любому_написанию(db, phones):
    user = User(phone=phones["plus"], name="Айгуль")
    db.add(user)
    db.commit()
    db.refresh(user)
    for variant in (phones["eight"], phones["seven"], phones["spaced"], phones["bare"]):
        found = find_user_by_phone(db, variant)
        assert found is not None, f"не нашёлся по написанию {variant}"
        assert found.id == user.id, f"написание {variant} привело к другому человеку"


def test_старая_запись_выправляется_на_месте(db, phones):
    # В базе номер лежит в старом виде (так писали до приведения). Первый же вход выправляет
    # строку — дальше человек ищется по одному виду, без разовой миграции всей базы.
    db.add(User(phone=phones["eight"], name="Рустам"))
    db.commit()
    found = find_user_by_phone(db, phones["plus"])
    assert found is not None
    assert found.phone == phones["plus"], "строку в базе не выправили"


def test_чужой_номер_не_подхватывается(db, phones):
    # Обратная сторона: приведение не должно склеить РАЗНЫХ людей.
    other = "+7" + str(int(phones["plus"][2:]) + 1).zfill(10)
    db.add(User(phone=phones["plus"], name="Айгуль"))
    db.add(User(phone=other, name="Рустам"))
    db.commit()
    found = find_user_by_phone(db, phones["eight"])
    assert found is not None and found.name == "Айгуль"


def test_пустой_номер_никого_не_находит(db, phones):
    db.add(User(phone=phones["plus"], name="Айгуль"))
    db.commit()
    assert find_user_by_phone(db, "") is None
    assert find_user_by_phone(db, None) is None


# ---------- обе двери к полю `User.phone` ----------

def _is_user_phone(node):
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "phone"
        and isinstance(node.value, ast.Name)
        and node.value.id == "User"
    )


def _raw_phone_lookup_lines(source):
    lines = set()
    for node in ast.walk(ast.parse(source)):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"where", "filter"}
        ):
            continue

        for predicate in node.args:
            for comparison in ast.walk(predicate):
                if not isinstance(comparison, ast.Compare):
                    continue
                operands = [comparison.left, *comparison.comparators]
                for left, operator, right in zip(operands, comparison.ops, operands[1:]):
                    if isinstance(operator, ast.Eq) and (_is_user_phone(left) or _is_user_phone(right)):
                        lines.add(comparison.lineno)
    return sorted(lines)


@pytest.mark.parametrize(
    ("source", "expected_lines"),
    [
        ("select(User).where(\n    User.phone == value\n)", [2]),
        ("sa.select(User).filter(value == User.phone)", [1]),
        ("stmt = select(User)\nstmt.where(User.phone == value)", [2]),
        ('doc = "select(User).where(User.phone == value)"', []),
        ("select(User).where(User.id == value)", []),
    ],
)
def test_phone_lookup_guard_checks_query_structure(source, expected_lines):
    assert _raw_phone_lookup_lines(source) == expected_lines


def test_поиск_по_телефону_идёт_через_одну_дверь():
    """Дверей к `User.phone` две: вход по коду и «поделился номером» из Telegram. Первую я
    починил, вторая осталась бы со старым сравнением — и правило держалось бы наполовину.

    Сторож читает исходники: прямое `User.phone ==` разрешено только внутри самой двери
    (`services.find_user_by_phone`). Всё остальное обязано звать её — иначе сравнение снова
    поедет по написанию номера.
    """
    app_dir = Path(__file__).resolve().parents[1] / "app"
    # Где сравнение по сырому полю оправдано, с причиной:
    allowed = {
        # сама дверь: она и перебирает написания
        "services.py",
        # приглашение по номеру и владелец промокода ищут ЧУЖОЙ номер, введённый вручную;
        # переводить их на дверь надо отдельной задачей — она чинит строку в базе, а это
        # побочный эффект, которого поиск «есть ли такой человек» не ждёт.
        "routers/promo.py",
        "routers/requests.py",
    }
    hits = []
    for path in sorted(app_dir.rglob("*.py")):
        relative = path.relative_to(app_dir).as_posix()
        if relative not in allowed:
            hits.extend(
                f"app/{relative}:{lineno}"
                for lineno in _raw_phone_lookup_lines(path.read_text(encoding="utf-8"))
            )
    assert not hits, (
        "поиск человека по телефону мимо find_user_by_phone() — %d шт. "
        "Разные написания одного номера снова дадут разные аккаунты:\n%s"
        % (len(hits), "\n".join(hits))
    )


def test_номер_из_телеграма_приводится_тем_же_правилом():
    """Копий правила было три, и ошибалась именно копия.

    `auth._norm_phone` оставлял только цифры и ведущий плюс: номер, которым человек поделился
    в Telegram как «89991234567», превращался в «+89991234567» — код страны 8 не существует.
    Сам с собой, введённым как «+7…», такой номер не совпадал, и человек получал второй
    аккаунт — ровно то, от чего защищает приведение.
    """
    from app.routers.auth import _norm_phone

    for raw in ["89991234567", "+7 999 123-45-67", "79991234567"]:
        assert _norm_phone(raw) == "+79991234567", f"телеграм-номер {raw} приведён не так, как везде"


def test_все_приведения_номера_согласованы_между_собой():
    """Проверяем СОГЛАСИЕ реализаций, а не их количество.

    Первая версия этого сторожа искала в исходниках «свою чистку телефона» и на первом же
    запуске обвинила три честных места: маску номера для логов (152-ФЗ), формат для SMS-шлюза
    (`79XXXXXXXXX`, без плюса) и цифры для чека ЮKassa. Все трое делают ДРУГУЮ работу —
    готовят номер для чужой системы, а не хранят его у нас. Тест, который краснеет на честном
    коде, приучает дописывать исключения вместо того, чтобы читать претензию (урок 2026-08-13).

    Поэтому сторож проверяет то, что важно на самом деле: два внутренних приведения — общее
    (`security.normalize_phone`) и телеграмное (`auth._norm_phone`) — обязаны давать ОДИН
    результат. Разойдутся — тест покраснеет, сколько бы копий ни было. Ключ сравнения
    `config._phone_key` сюда не входит: он не хранит номер, а сопоставляет его со списком
    из .env, и код страны в нём часть ключа (см. его docstring).
    """
    from app.routers.auth import _norm_phone

    for raw in ["+79991234567", "79991234567", "89991234567", "+7 999 123-45-67",
                "9991234567", "+380501234567", "tg12345", ""]:
        assert _norm_phone(raw) == normalize_phone(raw), f"реализации разошлись на {raw!r}"
