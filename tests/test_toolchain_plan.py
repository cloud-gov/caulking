"""Exercise the public CLI with disposable consumers, not planner imports."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "toolchain-plan.py"
PROVIDER = "https://github.com/cloud-gov/caulking"
REV = "eb08383c40c3dc431e656c3e47cdf6079ca6fd88"


class ToolchainPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        self.config = self.repo / ".pre-commit-config.yaml"

    def invoke(self, text=None, expected=0, extra_python_args=()):
        if text is not None:
            self.config.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        before = self.config.read_bytes() if self.config.is_file() else None
        result = subprocess.run(
            [sys.executable, "-I", *extra_python_args, str(SCRIPT), "--repo", str(self.repo)],
            cwd=self.repo, capture_output=True, text=True, timeout=10, check=False,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertLessEqual(len(result.stdout.encode("utf-8")), 1024 * 1024)
        if expected == 2:
            self.assertLess(len(result.stdout.encode("utf-8")), 8192)
        plan = json.loads(result.stdout)
        if before is not None:
            self.assertEqual(self.config.read_bytes(), before)
        return plan

    def remote(self, hook, repo=PROVIDER, rev=REV):
        return json.dumps({"repos": [{"repo": repo, "rev": rev, "hooks": [hook]}]})

    def test_provider_hints_are_advisory_at_any_revision(self):
        for repo in (PROVIDER, PROVIDER + ".git",
                     "https://github.com/cloud-gov/pre-commit-templates",
                     "https://github.com/cloud-gov/pre-commit-templates.git"):
            for rev in (REV, "v1.2.3", "main", "arbitrary-unfetched-ref"):
                with self.subTest(repo=repo, rev=rev):
                    plan = self.invoke(self.remote({"id": "shellcheck"}, repo, rev))
                    self.assertTrue(plan["complete"])
                    hook = plan["hooks"][0]
                    self.assertEqual(hook["formula_hints"], ["shellcheck"])
                    self.assertEqual(hook["contract"], "historical-advisory")
                    self.assertFalse(hook["manifest_verified"])
                    self.assertEqual(hook["rev"], rev)
                    self.assertEqual(hook["provider_evidence"],
                                     "shared-lineage-unverified" if "pre-commit-templates" in repo
                                     else "caulking-pr118-catalog")

    def test_provider_collisions_and_unknown_ids(self):
        for repo in ("https://github.com/shellcheck-py/shellcheck-py",
                     "https://github.com/pre-commit/pre-commit-hooks",
                     PROVIDER + "/", PROVIDER + "-evil", PROVIDER + "?ref=main",
                     "http://github.com/cloud-gov/caulking",
                     "git@github.com:cloud-gov/caulking.git"):
            with self.subTest(repo=repo):
                plan = self.invoke(self.remote({"id": "shellcheck"}, repo), expected=1)
                self.assertEqual(plan["hooks"][0]["requirements"], [])
                self.assertIsNone(plan["hooks"][0]["language"])
        self.invoke(self.remote({"id": "new-unmodeled-hook"}), expected=1)

    def test_managed_external_provider_requires_manifest_review(self):
        for language, runtime in (("python", "python"), ("golang", "go"), ("node", "node")):
            with self.subTest(language=language):
                hook = self.invoke(self.remote(
                    {"id": "shellcheck", "language": language}, "https://example.org/hooks"),
                    expected=1)["hooks"][0]
                self.assertEqual(hook["formula_hints"], [])
                self.assertIn({"name": runtime, "kind": "environment", "provision": "framework-managed"},
                              hook["requirements"])
                self.assertIn({"name": runtime, "kind": "runtime", "provision": "external-or-framework-provisioned"},
                              hook["requirements"])

    def test_local_familiar_id_cannot_select_formula(self):
        for language in ("system", "script", "python", "unsupported"):
            with self.subTest(language=language):
                text = json.dumps({"repos": [{"repo": "local", "hooks": [{
                    "id": "shellcheck", "name": "local", "language": language,
                    "entry": "totally-different-program",
                }]}]})
                hook = self.invoke(text, expected=1)["hooks"][0]
                self.assertEqual(hook["formula_hints"], [])
                self.assertEqual(hook["contract"], "unknown")

    def test_selfcontained_only_known_provider(self):
        for hook_id in ("check-yaml-selfcontained", "check-json-selfcontained"):
            with self.subTest(hook=hook_id):
                hook = self.invoke(self.remote({"id": hook_id}))["hooks"][0]
                self.assertEqual(hook["language"], "python")
                self.assertEqual(hook["formula_hints"], [])
                self.assertEqual(hook["requirements"][0]["provision"], "framework-managed")
                self.invoke(self.remote({"id": hook_id}, "https://example.org/hooks"), expected=1)
                for language in ("system", "golang", "docker"):
                    self.invoke(self.remote({"id": hook_id, "language": language}), expected=1)

    def test_dependency_changing_overrides(self):
        for override in ({"entry": "other"}, {"args": []}, {"args": ["--plugin=x"]},
                         {"additional_dependencies": ["plugin"]}, {"language": "python"},
                         {"language": "docker"}):
            with self.subTest(override=override):
                hook = self.invoke(self.remote({"id": "shellcheck", **override}), expected=1)["hooks"][0]
                if "entry" in override or "language" in override:
                    self.assertEqual(hook["formula_hints"], [])
                    self.assertNotIn("shellcheck", [r["name"] for r in hook["requirements"]])
                else:
                    self.assertEqual(hook["formula_hints"], ["shellcheck"])
                if override.get("language") == "python":
                    self.assertEqual(hook["requirements"][0]["provision"], "framework-managed")

    def test_entry_or_language_replacement_discards_stale_dependencies(self):
        for hook_id in ("shellcheck", "check-yaml", "pip-audit", "eslint", "yarn-audit"):
            for override in ({"entry": "different-program"}, {"language": "python"},
                             {"language": "script"}):
                with self.subTest(hook=hook_id, override=override):
                    hook = self.invoke(self.remote({"id": hook_id, **override}), expected=1)["hooks"][0]
                    self.assertEqual(hook["formula_hints"], [])
                    self.assertFalse(any(r["provision"] in ("external", "project-local")
                                         for r in hook["requirements"]))

    def test_source_json_yaml_and_absent_provider_ids(self):
        hook = self.invoke(self.remote({"id": "check-json"}))["hooks"][0]
        self.assertEqual(hook["formula_hints"], ["python"])
        self.assertNotIn("jq", [r["name"] for r in hook["requirements"]])
        hook = self.invoke(self.remote({"id": "check-yaml"}), expected=1)["hooks"][0]
        self.assertEqual(hook["formula_hints"], ["python"])
        self.assertIn({"name": "PyYAML", "provision": "external", "kind": "python-package"},
                      hook["requirements"])
        for hook_id in ("gitleaks", "go-test"):
            with self.subTest(hook=hook_id):
                hook = self.invoke(self.remote({"id": hook_id}), expected=1)["hooks"][0]
                self.assertEqual(hook["contract"], "unknown")
                self.assertEqual(hook["requirements"], [])
                self.assertEqual(hook["formula_hints"], [])

    def test_source_tool_and_iac_mappings(self):
        mappings = {
            "shfmt-check": "shfmt", "ruff-check": "ruff", "ruff-format": "ruff",
            "ruff-format-check": "ruff", "mypy": "mypy", "pyright": "pyright",
            "bandit": "bandit", "terraform-fmt": "terraform",
            "terraform-validate": "terraform", "tofu-fmt": "opentofu",
            "tofu-validate": "opentofu", "tflint": "tflint",
            "osv-scanner": "osv-scanner", "osv-scanner-lockfile": "osv-scanner",
        }
        for hook_id, formula in mappings.items():
            with self.subTest(hook=hook_id):
                hook = self.invoke(self.remote({"id": hook_id, "files": r"^infra/.*\.tf$",
                                                "pass_filenames": False}))["hooks"][0]
                self.assertEqual(hook["formula_hints"], [formula])
                self.assertEqual(hook["language"], "system")

    def test_go_selfcontained_has_no_external_formula_hints(self):
        for hook_id in ("gofmt-selfcontained", "go-vet-selfcontained",
                        "gosec-selfcontained", "govulncheck-selfcontained"):
            with self.subTest(hook=hook_id):
                hook = self.invoke(self.remote({"id": hook_id}))["hooks"][0]
                self.assertEqual(hook["language"], "golang")
                self.assertEqual(hook["formula_hints"], [])
                self.assertEqual(hook["requirements"], [
                    {"name": "go", "kind": "environment", "provision": "framework-managed"},
                    {"name": "go", "kind": "runtime", "provision": "external-or-framework-provisioned"},
                ])
                self.invoke(self.remote({"id": hook_id}, "https://example.org/hooks"), expected=1)

    def test_language_aliases_preserve_only_the_same_contract(self):
        for hook_id, alias, effective, formula in (
            ("shellcheck", "unsupported", "system", "shellcheck"),
            ("ruby-check", "unsupported", "system", "ruby"),
            ("bash-syntax", "unsupported", "system", "bash"),
            ("trailing-whitespace", "unsupported_script", "script", "bash"),
        ):
            with self.subTest(hook=hook_id):
                hook = self.invoke(self.remote({"id": hook_id, "language": alias}))["hooks"][0]
                self.assertEqual(hook["language"], alias)
                self.assertEqual(hook["effective_language"], effective)
                self.assertEqual(hook["formula_hints"], [formula])
                baseline = self.invoke(self.remote({"id": hook_id}))["hooks"][0]
                self.assertEqual(baseline["language"], effective)
        for hook_id, language in (("ruby-check", "script"), ("bash-syntax", "unsupported_script"),
                                  ("trailing-whitespace", "unsupported")):
            with self.subTest(hook=hook_id, language=language):
                hook = self.invoke(self.remote({"id": hook_id, "language": language}), expected=1)["hooks"][0]
                self.assertEqual(hook["formula_hints"], [])

    def test_bosh_ruby_local_entries_are_opaque(self):
        text = '''repos:
  - repo: local
    hooks:
      - id: bosh-template-check
        name: Validate BOSH release templates
        entry: bundle exec rspec spec/template_spec.rb
        language: system
        files: '^jobs/.*/templates/.*'
        pass_filenames: false
      - id: ruby-check
        name: Check release Ruby
        entry: bundle exec ruby -c
        language: unsupported
        types: [ruby]
'''
        hooks = self.invoke(text, expected=1)["hooks"]
        self.assertEqual(len(hooks), 2)
        for hook in hooks:
            self.assertEqual(hook["status"], "unresolved")
            self.assertEqual(hook["requirements"], [])
            self.assertEqual(hook["formula_hints"], [])

    def test_quoted_hash_and_shell_text_are_yaml_data(self):
        text = '''repos:
  - repo: https://github.com/cloud-gov/caulking
    rev: 'main#not-a-comment'
    hooks:
      - id: 'shellcheck#not-a-comment'
        entry: 'touch sentinel; $(touch sentinel2) # literal data'
'''
        hook = self.invoke(text, expected=1)["hooks"][0]
        self.assertEqual(hook["id"], "shellcheck#not-a-comment")
        self.assertEqual(hook["rev"], "main#not-a-comment")
        self.assertEqual(hook["formula_hints"], [])
        self.assertFalse((self.repo / "sentinel").exists())
        self.assertFalse((self.repo / "sentinel2").exists())

    def test_go_scanners_need_runtime(self):
        for hook_id in ("govulncheck", "gosec", "golangci-lint"):
            with self.subTest(hook=hook_id):
                hook = self.invoke(self.remote({"id": hook_id}))["hooks"][0]
                self.assertEqual(set(hook["formula_hints"]), {"go", hook_id})

    def test_project_requirements_remain_unresolved(self):
        for hook_id in ("yarn-audit", "pnpm-audit", "eslint", "prettier", "pip-audit"):
            with self.subTest(hook=hook_id):
                hook = self.invoke(self.remote({"id": hook_id}), expected=1)["hooks"][0]
                if hook_id == "pip-audit":
                    self.assertIn("Audit-target", " ".join(hook["unresolved"]))
                else:
                    self.assertIn("node", hook["formula_hints"])
                    self.assertTrue(any(r["provision"] == "project-local" for r in hook["requirements"]))

    def test_comments_quotes_flow_and_common_keys(self):
        text = '''# Real YAML, not a line-oriented hook ID scan
minimum_pre_commit_version: '3.6.0'
default_language_version: {python: python3.13}
default_stages: [pre-commit, pre-push]
default_install_hook_types: [pre-commit]
files: '.*'
exclude: '^vendor/'
fail_fast: false
ci: {skip: [], autofix_prs: false, submodules: false}
repos:
  - repo: "https://github.com/cloud-gov/caulking" # exact provider
    rev: 'main'
    hooks: [{id: 'check-json-selfcontained', name: 'quoted: # name', types: [json],
             types_or: [text], exclude_types: [], stages: [manual], files: '.*',
             always_run: true, pass_filenames: false, require_serial: true,
             verbose: false, alias: example, description: 'not evaluated'}]
'''
        plan = self.invoke(text)
        self.assertEqual(len(plan["hooks"]), 1)
        self.assertEqual(plan["hooks"][0]["language_version"], "python3.13")

    def test_mixed_and_empty_configs(self):
        self.assertEqual(self.invoke("repos: []")["hooks"], [])
        text = json.dumps({"repos": [{"repo": PROVIDER, "rev": REV,
                                     "hooks": [{"id": "shellcheck"}, {"id": "unknown"}]}]})
        plan = self.invoke(text, expected=1)
        self.assertEqual([h["status"] for h in plan["hooks"]], ["mapped", "unresolved"])
        self.invoke("repos: [{repo: meta, hooks: [{id: check-hooks-apply}]}]", expected=1)

    def test_invalid_shapes(self):
        for text in ("", "null", "[]", "repos: null", "repos: {}", "repos: [null]",
                     "repos: [{repo: null, hooks: []}]", "repos: [{repo: remote, hooks: []}]",
                     "repos: [{repo: remote, rev: 123, hooks: []}]",
                     "repos: [{repo: remote, rev: '', hooks: []}]",
                     "repos: [{repo: local, rev: abc, hooks: []}]",
                     "repos: [{repo: local, hooks: [{id: shellcheck}]}]",
                     "repos: [{repo: meta, hooks: null}]", "repos: []\nfail_fast: 1",
                     "repos: []\nci: {skip: null}", "repos: []\ndefault_language_version: {python: 3}"):
            with self.subTest(text=text):
                self.invoke(text, expected=2)
        for field, value in (("id", None), ("id", ""), ("args", "--flag"),
                             ("args", [1]), ("language", []), ("always_run", "true"),
                             ("language_version", None), ("entry", {}), ("types", None)):
            with self.subTest(field=field, value=value):
                self.invoke(self.remote({"id": "shellcheck", field: value}), expected=2)

    def test_unknown_keys_are_errors(self):
        for text in ("repos: []\nunknown: true", "repos: []\nci: {unknown: false}",
                     "repos: [{repo: meta, hooks: [], unknown: false}]",
                     self.remote({"id": "shellcheck", "unknown": "value"})):
            with self.subTest(text=text):
                self.assertIn("unsupported key", self.invoke(text, expected=2)["error"])

    def test_duplicates_all_depths(self):
        for text in ("repos: []\nrepos: []", "{repos: [], repos: []}",
                     "repos: [{repo: meta, repo: meta, hooks: []}]",
                     "repos: [{repo: meta, hooks: [{id: a, id: b}]}]",
                     "repos: []\nci: {skip: [], skip: []}",
                     "repos: []\ndefault_language_version: {python: a, python: b}"):
            with self.subTest(text=text):
                self.assertIn("duplicate YAML key", self.invoke(text, expected=2)["error"])

    def test_yaml_hazards(self):
        for text in ("repos: &a []", "repos: [*a]", "repos: &a [*a]",
                     "repos: []\n<<: {}", "repos: !!seq []", "repos: !custom []",
                     "!!python/object/apply:os.system ['touch sentinel']",
                     "repos: []\n---\nrepos: []", "repos: [", "{[x]: y}", "{1: x}",
                     "repos: 2026-99-99", "repos: " + "9" * 5000,
                     "repos: " + "[" * 40 + "]" * 40):
            with self.subTest(text=text):
                self.invoke(text, expected=2)

    def test_exact_byte_and_line_bounds_utf8_and_nul(self):
        prefix = b"repos: []\n#"
        exact = prefix + b"x" * (65536 - len(prefix))
        self.invoke(exact)
        self.invoke(exact + b"x", expected=2)
        self.invoke("repos: []\n" + "#\n" * 1023)
        self.invoke("repos: []\n" + "#\n" * 1024, expected=2)
        self.invoke(b"repos: []\n#\xff", expected=2)
        self.invoke(b"repos: []\0", expected=2)

    def test_missing_symlink_directory_and_fifo(self):
        self.invoke(expected=2)
        target = self.repo / "actual.yaml"
        target.write_text("repos: []", encoding="utf-8")
        self.config.symlink_to(target)
        self.invoke(expected=2)
        self.config.unlink()
        self.config.mkdir()
        self.invoke(expected=2)
        self.config.rmdir()
        if hasattr(os, "mkfifo"):
            os.mkfifo(self.config)
            self.invoke(expected=2)

    def test_never_execute_entry_or_import_consumer_modules(self):
        sentinel = self.repo / "sentinel"
        malicious = f"touch {sentinel}"
        for module in ("yaml.py", "json.py", "sitecustomize.py"):
            (self.repo / module).write_text(
                f"from pathlib import Path\nPath({str(sentinel)!r}).touch()\nraise RuntimeError('poison')\n",
                encoding="utf-8",
            )
        self.invoke(self.remote({"id": "shellcheck", "entry": malicious}), expected=1)
        self.assertFalse(sentinel.exists())

    def test_missing_dependency_is_actionable(self):
        plan = self.invoke("repos: []", expected=2, extra_python_args=("-S",))
        self.assertIn("PyYAML==6.0.3", plan["error"])
        self.assertIn("venv", plan["error"])

    def test_aggregate_hook_and_repository_boundaries(self):
        provider = {"repo": PROVIDER, "rev": REV, "hooks": [{"id": "shellcheck"}] * 256}
        plan = self.invoke(json.dumps({"repos": [provider]}))
        self.assertEqual(len(plan["hooks"]), 256)
        provider["hooks"].append({"id": "shellcheck"})
        self.assertIn("256 total hooks", self.invoke(json.dumps({"repos": [provider]}), expected=2)["error"])
        provider["hooks"] = [{"id": "shellcheck"}] * 2
        repositories = [provider] * 128
        self.assertEqual(len(self.invoke(json.dumps({"repos": repositories}))["hooks"]), 256)
        provider["hooks"].append({"id": "shellcheck"})
        self.assertIn("256 total hooks", self.invoke(json.dumps({"repos": repositories}), expected=2)["error"])
        provider["hooks"] = []
        repositories.append(provider)
        self.assertIn("128 repositories", self.invoke(json.dumps({"repos": repositories}), expected=2)["error"])

    def test_echoed_field_length_boundaries(self):
        for field in ("repo", "rev"):
            for length in (512, 513):
                with self.subTest(field=field, length=length):
                    provider = {"repo": PROVIDER, "rev": REV, "hooks": [{"id": "shellcheck"}]}
                    provider[field] = "x" * length
                    expected = 2 if length == 513 else 1 if field == "repo" else 0
                    plan = self.invoke(json.dumps({"repos": [provider]}), expected=expected)
                    if expected == 2:
                        self.assertIn("512 characters", plan["error"])
                    else:
                        self.assertEqual(plan["hooks"][0][field], "x" * length)
        for field in ("id", "language", "language_version"):
            for length in (128, 129):
                with self.subTest(field=field, length=length):
                    hook = {"id": "shellcheck", field: "x" * length}
                    expected = 2 if length == 129 else 0 if field == "language_version" else 1
                    plan = self.invoke(self.remote(hook), expected=expected)
                    if expected == 2:
                        self.assertIn("128 characters", plan["error"])
                    else:
                        self.assertEqual(plan["hooks"][0][field], "x" * length)

    def test_default_language_version_echo_is_bounded(self):
        for length in (128, 129):
            config = {"default_language_version": {"python": "x" * length},
                      "repos": [{"repo": PROVIDER, "rev": REV,
                                 "hooks": [{"id": "check-json-selfcontained"}]}]}
            plan = self.invoke(json.dumps(config), expected=0 if length == 128 else 2)
            if length == 128:
                self.assertEqual(plan["hooks"][0]["language_version"], "x" * length)
            else:
                self.assertIn("default_language_version value exceeds 128", plan["error"])
        self.invoke(json.dumps({"repos": [], "default_language_version": {"x" * 129: "default"}}), expected=2)

    def test_small_input_cannot_amplify_large_revision_across_hooks(self):
        text = 'repos: [{repo: remote, rev: "' + "😀" * 8000 + '", hooks: ['
        text += ",".join(["{id: x}"] * 4000) + "]}]"
        self.assertLessEqual(len(text.encode("utf-8")), 65536)
        self.assertIn("256 total hooks", self.invoke(text, expected=2)["error"])

    def test_output_budget_counts_nonascii_json_escapes_before_stdout(self):
        provider = {"repo": PROVIDER, "rev": "x" * 512,
                    "hooks": [{"id": "shellcheck"}] * 256}
        self.invoke(json.dumps({"repos": [provider]}))
        provider["rev"] = "😀" * 512  # 512 characters, but 6144 escaped JSON bytes per hook.
        text = json.dumps({"repos": [provider]}, ensure_ascii=False)
        self.assertLess(len(text.encode("utf-8")), 65536)
        error = self.invoke(text, expected=2)
        self.assertEqual(error, {"status": "error", "error": "encoded plan exceeds 1 MiB output budget"})
        # Non-ASCII is supported when its aggregate encoded size fits.
        provider["hooks"] = [{"id": "shellcheck"}]
        plan = self.invoke(json.dumps({"repos": [provider]}, ensure_ascii=False))
        self.assertEqual(plan["hooks"][0]["rev"], "😀" * 512)

    def test_hostile_error_text_is_truncated(self):
        # Stay below YAML's simple-key length limit so schema validation emits
        # the diagnostic whose truncation this case exercises.
        text = json.dumps({"repos": [], "😀" * 800: None}, ensure_ascii=False)
        self.assertLess(len(text.encode("utf-8")), 65536)
        error = self.invoke(text, expected=2)["error"]
        self.assertTrue(error.startswith("unsupported key"))
        self.assertTrue(error.endswith("..."))
        self.assertLessEqual(len(error), 515)


if __name__ == "__main__":
    unittest.main()
