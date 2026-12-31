"""Offline synthetic contracts plus opt-in genuine, provider-free integration."""

import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "validate-iac-directories.py"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


validator = load("iac_validator", CLI)
installer = load("iac_installer", ROOT / "scripts" / "install-iac-test-tools.py")
VALID = {"valid": True, "error_count": 0, "diagnostics": []}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="iac-tests-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repository with spaces"
        self.repo.mkdir()
        self.config(".")

    def config(self, directory, text='output "answer" { value = 42 }\n', filename="main.tf"):
        path = self.repo / directory
        path.mkdir(parents=True, exist_ok=True)
        (path / filename).write_text(text, encoding="utf-8")
        return path

    def invoke(self, executable, directories=(".",), tool="terraform", extra_env=None):
        args = [sys.executable, "-I", str(CLI), "--repo", str(self.repo), "--tool", tool]
        if executable is not None:
            args += ["--executable", str(executable)]
        for directory in directories:
            args += ["--directory", directory]
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=135,
            env={**os.environ, **(extra_env or {})}, check=False,
        )
        self.assertTrue(result.stdout, result.stderr)
        return result.returncode, json.loads(result.stdout)

    def fake(self, body):
        executable = self.root / "synthetic-tool"
        executable.write_text(f"#!{sys.executable} -I\n" + body, encoding="utf-8")
        executable.chmod(0o700)
        return executable


class SyntheticContracts(Fixture):
    """These tests use mocks/fakes; they do not qualify a genuine tool version."""

    def test_all_paths_preflight_before_any_process(self):
        marker = self.root / "ran"
        executable = self.fake(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
        (self.repo / "empty").mkdir()
        (self.repo / "alias").symlink_to(self.repo, target_is_directory=True)
        (self.repo / "escape").symlink_to(self.root, target_is_directory=True)
        for selection in [(".", "missing"), (".", "empty"), (".", "."),
                          (".", "./"), ("alias",), ("escape",), ("../",),
                          (str(self.repo),), ("",), tuple("." for _ in range(33))]:
            with self.subTest(selection=selection):
                code, _ = self.invoke(executable, selection)
                self.assertEqual(code, 2)
                self.assertFalse(marker.exists())

    def test_component_symlink_rejected_even_inside_root(self):
        self.config("actual/child")
        (self.repo / "link").symlink_to(self.repo / "actual", target_is_directory=True)
        with self.assertRaises(validator.Refusal):
            validator.targets(self.repo, ["link/child"], "terraform")

    def test_direct_only_regular_files_and_extensions(self):
        self.config("parent/child")
        with self.assertRaises(validator.Refusal):
            validator.targets(self.repo, ["parent"], "terraform")
        folder = self.repo / "parent"
        (folder / "link.tf").symlink_to(self.repo / "main.tf")
        with self.assertRaises(validator.Refusal):
            validator.targets(self.repo, ["parent"], "terraform")
        (folder / "link.tf").unlink()
        (folder / "directory.tf").mkdir()
        with self.assertRaises(validator.Refusal):
            validator.targets(self.repo, ["parent"], "terraform")
        self.config("tofu-only", filename="main.tofu")
        self.assertEqual(len(validator.targets(self.repo, ["tofu-only"], "tofu")), 1)
        with self.assertRaises(validator.Refusal):
            validator.targets(self.repo, ["tofu-only"], "terraform")

    def test_total_entry_bound(self):
        # Small patched bound exercises the same total-across-targets counter.
        self.config("nested")
        with mock.patch.object(validator, "MAX_ENTRIES", 2):
            with self.assertRaises(validator.Refusal):
                validator.targets(self.repo, [".", "nested"], "terraform")

    def test_physical_root_may_have_operator_symlink(self):
        alias = self.root / "operator-root"
        alias.symlink_to(self.repo, target_is_directory=True)
        self.assertEqual(validator.targets(alias, ["."], "terraform")[0][1], self.repo.resolve())

    def test_synthetic_version_boundaries_and_identity(self):
        for tool, product, floor, below in [
            ("terraform", "Terraform", "1.9.8", "1.9.7"),
            ("tofu", "OpenTofu", "1.9.0", "1.8.9"),
        ]:
            for version in (floor, "1.10.0", "1.99.0"):
                self.assertEqual(validator.qualified_version(tool, f"{product} v{version}\n".encode()), version)
            for version in (below, "2.0.0", floor + "-rc1", floor + "+dev", "01.9.8"):
                with self.assertRaises(validator.Refusal):
                    validator.qualified_version(tool, f"{product} v{version}\n".encode())
        with self.assertRaises(validator.Refusal):
            validator.qualified_version("tofu", b"Terraform v1.9.8\n")
        with self.assertRaises(validator.Refusal):
            validator.qualified_version("terraform", b"")

    def test_protocol_fail_closed(self):
        bad = [b"not json", b"[]", b"{}", b"null"]
        bad += [json.dumps(data).encode() for data in [
            {**VALID, "error_count": True}, {**VALID, "error_count": -1},
            {**VALID, "valid": False}, {**VALID, "error_count": 1},
            {**VALID, "diagnostics": [{"severity": "error"}]},
            {**VALID, "diagnostics": [{"severity": "unknown"}]},
        ]]
        for output in bad:
            with self.subTest(output=output), self.assertRaises(validator.Refusal):
                validator.validation_result(0, output)
        with self.assertRaises(validator.Refusal):
            validator.validation_result(1, json.dumps(VALID).encode())
        failure = {"valid": False, "error_count": 1, "diagnostics": [{"severity": "error"}]}
        for code in (0, 1):
            self.assertEqual(validator.validation_result(code, json.dumps(failure).encode())["status"], "invalid")

    def test_environment_allowlist(self):
        home = self.root / "clean-home"
        home.mkdir()
        with mock.patch.dict(os.environ, {
            "TF_CLI_ARGS": "apply", "TF_DATA_DIR": "/bad", "AWS_ACCESS_KEY_ID": "synthetic",
            "GOOGLE_APPLICATION_CREDENTIALS": "/bad", "TF_CLI_CONFIG_FILE": "/bad",
            "TOFU_CLI_CONFIG_FILE": "/bad", "LD_PRELOAD": "/bad",
        }):
            env = validator.clean_environment(home)
        self.assertEqual(set(env), {"PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "TF_CLI_CONFIG_FILE",
                                    "TF_IN_AUTOMATION", "TF_INPUT", "CHECKPOINT_DISABLE", "TOFU_TELEMETRY"})
        self.assertEqual(Path(env["TF_CLI_CONFIG_FILE"]).read_text(), "")

    def test_fixed_argv_clean_env_continue_after_invalid(self):
        self.config("bad")
        self.config("good space")
        log = self.root / "calls.jsonl"
        executable = self.fake(
            "import json, os, sys\n"
            f"with open({str(log)!r}, 'a') as f: f.write(json.dumps([sys.argv[1:], dict(os.environ), os.getcwd()]) + '\\n')\n"
            "if sys.argv[1:] == ['-version']:\n"
            " print('Terraform v1.9.8'); sys.exit(0)\n"
            "bad = sys.argv[1].endswith('/bad')\n"
            "print(json.dumps({'valid': not bad, 'error_count': int(bad), 'diagnostics': [{'severity': 'error'}] if bad else []}))\n"
            "sys.exit(int(bad))\n"
        )
        code, report = self.invoke(executable, ["bad", "good space"], extra_env={"TF_CLI_ARGS": "init"})
        self.assertEqual(code, 1)
        self.assertEqual([r["status"] for r in report["results"]], ["invalid", "valid"])
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(calls[0][0], ["-version"])
        for call, directory in zip(calls[1:], ["bad", "good space"]):
            self.assertEqual(call[0], [f"-chdir={self.repo.resolve() / directory}", "validate", "-json", "-no-color"])
            self.assertNotIn("TF_CLI_ARGS", call[1])
            self.assertNotIn("TF_DATA_DIR", call[1])
            self.assertNotEqual(call[2], str(self.repo))

    def test_missing_tool_probe_failure_and_malformed_output(self):
        code, _ = self.invoke(None, extra_env={"PATH": str(self.root / "absent")})
        self.assertEqual(code, 2)
        for body in ["raise SystemExit(1)\n", "print('OpenTofu v1.9.0')\n"]:
            code, report = self.invoke(self.fake(body))
            self.assertEqual(code, 2)
            self.assertEqual(report["results"], [])
        executable = self.fake("import sys\nprint('Terraform v1.9.8' if sys.argv[1:] == ['-version'] else 'bad JSON')\n")
        code, report = self.invoke(executable)
        self.assertEqual(code, 1)
        self.assertEqual(report["results"][0]["status"], "error")

    def test_capture_timeout_output_limit_and_reaping(self):
        env = validator.clean_environment(self.root)
        for script, seconds, budget in [
            ("import time; time.sleep(10)", 0.2, 1024),
            ("import os; os.write(1, b'x' * 2048)", 5, 1024),
            # Parent exits but descendant holds the pipes: must time out, kill group.
            ("import os,time; pid=os.fork(); time.sleep(10) if pid == 0 else None", 0.2, 1024),
        ]:
            children = []
            real_popen = subprocess.Popen

            def record(*args, **kwargs):
                process = real_popen(*args, **kwargs)
                children.append(process)
                return process

            with mock.patch.object(validator.subprocess, "Popen", side_effect=record):
                with self.assertRaises(validator.Refusal):
                    validator.capture([sys.executable, "-I", "-c", script], self.root, env,
                                      time.monotonic() + seconds, [budget])
            self.assertIsNotNone(children[0].returncode)

    def test_exhausted_budget_does_not_launch(self):
        with mock.patch.object(validator.subprocess, "Popen") as popen:
            with self.assertRaises(validator.Refusal):
                validator.capture(["unused"], self.root, {}, time.monotonic() - 1, [100])
            with self.assertRaises(validator.Refusal):
                validator.capture(["unused"], self.root, {}, time.monotonic() + 1, [0])
            popen.assert_not_called()


class InstallerContracts(Fixture):
    def test_https_only_and_bounded_download(self):
        with self.assertRaises(ValueError):
            installer.download("http://example.invalid/tool.zip", self.root / "never.zip")
        with self.assertRaises(ValueError):
            installer.HTTPSRedirect().redirect_request(None, None, 302, "", {}, "http://example.invalid")
        opener = mock.Mock()
        opener.open.return_value = io.BytesIO(b"12345")
        with mock.patch.object(installer.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(installer, "MAX_ARCHIVE", 4):
            with self.assertRaises(ValueError):
                installer.download("https://example.invalid/tool.zip", self.root / "bounded.zip")

    def test_extract_only_named_binary(self):
        archive = self.root / "archive.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("terraform", b"synthetic executable")
            bundle.writestr("../escape", b"must not extract")
        destination = self.root / "terraform"
        installer.extract_binary(archive, "terraform", destination)
        self.assertEqual(destination.read_bytes(), b"synthetic executable")
        self.assertEqual(destination.stat().st_mode & 0o777, 0o700)
        self.assertFalse((self.root.parent / "escape").exists())

    def test_missing_symlink_and_oversized_binary(self):
        archive = self.root / "archive.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            member = zipfile.ZipInfo("tofu")
            member.external_attr = 0o120777 << 16
            bundle.writestr(member, "target")
        for name in ("terraform", "tofu"):
            with self.assertRaises(ValueError):
                installer.extract_binary(archive, name, self.root / name)
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("terraform", b"12345")
        with mock.patch.object(installer, "MAX_BINARY", 4):
            with self.assertRaises(ValueError):
                installer.extract_binary(archive, "terraform", self.root / "terraform")

    def test_checksum_mismatch_never_installs(self):
        destination = self.root / "install"
        with mock.patch.object(sys, "argv", ["installer", "--tool", "terraform", "--destination", str(destination)]), \
                mock.patch.object(installer, "download", return_value="0" * 64), \
                mock.patch.object(installer, "extract_binary") as extract, \
                mock.patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as failure:
                installer.main()
            self.assertEqual(failure.exception.code, 1)
            extract.assert_not_called()
        self.assertFalse(destination.exists())

    def test_manifest_has_all_pinned_platforms(self):
        data = json.loads(installer.MANIFEST.read_text())
        for tool, floor in validator.FLOORS.items():
            fixture = data["tools"][tool]
            self.assertEqual(fixture["version"], ".".join(map(str, floor)))
            self.assertEqual(set(fixture["sha256"]), {"linux_amd64", "linux_arm64", "darwin_amd64", "darwin_arm64"})
            for digest in fixture["sha256"].values():
                self.assertRegex(digest, r"^[0-9a-f]{64}$")


@unittest.skipUnless(os.environ.get("IAC_TEST_BIN_DIR"), "genuine integration requires explicit IAC_TEST_BIN_DIR")
class GenuineFloorIntegration(Fixture):
    """Only these tests claim execution against genuine pinned tool binaries."""

    def test_genuine_tofu_loads_each_native_extension(self):
        executable = Path(os.environ["IAC_TEST_BIN_DIR"]).resolve() / "tofu"
        fixtures = [
            ("main.tofu", 'output "broken" { value = var.not_declared }\n'),
            ("main.tofu.json", json.dumps({
                "output": {"broken": {"value": "${var.not_declared}"}},
            })),
        ]
        for filename, configuration in fixtures:
            with self.subTest(extension=filename):
                directory = f"invalid {filename}"
                self.config(directory, configuration, filename)
                # Each selection contains only this extension. A tool ignoring
                # it would see an empty configuration and incorrectly pass.
                code, report = self.invoke(executable, [directory], "tofu")
                self.assertEqual(code, 1, report)
                self.assertEqual(report["version"], "1.9.0")
                self.assertEqual(len(report["results"]), 1, report)
                result = report["results"][0]
                self.assertEqual(result["status"], "invalid", report)
                self.assertGreater(result["error_count"], 0, report)
                self.assertTrue(any(
                    diagnostic["severity"] == "error"
                    and diagnostic["summary"] == "Reference to undeclared input variable"
                    for diagnostic in result["diagnostics"]
                ), report)

    def test_genuine_minimum_versions_and_explicit_nested_validation(self):
        self.config("nested invalid", 'output "broken" { value = missing_reference }\n')
        self.config("nested clean")
        self.config("json config", '{"output":{"json_answer":{"value":42}}}', "main.tf.json")
        self.config("uninitialized", 'module "needs_init" { source = "./child" }\n')
        self.config("uninitialized/child")
        self.config("tofu config", filename="main.tofu")
        self.config("tofu json", '{"output":{"answer":{"value":42}}}', "main.tofu.json")
        sentinel = self.root / "sentinel"
        sentinel.write_text("unchanged")
        poison = {
            "TF_CLI_ARGS": f"init -backend-config={sentinel}",
            "TF_CLI_ARGS_validate": f"apply -out={sentinel}",
            "TF_CLI_ARGS_version": "init",
            "TF_DATA_DIR": str(self.root / "redirected-data"),
            "TF_CLI_CONFIG_FILE": str(self.root / "nonexistent-config"),
        }
        for tool, floor in validator.FLOORS.items():
            executable = Path(os.environ["IAC_TEST_BIN_DIR"]).resolve() / tool
            with self.subTest(tool=tool):
                code, report = self.invoke(executable, ["."], tool, poison)
                self.assertEqual(code, 0, report)
                self.assertEqual(report["version"], ".".join(map(str, floor)))
                # Root success must not hide explicitly selected nested failure.
                code, report = self.invoke(executable, [".", "nested invalid", "nested clean", "json config"], tool, poison)
                self.assertEqual(code, 1, report)
                self.assertEqual([r["status"] for r in report["results"]], ["valid", "invalid", "valid", "valid"])
                code, report = self.invoke(executable, ["uninitialized"], tool)
                self.assertEqual(code, 1, report)
                self.assertEqual(report["results"][0]["status"], "invalid")
                self.assertIn("Module not installed", str(report))
                self.assertFalse((self.repo / "uninitialized" / ".terraform").exists())
                self.assertEqual(sentinel.read_text(), "unchanged")
                self.assertFalse((self.root / "redirected-data").exists())
                if tool == "tofu":
                    code, report = self.invoke(executable, ["tofu config", "tofu json"], tool)
                    self.assertEqual(code, 0, report)


if __name__ == "__main__":
    unittest.main(verbosity=2)
