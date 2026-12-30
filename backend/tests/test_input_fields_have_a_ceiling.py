"""Входные текстовые поля должны объявлять верхнюю границу длины."""
from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

APP = Path(__file__).resolve().parents[1] / "app"

# Входные модели в проекте используют суффиксы In/Body/Payload.
INPUT_SUFFIXES = ("In", "Body", "Payload")
CONSTRAINT_CALLS = {"Field", "StringConstraints", "constr"}
# Принимаем только полные шаблоны с точным числом символов или списком слов.
FINITE_PATTERN = re.compile(r"\^(?:\[[0-9a-zA-Z_-]+\]\{[1-9][0-9]*\}|\([a-z_]+(?:\|[a-z_]+)+\))\$")

CLOCK_PATTERN = r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$"

# Поля, которым потолок не нужен, — с причиной у каждого.
ALLOWED_WITHOUT = {
    # Значения из закрытых списков: их проверяет Literal/enum или отдельная валидация.
    "status", "kind", "direction", "watch_kind", "category", "period", "zone", "transport",
    "delivery_type", "urgency", "size", "role", "language", "method", "purpose", "tier",
    "provider", "type", "action", "mode", "sort", "order_by", "gender", "weekdays",
}

# Короткий потолок здесь ОСОЗНАННЫЙ: это не текст человека, а код или формат.
SHORT_ON_PURPOSE = {
    "card_last4",     # четыре цифры карты — больше и не бывает
    "cargo_type",     # тип груза из списка
    "urgency",        # now / bypath
    "status",         # done / cancelled / …
    "kind",           # тип бонуса, тип места
    "method",         # sbp / card
    "payment_method",  # способ оплаты из закрытого списка

    "language",       # ru / ba
    "gender",         # male / female
    "code",           # промокод: короткий по определению
    "transport",      # foot / bike / car
    "car_plate",      # госномер
    "zone",           # city / region
    "size",           # small / medium / large
    "delivery_type",  # poputka / courier / buy_bring
    "time",           # ЧЧ:ММ
    "mode",           # taxi / courier — закрытый список режимов
}



def _name(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _text_constraints(
    annotation: ast.expr, aliases: dict[str, ast.expr], seen: frozenset[str] = frozenset(),
) -> Iterator[tuple[ast.expr, ...]]:
    """Вернуть набор ограничений для каждой строковой ветви аннотации."""
    name = _name(annotation)
    if name in {"str", "StrictStr"}:
        yield ()
    elif isinstance(annotation, ast.Name) and name in aliases and name not in seen:
        yield from _text_constraints(aliases[name], aliases, seen | {name})
    elif isinstance(annotation, ast.Call) and _name(annotation.func) == "constr":
        yield (annotation,)
    elif isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        yield from _text_constraints(annotation.left, aliases, seen)
        yield from _text_constraints(annotation.right, aliases, seen)
    elif isinstance(annotation, ast.Subscript):
        args = annotation.slice.elts if isinstance(annotation.slice, ast.Tuple) else [annotation.slice]
        wrapper = _name(annotation.value)
        if wrapper == "Annotated":
            for constraints in _text_constraints(args[0], aliases, seen):
                yield (*constraints, *args[1:])
        elif wrapper in {"Optional", "Union"}:
            for arg in args:
                yield from _text_constraints(arg, aliases, seen)


def _limit(expr: ast.expr | None, aliases: dict[str, ast.expr]) -> int | None:
    """Вернуть буквальную длину, 0 для символического потолка, None при его отсутствии."""
    if not isinstance(expr, ast.Call) or _name(expr.func) not in CONSTRAINT_CALLS:
        return None
    keywords = {kw.arg: kw.value for kw in expr.keywords}
    value = keywords.get("max_length")
    if isinstance(value, ast.Name):
        value = aliases.get(value.id, value)
    if isinstance(value, ast.Constant) and type(value.value) is int and value.value > 0:
        return value.value
    if isinstance(value, ast.Attribute):
        return 0
    value = keywords.get("pattern")
    if isinstance(value, ast.Name):
        value = aliases.get(value.id, value)
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        if value.value == CLOCK_PATTERN or FINITE_PATTERN.fullmatch(value.value):
            return 0
    return None


def _text_fields(module: ast.Module) -> Iterator[tuple[str, ast.AnnAssign, list[list[int]]]]:
    aliases = {
        node.targets[0].id: node.value
        for node in module.body
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
    }
    models = [node for node in module.body if isinstance(node, ast.ClassDef)]
    model_names = {"BaseModel"}
    while True:
        descendants = {model.name for model in models if any(_name(base) in model_names for base in model.bases)}
        if descendants <= model_names:
            break
        model_names.update(descendants)
    for model in models:
        if model.name not in model_names or not model.name.endswith(INPUT_SUFFIXES):
            continue
        for field in model.body:
            if not isinstance(field, ast.AnnAssign) or not isinstance(field.target, ast.Name):
                continue
            branches = [
                [limit for expr in (*constraints, field.value) if (limit := _limit(expr, aliases)) is not None]
                for constraints in _text_constraints(field.annotation, aliases)
            ]
            if branches:
                yield model.name, field, branches


def _fields() -> Iterator[tuple[str, str, list[list[int]]]]:
    for path in sorted(APP.rglob("*.py")):
        module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for model, field, branches in _text_fields(module):
            yield field.target.id, f"{path.relative_to(APP.parent)}:{field.lineno} {model}.{field.target.id}", branches


def test_у_строковых_полей_запроса_есть_потолок():
    forgotten = [place for name, place, branches in _fields() if name not in ALLOWED_WITHOUT and not all(branches)]
    assert not forgotten, (
        "У этих полей запроса нет потолка длины: "
        + "; ".join(forgotten)
        + ". Поставь Field(..., max_length=N)."
    )


def test_потолки_не_стали_издевательски_маленькими():
    """Слишком тесное поле мешает отправить даже короткую фразу."""
    tight = [
        f"{place}={length}"
        for name, place, branches in _fields()
        if name not in SHORT_ON_PURPOSE
        for limits in branches
        for length in limits
        if 0 < length < 20
    ]
    assert not tight, "Эти поля обрезаны слишком сильно: " + "; ".join(tight)


def test_guard_finds_required_strings_and_real_constraints():
    source = """
Token = Annotated[str, Field(max_length=64)]

class InputBase(BaseModel):
    pass

class ExampleIn(InputBase):
    required: str
    defaulted: Optional[str] = "max_length=200"
    annotated: Token | None
    fixed: str = Field(pattern=r"^[a-f0-9]{64}$")
    variable: str = Field(pattern=r"^[a-z]+$")
    unbounded: Annotated[str, Field(max_length=None)]
    not_a_field: ClassVar[str]
"""
    assert {field.target.id: limits for _, field, limits in _text_fields(ast.parse(source))} == {
        "required": [[]],
        "defaulted": [[]],
        "annotated": [[64]],
        "fixed": [[0]],
        "variable": [[]],
        "unbounded": [[]],
    }


@pytest.mark.parametrize(
    ("model_name", "field", "normal_value", "max_length"),
    [
        ("PhoneIn", "phone", "+7 (900) 000-00-00", 64),
        ("VerifyIn", "phone", "+7 (900) 000-00-00", 64),
        ("VerifyIn", "code", "123456", 1024),
        ("TgVerifyIn", "request_id", "a" * 32, 64),
        ("TgVerifyIn", "code", "123456", 64),
        ("RefreshIn", "refresh_token", "review." + "a" * 64, 256),
        ("PushTokenIn", "token", "synthetic-fcm-token", 2048),
    ],
)
def test_auth_input_length_is_bounded_without_changing_normal_values(model_name, field, normal_value, max_length):
    from app.routers import auth

    model = getattr(auth, model_name)
    body = {
        "phone": "+79000000000",
        "code": "123456",
        "request_id": "a" * 32,
        "refresh_token": "a" * 64,
        "token": "synthetic-fcm-token",
    }
    for value in (normal_value, "a" * max_length):
        body[field] = value
        assert getattr(model.model_validate(body), field) == value
    body[field] = "a" * (max_length + 1)
    with pytest.raises(ValidationError) as error:
        model.model_validate(body)
    [(loc, kind)] = [(issue["loc"], issue["type"]) for issue in error.value.errors()]
    assert (loc, kind) == ((field,), "string_too_long")
