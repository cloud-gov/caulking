"""Real local-hook integration tests; install tools/hook-runner-test-requirements.txt.

No network hook repositories, global hook installation, or ambient runner lookup
inside fixtures. Run in an approved disposable Linux/macOS sandbox.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run-repo-hooks.py"
CONFIG = """repos:
  - repo: local
    hooks:
      - id: custom-check
        name: custom-check
        entry: custom-check
        language: system
        files: '\\.txt$'
"""


class RepoHookRunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.git = shutil.which("git")
        cls.real = {name: shutil.which(name) for name in ("prek", "pre-commit")}
        if not cls.git or not all(cls.real.values()):
            raise RuntimeError("install Git and the pinned real runners; integration tests must not skip")
        cls.git = os.path.abspath(cls.git)
        cls.real = {name: os.path.abspath(path) for name, path in cls.real.items()}
        for name, runner in cls.real.items():
            probe = subprocess.run([runner, "--version"], capture_output=True, timeout=10)
            print(f"real runner baseline: {name} path={runner!r} status={probe.returncode} "
                  f"stdout={probe.stdout[:2048]!r} stderr={probe.stderr[:2048]!r}",
                  file=sys.stderr)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="hook runner ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "repo with spaces"
        self.repo.mkdir()
        self.bin = self.root / "custom tools"
        self.bin.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.global_config = self.home / ".gitconfig"
        self.global_config.write_text("[user]\n\tname = Fixture\n\temail = fixture@example.invalid\n")
        self.global_config_before = self.global_config.read_bytes()
        self.log = self.root / "runner.jsonl"
        self.hook_log = self.root / "hook.jsonl"
        # Absolute Python shebangs keep the fixture independent of PATH Python.
        # Do not resolve sys.executable: the venv's location is significant.
        self.python = os.path.abspath(sys.executable)
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.startswith("GIT_") and key not in (
                "PYTHONPATH", "PYTHONHOME", "BASH_ENV", "ENV", "PRE_COMMIT_HOME",
                "PREK_HOME", "XDG_CACHE_HOME", "SKIP", "PRE_COMMIT_ALLOW_NO_CONFIG",
                "PREK_ALLOW_NO_CONFIG", "PRE_COMMIT_COLOR", "PREK_COLOR",
            )
        }
        self.env.update({
            "PATH": str(self.bin),
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / "config"),
            "XDG_CACHE_HOME": str(self.home / "cache"),
            "PRE_COMMIT_HOME": str(self.home / "pre-commit"),
            "PREK_HOME": str(self.home / "prek"),
            "RUNNER_LOG": str(self.log),
            "HOOK_LOG": str(self.hook_log),
            "EXPECTED_PATH": str(self.bin),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        })
        (self.bin / "git").symlink_to(self.git)
        self.write_executable(self.bin / "custom-check", """
import json, os, pathlib, sys
with open(os.environ['HOOK_LOG'], 'a') as log:
    log.write(json.dumps({'path': os.environ['PATH'], 'args': sys.argv[1:]}) + '\\n')
if os.environ['PATH'] != os.environ['EXPECTED_PATH']:
    sys.exit(19)
sys.exit(1 if any('BAD' in pathlib.Path(p).read_text() for p in sys.argv[1:]) else 0)
""")
        self.git_run("init", "-q")
        self.git_run("config", "user.name", "Fixture")
        self.git_run("config", "user.email", "fixture@example.invalid")
        self.git_run("config", "core.hooksPath", str(self.root / "no hooks"))
        (self.repo / ".pre-commit-config.yaml").write_text(CONFIG)
        (self.repo / "sample.txt").write_text("GOOD\n")
        self.git_run("add", ".")
        self.git_run("commit", "-qm", "fixture: baseline")
        self.git_config_before = (self.repo / ".git" / "config").read_bytes()

    def tearDown(self):
        self.assertEqual((self.repo / ".git" / "config").read_bytes(), self.git_config_before)
        self.assertEqual(self.global_config.read_bytes(), self.global_config_before)

    def write_executable(self, path, body):
        path.write_text(f"#!{self.python} -I\n" + body)
        path.chmod(0o755)

    def git_run(self, *args):
        return subprocess.run(
            [self.git, *args], cwd=self.repo, env=self.env,
            check=True, capture_output=True, timeout=20,
        )

    def wrap(self, name, filename=None, before_exec=""):
        path = self.bin / (filename or name)
        self.write_executable(path, f"""
import json, os, sys
with open(os.environ['RUNNER_LOG'], 'a') as log:
    log.write(json.dumps({{'runner': {name!r}, 'args': sys.argv[1:], 'path': os.environ['PATH']}}) + '\\n')
{before_exec}
os.execv({self.real[name]!r}, [{self.real[name]!r}, *sys.argv[1:]])
""")
        return path

    def records(self, path=None):
        path = path or self.log
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def invoke(self, *args, mode="--all-files", repo=None, env=None, cwd=None):
        return subprocess.run(
            [self.python, "-I", str(SCRIPT), "--repo", str(repo or self.repo), mode, *args],
            cwd=cwd or self.root, env=env or self.env, capture_output=True, timeout=25,
        )

    def assert_success(self, result):
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))

    def test_prefer_real_prek_and_preserve_path(self):
        self.wrap("prek")
        self.wrap("pre-commit")
        # Duplicates and nonexistent absolute tool paths are retained verbatim.
        self.env["PATH"] = str(self.bin) + ":/nonexistent:" + str(self.bin)
        self.env["EXPECTED_PATH"] = self.env["PATH"]
        result = self.invoke()
        self.assert_success(result)
        self.assertIn(b"prek 0.4.0", result.stderr)
        records = self.records()
        self.assertEqual([item["runner"] for item in records], ["prek", "prek"])
        self.assertEqual(records[1]["args"], [
            "run", "--config", str(self.repo / ".pre-commit-config.yaml"),
            "--stage", "pre-commit", "--show-diff-on-failure", "--all-files",
        ])
        self.assertTrue(self.records(self.hook_log))
        self.assertTrue(all(item["path"] == self.env["PATH"] for item in records + self.records(self.hook_log)))

    def test_real_pre_commit_fallback_only_when_prek_absent(self):
        self.wrap("pre-commit")
        result = self.invoke()
        self.assert_success(result)
        self.assertIn(b"pre-commit 4.2.0", result.stderr)
        self.assertEqual([item["runner"] for item in self.records()], ["pre-commit", "pre-commit"])
        self.assertIn("--hook-stage", self.records()[1]["args"])
        self.assertTrue(self.records(self.hook_log))

    def test_absolute_override_identity_not_filename(self):
        self.wrap("prek")
        override = self.wrap("pre-commit", "operator wrapper")
        self.assert_success(self.invoke("--runner", str(override)))
        self.assertEqual([item["runner"] for item in self.records()], ["pre-commit", "pre-commit"])

    def test_relative_empty_and_unset_path_refused_before_execution(self):
        self.wrap("prek")
        self.wrap("pre-commit")
        for value in ("", self.bin.name, str(self.bin) + ":", ":" + str(self.bin),
                      str(self.bin) + ":relative", None):
            with self.subTest(path=value):
                env = dict(self.env)
                if value is None:
                    del env["PATH"]
                else:
                    env["PATH"] = value
                result = self.invoke(env=env)
                self.assertEqual(result.returncode, 2)
                self.assertIn(b"only absolute, nonempty entries", result.stderr)
                self.assertEqual(self.records(), [])
                self.assertEqual(self.records(self.hook_log), [])

    def test_real_hook_failure_never_retries(self):
        for name in self.real:
            with self.subTest(runner=name):
                self.wrap("prek")
                override = self.wrap("pre-commit") if name == "pre-commit" else self.bin / "prek"
                self.wrap("pre-commit")
                self.log.unlink(missing_ok=True)
                (self.repo / "sample.txt").write_text("BAD\n")
                result = self.invoke("--runner", str(override))
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual([item["runner"] for item in self.records()], [name, name])
                self.assertIn(b"Failed", result.stdout + result.stderr)

    def test_default_prek_hook_failure_does_not_fallback(self):
        self.wrap("prek")
        self.wrap("pre-commit")
        (self.repo / "sample.txt").write_text("BAD\n")
        self.assertEqual(self.invoke().returncode, 1)
        self.assertEqual([item["runner"] for item in self.records()], ["prek", "prek"])

    def test_framework_rejects_invalid_yaml_without_fallback(self):
        self.wrap("prek")
        self.wrap("pre-commit")
        (self.repo / ".pre-commit-config.yaml").write_text("repos: [\n")
        self.assertNotEqual(self.invoke().returncode, 0)
        self.assertEqual([item["runner"] for item in self.records()], ["prek", "prek"])

    def test_real_staged_vs_all_files(self):
        for name in self.real:
            with self.subTest(runner=name):
                runner = self.wrap(name)
                (self.repo / "sample.txt").write_text("GOOD staged\n")
                self.git_run("add", "sample.txt")
                (self.repo / "sample.txt").write_text("BAD unstaged\n")
                self.assert_success(self.invoke("--runner", str(runner), mode="--staged"))
                self.assertEqual((self.repo / "sample.txt").read_text(), "BAD unstaged\n")
                result = self.invoke("--runner", str(runner))
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertNotIn("--all-files", self.records()[-3]["args"])

    def test_missing_runners_is_error(self):
        result = self.invoke()
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"neither prek nor pre-commit", result.stderr)

    def test_isolated_adapter_ignores_python_bootstrap_environment(self):
        marker = self.root / "pythonpath-loaded"
        (self.root / "argparse.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).touch()\nraise RuntimeError('shadowed')\n"
        )
        # No runner: this tests only the adapter bootstrap, not child Python,
        # whose inherited bootstrap environment remains operator authority.
        result = self.invoke(env=dict(self.env, PYTHONPATH=str(self.root),
                                      PYTHONHOME=str(self.root / "not-python")))
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"neither prek nor pre-commit", result.stderr)
        self.assertFalse(marker.exists())

    def test_nested_nonrepo_and_bare_rejected(self):
        self.wrap("prek")
        nested = self.repo / "nested"
        nested.mkdir()
        bare = self.root / "bare"
        self.git_run("init", "--bare", str(bare))
        for path in (nested, self.root, bare):
            with self.subTest(path=path):
                self.assertEqual(self.invoke(repo=path).returncode, 2)
                self.assertEqual(self.records(), [])

    def test_physical_root_symlink_is_accepted(self):
        self.wrap("prek")
        alias = self.root / "alias"
        alias.symlink_to(self.repo, target_is_directory=True)
        self.assert_success(self.invoke(repo=alias))

    def test_git_overrides_cannot_retarget_repository(self):
        self.wrap("prek")
        env = dict(self.env, GIT_DIR=str(self.root / "missing"), GIT_WORK_TREE=str(self.root),
                   GIT_INDEX_FILE=str(self.root / "wrong-index"), GIT_CONFIG_COUNT="1",
                   GIT_CONFIG_KEY_0="core.bare", GIT_CONFIG_VALUE_0="true")
        self.assert_success(self.invoke(env=env))
        self.assertFalse((self.root / "wrong-index").exists())

    def test_configuration_must_be_direct_bounded_regular_file(self):
        self.wrap("prek")
        config = self.repo / ".pre-commit-config.yaml"
        config.unlink()
        self.assertEqual(self.invoke().returncode, 2)
        config.symlink_to(self.repo / "sample.txt")
        self.assertEqual(self.invoke().returncode, 2)
        config.unlink()
        config.mkdir()
        self.assertEqual(self.invoke().returncode, 2)
        config.rmdir()
        os.mkfifo(config)
        self.assertEqual(self.invoke().returncode, 2)
        config.unlink()
        for content in (b"x" * (64 * 1024 + 1), b"repos: []\0"):
            config.write_bytes(content)
            self.assertEqual(self.invoke().returncode, 2)
        self.assertEqual(self.records(), [])

    def test_operator_skip_is_preserved_not_a_guarantee_all_hooks_ran(self):
        for name in self.real:
            with self.subTest(runner=name):
                runner = self.wrap(name)
                (self.repo / "sample.txt").write_text("BAD\n")
                result = self.invoke("--runner", str(runner), env=dict(self.env, SKIP="custom-check"))
                self.assertEqual(result.returncode, 1 if name == "prek" else 0,
                                 (result.stdout, result.stderr))
                if name == "prek":
                    self.assertIn(b"No hooks found after filtering", result.stderr)
                self.assertEqual(self.records(self.hook_log), [])

    def test_empty_configuration_is_framework_policy(self):
        (self.repo / ".pre-commit-config.yaml").write_text("repos: []\n")
        for name in self.real:
            with self.subTest(runner=name):
                runner = self.wrap(name)
                result = self.invoke("--runner", str(runner))
                self.assertEqual(result.returncode, 1 if name == "prek" else 0,
                                 (result.stdout, result.stderr))
                if name == "prek":
                    self.assertIn(b"No hooks found after filtering", result.stderr)
                self.assertEqual(self.records(self.hook_log), [])

    def test_missing_configuration_rejected_despite_framework_optout(self):
        self.wrap("prek")
        (self.repo / ".pre-commit-config.yaml").unlink()
        env = dict(self.env, PRE_COMMIT_ALLOW_NO_CONFIG="1", PREK_ALLOW_NO_CONFIG="1")
        self.assertEqual(self.invoke(env=env).returncode, 2)
        self.assertEqual(self.records(), [])

    def test_required_mode_and_override_validation(self):
        self.wrap("prek")
        for args in (("--runner", "prek"), ("--runner", str(self.root / "absent")),
                     ("--runner", str(self.repo)), ("--timeout", "0"), ("--timeout", "301"),
                     ("--staged",)):
            with self.subTest(args=args):
                self.assertEqual(self.invoke(*args).returncode, 2)
        result = subprocess.run([self.python, "-I", str(SCRIPT), "--repo", str(self.repo)],
                                env=self.env, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.records(), [])

    def test_probe_failure_wrong_identity_and_versions_do_not_fallback(self):
        self.wrap("pre-commit")
        cases = ["sys.exit(7)", "print('unknown 1.0.0'); sys.exit(0)",
                 "print('pre-commit 4.2.0'); sys.exit(0)",
                 "print('prek 0.3.9'); sys.exit(0)", "print('prek 1.0.0'); sys.exit(0)",
                 "print('prek 0.4.0rc1'); sys.exit(0)"]
        for body in cases:
            with self.subTest(probe=body):
                self.log.unlink(missing_ok=True)
                self.wrap("prek", before_exec=body)
                self.assertEqual(self.invoke().returncode, 2)
                self.assertEqual([item["runner"] for item in self.records()], ["prek"])

    def test_pre_commit_version_bounds(self):
        for version in ("4.1.0", "5.0.0"):
            with self.subTest(version=version):
                self.wrap("pre-commit", before_exec=f"print('pre-commit {version}'); sys.exit(0)")
                self.assertEqual(self.invoke().returncode, 2)

    def test_observed_prek_build_banner_runs_real_hooks(self):
        banner = "prek 0.4.0 (b570c73d2 2026-05-14)\n"
        self.wrap("pre-commit")
        self.wrap("prek", before_exec=(
            f"if sys.argv[1] == '--version': sys.stdout.write({banner!r}); sys.exit(0)"
        ))
        result = self.invoke()
        self.assert_success(result)
        self.assertIn(banner.strip().encode(), result.stderr)
        self.assertEqual([item["runner"] for item in self.records()], ["prek", "prek"])
        self.assertTrue(self.records(self.hook_log))

    def test_malformed_build_banners_and_out_of_range_versions_refused(self):
        self.wrap("pre-commit")
        banners = [
            "prek 0.4.0 (b570c73d2 2026-05-14) extra\n",
            "prek 0.4.0 (b570c73d2 2026-05-14)\nextra\n",
            "prek 0.4.0\n(b570c73d2 2026-05-14)\n",
            "prek 0.4.0 (b570c73d2 2026-05-14)\n\n",
            "prek 0.4.0 (B570C73D2 2026-05-14)\n",
            "prek 0.4.0 (z570c73d2 2026-05-14)\n",
            "prek 0.4.0 (b570c7 2026-05-14)\n",
            "prek 0.4.0 (" + "a" * 41 + " 2026-05-14)\n",
            "prek 0.4.0 (b570c73d2 2026-5-14)\n",
            "prek 0.4.0 (b570c73d2 2026/05/14)\n",
            "prek 0.4.0 (b570c73d2 2026-05-14\n",
            "prek 0.4.0rc1 (b570c73d2 2026-05-14)\n",
            "prek 0.3.9 (b570c73d2 2026-05-14)\n",
            "prek 1.0.0 (b570c73d2 2026-05-14)\n",
        ]
        for banner in banners:
            with self.subTest(banner=banner):
                self.log.unlink(missing_ok=True)
                self.wrap("prek", before_exec=f"sys.stdout.write({banner!r}); sys.exit(0)")
                result = self.invoke()
                self.assertEqual(result.returncode, 2, (result.stdout, result.stderr))
                self.assertEqual([item["runner"] for item in self.records()], ["prek"])
                self.assertEqual(self.records(self.hook_log), [])

    def test_pre_commit_build_suffix_is_not_accepted_for_explicit_override(self):
        banner = "pre-commit 4.2.0 (b570c73d2 2026-05-14)\n"
        runner = self.wrap("pre-commit", "operator wrapper", before_exec=(
            f"sys.stdout.write({banner!r}); sys.exit(0)"
        ))
        result = self.invoke("--runner", str(runner))
        self.assertEqual(result.returncode, 2, (result.stdout, result.stderr))
        self.assertEqual([item["runner"] for item in self.records()], ["pre-commit"])
        self.assertEqual(self.records(self.hook_log), [])

    def test_unlaunchable_selected_runner_does_not_fallback(self):
        self.wrap("pre-commit")
        broken = self.bin / "prek"
        broken.write_text("#!/nonexistent/interpreter\n")
        broken.chmod(0o755)
        self.assertEqual(self.invoke().returncode, 2)
        self.assertEqual(self.records(), [])

    def test_probe_output_limit_does_not_fallback(self):
        self.wrap("pre-commit")
        self.wrap("prek", before_exec="os.write(1, b'x' * (1024 * 1024 + 1)); sys.exit(0)")
        result = self.invoke()
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"output exceeds 1 MiB", result.stderr)
        self.assertEqual(result.stdout, b"")
        self.assertEqual([item["runner"] for item in self.records()], ["prek"])

    def test_child_statuses_are_not_masked(self):
        # Fault injection only; successful integration above always execs real runners.
        for code in (0, 2, 17, 125, 126):
            with self.subTest(code=code):
                self.wrap("prek", before_exec=f"if sys.argv[1] == 'run': sys.exit({code})")
                result = self.invoke()
                self.assertEqual(result.returncode, code if code <= 125 else 2,
                                 (result.stdout, result.stderr))

    def test_output_limit_is_combined_and_bounded(self):
        self.wrap("pre-commit")
        self.wrap("prek", before_exec="""
if sys.argv[1] == 'run':
    os.write(1, b'x' * (600 * 1024))
    os.write(2, b'y' * (600 * 1024))
    sys.exit(0)
""")
        result = self.invoke()
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"output exceeds 1 MiB", result.stderr)
        self.assertLess(len(result.stdout) + len(result.stderr), 1024 * 1024 + 1024)
        self.assertEqual([item["runner"] for item in self.records()], ["prek", "prek"])

    def test_timeout_kills_process_group(self):
        marker = self.root / "escaped"
        self.wrap("pre-commit")
        self.wrap("prek", before_exec=f"""
if sys.argv[1] == 'run':
    import subprocess, time
    subprocess.Popen([{self.python!r}, '-I', '-c',
        "import pathlib,time; time.sleep(2); pathlib.Path({str(marker)!r}).touch()"])
    time.sleep(10)
""")
        started = time.monotonic()
        result = self.invoke("--timeout", "1")
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"deadline exceeded", result.stderr)
        self.assertLess(time.monotonic() - started, 5)
        time.sleep(2.2)
        self.assertFalse(marker.exists())
        self.assertTrue(all(item["runner"] == "prek" for item in self.records()))

    def test_shared_timeout_includes_probe(self):
        self.wrap("prek", before_exec="import time; time.sleep(0.65)")
        result = self.invoke("--timeout", "1")
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"deadline exceeded", result.stderr)

    def test_unread_output_pipe_cannot_extend_child_lifetime(self):
        marker = self.root / "outlived-deadline"
        self.wrap("prek", before_exec=f"""
if sys.argv[1] == 'run':
    import subprocess, time
    subprocess.Popen([{self.python!r}, '-I', '-c',
        "import pathlib,time; time.sleep(2); pathlib.Path({str(marker)!r}).touch()"])
    os.write(1, b'x' * (512 * 1024))
    time.sleep(10)
""")
        with subprocess.Popen(
            [self.python, "-I", str(SCRIPT), "--repo", str(self.repo),
             "--all-files", "--timeout", "1"],
            cwd=self.root, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ) as adapter:
            try:
                # Deliberately do not drain either pipe until after the managed
                # group's deadline and the descendant's attempted marker write.
                time.sleep(2.3)
                stdout, stderr = adapter.communicate(timeout=10)
            finally:
                if adapter.poll() is None:
                    adapter.kill()
                    adapter.communicate()
        self.assertEqual(adapter.returncode, 2, (stdout, stderr))
        self.assertIn(b"deadline exceeded", stderr)
        self.assertFalse(marker.exists())
        self.assertEqual(stdout, b"")

    def test_signalled_runner_maps_to_adapter_error(self):
        self.wrap("prek", before_exec=f"if sys.argv[1] == 'run': os.kill(os.getpid(), {signal.SIGTERM})")
        self.assertEqual(self.invoke().returncode, 2)

    def test_adapter_termination_cleans_up_hook_group(self):
        for signum in (signal.SIGTERM, signal.SIGHUP):
            for close_pipes in (False, True):
                with self.subTest(signal=signum, closed_pipes=close_pipes):
                    ready = self.root / "descendant-ready"
                    marker = self.root / "termination-escaped"
                    ready.unlink(missing_ok=True)
                    marker.unlink(missing_ok=True)
                    descendant = (
                        "import os,pathlib,time; "
                        + ("os.close(1); os.close(2); " if close_pipes else "")
                        + f"pathlib.Path({str(ready)!r}).touch(); "
                        + f"time.sleep(2); pathlib.Path({str(marker)!r}).touch()"
                    )
                    self.wrap("prek", before_exec=f"""
if sys.argv[1] == 'run':
    import subprocess, time
    subprocess.Popen([{self.python!r}, '-I', '-c', {descendant!r}])
    if {close_pipes!r}:
        os.close(1)
        os.close(2)
    time.sleep(20)
""")
                    with subprocess.Popen(
                        [self.python, "-I", str(SCRIPT), "--repo", str(self.repo),
                         "--all-files", "--timeout", "15"],
                        cwd=self.root, env=self.env,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    ) as adapter:
                        try:
                            deadline = time.monotonic() + 5
                            while not ready.exists() and time.monotonic() < deadline:
                                if adapter.poll() is not None:
                                    break
                                time.sleep(0.01)
                            self.assertTrue(ready.exists(), "hook descendant did not start")
                            adapter.send_signal(signum)
                            # A burst exercises repeated termination requests;
                            # deterministic cleanup-phase injection is below.
                            for _ in range(10):
                                adapter.send_signal(signum)
                            stdout, stderr = adapter.communicate(timeout=5)
                        finally:
                            if adapter.poll() is None:
                                adapter.kill()
                                adapter.communicate()
                    self.assertEqual(adapter.returncode, 2, (stdout, stderr))
                    self.assertIn(f"interrupted by {signum.name}".encode(), stderr)
                    time.sleep(2.1)
                    self.assertFalse(marker.exists())

    def test_termination_in_spawn_publication_window_and_cleanup(self):
        self.wrap("prek")
        # Run an isolated driver so signal handlers and monkeypatches cannot
        # affect the test process. Popen still creates a real child. Inject a
        # signal after spawn but before returning the child's ownership handle,
        # then inject repeated signals during killpg and wait.
        driver = f"""
import os, runpy, signal, subprocess
namespace = runpy.run_path({str(SCRIPT)!r})
real_popen = subprocess.Popen
real_killpg = os.killpg
children = []
def spawn(*args, **kwargs):
    child = real_popen(*args, **kwargs)
    children.append(child)
    real_wait = child.wait
    def wait(*args, **kwargs):
        os.kill(os.getpid(), signal.SIGHUP)
        os.kill(os.getpid(), signal.SIGTERM)
        return real_wait(*args, **kwargs)
    child.wait = wait
    os.kill(os.getpid(), signal.SIGTERM)
    return child
def killpg(*args):
    os.kill(os.getpid(), signal.SIGTERM)
    os.kill(os.getpid(), signal.SIGHUP)
    return real_killpg(*args)
subprocess.Popen = spawn
os.killpg = killpg
status = namespace['main'](['--repo', {str(self.repo)!r}, '--all-files'])
assert status == 2, status
assert len(children) == 1, children
assert children[0].returncode is not None
try:
    os.waitpid(children[0].pid, os.WNOHANG)
except ChildProcessError:
    pass
else:
    raise AssertionError('direct child was not reaped')
"""
        result = subprocess.run([self.python, "-I", "-c", driver],
                                cwd=self.root, env=self.env, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertIn(b"interrupted by SIGTERM", result.stderr)
        self.assertEqual(self.records(self.hook_log), [])


if __name__ == "__main__":
    unittest.main()
