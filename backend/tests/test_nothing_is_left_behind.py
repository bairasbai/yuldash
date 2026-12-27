"""«Удалили всё, что вы загружали» должно быть правдой — и бонус за друга должен приходить.

**Файлы после удаления аккаунта.** Волна 15 уже добавила уборку файлов, на которые нигде нет
ссылки: человек записал голосовое, передумал отправлять — файл лежит на диске, а в базе о нём
ничего. Уборка ищет такие файлы по префиксу имени: сервер начинает имя с номера владельца.

Только вот голосовые и фото чата именовались БЕЗ номера — просто случайной строкой
(аудит 2026-08-08, волна 127). То есть код честно перечислял области «chat» и «voice», а найти
в них ничего не мог. Проверено пробой: после загрузки поиск по владельцу давал ноль файлов,
и они переживали удаление аккаунта, уходя лишь ночной чисткой через 35 дней — дольше срока,
который обещан в законе о персональных данных.

Это «зелёное на пустоте»: строчка уборки есть, работает, ничего не находит.

**Бонус за друга.** Сосед позвал водителя в Юлдаш, тот раскатался — бонус пригласившему
не приходил. Начисление стояло на трёх дверях к «поездка состоялась» (бронь у водителя,
семейный контроль, такси), а на четвёртой — кнопке «Завершить рейс», самой частой у водителя, —
его не было. Проверено пробой: три рейса, закрытые этой кнопкой, дали ноль бонусов.
"""
from __future__ import annotations

import pytest
from sqlmodel import Session, select

from app import storage
from app.db import engine
from app.models import ReferralBonus, Ride, User, UserRole
from app.timeutil import utcnow

from test_api import _ride

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200
M4A = b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 100


def _файлы(uid: int) -> list[str]:
    st = storage.get_storage()
    return [k for area in ("voice", "chat", "docs", "evidence") for k in st.iter_owned([area], uid)]


def test_загруженное_и_неприложенное_находится_по_владельцу(client, user_factory):
    """Главное: без этого уборка при удалении аккаунта ищет и не находит.

    Считаем ПРИРОСТ, а не общее число: хранилище в тестах общее, и от прошлых прогонов там
    остаются файлы с тем же номером владельца. Первая версия этого теста именно на этом
    и ослепла — мутация «убрать номер из имени» проходила мимо неё зелёной.
    """
    человек = user_factory("СледЧеловек")
    было = set(_файлы(человек["id"]))

    assert client.post("/voice", headers=человек["auth"],
                       files={"file": ("v.m4a", M4A, "audio/mp4")}).status_code == 200
    assert client.post("/upload/chat-photo", headers=человек["auth"],
                       files={"file": ("p.png", PNG, "image/png")}).status_code == 200

    новые = set(_файлы(человек["id"])) - было

    assert len(новые) == 2, (
        f"только что загруженные файлы не находятся по владельцу: {новые}. Значит уборка "
        "при удалении аккаунта пройдёт вхолостую, а голосовые и фото останутся на диске"
    )
    assert any(k.startswith("voice/") for k in новые), f"голосовое не найдено: {новые}"
    assert any(k.startswith("chat/") for k in новые), f"фото чата не найдено: {новые}"


def test_удаление_аккаунта_забирает_эти_файлы(client, user_factory):
    человек = user_factory("СледУходящий")
    client.post("/voice", headers=человек["auth"], files={"file": ("v.m4a", M4A, "audio/mp4")})
    client.post("/upload/chat-photo", headers=человек["auth"], files={"file": ("p.png", PNG, "image/png")})
    assert _файлы(человек["id"]), "проба не удалась: файлов нет ещё до удаления"

    r = client.post("/me/delete", headers=человек["auth"], json={"confirm": "УДАЛИТЬ"})

    assert r.status_code == 200, r.text
    assert _файлы(человек["id"]) == [], (
        "файлы пережили удаление аккаунта — «удалили всё, что вы загружали» оказалось неправдой"
    )


def test_чужие_файлы_удаление_не_трогает(client, user_factory, tmp_path, monkeypatch):
    """Обратная сторона: уборка по префиксу не должна задеть соседа."""
    monkeypatch.setattr(storage, "MEDIA_DIR", str(tmp_path / "media"))
    monkeypatch.setattr(storage, "PRIVATE_DIR", str(tmp_path / "private"))
    monkeypatch.setattr(storage, "_storage", storage.LocalStorage())
    уходит = user_factory("СледУходит2")
    остаётся = user_factory("СледОстаётся")

    for человек in (остаётся, уходит):
        ответ = client.post("/voice", headers=человек["auth"], files={"file": ("v.m4a", M4A, "audio/mp4")})
        assert ответ.status_code == 200, ответ.text

    было_у_соседа = _файлы(остаётся["id"])
    было_у_уходящего = _файлы(уходит["id"])
    assert len(было_у_соседа) == 1
    assert len(было_у_уходящего) == 1

    удаление = client.post("/me/delete", headers=уходит["auth"], json={"confirm": "УДАЛИТЬ"})

    assert удаление.status_code == 200, удаление.text
    assert _файлы(уходит["id"]) == []
    assert _файлы(остаётся["id"]) == было_у_соседа, "удаление задело файлы постороннего"


@pytest.fixture
def приглашённый_водитель(client, user_factory):
    сосед = user_factory("БонусСосед")
    водитель = user_factory("БонусВодитель", role=UserRole.driver)
    with Session(engine) as s:
        d = s.get(User, водитель["id"])
        d.referred_by = сосед["id"]
        s.add(d)
        s.commit()
    return сосед, водитель


def _рейс_завершён_кнопкой(client, водитель, user_factory, номер: int) -> None:
    from datetime import timedelta

    пассажир = user_factory(f"БонусПас{номер}")
    rid = _ride(client, водитель, comment=f"рейс {номер}", day=f"2030-05-0{номер + 1}")
    bid = client.post("/bookings", headers=пассажир["auth"],
                      json={"ride_id": rid, "seats": 1}).json()["id"]
    client.post(f"/bookings/{bid}/confirm", headers=водитель["auth"])
    client.post(f"/bookings/{bid}/board", headers=водитель["auth"], json={"code": ""})
    with Session(engine) as s:                       # время выезда прошло
        r = s.get(Ride, rid)
        r.depart_at = utcnow() - timedelta(hours=2)
        s.add(r)
        s.commit()
    assert client.post(f"/rides/{rid}/complete", headers=водитель["auth"]).status_code == 200


def test_бонус_приходит_и_за_кнопку_завершить_рейс(client, приглашённый_водитель, user_factory):
    """Водитель закрывает рейсы этой кнопкой — значит бонус должен приходить и здесь."""
    _, водитель = приглашённый_водитель
    for i in range(3):                               # нужны три РАЗНЫХ пассажира
        _рейс_завершён_кнопкой(client, водитель, user_factory, i)

    with Session(engine) as s:
        бонусы = s.exec(select(ReferralBonus).where(
            ReferralBonus.invited_user_id == водитель["id"]
        )).all()

    assert бонусы, (
        "сосед позвал водителя, тот раскатался — а бонус не начислен, потому что рейсы "
        "закрывались не той кнопкой"
    )


def test_бонус_не_задваивается(client, приглашённый_водитель, user_factory):
    """Обратная сторона: четвёртая дверь не должна начислить второй бонус за того же человека."""
    _, водитель = приглашённый_водитель
    for i in range(4):
        _рейс_завершён_кнопкой(client, водитель, user_factory, i)

    with Session(engine) as s:
        бонусы = s.exec(select(ReferralBonus).where(
            ReferralBonus.invited_user_id == водитель["id"]
        )).all()

    assert len(бонусы) == 1, f"бонус начислен {len(бонусы)} раз за одного приглашённого"


def test_все_двери_к_завершению_начисляют_бонус():
    """Сторож: дверей к «поездка состоялась» четыре, и они уже расходились."""
    from pathlib import Path

    routers = Path(__file__).resolve().parents[1] / "app" / "routers"
    for файл in ("bookings.py", "family.py", "instant.py", "rides.py"):
        src = (routers / файл).read_text(encoding="utf-8")
        assert "reward_driver_referral" in src, (
            f"в {файл} завершение поездки не начисляет бонус пригласившему — "
            "человек, позвавший водителя, останется без обещанного"
        )


def test_каждая_папка_с_файлами_людей_попадает_в_удаление():
    """Сторож на класс: следующая папка должна унаследовать уборку сама.

    Волна 127 чинила ровно это — уборка перечисляла папки, а найти в них ничего не могла.
    Дыру закрыли, но защиты от повторения не поставили: заведи завтра новую папку (фото машины,
    скан справки, что угодно) — и файлы человека переживут удаление его аккаунта, а обещание
    «удалили всё, что вы загружали» станет неправдой. Молча: ни один тест бы не покраснел.

    Ищем по признаку — все места, где сервер сохраняет файл, — и сверяем со списком уборки.
    """
    import re
    from pathlib import Path

    корень = Path(__file__).resolve().parents[1] / "app"
    папки = set()
    for файл in list(корень.glob("*.py")) + list((корень / "routers").glob("*.py")):
        текст = файл.read_text(encoding="utf-8")
        папки |= set(re.findall(r'save,\s*f"([a-z_]+)/', текст))
        папки |= set(re.findall(r'\.save\(\s*f"([a-z_]+)/', текст))

    assert папки, "не нашёл ни одного места сохранения файлов — проверь сам тест"

    уборка = (корень / "account.py").read_text(encoding="utf-8")
    строка = re.search(r"iter_owned\(\[([^\]]*)\]", уборка)
    assert строка, "в удалении аккаунта пропал перебор файлов человека"
    в_уборке = set(re.findall(r'"([a-z_]+)"', строка.group(1)))

    забыты = папки - в_уборке
    assert not забыты, (
        f"файлы из этих папок переживут удаление аккаунта: {sorted(забыты)}. Человек нажал "
        f"«удалить всё», а его фото и записи остались лежать на диске. Добавь папку в перебор "
        f"внутри account.py (сейчас там {sorted(в_уборке)})"
    )
