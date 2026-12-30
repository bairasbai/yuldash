"""Сторож: сообщение, которое читает человек, должно быть на двух языках.

Главное правило Юлдаша — любая видимая надпись существует по-русски и по-башкирски. Для
экранов приложения это давно стережёт отдельный тест, а серверные сообщения об ошибках
никто не проверял. А это ровно те слова, которые человек видит в худшую минуту: «время
выезда уже прошло», «код больше не действует», «сначала закрой комиссию».

Для двуязычных ошибок в проекте есть `herr(status, ru, ba)`. Голый `HTTPException` с русским
текстом означает, что башкироязычному человеку показали строку, которую он может не понять,
— и произошло это молча, никакой тест не падал.

Тест разбирает исходники и требует: русский текст в `HTTPException` допустим только там, где
его читает НЕ обычный человек, — админские ручки, служебные сбои инфраструктуры, заглушки
неподключённых входов. Всё остальное должно идти через `herr`.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "app"

CYRILLIC = re.compile(r"[\u0400-\u052f]")
LANGUAGES = {"ru", "ba"}

# Кого эти строки НЕ касаются: их не видит обычный человек.
ADMIN_ONLY = ("Только для админа", "Только для администратора")

# Ручки админки: их сообщения читает Александр, а не человек в дороге.
ADMIN_TEXTS = (
    "Слоты основателей заняты (",             # /admin/ads: начало f-строки с лимитом
    "У пользователя нет зафиксированного устройства",   # /admin/bans/device
    "Укажи device_id или user_id",           # /admin/bans/device
    "Вина на заявителе: наказание легло бы на обвинённого — заведи встречный спор",  # модерация спора
    "У оценки нет текста для модерации",     # очередь модерации отзывов
)
INFRA_HINTS = (
    "SMS не настроены",       # ключа провайдера нет в окружении — сообщение дежурному, не человеку
    "SMS не отправлено",      # сбой шлюза: клиент показывает своё «не получилось, повтори»
    "SMS-шлюз временно недоступен",
    "Сервис не настроен",
)
STUBS = (
    "VK-вход ещё не подключён",       # кнопки нет ни в одном живом клиенте, заглушка для старых
    "WhatsApp-вход ещё не подключён",
)
SERVICE_TEXTS = ("Пустой токен", "Нужен device_id или user_id", "Недопустимый тип бонуса (welcome|boost|taxi_ride)")


def _sources() -> list[tuple[Path, str]]:
    return [(p, p.read_text(encoding="utf-8")) for p in APP.rglob("*.py")]


def _invalid_translation(value: ast.expr) -> bool:
    if isinstance(value, ast.JoinedStr):
        return not any(
            isinstance(part, ast.FormattedValue)
            or (isinstance(part, ast.Constant) and bool(part.value.strip()))
            for part in value.values
        )
    if isinstance(value, (ast.List, ast.Tuple, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp)):
        return True
    try:
        literal = ast.literal_eval(value)
    except (TypeError, ValueError):
        return False  # Динамические выражения остаются за сквозными тестами.
    return not isinstance(literal, str) or not literal.strip()


def _untranslated_detail(detail: ast.expr) -> bool:
    if isinstance(detail, ast.Dict):
        translations = {
            key.value: value
            for key, value in zip(detail.keys, detail.values, strict=True)
            if isinstance(key, ast.Constant) and key.value in LANGUAGES
        }
        if translations:
            return translations.keys() != LANGUAGES or any(_invalid_translation(value) for value in translations.values())

    allowed = ADMIN_ONLY + INFRA_HINTS + STUBS + SERVICE_TEXTS + ADMIN_TEXTS
    return any(
        isinstance(part, ast.Constant)
        and isinstance(part.value, str)
        and CYRILLIC.search(part.value)
        and part.value not in allowed
        for part in ast.walk(detail)
    )


def _untranslated_lines(src: str) -> list[int]:
    tree = ast.parse(src)
    exception_names = {"HTTPException"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in {
            "fastapi", "fastapi.exceptions", "starlette.exceptions",
        }:
            exception_names.update(
                alias.asname or alias.name for alias in node.names if alias.name == "HTTPException"
            )

    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            is_http_exception = node.func.id in exception_names
        else:
            is_http_exception = isinstance(node.func, ast.Attribute) and node.func.attr == "HTTPException"
        if not is_http_exception:
            continue
        positional = node.args[1] if len(node.args) > 1 else None
        detail = next((kw.value for kw in node.keywords if kw.arg == "detail"), positional)
        if detail is not None and _untranslated_detail(detail):
            lines.append(node.lineno)
    return sorted(lines)


def _one_sided_messages() -> list[str]:
    return [
        f"{path.relative_to(APP.parent)}:{line}"
        for path, src in _sources()
        for line in _untranslated_lines(src)
    ]


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        ('HTTPException(409, "Время уже прошло")', [1]),
        ('HTTPException(status_code=409, detail="Время уже прошло")', [1]),
        ('HTTPException(status.CONFLICT, detail="Время уже прошло")', [1]),
        ('HTTPException(409, {"ru": "Время уже прошло"})', [1]),
        ('HTTPException(detail={"ba": "Сығыу ваҡыты үтеп киткән"}, status_code=409)', [1]),
        ('HTTPException(409, {"ru": "Время уже прошло", "ba": " "})', [1]),
        ('HTTPException(409, {"ru": None, "ba": "Хата"})', [1]),
        ('HTTPException(409, {"ru": "", "ba": ""})', [1]),
        ('HTTPException(409, {"ru": "Ошибка", "ba": f""})', [1]),
        ('HTTPException(409, {"ru": "Ошибка", "ba": f"   "})', [1]),
        ('HTTPException(409, {"ru": "Ошибка", "ba": []})', [1]),
        ('HTTPException(409, {"ru": "Ошибка", "ba": {}})', [1]),
        ('HTTPException(409, {"ru": "Ошибка", "ba": ()})', [1]),
        ('HTTPException(409, {"ru": "Ошибка", "ba": -1})', [1]),
        ('HTTPException(409, {"ru": "Ошибка", "ba": f"{translated}"})', []),
        ('fastapi.HTTPException(detail="Время уже прошло", status_code=409)', [1]),
        ('from fastapi import HTTPException as Error\nError(409, detail="Время уже прошло")', [2]),
        ('HTTPException(409, {"ru": "Время прошло", "ba": "Ваҡыт үтеп китте"})', []),
        ('HTTPException(status_code=403, detail="Только для админа")', []),
        ('HTTPException(400, f"Слоты основателей заняты ({limit}/{limit})")', []),
        ('HTTPException(400, "Слоты основателей заняты, проверь условия")', [1]),
        ('# HTTPException(409, "Время уже прошло")', []),
        ('HTTPException(status_code=401)', []),
        ('HTTPException(409, shared_detail)', []),
    ],
)
def test_сторож_различает_вызовы_и_переводы(src, expected):
    assert _untranslated_lines(src) == expected


def test_ошибки_человеку_на_двух_языках():
    forgotten = _one_sided_messages()
    assert not forgotten, (
        "Эти сообщения человек увидит только по-русски: "
        + "; ".join(forgotten)
        + ". Используй herr(код, ru, ba) — или добавь причину в списки исключений этого теста, "
        "если строку читает админ, а не пользователь."
    )


def test_двуязычная_ошибка_действительно_двуязычна():
    """Проверка самого инструмента: herr кладёт оба языка, а не дублирует один."""
    from app.errors import herr

    exc = herr(409, "Код уже погашён", "Код инде ҡулланылған")
    assert exc.status_code == 409
    assert exc.detail["ru"] and exc.detail["ba"]
    assert exc.detail["ru"] != exc.detail["ba"], "башкирский текст совпал с русским — перевода нет"


def test_живая_ошибка_приходит_с_обоими_языками(client, user_factory):
    """Сквозная проверка: то, что реально уходит клиенту, содержит оба языка."""
    driver = user_factory("ДвуязычнаяОшибкаВодитель")
    r = client.post("/rides", headers=driver["auth"], json={
        "from_city": "Баймак", "to_city": "Сибай",
        "depart_at": "2020-01-01T10:00:00", "seats_total": 3, "price": 300,   # время в прошлом
    })
    assert r.status_code == 400, r.text
    assert r.json().get("detail") == {
        "ru": "Время выезда уже прошло",
        "ba": "Сығыу ваҡыты үтеп киткән",
    }
