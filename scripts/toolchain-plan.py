"""Read-only, advisory dependency mapping; never execute a configured hook."""

import sys

sys.dont_write_bytecode = True

import argparse
import json
import os
from pathlib import Path
import stat


MAX_BYTES = 64 * 1024
MAX_LINES = 1024
MAX_DEPTH = 32
MAX_REPOS = 128
MAX_HOOKS = 256
MAX_REFERENCE_CHARS = 512
MAX_HOOK_FIELD_CHARS = 128
MAX_OUTPUT_BYTES = 1024 * 1024
MAX_ERROR_CHARS = 512
PROVIDERS = frozenset(
    f"https://github.com/cloud-gov/{name}{suffix}"
    for name in ("caulking", "pre-commit-templates")
    for suffix in ("", ".git")
)
# Reconciled against PR #118 .pre-commit-hooks.yaml and scripts/toolchain.sh
# at eb08383c40c3dc431e656c3e47cdf6079ca6fd88. Historical contract hints,
# NOT a manifest for the consumer's revision (or verified legacy-provider IDs).
# Names only: this module deliberately has no package-manager command generation.
EXTERNAL = {
    "check-merge-conflict": ("bash",),
    "check-added-large-files": ("bash",),
    "trailing-whitespace": ("bash",),
    "end-of-file-fixer": ("bash",),
    "bash-syntax": ("bash",),
    "ruby-check": ("ruby",),
    "shellcheck": ("shellcheck",),
    "shfmt": ("shfmt",),
    "shfmt-check": ("shfmt",),
    "yamllint": ("yamllint",),
    "check-json": ("python",),
    "check-yaml": ("python",),
    "actionlint": ("actionlint",),
    "ruff-check": ("ruff",),
    "ruff-format": ("ruff",),
    "ruff-format-check": ("ruff",),
    "mypy": ("mypy",),
    "pyright": ("pyright",),
    "bandit": ("bandit",),
    "go-fmt": ("go",),
    "go-vet": ("go",),
    "golangci-lint": ("go", "golangci-lint"),
    "gosec": ("go", "gosec"),
    "govulncheck": ("go", "govulncheck"),
    "pip-audit": ("python", "pip-audit"),
    "npm-audit": ("node",),
    "yarn-audit": ("node",),
    "pnpm-audit": ("node",),
    "eslint": ("node",),
    "prettier": ("node",),
    "terraform-fmt": ("terraform",),
    "terraform-validate": ("terraform",),
    "tofu-fmt": ("opentofu",),
    "tofu-validate": ("opentofu",),
    "tflint": ("tflint",),
    "osv-scanner": ("osv-scanner",),
    "osv-scanner-lockfile": ("osv-scanner",),
}
SELFCONTAINED = {
    "check-yaml-selfcontained": "python",
    "check-json-selfcontained": "python",
    "gofmt-selfcontained": "golang",
    "go-vet-selfcontained": "golang",
    "gosec-selfcontained": "golang",
    "govulncheck-selfcontained": "golang",
}
SCRIPT_HOOKS = frozenset(("check-merge-conflict", "check-added-large-files",
                          "trailing-whitespace", "end-of-file-fixer"))
LANGUAGE_ALIASES = {"unsupported": "system", "unsupported_script": "script"}
MANAGED = {"python": "python", "golang": "go", "node": "node", "ruby": "ruby"}
FORMULAS = frozenset(
    ("bash", "ruby", "shellcheck", "shfmt", "yamllint",
     "actionlint", "go", "golangci-lint", "gosec", "govulncheck", "python",
     "pip-audit", "node", "ruff", "mypy", "pyright", "bandit", "terraform",
     "opentofu", "tflint", "osv-scanner")
)

ROOT_FIELDS = {
    "repos": "list", "minimum_pre_commit_version": "str",
    "default_language_version": "string_map", "default_stages": "strings",
    "default_install_hook_types": "strings", "files": "str", "exclude": "str",
    "fail_fast": "bool", "ci": "ci",
}
HOOK_FIELDS = {
    **dict.fromkeys(("id", "name", "alias", "entry", "language", "language_version",
                     "files", "exclude", "description", "log_file"), "str"),
    **dict.fromkeys(("args", "additional_dependencies", "types", "types_or",
                     "exclude_types", "stages"), "strings"),
    **dict.fromkeys(("always_run", "pass_filenames", "require_serial", "verbose"), "bool"),
    "minimum_pre_commit_version": "str",
}
CI_FIELDS = {
    "autofix_commit_msg": "str", "autofix_prs": "bool",
    "autoupdate_branch": "str", "autoupdate_commit_msg": "str",
    "autoupdate_schedule": "str", "skip": "strings", "submodules": "bool",
}


class InvalidInput(ValueError):
    """Input outside the explicitly supported subset."""


def read_config(repo):
    """Open only the direct config file, refusing symlinks and special files."""
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_NONBLOCK"):
        raise InvalidInput("platform requires O_NOFOLLOW and O_NONBLOCK")
    path = Path(repo) / ".pre-commit-config.yaml"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise InvalidInput(".pre-commit-config.yaml must be a direct regular file")
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise InvalidInput("config exceeds 64 KiB")
    if b"\0" in data:
        raise InvalidInput("config contains NUL")
    text = data.decode("utf-8")
    if len(text.splitlines()) > MAX_LINES:
        raise InvalidInput("config exceeds 1024 lines")
    return text


def parse_config(text, yaml):
    # Events are checked before any YAML object construction. This also bounds
    # nesting before SafeLoader's recursive composer/constructor is entered.
    depth = 0
    for event in yaml.parse(text, Loader=yaml.SafeLoader):
        if isinstance(event, yaml.events.AliasEvent) or getattr(event, "anchor", None):
            raise InvalidInput("YAML aliases and anchors are unsupported")
        if getattr(event, "tag", None):
            raise InvalidInput("explicit YAML tags are unsupported")
        if isinstance(event, yaml.events.ScalarEvent) and event.value == "<<":
            raise InvalidInput("YAML merge keys are unsupported")
        if isinstance(event, (yaml.events.MappingStartEvent, yaml.events.SequenceStartEvent)):
            depth += 1
            if depth > MAX_DEPTH:
                raise InvalidInput("YAML nesting exceeds 32 levels")
        elif isinstance(event, (yaml.events.MappingEndEvent, yaml.events.SequenceEndEvent)):
            depth -= 1

    class StrictLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            seen = set()
            for key, _ in node.value:
                if not isinstance(key, yaml.nodes.ScalarNode) or key.tag != "tag:yaml.org,2002:str":
                    raise InvalidInput("mapping keys must be strings")
                if key.value in seen:
                    raise InvalidInput(f"duplicate YAML key: {key.value}")
                seen.add(key.value)
            return super().construct_mapping(node, deep=deep)

    return yaml.load(text, Loader=StrictLoader)


def validate_fields(value, fields, where, required=()):
    if not isinstance(value, dict):
        raise InvalidInput(f"{where} must be a mapping")
    for key in value:
        if key not in fields:
            raise InvalidInput(f"unsupported key {where}.{key}")
    for key in required:
        if key not in value:
            raise InvalidInput(f"missing {where}.{key}")
    for key, item in value.items():
        kind = fields[key]
        valid = {
            "str": lambda: isinstance(item, str),
            "bool": lambda: type(item) is bool,
            "list": lambda: isinstance(item, list),
            "strings": lambda: isinstance(item, list) and all(isinstance(x, str) for x in item),
            "string_map": lambda: isinstance(item, dict) and all(
                isinstance(k, str) and isinstance(v, str) for k, v in item.items()),
            "ci": lambda: isinstance(item, dict),
        }[kind]()
        if not valid:
            raise InvalidInput(f"{where}.{key} must have shape {kind}")
        if kind == "ci":
            validate_fields(item, CI_FIELDS, f"{where}.ci")


def validate_length(value, limit, where):
    if len(value) > limit:
        raise InvalidInput(f"{where} exceeds {limit} characters")


def validate_config(config):
    validate_fields(config, ROOT_FIELDS, "config", ("repos",))
    # Bound aggregate expansion before constructing any per-hook output objects.
    if len(config["repos"]) > MAX_REPOS:
        raise InvalidInput("config exceeds 128 repositories")
    hook_count = 0
    for provider in config["repos"]:
        if isinstance(provider, dict) and isinstance(provider.get("hooks"), list):
            hook_count += len(provider["hooks"])
    if hook_count > MAX_HOOKS:
        raise InvalidInput("config exceeds 256 total hooks")
    for language, version in config.get("default_language_version", {}).items():
        validate_length(language, MAX_HOOK_FIELD_CHARS, "default_language_version key")
        validate_length(version, MAX_HOOK_FIELD_CHARS, "default_language_version value")
    for index, provider in enumerate(config["repos"]):
        where = f"repos[{index}]"
        validate_fields(provider, {"repo": "str", "rev": "str", "hooks": "list"},
                        where, ("repo", "hooks"))
        for key in ("repo", "rev"):
            if key in provider:
                validate_length(provider[key], MAX_REFERENCE_CHARS, f"{where}.{key}")
        if not provider["repo"].strip():
            raise InvalidInput(f"{where}.repo must be nonempty")
        if provider["repo"] in ("local", "meta"):
            if "rev" in provider:
                raise InvalidInput(f"{where}.rev is not supported for local/meta")
        elif not provider.get("rev", "").strip():
            raise InvalidInput(f"{where} requires a nonempty string rev")
        for hook_index, hook in enumerate(provider["hooks"]):
            location = f"{where}.hooks[{hook_index}]"
            required = ("id", "name", "entry", "language") if provider["repo"] == "local" else ("id",)
            validate_fields(hook, HOOK_FIELDS, location, required)
            for key in ("id", "language", "language_version"):
                if key in hook:
                    validate_length(hook[key], MAX_HOOK_FIELD_CHARS, f"{location}.{key}")
            for key in ("id", "language", "entry", "name", "language_version"):
                if key in hook and not hook[key].strip():
                    raise InvalidInput(f"{location}.{key} must be nonempty")


def requirement(name, provision="external", kind="runtime-or-tool"):
    return {"name": name, "provision": provision, "kind": kind}


def plan_hook(provider, hook, defaults):
    repo, hook_id = provider["repo"], hook["id"]
    recognized = repo in PROVIDERS
    known = recognized and (hook_id in EXTERNAL or hook_id in SELFCONTAINED)
    language = hook.get("language")
    language_source = "explicit" if language else "unknown"
    historical_language = SELFCONTAINED.get(hook_id, "script" if hook_id in SCRIPT_HOOKS else "system")
    if not language and known:
        language = historical_language
        language_source = "historical-contract"
    effective_language = LANGUAGE_ALIASES.get(language, language)
    same_language = effective_language == historical_language
    # An arbitrary replacement entry or changed language invalidates the old
    # dependency hints. Args still retain advisory hints, with unresolved status.
    use_contract = known and same_language and "entry" not in hook
    reasons, requirements = [], []
    if not known:
        reasons.append("Hook/provider contract is unknown; no manifest was fetched.")
    if language in MANAGED:
        runtime = MANAGED[language]
        requirements.append(requirement(runtime, "framework-managed", "environment"))
        requirements.append(requirement(runtime, "external-or-framework-provisioned", "runtime"))
    elif not (use_contract and hook_id in EXTERNAL):
        reasons.append("Language is absent, external, or unsupported; runtime mapping is unresolved.")
    if use_contract and hook_id in EXTERNAL:
        requirements.extend(requirement(name) for name in EXTERNAL[hook_id])
    if repo == "local":
        reasons.append("Local entries are opaque; familiar IDs do not establish dependencies.")
    if known and not same_language:
        reasons.append("Language override differs from the historical contract.")
    if "entry" in hook or "args" in hook or "additional_dependencies" in hook:
        reasons.append("Entry/args/additional_dependencies may change dependencies; review required.")
    if use_contract and hook_id == "check-yaml":
        requirements.append(requirement("PyYAML", "external", "python-package"))
        reasons.append("Ambient Python requires PyYAML; interpreter/package provisioning is unresolved.")
    if use_contract and hook_id == "pip-audit":
        reasons.append("Audit-target configuration is unresolved; no project coverage is established.")
    if use_contract and hook_id in ("yarn-audit", "pnpm-audit"):
        manager = hook_id.removesuffix("-audit")
        requirements.append(requirement(manager, "project-local", "package-manager"))
        reasons.append("Project package-manager version and configuration are unresolved.")
    if use_contract and hook_id in ("eslint", "prettier"):
        requirements.append(requirement(hook_id, "project-local", "tool"))
        reasons.append("Project-local JavaScript tools, plugins and versions are unresolved.")
    return {
        "repo": repo, "rev": provider.get("rev"), "id": hook_id,
        "status": "unresolved" if reasons else "mapped",
        "contract": "historical-advisory" if known else "unknown",
        "provider_evidence": (
            "shared-lineage-unverified" if known and "pre-commit-templates" in repo
            else "caulking-pr118-catalog" if known else "unknown"
        ),
        "manifest_verified": False, "language": language,
        "effective_language": effective_language,
        "language_source": language_source,
        "language_version": hook.get("language_version", defaults.get(language, "default")),
        "requirements": requirements,
        "formula_hints": sorted({r["name"] for r in requirements
                                 if r["provision"] == "external" and r["name"] in FORMULAS}),
        "unresolved": reasons,
    }


def build_plan(config):
    hooks = [plan_hook(provider, hook, config.get("default_language_version", {}))
             for provider in config["repos"] for hook in provider["hooks"]]
    complete = all(hook["status"] == "mapped" for hook in hooks)
    return {
        "schema_version": 1, "status": "complete" if complete else "unresolved",
        "complete": complete, "manifest_verified": False,
        "scope": "dependency mapping only; not installation, compatibility, readiness or security",
        "warnings": ["Remote manifests are not fetched. Revisions (including branch refs) are unverified; "
                     "historical contracts may differ at the configured revision.",
                     "Filters, stages and CI settings are validated for shape, not evaluated; all listed hooks are planned."],
        "hooks": hooks,
    }


def encode_plan(plan):
    """Buffer at most 1 MiB, counting ASCII JSON escapes and the final newline.

    iterencode avoids a giant temporary serialization. Validation has already
    bounded echoed scalars, so individual encoder chunks are bounded as well.
    No partial plan is sent to stdout when the output budget is exceeded.
    """
    output = bytearray()
    encoder = json.JSONEncoder(ensure_ascii=True, indent=2, sort_keys=True)
    for chunk in encoder.iterencode(plan):
        encoded = chunk.encode("ascii")
        if len(output) + len(encoded) + 1 > MAX_OUTPUT_BYTES:
            raise InvalidInput("encoded plan exceeds 1 MiB output budget")
        output.extend(encoded)
    output.extend(b"\n")
    return output.decode("ascii")


def error_json(message):
    # Diagnostics can contain hostile YAML keys, parser excerpts or paths.
    message = message[:MAX_ERROR_CHARS] + ("..." if len(message) > MAX_ERROR_CHARS else "")
    return json.dumps({"status": "error", "error": message}, ensure_ascii=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="directory containing .pre-commit-config.yaml")
    args = parser.parse_args()
    try:
        import yaml
    except ImportError:
        print(error_json("Install PyYAML==6.0.3 in an explicit venv; see docs/toolchain-plan.md"))
        return 2
    try:
        if yaml.__version__ != "6.0.3":
            raise InvalidInput("PyYAML==6.0.3 is required; see docs/toolchain-plan.md")
        config = parse_config(read_config(args.repo), yaml)
        validate_config(config)
        plan = build_plan(config)
        output = encode_plan(plan)
    except (OSError, ValueError, yaml.YAMLError, RecursionError) as exc:
        print(error_json(str(exc)))
        return 2
    sys.stdout.write(output)
    return 0 if plan["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
