# Reusable hygiene and syntax hooks (development)

Caulking's `.pre-commit-hooks.yaml` provides a small, opt-in hook foundation.
It does not install global Git hooks or change the repository's own pinned
`.pre-commit-config.yaml`. Consumers select individual hooks; pre-commit does
not inherit whole configurations.

## Try an exact development revision

In a consumer repository's `.pre-commit-config.yaml`, use the following shape.
**Replace the placeholder with the full 40-character commit SHA containing the
reviewed foundation.** It is intentionally not a runnable release pin. Review
provider code before execution and pin the inspected commit, not a branch name.

```yaml
repos:
  - repo: https://github.com/cloud-gov/caulking
    rev: REPLACE_WITH_REVIEWED_40_CHARACTER_COMMIT_SHA
    hooks:
      - id: check-merge-conflict
      - id: check-added-large-files
      - id: trailing-whitespace
      - id: end-of-file-fixer
      - id: check-yaml-selfcontained
      - id: check-json-selfcontained
      - id: bash-syntax
      - id: ruby-check
```

Run `pre-commit run --all-files` from that consumer. This document announces
neither a published release nor a freeze or migration policy for any other
repository. Existing Caulking global-hook installations remain separate.

## Contracts and dependencies

| Hook | Behavior |
| --- | --- |
| `check-merge-conflict` | Reject lines beginning with seven `<`, `=`, or `>` characters; report read errors and all failing files. This simple heuristic can flag intentional marker examples. |
| `check-added-large-files` | Reject every supplied regular, non-symlink file over 500 KiB, including modified files (despite the historical ID). Override with `args: ['--maxkb=1024', '--']`; keep the final `--` so filenames cannot become options. |
| `trailing-whitespace` | Remove trailing spaces/tabs; return failure when changes require review and re-staging. |
| `end-of-file-fixer` | Ensure one trailing LF on nonempty text; leave empty files alone. CRLF is not normalized. Return failure when changes require review and re-staging. |
| `check-yaml-selfcontained` | UTF-8, one safe YAML document per file using `PyYAML==6.0.3`. Reject Python object tags; not a schema or duplicate-key linter. |
| `check-json-selfcontained` | UTF-8 JSON using Python's standard parser (including its duplicate-key and NaN semantics); no PyYAML dependency. |
| `bash-syntax` | Run `bash -n` separately on every shell file; aggregate failures. Bash syntax is not POSIX-shell portability linting. |
| `ruby-check` | Run `ruby -c` separately on every Ruby file; aggregate failures. |

Prerequisites:

- Git and pre-commit (validation currently pins `pre-commit==4.2.0`).
- Python 3.9+ for the provider package; the CI matrix uses Python 3.13.17
  (available for macOS arm64/x64 as well as Ubuntu). Local sandbox validation
  also uses a Python 3.12 image; it does not replace the cross-platform CI run.
  Pre-commit creates isolated Python environments and installs the package
  using pinned `setuptools==80.9.0`. YAML also installs pinned PyYAML.
  Python entries use `python -I -m ...` so consumer modules and `PYTHONPATH`
  cannot shadow the installed checkers or their imports.
  This protection applies to provider hook execution, **not** pre-commit's
  third-party environment provisioning. Install both Python hook environments
  in a trusted working directory with a clean environment before testing
  execution against hostile consumer modules or `PYTHONPATH`. In particular,
  pre-commit's `python -mvirtualenv` subprocess can import poisoned modules
  during provisioning; the provider entrypoint's `-I` cannot protect that step.
- Bash on `PATH` for all script hooks, and Ruby on `PATH` when selecting
  `ruby-check`. Bash and Ruby are **not** downloaded by these hooks. Standard
  macOS/BSD or Linux command-line utilities are needed by the hygiene scripts.
- Initial provider fetch and Python environment installation need network
  access (or deliberately pre-populated caches/package sources). Direct pins
  do not pin every transitive dependency or provide artifact hashes.

The fixers skip symlinks and NUL-containing binary input rather than rewrite
it. They preserve permission bits and use same-directory temporary files with
checked writes before replacement. They do not promise preservation of all
filesystem metadata, hard-link identity, or safety against concurrent edits.
Review and re-stage changes before committing. Syntax-only checks are not
security scans or comprehensive language validation.

## Validate the foundation

Run only in a reviewed sandbox, as a non-root user: the inherited permission
regressions intentionally make temporary directories read-only. No secrets,
host Git configuration, or privileged mounts are needed. Do not treat a Git
worktree or Python virtual environment as the sandbox itself.

Inside that environment, with Bash, Ruby, Git, `make`, and `xxd` available:

```sh
python3 -m venv /path/to/disposable/venv
/path/to/disposable/venv/bin/python -m pip install \
  pre-commit==4.2.0 PyYAML==6.0.3 setuptools==80.9.0
make check-hook-foundation PYTHON=/path/to/disposable/venv/bin/python
```

The target runs imported parser unit tests, real pre-commit consumer tests, and
both whitespace data-loss regression suites. The consumer runner copies an
explicit provider file set into a disposable Git repository and pins its local
commit; it neither imports the provider into the runner nor changes the source
checkout's Git state. It keeps executable modes intact and fails if scripts
are not executable. Framework/runtime absence is a failure, not a skipped test.
Tests cover valid/invalid batches, spaces and leading dashes in filenames,
Python module shadowing, expected diagnostics, fixer mutations, and idempotence.
The shadowing test explicitly warms both Python environments before creating
poison modules, then retains those modules and hostile `PYTHONPATH` for valid
and invalid provider executions. It does not claim safe provisioning under a
poisoned environment.

`.github/workflows/hook-foundation.yml` runs this target on Ubuntu and macOS
with read-only repository permissions. It performs validation only: no release,
publication, global-hook installation, or write-capable action.

See [provenance](provenance/hook-foundation.md) for source revisions, credit,
license, preserved history, and adaptations.
