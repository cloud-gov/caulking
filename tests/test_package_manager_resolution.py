"""Run in the workspace sandbox after separately provisioning the pinned tools.

PACKAGE_MANAGER_TEST_BIN_DIR: direct manager bin directory (otherwise use PATH).
PACKAGE_MANAGER_TEST_NODE: absolute Node 22 executable (otherwise use PATH).
No installation or network requests are performed by this suite.
"""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "resolve-package-manager.py"
SPEC = importlib.util.spec_from_file_location("resolver", SCRIPT)
resolver = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(resolver)
VERSIONS = json.loads((ROOT / "tools" / "package-manager-test-versions.json").read_text())


class ResolutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        search_path = os.environ.get("PACKAGE_MANAGER_TEST_BIN_DIR", os.environ.get("PATH", ""))
        cls.node = os.environ.get("PACKAGE_MANAGER_TEST_NODE") or shutil.which("node")
        cls.managers = {name: shutil.which(name, path=search_path) for name in ("yarn", "pnpm")}
        if not cls.node or not all(cls.managers.values()):
            raise RuntimeError("Provision Node 22 and direct yarn@1.22.22 / pnpm@9.15.9 packages; see docs/package-manager-resolution.md")
        cls.node = str(Path(cls.node).resolve())
        cls.managers = {name: str(Path(path).resolve()) for name, path in cls.managers.items()}

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="manager fixtures with spaces ")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.repo = self.base / "consumer"
        self.repo.mkdir()
        self.bin = self.base / "minimal bin"
        self.bin.mkdir()
        (self.bin / "node").symlink_to(self.node)
        for name, entry in self.managers.items():
            (self.bin / name).symlink_to(entry)
        self.env = dict(os.environ, PATH=str(self.bin))
        self.manifest()

    def manifest(self, manager="yarn", **extra):
        document = {"packageManager": f"{manager}@{VERSIONS[manager]}"}
        document.update(extra)
        (self.repo / "package.json").write_text(json.dumps(document))

    def command(self, *args):
        return [sys.executable, "-I", str(SCRIPT), "--repo", str(self.repo), *map(str, args)]

    def run_cli(self, *args, success=True, contains=None):
        result = subprocess.run(self.command(*args), env=self.env, capture_output=True,
                                text=True, timeout=15, check=False)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        diagnostic = json.loads(result.stderr)["error"]
        if contains:
            self.assertIn(contains, diagnostic)
        return diagnostic

    def fake_package(self, source, manager="yarn", name=None, version=None, bins=None):
        root = self.base / ("fixture-" + manager)
        entry = root / resolver.ENTRYPOINTS[manager]
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(source)
        manifest = {"name": name or manager, "version": version or VERSIONS[manager],
                    "bin": bins if bins is not None else {manager: resolver.ENTRYPOINTS[manager]}}
        (root / "package.json").write_text(json.dumps(manifest))
        return entry

    def test_real_installed_managers(self):
        for manager in ("yarn", "pnpm"):
            with self.subTest(manager=manager):
                self.manifest(manager)
                result = self.run_cli()
                self.assertEqual(result["manager"], manager)
                self.assertEqual(result["requested"], VERSIONS[manager])
                self.assertEqual(result["observed"], VERSIONS[manager])
                self.assertEqual(result["entry"], self.managers[manager])
                self.assertEqual(result["root"], str(self.repo.resolve()))
                self.assertTrue(result["path_preserved"])
                self.assertEqual(result["node"]["path"], self.node)

    def test_explicit_direct_package_outside_path(self):
        (self.bin / "yarn").unlink()
        self.run_cli("--manager-executable", self.managers["yarn"], "--node", self.node)

    def test_consumer_configs_scripts_and_environment_are_not_executed(self):
        sentinel = self.base / "must-not-exist"
        poison = self.repo / "poison.cjs"
        poison.write_text(f"require('fs').writeFileSync({json.dumps(str(sentinel))}, 'BAD'); process.exit(83);")
        (self.repo / ".yarnrc").write_text(f'yarn-path "{poison}"\n')
        (self.repo / ".yarnrc.yml").write_text(f"yarnPath: {json.dumps(str(poison))}\n")
        (self.repo / ".npmrc").write_text("registry=http://127.0.0.1:1\nonload-script=" + str(poison))
        self.env.update(NODE_OPTIONS=f"--require={poison}", NODE_PATH=str(self.repo),
                        npm_config_onload_script=str(poison), NPM_CONFIG_REGISTRY="http://127.0.0.1:1",
                        YARN_PATH=str(poison), PNPM_HOME=str(self.repo), COREPACK_HOME=str(self.repo))
        for manager in ("yarn", "pnpm"):
            self.manifest(manager, scripts={"preinstall": f"node {poison}", "version": f"node {poison}"})
            self.run_cli()
        self.assertFalse(sentinel.exists())

    def test_probe_environment_cwd_and_path(self):
        # This fixture observes the actual child environment, not just the report.
        source = """
const fs = require('fs');
const env = process.env;
if (env.PATH !== EXPECTED_PATH || process.cwd() === REPO || env.HOME !== process.cwd() ||
    env.NODE_OPTIONS || env.NODE_PATH || env.npm_config_registry || env.NPM_CONFIG_REGISTRY ||
    env.PNPM_HOME || env.YARN_PATH || env.COREPACK_HOME || env.SECRET_CANARY ||
    env.YARN_IGNORE_PATH !== '1' || env.COREPACK_ENABLE_NETWORK !== '0' ||
    (fs.statSync(process.cwd()).mode & 0o077) !== 0 ||
    process.argv.length !== 3 || process.argv[2] !== '--version') process.exit(81);
console.log('1.22.22');
"""
        path = str(self.bin) + ":" + str(self.bin) + "/"
        self.env.update(PATH=path, SECRET_CANARY="do-not-forward", NODE_OPTIONS="--invalid",
                        NODE_PATH="bad", npm_config_registry="bad", NPM_CONFIG_REGISTRY="bad",
                        PNPM_HOME="bad", YARN_PATH="bad", COREPACK_HOME="bad")
        entry = self.fake_package(source.replace("EXPECTED_PATH", json.dumps(path)).replace("REPO", json.dumps(str(self.repo))))
        self.run_cli("--manager-executable", entry)

    def test_unsafe_temp_bases_rejected_without_execution_or_added_files(self):
        sentinel = self.base / "must-not-execute"
        node_dir = self.base / "node installation"
        node_dir.mkdir()
        node = node_dir / "node"
        node.write_text("#!/bin/sh\nprintf BAD > '" + str(sentinel) + "'\nprintf 'v22.23.2\\n'\n")
        node.chmod(0o700)
        entry = self.fake_package("throw Error('must not execute')")
        package_root = entry.parent.parent
        for tree in (self.repo, package_root, node_dir):
            nested = tree / "nested temp"
            nested.mkdir()
            alias = self.base / (tree.name + " alias")
            alias.symlink_to(nested, target_is_directory=True)
            for candidate in (tree, nested, alias):
                for variable in ("TMPDIR", "TEMP", "TMP"):
                    with self.subTest(tree=tree.name, candidate=str(candidate), variable=variable):
                        for key in ("TMPDIR", "TEMP", "TMP"):
                            self.env.pop(key, None)
                        self.env[variable] = str(candidate)
                        before = sorted(str(path.relative_to(self.base)) for path in self.base.rglob("*"))
                        self.run_cli("--manager-executable", entry, "--node", node,
                                     success=False, contains="outside the consumer")
                        after = sorted(str(path.relative_to(self.base)) for path in self.base.rglob("*"))
                        self.assertEqual(before, after)
                        self.assertFalse(sentinel.exists())

    def test_invalid_temp_base_and_no_fallback(self):
        for value in ("", "relative", str(self.base / "missing"), str(self.repo / "package.json")):
            with self.subTest(value=value):
                self.env.update(TMPDIR=value, TEMP=str(self.base), TMP=str(self.base))
                self.run_cli(success=False, contains="absolute existing directory")

    def test_safe_sibling_temp_base_and_fallback_variables(self):
        # A common ancestor is allowed; the actual private cwd is a sibling of
        # the consumer, not inside it. Exercise physical symlink normalization.
        alias = self.base / "safe base alias"
        alias.symlink_to(self.base, target_is_directory=True)
        for variable in ("TMPDIR", "TEMP", "TMP"):
            with self.subTest(variable=variable):
                for key in ("TMPDIR", "TEMP", "TMP"):
                    self.env.pop(key, None)
                self.env[variable] = str(alias)
                self.run_cli()
                self.assertEqual(list(self.base.glob("caulking-manager-*")), [])
        for key in ("TMPDIR", "TEMP", "TMP"):
            self.env.pop(key, None)
        self.run_cli()

    def test_missing_manager_does_not_fall_back_to_competing_manager(self):
        (self.bin / "yarn").unlink()
        self.run_cli(success=False, contains="missing from PATH")

    def test_same_name_path_precedence_and_explicit_override(self):
        bad_bin = self.base / "earlier competing bin"
        bad_bin.mkdir()
        sentinel = self.base / "bad candidate executed"
        source = "#!/usr/bin/env node\nrequire('fs').writeFileSync(" + json.dumps(str(sentinel)) + ", 'BAD');\n"
        for manager, options, diagnostic in (
                ("yarn", {"name": "corepack"}, "Corepack"),
                ("pnpm", {"version": "9.15.8"}, "installed package name/version")):
            with self.subTest(manager=manager):
                self.manifest(manager)
                bad_entry = self.fake_package(source, manager=manager, **options)
                bad_entry.chmod(0o700)
                (bad_bin / manager).symlink_to(bad_entry)
                self.env["PATH"] = str(bad_bin) + os.pathsep + str(self.bin)
                # The later real package must not rescue an earlier invalid
                # same-name candidate; neither candidate is probed on refusal.
                self.run_cli(success=False, contains=diagnostic)
                self.assertFalse(sentinel.exists())

                self.env["PATH"] = str(self.bin) + os.pathsep + str(bad_bin)
                result = self.run_cli()
                self.assertEqual(result["entry"], self.managers[manager])
                self.assertEqual(result["observed"], VERSIONS[manager])

                self.env["PATH"] = str(bad_bin) + os.pathsep + str(self.bin)
                result = self.run_cli("--manager-executable", self.managers[manager])
                self.assertEqual(result["entry"], self.managers[manager])
                self.assertEqual(result["observed"], VERSIONS[manager])
                self.assertFalse(sentinel.exists())

    def test_missing_node(self):
        (self.bin / "node").unlink()
        self.run_cli(success=False, contains="missing from PATH")

    def test_node_version_is_actually_checked(self):
        node = self.base / "test node"
        for version in ("v18.20.0", "v20.0.0", "v23.0.0", "v22.0.0-rc.1", "unexpected"):
            with self.subTest(version=version):
                node.write_text("#!/bin/sh\nprintf '%s\\n' '" + version + "'\n")
                node.chmod(0o700)
                self.run_cli("--node", node, success=False, contains="unsupported Node")

    def test_invalid_path(self):
        for path in ("", ":/bin", "/bin:", "/bin::/usr/bin", ".:/bin", "relative"):
            with self.subTest(path=path):
                self.env["PATH"] = path
                self.run_cli(success=False, contains="absolute, nonempty")

    def test_relative_overrides_rejected(self):
        for option in ("--manager-executable", "--node"):
            self.run_cli(option, "relative", success=False, contains="absolute")

    def test_selection_rejections(self):
        for value in (None, 12, {}, "npm@10.0.0", "yarn", "yarn@^1.22.22", "yarn@1.22.21",
                      "yarn@1.22.22+sha512.abc", "yarn@01.22.22", "yarn@1.22.22-rc.1",
                      "pnpm@9.15.8", "pnpm@10.0.0"):
            with self.subTest(value=value):
                (self.repo / "package.json").write_text(json.dumps({"packageManager": value}))
                self.run_cli(success=False)

    def test_berry_is_explicitly_unsupported(self):
        self.manifest(packageManager="yarn@4.9.1")
        self.run_cli(success=False, contains="Berry")

    def test_no_lockfile_inference(self):
        (self.repo / "package.json").write_text("{}")
        (self.repo / "yarn.lock").write_text("")
        (self.repo / "pnpm-lock.yaml").write_text("")
        self.run_cli(success=False, contains="no lockfile inference")

    def test_strict_json(self):
        for data in (b'{"packageManager":"yarn@1.22.22","packageManager":"pnpm@9.15.9"}',
                     b'{"x":{"a":1,"a":2}}', b'{"a":NaN}', b'[]', b'{', b'\xff',
                     b'{"x":' + b'[' * 33 + b'0' + b']' * 33 + b'}', b' ' * 262145):
            with self.subTest(data=data[:50]):
                (self.repo / "package.json").write_bytes(data)
                self.run_cli(success=False)

    def test_missing_symlink_directory_fifo_manifest(self):
        target = self.repo / "package.json"
        target.unlink()
        self.run_cli(success=False)
        other = self.base / "other.json"
        other.write_text('{"packageManager":"yarn@1.22.22"}')
        target.symlink_to(other)
        self.run_cli(success=False)
        target.unlink()
        target.mkdir()
        self.run_cli(success=False)
        target.rmdir()
        os.mkfifo(target)
        self.run_cli(success=False)

    def test_corepack_name_rejected_before_any_execution(self):
        sentinel = self.base / "executed"
        entry = self.fake_package(f"require('fs').writeFileSync({json.dumps(str(sentinel))}, 'BAD');", name="corepack")
        self.run_cli("--manager-executable", entry, "--node", self.base / "missing-node",
                     success=False, contains="Corepack")
        self.assertFalse(sentinel.exists())

    def test_corepack_path_rejected(self):
        entry = self.base / "corepack" / "dist" / "yarn.js"
        entry.parent.mkdir(parents=True)
        entry.write_text("throw Error('must not execute')")
        self.run_cli("--manager-executable", entry, success=False, contains="Corepack")

    def test_shell_wrapper_and_unknown_layout_rejected(self):
        entry = self.base / "wrapper"
        entry.write_text("#!/bin/sh\nexit 99\n")
        self.run_cli("--manager-executable", entry, success=False, contains="unknown manager layout")

    def test_metadata_mismatch_and_bin_manifest_rejected(self):
        for options in ({"name": "unexpected"}, {"version": "1.22.21"}, {"bins": {"yarn": "other.js"}},
                        {"bins": "bin/yarn.js"}):
            with self.subTest(options=options):
                entry = self.fake_package("throw Error('must not execute')", **options)
                self.run_cli("--manager-executable", entry, success=False, contains="installed package")

    def test_metadata_symlink_rejected(self):
        entry = self.fake_package("throw Error('must not execute')")
        metadata = entry.parent.parent / "package.json"
        saved = metadata.with_suffix(".saved")
        metadata.rename(saved)
        metadata.symlink_to(saved)
        self.run_cli("--manager-executable", entry, success=False, contains="non-symlink")

    def test_installed_metadata_has_same_json_bounds(self):
        entry = self.fake_package("throw Error('must not execute')")
        metadata = entry.parent.parent / "package.json"
        for data in (b'{"name":"yarn","name":"yarn"}', b' ' * 262145,
                     b'{"a":' + b'[' * 33 + b'0' + b']' * 33 + b'}'):
            metadata.write_bytes(data)
            self.run_cli("--manager-executable", entry, success=False)

    def test_observed_wrong_version_or_output_rejected(self):
        for source in ("console.log('1.22.21')", "console.log('noise\\n1.22.22')", "process.exit(2)",
                       "process.stdout.write(Buffer.from([255]))"):
            entry = self.fake_package(source)
            self.run_cli("--manager-executable", entry, success=False)

    def test_output_bounded_on_both_streams(self):
        for stream in ("stdout", "stderr"):
            entry = self.fake_package(f"process.{stream}.write('x'.repeat(65537)); setInterval(()=>{{}}, 1000)")
            self.run_cli("--manager-executable", entry, success=False, contains="64 KiB")

    def test_timeout(self):
        entry = self.fake_package("setInterval(()=>{}, 1000)")
        started = time.monotonic()
        self.run_cli("--manager-executable", entry, success=False, contains="timeout")
        self.assertLess(time.monotonic() - started, 14)

    def test_term_cleans_process_group(self):
        ready = self.base / "ready"
        survived = self.base / "survived"
        child = "setTimeout(()=>require('fs').writeFileSync(" + json.dumps(str(survived)) + ", 'BAD'), 1800)"
        source = ("require('child_process').spawn(process.execPath, ['-e', " + json.dumps(child) + "]);")
        source += "require('fs').writeFileSync(" + json.dumps(str(ready)) + ", 'ready');setInterval(()=>{}, 1000)"
        entry = self.fake_package(source)
        process = subprocess.Popen(self.command("--manager-executable", entry), env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 5
            while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(ready.exists(), "probe did not start")
            process.send_signal(signal.SIGTERM)
            stdout, stderr = process.communicate(timeout=5)
            self.assertNotEqual(process.returncode, 0)
            self.assertEqual(stdout, "")
            self.assertIn("interrupted", json.loads(stderr)["error"])
            time.sleep(2)
            self.assertFalse(survived.exists(), "probe descendant survived resolver TERM")
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate()


class PureValidationTests(unittest.TestCase):
    def test_unsafe_temp_selection_precedes_any_tempfile_or_probe(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            repo = base / "consumer"
            repo.mkdir()
            (repo / "package.json").write_text('{"packageManager":"yarn@1.22.22"}')
            package = base / "manager"
            (package / "bin").mkdir(parents=True)
            entry = package / "bin" / "yarn.js"
            entry.write_text("unused")
            (package / "package.json").write_text(json.dumps({
                "name": "yarn", "version": "1.22.22", "bin": {"yarn": "./bin/yarn.js"}}))
            node_dir = base / "node"
            node_dir.mkdir()
            node = node_dir / "node"
            node.write_text("unused")
            node.chmod(0o700)
            args = resolver.argparse.Namespace(repo=str(repo), manager_executable=str(entry), node=str(node))
            with mock.patch.object(resolver.tempfile, "gettempdir") as discover, \
                    mock.patch.object(resolver.tempfile, "TemporaryDirectory") as create, \
                    mock.patch.object(resolver, "probe") as probe:
                for tree in (repo, package, node_dir):
                    with self.subTest(tree=tree.name), mock.patch.dict(os.environ, {"TMPDIR": str(tree), "PATH": str(base)}):
                        with self.assertRaisesRegex(resolver.ResolutionError, "outside the consumer"):
                            resolver.resolve(args)
                discover.assert_not_called()
                create.assert_not_called()
                probe.assert_not_called()

    def test_supported_floor_and_major_ceiling(self):
        for selection in ("yarn@1.22.22", "yarn@1.99.0", "pnpm@9.15.9", "pnpm@9.99.0"):
            self.assertEqual("@".join(resolver.selected_manager({"packageManager": selection})), selection)

    def test_nonstandard_constants(self):
        with self.assertRaises(resolver.ResolutionError):
            resolver.invalid_constant("NaN")

    def test_termination_during_process_creation_and_cleanup(self):
        # Regression: never raise from the signal handler while Popen owns a
        # child that has not been returned, nor while killpg/wait are running.
        termination = resolver.Termination()
        child = mock.Mock()
        child.pid = 12345

        def created(*_args, **_kwargs):
            termination.record(signal.SIGTERM, None)
            return child

        def killed(*_args):
            termination.record(signal.SIGTERM, None)

        with mock.patch.object(resolver.subprocess, "Popen", side_effect=created), \
                mock.patch.object(resolver.os, "killpg", side_effect=killed) as kill, \
                mock.patch.object(resolver.selectors, "DefaultSelector"):
            with self.assertRaisesRegex(resolver.ResolutionError, "interrupted"):
                resolver.probe(["unused"], "/", {}, time.monotonic() + 10, [65536], termination)
            kill.assert_called_once_with(child.pid, signal.SIGKILL)
            child.wait.assert_called_once()
            child.stdout.close.assert_called_once()
            child.stderr.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
