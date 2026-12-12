"""CLI regression tests on an isolated repository; never modify the caller's index."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "check_code_growth.py"
SOURCE = "backend/app/orders.py"


class GrowthTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="growth-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, PYTHONUTF8="1")
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")
        self.put(SOURCE, 599)
        self.put("webapp/src/ui.css", 1000)
        self.put("android/app/src/main/java/example/Old.kt", 700)
        self.put("tools/script.py", 30)
        self.put(".gitignore", 1, b"ignored.py\n")
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, env=self.env, stderr=subprocess.PIPE)

    def commit(self):
        self.git("add", "--", ".")
        self.git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD").decode().strip()

    def put(self, name, count, line=b"x\n"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(line * count)
        return path

    def check(self, *args, expected=0):
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--base", self.base, "--json", *args],
                                cwd=self.root, env=self.env, capture_output=True, check=False)
        self.assertEqual(result.returncode, expected, result.stderr.decode(errors="replace"))
        if expected == 2:
            self.assertFalse(result.stdout)
            return result.stderr.decode()
        return json.loads(result.stdout)

    def test_unchanged_and_docs_only(self):
        self.put("docs/guide.md", 1200)
        self.assertEqual(self.check()["changes"], [])

    def test_commit_index_and_disk_count_once(self):
        self.put(SOURCE, 600)
        target = self.commit()
        self.put(SOURCE, 606)
        self.git("add", SOURCE)
        self.put(SOURCE, 602)
        before = self.git("status", "--porcelain")
        self.assertEqual(self.check("--target", target)["changes"][0]["after"], 600)
        row, = self.check()["changes"]
        self.assertEqual((row["before"], row["after"], row["delta"], row["review"]), (599, 602, 3, True))
        self.assertEqual(self.git("status", "--porcelain"), before)

    def test_staged_only_and_untracked(self):
        self.put(SOURCE, 600)
        self.git("add", SOURCE)
        self.put("webapp/src/два слова.tsx", 601)
        self.put("web/components/Latest.tsx", 599)
        rows = {r["path"]: r for r in self.check()["changes"]}
        self.assertTrue(rows[SOURCE]["review"])
        self.assertEqual(rows["webapp/src/два слова.tsx"]["delta"], 601)
        self.assertFalse(rows["web/components/Latest.tsx"]["review"])

    def test_tests_separate_and_ignored_excluded(self):
        for path in ("android/app/src/androidTest/kotlin/X.kt", "android/app/src/test/java/Y.kt",
                     "tools/tests/test_a.py", "webapp/src/a.test.ts", "webapp/tests/check.mjs", "backend/tests/test_x.py"):
            self.put(path, 777)
        for path in ("backend/app/ignored.py", "webapp/src/generated/a.ts", "tools/vendor/external.py",
                     "backend/app/.env.sample.py", "backend/app/credentials.py", "webapp/src/asset.json"):
            self.put(path, 750, b"\0\n")
        report = self.check()
        self.assertEqual(report["net_lines"], {"test": 6 * 777, "product": 0, "tool": 0})
        rows = report["changes"]
        self.assertEqual(len(rows), 6)
        self.assertTrue(all(row["group"] == "test" and not row["review"] for row in rows))

    def test_shrink_delete_large_growth_and_line_endings(self):
        self.put(SOURCE, 598, b"x\r\n")
        with (self.root / SOURCE).open("ab") as stream:
            stream.write(b"last")
        self.put("webapp/src/ui.css", 970)
        (self.root / "android/app/src/main/java/example/Old.kt").unlink()
        self.put("tools/script.py", 630)
        rows = {row["path"]: row for row in self.check()["changes"]}
        self.assertNotIn(SOURCE, rows)
        self.assertTrue(rows["tools/script.py"]["review"])
        self.assertEqual(rows["webapp/src/ui.css"]["delta"], -30)
        self.assertFalse(rows["webapp/src/ui.css"]["review"])
        self.assertEqual(rows["android/app/src/main/java/example/Old.kt"]["after"], 0)

    def test_sparse_files_not_deletions(self):
        self.git("sparse-checkout", "set", "--no-cone", "/tools/")
        self.assertFalse((self.root / SOURCE).exists())
        self.assertEqual(self.check()["changes"], [])

    def test_reject_bad_base_and_binary(self):
        self.check("--target", "invalid", expected=2)
        self.put(SOURCE, 1, b"\0do not display")
        self.check(expected=2)
        self.base = "0" * 40
        self.check(expected=2)

    def test_link_is_not_followed(self):
        if os.name == "nt":
            # The tracked file makes Git report the path even inside a junction.
            name = SOURCE
            link = (self.root / name).parent
            target = link.rename(self.root / "linked-app")
            command = ("$ErrorActionPreference = 'Stop'; "
                       "New-Item -ItemType Junction -Path $env:YULDASH_SYNTHETIC_LINK "
                       "-Target $env:YULDASH_SYNTHETIC_TARGET | Out-Null")
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                           check=True, capture_output=True, timeout=30,
                           env={**self.env, "YULDASH_SYNTHETIC_LINK": str(link),
                                "YULDASH_SYNTHETIC_TARGET": str(target)})
            self.addCleanup(link.rmdir)
        else:
            name = "backend/app/link.py"
            (self.root / name).symlink_to(self.root / SOURCE)

        self.assertIn(f"Ссылка вместо исходника: {name!r}", self.check(expected=2))

    def test_git_symlink_is_rejected_without_os_link_privilege(self):
        oid = self.git("rev-parse", "HEAD:" + SOURCE).decode().strip()
        self.git("update-index", "--add", "--cacheinfo", f"120000,{oid},backend/app/alias.py")
        self.check(expected=2)

    def test_hardlink_is_rejected(self):
        os.link(self.root / SOURCE, self.root / "backend/app/alias.py")
        self.check(expected=2)

    def test_no_fixture_output_on_bad_revision(self):
        self.base = "HEAD"
        self.check(expected=2)

    def test_growth_of_large_file_and_text_summary(self):
        self.put("webapp/src/ui.css", 1001)
        row, = self.check()["changes"]
        self.assertEqual((row["delta"], row["review"]), (1, True))
        result = subprocess.check_output([sys.executable, "-B", str(SCRIPT), "--base", self.base],
                                         cwd=self.root, env=self.env).decode()
        self.assertIn("1000 -> 1001 (+1)", result)
        self.assertIn("РАЗБОР", result)
