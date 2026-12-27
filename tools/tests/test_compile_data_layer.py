import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "compile-data-layer.sh"

if os.name == "nt":
    git = shutil.which("git")
    git_bash = Path(git).resolve().parents[1] / "bin" / "bash.exe" if git else None
    bash = str(git_bash) if git_bash and git_bash.is_file() else None
else:
    bash = shutil.which("bash")


@unittest.skipUnless(bash, "Bash required (Git Bash on Windows)")
class CompileDataLayerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "fixture checkout"
        tools = self.root / "tools"
        (tools / "stubs").mkdir(parents=True)
        shutil.copyfile(SCRIPT, tools / SCRIPT.name)
        (tools / "stubs" / "Stub.kt").touch()
        self.source = self.root / "android" / "app" / "src" / "Screen with spaces.kt"
        self.source.parent.mkdir(parents=True)
        self.source.touch()

        cache = self.root / "cache"
        libs = cache / "libs"
        libs.mkdir(parents=True)
        for name in ("android-all", "coroutines", "coroutines-android", "okhttp", "okio"):
            (libs / f"{name}.jar").touch()
        compiler = cache / "kotlinc" / "bin" / "kotlinc"
        compiler.parent.mkdir(parents=True)
        compiler.write_text(
            """#!/usr/bin/env bash
set -eu
output=
saw_source=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    -d) output=$2; shift ;;
    */'Screen with spaces.kt') saw_source=1 ;;
  esac
  shift
done
if [ "$output" = out ]; then
  mkdir -p out
  touch out/Fake.class
elif [ "$output" = out-syntax ] && [ "$saw_source" -eq 1 ]; then
  printf '%s' "$FIXTURE_DIAGNOSTICS" >&2
  exit "$FIXTURE_STATUS"
else
  echo "Unexpected compiler arguments" >&2
  exit 99
fi
""",
            encoding="utf-8",
            newline="\n",
        )
        compiler.chmod(0o755)
        self.bash_env = self.root / "no-downloads.sh"
        self.bash_env.write_text(
            "curl() { echo 'Unexpected download' >&2; return 98; }\n"
            "unzip() { echo 'Unexpected extraction' >&2; return 98; }\n",
            encoding="utf-8",
            newline="\n",
        )

    def run_check(self, status, diagnostics=""):
        env = {
            **os.environ,
            "BASH_ENV": self.bash_env.as_posix(),
            "FIXTURE_STATUS": str(status),
            "FIXTURE_DIAGNOSTICS": diagnostics,
        }
        result = subprocess.run(
            [bash, "--noprofile", "--norc", "tools/compile-data-layer.sh", "cache"],
            cwd=self.root,
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertNotIn("Unexpected download", result.stderr)
        self.assertNotIn("Unexpected compiler arguments", result.stderr)
        return result

    def test_reports_compiler_outcomes(self):
        unresolved = "e: file:///Screen.kt:5:1 Unresolved reference 'Compose'.\n"
        oom = "Caused by: java.lang.OutOfMemoryError: Java heap space\n"
        cases = (
            (0, "", 0, "ошибок разбора нет"),
            (1, unresolved, 0, "часть зависимостей недоступна"),
            (1, "Screen.kt:5:1: error: unresolved reference: Compose\n", 0, "часть зависимостей недоступна"),
            (1, "e: Screen.kt:3:1 Expecting an expression\n" + unresolved, 1, "ошибки разбора"),
            (1, "e: Screen.kt:2:1 Conflicting import\n" + unresolved, 1, "конфликтующие импорты"),
            (1, "", 1, "не завершилась"),
            (1, "Error: Could not create the Java Virtual Machine.\n", 1, "не завершилась"),
            (1, unresolved + oom, 1, "не завершилась"),
            (1, oom + unresolved, 1, "не завершилась"),
            (1, unresolved + "exception: java.lang.OutOfMemoryError: Java heap space\n", 1, "не завершилась"),
            (1, unresolved + "# There is insufficient memory for the Java Runtime Environment to continue.\n", 1, "не завершилась"),
            (1, "# A fatal error has been detected by the Java Runtime Environment:\n" + unresolved, 1, "не завершилась"),
            (1, unresolved + "kotlinc: line 98: 111 Terminated\n", 1, "не завершилась"),
            (0, oom, 1, "не завершилась"),
            (2, unresolved, 2, "не завершилась"),
            (137, unresolved, 137, "не завершилась"),
            (143, unresolved, 143, "не завершилась"),
        )
        for status, diagnostics, expected, message in cases:
            with self.subTest(status=status, diagnostics=diagnostics):
                result = self.run_check(status, diagnostics)
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode, expected, output)
                self.assertIn(message, output)
                self.assertEqual("✓ ошибок разбора нет" in output, expected == 0)

    def test_rejects_an_empty_source_tree(self):
        self.source.unlink()
        result = self.run_check(0)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("не найдены исходники Kotlin", result.stderr)
        self.assertNotIn("✓ ошибок разбора нет", result.stdout)

    def test_rejects_a_failed_source_scan(self):
        self.source.unlink()
        self.source.parent.rmdir()
        result = self.run_check(0)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("✓ ошибок разбора нет", result.stdout)
