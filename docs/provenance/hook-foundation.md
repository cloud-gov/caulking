# Reusable hook foundation provenance

This is a bounded extraction for [cloud-gov/caulking#121](https://github.com/cloud-gov/caulking/issues/121),
not an import of the complete template/toolchain project.

## Source history and credit

Credit belongs to the Cloud.gov / GSA contributors to both source repositories.
Keep the linked Git history as the attribution and adaptation trail:

- Original project: [cloud-gov/pre-commit-templates](https://github.com/cloud-gov/pre-commit-templates),
  source `main` revision
  [`fdc9551daaf9bf16c889e8bfa4e0cb7a07cf60b2`](https://github.com/cloud-gov/pre-commit-templates/tree/fdc9551daaf9bf16c889e8bfa4e0cb7a07cf60b2).
  The hygiene scripts, hook definitions, and whitespace regression lineage
  originate there. Its history remains authoritative for earlier authorship.
- Immediate extraction source: the original Caulking consolidation PR checkout,
  branch `feat/consolidate-templates-and-brewfiles`, revision
  [`eb08383c40c3dc431e656c3e47cdf6079ca6fd88`](https://github.com/cloud-gov/caulking/tree/eb08383c40c3dc431e656c3e47cdf6079ca6fd88).
  This revision includes the isolated Python package, Python unit tests, and
  whitespace safety repairs used here. This extraction does not adopt that
  branch's release, compatibility-endpoint, or toolchain claims.
- Destination base: Caulking
  `68c6d45f9b2cefe334672e6715323a2b776806c4`.

Both sources' `LICENSE.md` declare the work public domain within the United
States and waive copyright and related rights worldwide through
[CC0 1.0 Universal](https://creativecommons.org/publicdomain/zero/1.0/legalcode).
The destination [license](../../LICENSE.md) retains that same notice, including
the no-warranty and no-implied-endorsement provisions. No license or source
credit is replaced by this provenance record.

## File-level extraction and adaptations

Paths below are relative to both the immediate source and destination unless
noted otherwise.

| Assets | Treatment |
| --- | --- |
| `scripts/trailing-whitespace.sh`, `scripts/end-of-file-fixer.sh` | Imported with their atomic-replace, binary/NUL guards, checked write paths, content invariants, mode preservation, and historical comments. Trailing-whitespace was subsequently adapted after independent security review: capture each `wc -lc` status separately and validate exactly two nonnegative decimal integers before using the counts; measurement failures clean up and leave the original unchanged with exit 2. |
| `scripts/test-trailing-whitespace.sh`, `scripts/test-end-of-file-fixer.sh` | Imported regression suites, including original failure injection, permissions, idempotence, symlink, binary, batch, and awkward-filename cases. Added trailing-whitespace injections at both original/rewrite count measurements: failed `wc -lc` with empty or plausible output, plus successful but empty, missing-field, extra-field, negative, or nonnumeric output. Assert unchanged bytes, exit 2, no leftover temporary files, and the targeted measurement diagnostic. Historical version references describe source-project regressions, not a new Caulking release. |
| `cloud_gov_pre_commit_checks/__init__.py`, `cloud_gov_pre_commit_checks/__main__.py`, `tests/test_python_checks.py` | Imported isolated entry points and parser/unit regressions; JSON stays independent of PyYAML. |
| `pyproject.toml` | Imported minimal package definition; build dependency narrowed from `setuptools>=61` to `setuptools==80.9.0` for a fixed, Python-3.9-compatible build backend. Version `0.0.0` is internal packaging metadata, not a release announcement. |
| `scripts/check-merge-conflict.sh` | Adapted marker checker: option-like paths (including `-`) are file paths; distinguish grep's no-match status from read errors, report failures, and continue the batch. |
| `scripts/check-large-files.sh` | Adapted size checker: explicit `--` ends options, decimal/bounded size arithmetic, aggregate read failures, preserve symlink exclusion. With no files, do nothing instead of consulting the consumer's staged Git state. |
| `.pre-commit-hooks.yaml` | Extract only eight hygiene/syntax IDs. Keep script-based provider resolution and Python `-I` module entry points; retain pinned PyYAML. Add `--` to size-check args to protect option-shaped filenames. |
| `scripts/check-bash-syntax.sh`, `scripts/check-ruby-syntax.sh` | New wrappers replacing the source's single `bash -n` / `ruby -c` command entries. Check each quoted filename and aggregate failures; neither interpreter treats later filenames merely as arguments to the first script. |
| `tests/test_hook_foundation.py` | New real-framework consumer tests. Use a disposable local Git provider snapshot, exact commit revision, and isolated consumer/cache/home; never import provider code into the runner. Require actual expected diagnostics and mutations, not arbitrary failures. |
| `Makefile`, `.github/workflows/hook-foundation.yml` | Add a separate validation target and read-only Ubuntu/macOS matrix. No change to the existing install/verify workflow or repository lint configuration. |
| `docs/reusable-hooks.md` | New development-consumer and dependency documentation. |

The action revisions were initially taken from the maintainer workspace's pinned
CI configuration and verified against upstream tags. Colleague review prompted
aligning checkout with caulking PR #119: v6.1.0 at
`d23441a48e516b6c34aea4fa41551a30e30af803`, avoiding an unrelated major-version
upgrade. The size hook retains its historical ID while its display name now
explicitly covers added and modified files. Usage documentation records the
unchanged CRLF limitation and revision-bound downstream configuration evidence;
it does not claim production adoption of every new hook.
The initial Python 3.12.15 pin was unsuitable for the macOS arm64 runner: setup
failed because no matching artifact was available. The primary verified Python
3.13.17 macOS arm64 and x64 artifacts in the upstream `actions/python-versions`
`versions-manifest.json`; the Ubuntu/macOS workflow now pins that portable
version, rather than reusing a Linux-only validation pin. Local sandbox testing
uses a Python 3.12 image; qualification of 3.13.17 on both operating systems is
the CI matrix's responsibility. Framework
`pre-commit==4.2.0` exercises the established `language: script` / `python`
interfaces. `PyYAML==6.0.3` preserves the extraction source's runtime pin;
`setuptools==80.9.0` pins the package build backend as well as the validation
environment's copy. These direct pins do not constitute a transitive lockfile,
artifact-hash verification, or a claim that dependency security has been
certified.

Independent QA also demonstrated that the inherited whitespace-stripped digest
was insufficient: a successful but faulty `sed` could remove indentation or
interior spaces, or relocate a newline, while satisfying counts and digest.
Trailing-whitespace now additionally validates the exact allowed transformation
with an independent `od`/`awk` byte-stream oracle, without adding a Python runtime
dependency. Only spaces/tabs immediately before each original LF or EOF may be
removed; all other bytes and original LF positions are preserved. For an
unterminated final line, either no final LF (GNU sed) or one appended LF (BSD
sed) is explicitly accepted. Validation failures remove both temporary files,
leave the original untouched, and report exit 2. Original count/digest checks
remain as additional guards, not substitutes for exact transformation checking.

New regressions inject successful `sed` output that removes indentation or
interior spaces or relocates a newline, asserting unchanged originals, exit 2,
and no leftover temporary files. Positive fixtures cover both permitted final-LF
conventions for text and blank unterminated tails. The count-failure fixtures
also include a later file that must still be fixed despite the earlier error;
the aggregate status must remain 2.

The consumer shadow-resistance regression provisions both Python environments
with clean inputs before introducing hostile modules and `PYTHONPATH`. This
test boundary reflects the provider's `python -I` execution guarantee, not a
guarantee about pre-commit's third-party provisioning subprocesses. Initial
sandbox validation showed that `python -mvirtualenv` can import consumer poison
during provisioning; warming environments first avoids conflating that upstream
boundary with provider entrypoint isolation. The hostile execution inputs,
expected parser diagnostics, and no-poison-execution assertions remain intact.

Excluded: ambient YAML/JSON variants, all other tool hooks, email policy,
global-hook behavior, release machinery, Go, starter configs, Brewfiles,
toolchain installation, TUI, and packaging templates.
