"""Compare physical source lines with a package base. A review signal, not a quality score."""

import argparse
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

from audit_inventory import exclusion

REVIEW_AT = 600
ROOTS = (
    "android/app/src/main/java", "android/app/src/main/kotlin", "android/app/src/test",
    "android/app/src/androidTest", "backend/app", "backend/tests", "webapp/src", "webapp/tests",
    "web/app", "web/components", "web/src", "web/tests", "tools",
)
EXTENSIONS = {".kt", ".java", ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".css"}


def git(*args):
    return subprocess.check_output(["git", "--no-lazy-fetch", *args], stderr=subprocess.PIPE,
                                   env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})


def category(name):
    parts = name.lower().split("/")
    if (exclusion(name) or Path(name).suffix.lower() not in EXTENSIONS
            or any(part in {"generated", "vendor", "fixtures", "stubs", "mobile", "buildconfig.java"}
                   or part.startswith(".") for part in parts)):
        return None
    if (set(parts) & {"test", "androidtest", "tests", "__tests__"} or parts[-1].startswith("test_")
            or any(mark in parts[-1] for mark in (".test.", ".spec.", "-test.", "_test."))):
        return "test"
    return "tool" if parts[0] == "tools" else "product"


def tree(revision):
    if not re.fullmatch(r"[0-9a-f]{40}", revision) or git("cat-file", "-t", revision).strip() != b"commit":
        raise ValueError("Нужен полный SHA локального коммита")
    result = {}
    for entry in git("ls-tree", "-rz", revision, "--", *ROOTS).split(b"\0"):
        if not entry:
            continue
        meta, name = entry.decode().split("\t", 1)
        if category(name):
            mode, _, oid = meta.split()
            if not mode.startswith("100"):
                raise ValueError(f"Необычный тип файла в Git: {name!r}")
            result[name] = oid
    return result


def disk_lines(name):
    # Never follow a link or Windows junction, including in a parent directory.
    path = Path()
    for part in name.split("/"):
        path /= part
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"Ссылка вместо исходника: {name!r}")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"Необычный тип файла: {name!r}")
    return count(path.read_bytes(), name)


def working_tree():
    result = {}
    entries = git("ls-files", "-tz", "--stage", "--others", "--exclude-standard", "--", *ROOTS)
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        tag, rest = entry.decode().split(" ", 1)
        oid = None
        if tag == "?":
            name = rest
        else:
            meta, name = rest.split("\t", 1)
        if not category(name):
            continue
        if tag != "?":
            mode, oid, stage = meta.split()
            if stage != "0" or not mode.startswith("100"):
                raise ValueError(f"Конфликт или ссылка: {name!r}")
        lines = disk_lines(name)
        if lines is not None:
            result[name] = lines
        elif tag == "S" and oid:  # Sparse checkout: absence on disk does not mean deleted.
            result[name] = oid
        elif tag == "?":
            raise ValueError(f"Новый файл исчез: {name!r}")
    return result


def count(data, name):
    if b"\0" in data:
        raise ValueError(f"Ожидался текст: {name!r}")
    return len(data.splitlines())


def compare(before, after):
    changes = []
    with subprocess.Popen(["git", "--no-lazy-fetch", "cat-file", "--batch"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as reader:
        def lines(value, name):
            if isinstance(value, int):
                return value
            reader.stdin.write(value.encode() + b"\n")
            reader.stdin.flush()
            header = reader.stdout.readline().split()
            if len(header) != 3 or header[1] != b"blob" or header[0].decode() != value:
                raise ValueError(f"Нет локального содержимого: {name!r}")
            data = reader.stdout.read(int(header[2]))
            if reader.stdout.read(1) != b"\n":
                raise ValueError("Неполный ответ Git")
            return count(data, name)

        for name in sorted(before.keys() | after.keys()):
            if before.get(name) == after.get(name):
                continue
            old = lines(before.get(name, 0), name)
            new = lines(after.get(name, 0), name)
            if new != old:
                group = category(name)
                changes.append({"path": name, "group": group, "before": old, "after": new, "delta": new - old,
                                "review": group != "test" and new > old and new >= REVIEW_AT})
        reader.stdin.close()
        if reader.wait():
            raise ValueError("Ошибка чтения локальных объектов Git")
    return sorted(changes, key=lambda row: (not row["review"], -row["delta"], row["path"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Full SHA of the package base")
    parser.add_argument("--target", help="Full SHA instead of the current working tree")
    parser.add_argument("--json", action="store_true", help="All changed line counts, including tests")
    args = parser.parse_args()
    try:
        if any(key in os.environ for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")):
            raise ValueError("Убери переопределения рабочего дерева Git")
        if git("rev-parse", "--show-prefix").strip():
            raise ValueError("Запусти из корня своего рабочего дерева")
        before = tree(args.base)
        after = tree(args.target) if args.target is not None else working_tree()
        changes = compare(before, after)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Проверка роста не выполнена: {exc}", file=sys.stderr)
        return 2
    review = sum(row["review"] for row in changes)
    totals = {group: sum(row["delta"] for row in changes if row["group"] == group)
              for group in ("product", "test", "tool")}
    if args.json:
        print(json.dumps({"base": args.base, "target": args.target or "WORKTREE", "review_count": review,
                          "net_lines": totals, "changes": changes}))
    else:
        print(f"{args.base} -> {args.target or 'WORKTREE'}: изменили длину {len(changes)}, на разбор: {review}")
        print(f"Строк: продукт {totals['product']:+d}, тесты {totals['test']:+d}, инструменты {totals['tool']:+d}")
        for row in changes[:15]:
            flag = "РАЗБОР" if row["review"] else row["group"]
            print(f"{flag}: {row['path']!r} {row['before']} -> {row['after']} ({row['delta']:+d})")
        if len(changes) > 15:
            print("Полный список: повтори с --json")
        if review:
            print("Объясни рост или выдели самостоятельную часть с проверкой поведения. Не дроби ради числа.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
