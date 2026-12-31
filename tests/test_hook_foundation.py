"""Real pre-commit consumers of a disposable, exact-commit provider snapshot.

Run only in a reviewed sandbox. The runner never imports provider code: it
copies an explicit file set, commits that snapshot locally, and lets pre-commit
install/run it in its normal environments. No source checkout is committed or
configured by this suite. Missing pre-commit or runtimes is a failure, not a skip.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = (
    "check-merge-conflict.sh",
    "check-large-files.sh",
    "trailing-whitespace.sh",
    "end-of-file-fixer.sh",
    "check-bash-syntax.sh",
    "check-ruby-syntax.sh",
)
HOOKS = (
    "check-merge-conflict",
    "check-added-large-files",
    "trailing-whitespace",
    "end-of-file-fixer",
    "check-yaml-selfcontained",
    "check-json-selfcontained",
    "bash-syntax",
    "ruby-check",
)
PROVIDER_FILES = (
    ".pre-commit-hooks.yaml",
    "pyproject.toml",
    "LICENSE.md",
    "cloud_gov_pre_commit_checks/__init__.py",
    "cloud_gov_pre_commit_checks/__main__.py",
    *(f"scripts/{name}" for name in SCRIPTS),
)


class HookFoundationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="hook-foundation-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.home = cls.root / "home"
        cls.home.mkdir()
        cls.env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("GIT_", "PYTHON", "PRE_COMMIT"))
            and key not in {"SKIP", "BASH_ENV", "ENV", "RUBYOPT", "RUBYLIB"}
        }
        cls.env.update(
            HOME=str(cls.home),
            XDG_CONFIG_HOME=str(cls.home / "config"),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_SYSTEM=os.devnull,
            GIT_TERMINAL_PROMPT="0",
            PRE_COMMIT_HOME=str(cls.root / "pre-commit-cache"),
            PRE_COMMIT_NO_CONCURRENCY="1",
            LC_ALL="C",
        )
        for tool in ("git", "bash", "ruby"):
            if shutil.which(tool, path=cls.env["PATH"]) is None:
                raise AssertionError(f"required runtime missing: {tool}")
        result = cls.command(
            [sys.executable, "-I", "-m", "pre_commit", "--version"], cls.root
        )
        if result.returncode != 0 or "pre-commit " not in result.stdout:
            raise AssertionError(f"pre-commit is required, not optional:\n{result.stdout}")

        cls.provider = cls.root / "provider"
        cls.provider.mkdir()
        for relative in PROVIDER_FILES:
            source = ROOT / relative
            if source.is_symlink() or not source.is_file():
                raise AssertionError(f"expected regular provider file: {relative}")
            target = cls.provider / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        # Never repair modes here: the snapshot must exercise what consumers get.
        for name in SCRIPTS:
            if not (cls.provider / "scripts" / name).stat().st_mode & stat.S_IXUSR:
                raise AssertionError(f"provider script must be executable: {name}")
        cls.git(cls.provider, "init", "--quiet", "--template=")
        cls.git(cls.provider, "add", "--", *PROVIDER_FILES)
        cls.git(
            cls.provider,
            "-c", "user.name=Hook fixture",
            "-c", "user.email=hook-fixture@example.invalid",
            "-c", "commit.gpgsign=false",
            "commit", "--quiet", "-m", "test: disposable provider snapshot",
        )
        cls.revision = cls.git(cls.provider, "rev-parse", "HEAD").stdout.strip()
        if len(cls.revision) != 40:
            raise AssertionError(f"expected exact snapshot SHA: {cls.revision}")

    @classmethod
    def command(cls, args, cwd, env=None):
        return subprocess.run(
            args, cwd=cwd, env=cls.env if env is None else env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=300, check=False,
        )

    @classmethod
    def git(cls, cwd, *args):
        result = cls.command(["git", "-c", "core.hooksPath=/dev/null", *args], cwd)
        if result.returncode != 0:
            raise AssertionError(f"git fixture setup failed: {args}\n{result.stdout}")
        return result

    def setUp(self):
        self.consumer = self.root / self.id().rsplit(".", 1)[-1]
        self.consumer.mkdir()
        self.git(self.consumer, "init", "--quiet", "--template=")
        # JSON is also valid YAML, avoiding a parser dependency in this runner.
        config = {"repos": [{
            "repo": str(self.provider),
            "rev": self.revision,
            "hooks": [{"id": hook} for hook in HOOKS],
        }]}
        (self.consumer / ".pre-commit-config.yaml").write_text(
            json.dumps(config) + "\n", encoding="utf-8"
        )

    def write(self, name, content):
        path = self.consumer / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
        self.git(self.consumer, "add", "--", name)
        return path

    def run_hook(self, hook, status=0, env=None):
        result = self.command(
            [sys.executable, "-I", "-m", "pre_commit", "run", hook,
             "--all-files", "--verbose", "--color=never"],
            self.consumer, env=env,
        )
        self.assertEqual(result.returncode, status, result.stdout)
        self.assertIn(f"- hook id: {hook}", result.stdout)
        self.assertNotIn("Skipped", result.stdout)
        self.assertNotIn("(no files to check)", result.stdout)
        self.assertNotIn("Traceback", result.stdout)
        self.assertNotIn("Executable `", result.stdout)
        self.assertIn("Passed" if status == 0 else "Failed", result.stdout)
        return result.stdout

    def assert_syntax_batches(self, hook, suffix, valid, invalid, diagnostic):
        names = [f"good file.{suffix}", f"-leading.{suffix}", f"later.{suffix}"]
        for name in names:
            self.write(name, valid)
        self.run_hook(hook)
        for name in names[1:]:
            self.write(name, invalid)
        output = self.run_hook(hook, 1)
        self.assertIn("- exit code: 1", output)
        self.assertIn(diagnostic, output)
        for name in names[1:]:
            self.assertIn(name, output)
            self.assertEqual((self.consumer / name).read_text(), invalid)
        self.assertEqual((self.consumer / names[0]).read_text(), valid)

    def test_bash_batches(self):
        self.assert_syntax_batches(
            "bash-syntax", "sh", "#!/bin/bash\necho safe\n",
            "#!/bin/bash\nif then\n", "syntax error",
        )

    def test_ruby_batches(self):
        self.assert_syntax_batches(
            "ruby-check", "rb", "puts 'safe'\n", "def broken(\n", "syntax error",
        )

    def test_json_batches(self):
        self.assert_syntax_batches(
            "check-json-selfcontained", "json", '{"café": "雪"}\n',
            '{"key": }\n', "JSON check failed: Expecting value",
        )

    def test_yaml_batches(self):
        self.assert_syntax_batches(
            "check-yaml-selfcontained", "yaml", "café: 雪\n",
            "key: [unterminated\n", "YAML check failed: while parsing",
        )

    def test_python_module_shadow_resistance(self):
        cases = (
            ("json", '{"ok": true}\n', '{"key": }\n', "JSON check failed"),
            ("yaml", "ok: true\n", "key: [\n", "YAML check failed"),
        )
        # Provision BOTH Python environments before adding poison. The provider's
        # -I entrypoints defend hook execution, not pre-commit's third-party
        # provisioning subprocesses (such as python -mvirtualenv). Do not depend
        # on another test having populated the shared cache first.
        for suffix, valid, _, _ in cases:
            self.write(f"-shadow input.{suffix}", valid)
            self.run_hook(f"check-{suffix}-selfcontained")

        # During provider execution these files must never run, either from cwd
        # or inherited PYTHONPATH. Keep all hostile inputs and assertions active.
        poison = (
            "from pathlib import Path\n"
            "Path('shadow-executed').touch()\n"
            "raise RuntimeError('CONSUMER SHADOW EXECUTED')\n"
        )
        for name in ("json.py", "yaml.py", "sitecustomize.py", "usercustomize.py",
                     "cloud_gov_pre_commit_checks/__init__.py",
                     "cloud_gov_pre_commit_checks/__main__.py"):
            self.write(name, poison)
        env = dict(self.env, PYTHONPATH=str(self.consumer))
        for suffix, valid, invalid, diagnostic in cases:
            hook = f"check-{suffix}-selfcontained"
            name = f"-shadow input.{suffix}"
            self.write(name, valid)
            self.run_hook(hook, env=env)
            self.write(name, invalid)
            output = self.run_hook(hook, 1, env=env)
            self.assertIn(f"{name}: {diagnostic}", output)
            self.assertIn("- exit code: 1", output)
            self.assertNotIn("CONSUMER SHADOW EXECUTED", output)
        self.assertFalse((self.consumer / "shadow-executed").exists())

    def test_merge_conflict_batches(self):
        names = ["good file.txt", "-leading.txt", "later.txt", "-"]
        for name in names:
            self.write(name, "ordinary text\n")
        self.run_hook("check-merge-conflict")
        for name in names[1:]:
            self.write(name, "<<<<<<< branch\n=======\n>>>>>>> other\n")
        output = self.run_hook("check-merge-conflict", 1)
        self.assertIn("- exit code: 1", output)
        for name in names[1:]:
            self.assertIn(f"Found merge conflict markers in {name}", output)

    def test_merge_conflict_read_error_and_later_file(self):
        # pre-commit filters missing paths, so exercise the read-error boundary
        # directly as well, using only the disposable provider snapshot.
        self.write("later.txt", ">>>>>>> branch\n")
        result = self.command(
            ["bash", str(self.provider / "scripts/check-merge-conflict.sh"),
             "missing file.txt", "later.txt"], self.consumer,
        )
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("Cannot check merge conflict markers in missing file.txt", result.stdout)
        self.assertIn("Found merge conflict markers in later.txt", result.stdout)

    def test_large_file_batches_and_option_filename(self):
        names = ["good file.txt", "-leading.txt", "--maxkb=999999.txt"]
        for name in names:
            self.write(name, b"x" * (500 * 1024))
        self.run_hook("check-added-large-files")
        for name in names[1:]:
            self.write(name, b"x" * (500 * 1024 + 1))
        output = self.run_hook("check-added-large-files", 1)
        self.assertIn("- exit code: 1", output)
        for name in names[1:]:
            self.assertIn(f"ERROR: {name} is 500KB (max: 500KB)", output)

    def assert_fixer_batches(self, hook, dirty, clean, message):
        names = ["good file.txt", "-leading.txt", "later.txt"]
        for name in names:
            self.write(name, clean)
        self.run_hook(hook)
        for name in names[1:]:
            self.write(name, dirty)
        output = self.run_hook(hook, 1)
        self.assertIn("- exit code: 1", output)
        self.assertIn("files were modified by this hook", output)
        for name in names[1:]:
            self.assertIn(f"{message}: {name}", output)
        for name in names:
            self.assertEqual((self.consumer / name).read_bytes(), clean)
        self.run_hook(hook)  # Idempotence through the actual framework.

    def test_trailing_whitespace_batches(self):
        self.assert_fixer_batches(
            "trailing-whitespace", b"a  \nb\t\n", b"a\nb\n", "Fixed trailing whitespace"
        )

    def test_end_of_file_batches(self):
        self.assert_fixer_batches(
            "end-of-file-fixer", b"a\nb\n\n\n", b"a\nb\n", "Fixed end of file"
        )


if __name__ == "__main__":
    unittest.main()
