"""Offline real-pip-audit integration tests; run only in a reviewed sandbox."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit-python-requirements.py"
SPEC = importlib.util.spec_from_file_location("consumer_audit", SCRIPT)
AUDIT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AUDIT)


@contextmanager
def osv_fixture(vulnerable=False, failure=False):
    queries = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            query = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            queries.append(query)
            if failure:
                self.send_response(500)
                self.end_headers()
                return
            body = {}
            if vulnerable and query["package"]["name"] == "consumer-vulnerable":
                body = {"vulns": [{
                    "id": "GHSA-2222-3333-4444", "aliases": ["CVE-2099-0001"],
                    "modified": "2026-01-01T00:00:00Z", "published": "2026-01-01T00:00:00Z",
                    "summary": "Synthetic offline test vulnerability", "details": "Fixture only.",
                    "affected": [{
                        "package": {"ecosystem": "PyPI", "name": "consumer-vulnerable"},
                        "versions": ["1.0"],
                        "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "2.0"}]}],
                    }],
                    "references": [],
                }]}
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1/query", queries
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class ConsumerAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Missing prerequisites fail the suite, never silently skip the integration proof.
        AUDIT.check_prerequisites()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="consumer-audit-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "consumer"
        self.repo.mkdir()
        self.target = self.repo / "requirements.txt"
        self.target.write_text("consumer-clean==3.0\n", encoding="utf-8")

    def run_cli(self, endpoint, targets=("requirements.txt",), extra=(), environment=None):
        command = [sys.executable, "-I", str(SCRIPT), "--repo", str(self.repo), "--osv-url", endpoint]
        for target in targets:
            command.extend(("--requirements", target))
        command.extend(extra)
        env = dict(os.environ)
        for key in tuple(env):
            if "proxy" in key.lower():
                del env[key]
        env["NO_PROXY"] = "127.0.0.1,::1"
        if environment:
            env.update(environment)
        return subprocess.run(command, cwd=self.repo, env=env, capture_output=True, text=True, timeout=140, check=False)

    def test_real_clean_queries_only_selected_consumer_pins(self):
        self.target.write_text("# Fully enumerated\nConsumer_Clean==3.0\n\n", encoding="utf-8")
        (self.repo / "transitive.txt").write_text("consumer-transitive==4.0\nconsumer-clean==3.0\n", encoding="utf-8")
        with osv_fixture() as (endpoint, queries):
            result = self.run_cli(endpoint, ("requirements.txt", "transitive.txt"))
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = {("consumer-clean", "3.0"), ("consumer-transitive", "4.0")}
        self.assertEqual({(q["package"]["name"], q["version"]) for q in queries}, expected)
        self.assertTrue(all(q["package"]["ecosystem"] == "PyPI" for q in queries))
        report = json.loads(result.stdout)
        self.assertEqual({(d["name"], d["version"]) for d in report["dependencies"]}, expected)
        self.assertTrue(all(not d["vulns"] for d in report["dependencies"]))

    def test_real_vulnerability_is_nonzero_with_exact_consumer_result(self):
        self.target.write_text("consumer-vulnerable==1.0\n", encoding="utf-8")
        with osv_fixture(vulnerable=True) as (endpoint, queries):
            result = self.run_cli(endpoint)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual([(q["package"]["name"], q["version"]) for q in queries], [("consumer-vulnerable", "1.0")])
        dependency = json.loads(result.stdout)["dependencies"][0]
        self.assertEqual((dependency["name"], dependency["version"]), ("consumer-vulnerable", "1.0"))
        self.assertEqual(len(dependency["vulns"]), 1)
        vulnerability = dependency["vulns"][0]
        identifiers = {vulnerability["id"], *vulnerability["aliases"]}
        self.assertTrue({"GHSA-2222-3333-4444", "CVE-2099-0001"} <= identifiers)

    def test_real_nested_paths_with_spaces_and_extension_independent_pins(self):
        self.repo = self.root / "consumer with spaces"
        directory = self.repo / "nested requirements"
        directory.mkdir(parents=True)
        target = directory / "deployment pins.export"
        target.write_text("consumer-nested==5.0\n", encoding="utf-8")
        with osv_fixture() as (endpoint, queries):
            result = self.run_cli(endpoint, ("nested requirements/deployment pins.export",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([(q["package"]["name"], q["version"]) for q in queries], [("consumer-nested", "5.0")])
        dependencies = json.loads(result.stdout)["dependencies"]
        self.assertEqual([(d["name"], d["version"]) for d in dependencies], [("consumer-nested", "5.0")])
        self.assertEqual(dependencies[0]["vulns"], [])

    def test_real_service_error_is_not_clean(self):
        with osv_fixture(failure=True) as (endpoint, queries):
            result = self.run_cli(endpoint, extra=("--timeout", "10"))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertTrue(queries)
        self.assertEqual(result.stdout, "")

    def test_no_ambient_default(self):
        for arguments in ([], ["--repo", str(self.repo)], ["--requirements", "requirements.txt"]):
            with self.subTest(arguments=arguments):
                result = subprocess.run([sys.executable, "-I", str(SCRIPT), *arguments], capture_output=True, timeout=10, check=False)
                self.assertEqual(result.returncode, 2)

    def test_refused_syntax_never_queries(self):
        invalid = [
            "", "# only a comment\n", "foo", "foo>=1", "foo==1.*", "foo===1.0",
            "foo[extra]==1", "foo==1; python_version>'3'", "foo @ https://example.invalid/a.whl",
            "-r nested.txt", "-c constraints.txt", "--index-url https://example.invalid",
            "-e .", "./package", "https://example.invalid/a.whl", "foo==1 \\\n bar==2",
            "foo==1 --hash=sha256:abcd", "foo==1 # inline", "foo==nonsense", "foo==1\nFOO==2",
            "foo==1\x00", "foo==1\n$(touch sentinel)", "-foo==1", "foo==1\xff",
        ]
        with osv_fixture() as (endpoint, queries):
            for text in invalid:
                with self.subTest(text=text):
                    self.target.write_text(text, encoding="utf-8")
                    result = self.run_cli(endpoint)
                    self.assertEqual(result.returncode, 2, result.stdout)
                    self.assertEqual(result.stdout, "")
            self.target.write_bytes(b"foo==1\n\xff")
            self.assertEqual(self.run_cli(endpoint).returncode, 2)
        self.assertEqual(queries, [])

    def test_unsupported_manifest_and_lock_formats_never_query(self):
        targets = {
            "pyproject.toml": '[project]\nname = "consumer"\ndependencies = ["foo==1"]\n',
            "poetry.lock": '[[package]]\nname = "foo"\nversion = "1"\n',
            "uv.lock": 'version = 1\n[[package]]\nname = "foo"\nversion = "1"\n',
            "Pipfile": '[packages]\nfoo = "==1"\n',
            "Pipfile.lock": '{"default": {"foo": {"version": "==1"}}}\n',
            "setup.py": 'raise RuntimeError("must never execute")\n',
        }
        with osv_fixture() as (endpoint, queries):
            for filename, content in targets.items():
                with self.subTest(filename=filename):
                    (self.repo / filename).write_text(content, encoding="utf-8")
                    result = self.run_cli(endpoint, (filename,))
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(result.stdout, "")
        self.assertEqual(queries, [])

    def test_paths_and_empty_secondary_refused_before_queries(self):
        outside = self.root / "outside.txt"
        outside.write_text("outside==1\n", encoding="utf-8")
        (self.repo / "link.txt").symlink_to(outside)
        (self.repo / "inside-link.txt").symlink_to(self.target)
        (self.repo / "directory-link").symlink_to(self.root, target_is_directory=True)
        (self.repo / "empty.txt").touch()
        (self.repo / "directory").mkdir()
        os.mkfifo(self.repo / "fifo")
        cases = [
            ("missing.txt",), (str(outside),), ("../outside.txt",), ("./requirements.txt",),
            ("link.txt",), ("inside-link.txt",), ("directory-link/outside.txt",), ("directory",),
            ("fifo",), ("requirements.txt", "empty.txt"),
        ]
        with osv_fixture() as (endpoint, queries):
            for targets in cases:
                with self.subTest(targets=targets):
                    self.assertEqual(self.run_cli(endpoint, targets).returncode, 2)
        self.assertEqual(queries, [])

    def test_limits(self):
        with self.assertRaises(AUDIT.AuditError):
            AUDIT.collect_pins(self.repo, ["requirements.txt"] * 17)
        self.target.write_bytes(b"#" * (64 * 1024 + 1))
        with self.assertRaises(AUDIT.AuditError):
            AUDIT.collect_pins(self.repo, ["requirements.txt"])
        self.target.write_bytes(b"foo==1\n#" + b"x" * (64 * 1024 - 8))
        with self.assertRaises(AUDIT.AuditError):
            AUDIT.collect_pins(self.repo, ["requirements.txt"] * 5)
        self.target.write_text("foo==1\n" * 1025, encoding="utf-8")
        with self.assertRaises(AUDIT.AuditError):
            AUDIT.collect_pins(self.repo, ["requirements.txt"])

    def test_normalization_and_cross_file_conflict(self):
        self.target.write_text("Consumer_Name==v1.0\nconsumer-name==1.0\n", encoding="utf-8")
        self.assertEqual(AUDIT.collect_pins(self.repo, ["requirements.txt"]), {"consumer-name": "1.0"})
        (self.repo / "conflict.txt").write_text("consumer.name==2.0\n", encoding="utf-8")
        with self.assertRaises(AUDIT.AuditError):
            AUDIT.collect_pins(self.repo, ["requirements.txt", "conflict.txt"])

    def test_unreadable_target_and_nul_path_refused(self):
        # chmod is not a reliable unreadability test when CI runs as root.
        with patch.object(AUDIT, "read_target", side_effect=PermissionError):
            self.assertEqual(AUDIT.main(["--repo", str(self.repo), "--requirements", "requirements.txt"]), 2)
        with self.assertRaises(AUDIT.AuditError):
            AUDIT.collect_pins(self.repo, ["bad\x00path"])

    def test_consumer_code_and_python_pip_environment_cannot_redirect_scanner(self):
        sentinel = self.repo / "EXECUTED"
        malicious = f"from pathlib import Path\nPath({str(sentinel)!r}).touch()\nraise RuntimeError('consumer code executed')\n"
        for filename in ("sitecustomize.py", "pip_audit.py", "setup.py", "packaging.py"):
            (self.repo / filename).write_text(malicious, encoding="utf-8")
        (self.repo / "pyproject.toml").write_text('[build-system]\nrequires=[]\nbuild-backend="setup"\n', encoding="utf-8")
        with osv_fixture() as (endpoint, queries):
            result = self.run_cli(endpoint, environment={
                "PYTHONPATH": str(self.repo), "PYTHONHOME": str(self.repo),
                "PIP_AUDIT_OSV_URL": "https://example.invalid", "PIP_INDEX_URL": "https://example.invalid",
                "PIP_REQUIREMENT": str(self.repo / "setup.py"),
            })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(sentinel.exists())
        self.assertEqual({q["package"]["name"] for q in queries}, {"consumer-clean"})

    def test_captured_pins_survive_source_replacement(self):
        pins = AUDIT.collect_pins(self.repo, ["requirements.txt"])
        self.target.unlink()
        self.target.symlink_to(self.repo / "setup.py")
        with osv_fixture() as (endpoint, queries), patch.dict(os.environ, {"NO_PROXY": "127.0.0.1"}, clear=True):
            status, _ = AUDIT.audit(pins, endpoint, 30)
        self.assertEqual(status, 0)
        self.assertEqual({q["package"]["name"] for q in queries}, {"consumer-clean"})

    def test_endpoint_and_timeout_policy(self):
        for endpoint in ("http://localhost/v1/query", "http://example.invalid", "file:///tmp/data", "https://user:pass@example.invalid", "https://example.invalid/?secret=x", "https://example.invalid/#fragment"):
            with self.subTest(endpoint=endpoint), self.assertRaises(AUDIT.AuditError):
                AUDIT.validate_osv_url(endpoint)
        self.assertEqual(AUDIT.validate_osv_url(AUDIT.DEFAULT_OSV_URL), AUDIT.DEFAULT_OSV_URL)
        self.assertEqual(AUDIT.validate_osv_url("http://[::1]:8080/query"), "http://[::1]:8080/query")
        with osv_fixture() as (endpoint, queries):
            for timeout in ("0", "121"):
                self.assertEqual(self.run_cli(endpoint, extra=("--timeout", timeout)).returncode, 2)
        self.assertEqual(queries, [])

    def test_missing_and_wrong_prerequisite_fail_closed(self):
        with patch.object(AUDIT.importlib.metadata, "version", side_effect=AUDIT.importlib.metadata.PackageNotFoundError):
            with self.assertRaises(AUDIT.AuditError):
                AUDIT.check_prerequisites()
        with patch.object(AUDIT.importlib.metadata, "version", return_value="0.0"):
            with self.assertRaises(AUDIT.AuditError):
                AUDIT.check_prerequisites()

    def test_runner_timeout_and_output_caps_with_synthetic_processes(self):
        # Synthetic processes test runner boundaries only, not scanner correctness.
        programs = (
            ("import time; time.sleep(30)", "timeout"),
            ("import os; os.write(1, b'x' * (2 * 1024 * 1024))", "1 MiB"),
            ("import os; os.write(2, b'x' * (2 * 1024 * 1024))", "1 MiB"),
        )
        for program, expected in programs:
            with self.subTest(expected=expected), self.assertRaisesRegex(AUDIT.AuditError, expected):
                AUDIT.bounded_run([sys.executable, "-I", "-c", program], self.root, AUDIT.scanner_environment(self.root), 1)

    def test_incomplete_reports_are_not_clean_synthetic_boundary(self):
        for status, report in ((0, {}), (0, {"dependencies": []}), (1, {"dependencies": [{"name": "consumer-clean", "version": "3.0", "vulns": []}]}), (2, {})):
            with self.subTest(status=status, report=report), patch.object(AUDIT, "bounded_run", return_value=(status, json.dumps(report).encode())):
                with self.assertRaises(AUDIT.AuditError):
                    AUDIT.audit({"consumer-clean": "3.0"}, AUDIT.DEFAULT_OSV_URL, 1)

    def test_reserialized_report_byte_cap_synthetic_boundary(self):
        # Compact UTF-8 scanner output fits the input cap, but ASCII JSON escaping
        # would expand it beyond the final stdout cap. Refuse before any print.
        report = {"dependencies": [{
            "name": "consumer-clean", "version": "3.0", "vulns": [],
        }], "annotation": "é" * (AUDIT.MAX_OUTPUT_BYTES // 4)}
        scanner_output = json.dumps(report, ensure_ascii=False).encode("utf-8")
        self.assertLess(len(scanner_output), AUDIT.MAX_OUTPUT_BYTES)
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(AUDIT, "bounded_run", return_value=(0, scanner_output)):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                status = AUDIT.main(["--repo", str(self.repo), "--requirements", "requirements.txt"])
        self.assertEqual(status, 2)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("serialized report exceeded 1 MiB", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
