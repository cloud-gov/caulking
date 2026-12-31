# Read-only toolchain plan

`scripts/toolchain-plan.py` maps the exact `.pre-commit-config.yaml` in a
consumer directory to a JSON dependency plan. It is an opt-in inspection tool,
not an installer, bootstrapper, hook runner, manifest verifier, or security scan.
It does not change Caulking's global hooks, Makefile, or existing installers.

## Explicit prerequisites and invocation

Use Python 3.13.17 (the CI version) and a dedicated virtual environment. These
are **manual provisioning commands**, separate from the read-only planner. Run
candidate code and tests only in your approved workspace sandbox; a Git worktree
by itself is not a sandbox. Choose a writable venv path outside the consumer.

```sh
python3 -I -m venv /path/to/toolchain-plan-venv
/path/to/toolchain-plan-venv/bin/python -I -m pip install -r tools/toolchain-plan-requirements.txt
/path/to/toolchain-plan-venv/bin/python -I scripts/toolchain-plan.py --repo /path/to/consumer
```

The requirements file pins only `PyYAML==6.0.3`. The CLI checks that exact parser
version and never installs it automatically. The pin is not a hash lock or a
dependency security certification. Use `-I` to exclude consumer modules and
`PYTHONPATH` from Python import resolution. The planner disables bytecode writes.
The script is intentionally non-executable and has no shebang; invoke it through
the venv's Python with `-I`, not as a direct executable.

| Exit | Meaning |
| --- | --- |
| 0 | `status: complete`: every listed hook has a mapping in the bounded catalog (an empty list is vacuously complete). |
| 1 | Valid supported input, with at least one `unresolved` hook or dependency question. All hooks remain in the output. |
| 2 | Invalid/unsupported input, resource/output limit, file error, or prerequisite error. A JSON `status: error` includes the diagnostic. CLI argument errors use argparse's normal stderr diagnostic. |

**Complete means mapping only.** It does not mean anything is installed,
resolvable, compatible, executable, safe, or sufficient for security coverage.
The tool neither resolves executables nor checks versions, package-manager
availability, project dependencies, lockfiles, or the consumer's file contents.

## Provider and language resolution

Only these exact repository values select historical Caulking contract hints:

- `https://github.com/cloud-gov/caulking`
- `https://github.com/cloud-gov/caulking.git`
- `https://github.com/cloud-gov/pre-commit-templates`
- `https://github.com/cloud-gov/pre-commit-templates.git`

No URL normalization, redirects, alternate schemes, hostname case folding,
query strings, trailing slashes, SSH URLs, or lookalike names are accepted as
equivalent. Matching a familiar hook ID at another provider is **not** evidence
of the hook's language or dependencies. Unknown IDs/providers, including `meta`,
are valid input but unresolved. For example, `shellcheck-py` is not mapped to an
external `shellcheck` formula just because its hook ID is `shellcheck`.

The catalog was reconciled against the Caulking PR #118 source described below.
The legacy template URLs reuse those hints as shared-lineage advice only;
their historical manifests were not independently verified. Per-hook
`provider_evidence` distinguishes `caulking-pr118-catalog` from
`shared-lineage-unverified` (and `unknown` for unmodeled providers/IDs).

Every non-`local`/non-`meta` repository requires a nonempty **string** `rev`.
Quote numeric-looking revisions. A tag, commit, or branch string is accepted,
but no ref is resolved and no manifest is fetched. Use immutable full commit
references when configuring actual execution. Even a 40-character SHA does not
verify that the selected hook exists or has its historical contract. Every
output hook and the top-level plan explicitly say `manifest_verified: false`.
`historical-advisory` mappings are hypotheses to review against the actual
revision, not claims about a published provider manifest or current release.

An explicit `language` takes precedence over a historical hint. Supported
managed languages are `python`, `golang`, `node`, and `ruby`. Their output
distinguishes a `framework-managed` environment from an
`external-or-framework-provisioned` runtime. Creating an environment is not
proof the required interpreter/toolchain can be provisioned; Python and Go
runtime availability remain unverified. A changed language makes the historical
external/project-local dependency hints unreliable: they are suppressed, not
recommended as unnecessary system installs. The result remains unresolved,
with managed environment/runtime metadata when applicable. No replacement
entry's dependencies are inferred. Other languages are unresolved, not guessed.
The aliases `unsupported` → `system` and `unsupported_script` → `script` preserve
the same historical contract; output retains the supplied `language` and reports
its `effective_language`. This is a mapping equivalence, not a claim that an
installed framework version supports those names. Crossing between system and
script contracts still counts as a language change.

For another provider, explicit managed language records these environment and
runtime requirements but still leaves the opaque hook contract unresolved.
Local hooks always remain unresolved: their entries are arbitrary code, even
when their ID matches a catalog entry. No formula is selected from a local ID.
Known self-contained YAML/JSON IDs infer Python management, and the four known
self-contained Go IDs infer Go management, **only** for an exact recognized
provider. Overriding their language changes that metadata and leaves them
unresolved.

The presence of `entry`, `args`, or `additional_dependencies` makes a hook
unresolved, even an empty list. Such settings can change the command, plugins,
or dependency set; the planner never parses an entry as a shell command or
attempts to infer safety from its arguments. An `entry` override suppresses
historical external/project-local requirements; `args` and
`additional_dependencies` may retain advisory hints but are unresolved. These
fields are not executed.
`language_version` and `default_language_version` are reported, not resolved or
checked against installed runtimes. Other validated fields do not change the
mapping; stages, filters, regexes and CI skip settings are not evaluated. Every
listed hook is planned, including hooks that would not run at a particular stage.

## Catalog boundaries

The explicit catalog is in `EXTERNAL`, `SELFCONTAINED`, and `FORMULAS` in the
script. Formula hints contain names only, not installation commands. They are
not a promise of package availability on either OS. Basic OS facilities used
by shell scripts are outside this small tool-level mapping.

- Ambient `check-json` uses Python's standard-library JSON parser, **not jq**.
  Ambient `check-yaml` requires Python and external PyYAML; interpreter/package
  provisioning remains unresolved. This is distinct from the planner's own
  pinned parser dependency and the managed self-contained hook variant.
- Go scanners/linters (`govulncheck`, `gosec`, `golangci-lint`) include `go`, not
  just the scanner binary. The planner does not read modules or Go version files.
- `gofmt-selfcontained`, `go-vet-selfcontained`, `gosec-selfcontained` and
  `govulncheck-selfcontained` use `golang` management and have no external formula
  hints. Neither toolchain provisioning nor the historical pinned tool versions
  are verified; output `language_version` describes consumer configuration only.
- `shfmt-check`, the three Ruff IDs, Mypy, Pyright and Bandit map to their
  respective tool names. `terraform-fmt`/`terraform-validate` map to `terraform`,
  `tofu-fmt`/`tofu-validate` to `opentofu`, `tflint` to `tflint`, and the two OSV
  IDs to `osv-scanner`. These are names, not tap/cask/install instructions.
- The historical source has `bash-syntax` and `ruby-check` as `system` hooks;
  only the four modeled hygiene wrappers use `script`. This CLI does not depend
  on issue #121 or use that separate foundation's changed wrapper contracts.
- `gitleaks` is explicitly **not** a provider hook in the reconciled manifest;
  `go-test` is absent too. Both are unresolved IDs even at a recognized provider.
  The source toolchain's broader ID-only mapping is not proof of provider IDs.
- `yarn-audit` and `pnpm-audit` include Node and a **project-local package-manager**
  requirement, not a global yarn/pnpm installation recommendation. The project's
  package-manager version/configuration remains unresolved.
- `eslint` and `prettier` require Node and a **project-local tool**. Their plugins,
  versions and configuration remain unresolved; global formulas are not enough.
- `pip-audit` names its tool/runtime but is always unresolved for audit-target
  configuration. Scanning the hook's own isolated environment must not be
  mistaken for auditing the consumer's Python project.

## Supported YAML subset

The input must be one UTF-8 document, no NUL, at most **65,536 bytes** and
**1,024 lines**. The file is opened read-only with `O_NOFOLLOW` and `O_NONBLOCK`,
then its opened descriptor must identify a regular file. At most 65,537 bytes
are read to detect overflow. The final config path cannot be a symlink, FIFO,
directory, or device. The caller-selected directory and its ancestors may be
symlinks: this is not a filesystem containment API or an atomic repository
snapshot. Unsupported platforms without these open flags fail closed.

Input byte limits alone do not bound the output: a shared revision or default
language version is repeated for every hook. Before constructing the plan, the
validator enforces these additional limits (string lengths count Unicode code
points, not encoded bytes):

| Resource | Maximum |
| --- | --- |
| Repository entries | 128 |
| Total hook entries across all repositories | 256 |
| Each `repo` or `rev` string | 512 characters |
| Each hook `id`, `language`, or `language_version` | 128 characters |
| Each `default_language_version` key or value | 128 characters |
| Encoded plan, including indentation and final newline | 1,048,576 bytes (1 MiB) |

The count and echoed-field bounds limit expansion before any per-hook plan
objects are built. A second guard incrementally encodes the bounded plan,
counting actual ASCII JSON bytes (including Unicode escapes), retaining no more
than the output budget. It does not construct a giant serialized string and
then check its length. No plan bytes reach stdout until encoding succeeds.
Exceeding the budget produces only a compact JSON error and exit 2, never a
partial plan. Non-ASCII input is supported within these bounds; supplementary
Unicode characters need twelve bytes each when escaped in the output.

JSON error diagnostics are truncated to 512 characters plus an optional `...`
suffix before encoding, so hostile YAML keys, parser excerpts and paths cannot
produce unbounded diagnostic output. Even maximally escaped diagnostics fit
within 8 KiB. CLI argument diagnostics remain argparse's normal stderr output.

Comments, quoted strings and flow-style mappings/sequences work. PyYAML's safe
scalar semantics apply: booleans/null/numbers are not accepted where strings
are required. Duplicate string keys are rejected at **every depth**. Mapping
keys must be strings. Before object construction, the event stream rejects
anchors, aliases, explicit tags (including otherwise-safe explicit tags), and
nesting deeper than 32 collections. Merge syntax is unsupported: the reserved
scalar `<<` is conservatively rejected anywhere, even when quoted. No custom
YAML constructors, evaluation, subprocess, network call, or hook execution is
used by the planner.

These allowlists are deliberate, not a full reimplementation of pre-commit's
configuration validator. Unknown keys and malformed modeled fields are errors,
not silently dropped configuration. Null is not a substitute for an omitted
field. Future framework keys require an explicit planner update.

| Location | Supported keys and shapes |
| --- | --- |
| Root | Required `repos` list; strings `minimum_pre_commit_version`, `files`, `exclude`; string-to-string mapping `default_language_version`; lists of strings `default_stages`, `default_install_hook_types`; boolean `fail_fast`; mapping `ci`. |
| Repository | Required nonempty string `repo`, list `hooks`; required nonempty string `rev` except for `local`/`meta` where it is rejected. |
| Hook | Required nonempty string `id`; strings `name`, `alias`, `entry`, `language`, `language_version`, `files`, `exclude`, `description`, `log_file`, `minimum_pre_commit_version`; lists of strings `args`, `additional_dependencies`, `types`, `types_or`, `exclude_types`, `stages`; booleans `always_run`, `pass_filenames`, `require_serial`, `verbose`. When supplied, `name`, `entry`, `language`, `language_version` must also be nonempty. Local hooks require `name`, `entry`, `language`. |
| `ci` | Strings `autofix_commit_msg`, `autoupdate_branch`, `autoupdate_commit_msg`, `autoupdate_schedule`; booleans `autofix_prs`, `submodules`; list of strings `skip`. |

This validates shapes, not regular expression syntax, allowed stage names,
framework version compatibility, or the semantics of entries/dependencies.

## Validation

Inside an approved sandbox with the venv provisioned as above:

```sh
/path/to/toolchain-plan-venv/bin/python -I -m unittest discover -s tests -p test_toolchain_plan.py -v
```

The tests invoke the real CLI in disposable consumers and assert return codes,
JSON fields, unchanged input, provider collisions, overrides, malicious entries,
import shadow resistance, missing parser, strict YAML handling, and file/size
limits. Regressions also cover aggregate repository/hook counts, echoed-field
boundaries, shared revision amplification, Unicode-escaped output budgeting,
and bounded errors. The independent read-only CI workflow runs the same suite on Ubuntu and
macOS with pinned checkout/setup-python actions and Python 3.13.17. Tests do
launch subprocesses to exercise the CLI; the planner itself does not.

## Provenance and limitations

This is a bounded new implementation for
[cloud-gov/caulking#125](https://github.com/cloud-gov/caulking/issues/125).
The design adapts a bounded subset of the tool-name mapping from
[PR #118](https://github.com/cloud-gov/caulking/pull/118), source revision
[`eb08383c40c3dc431e656c3e47cdf6079ca6fd88`](https://github.com/cloud-gov/caulking/tree/eb08383c40c3dc431e656c3e47cdf6079ca6fd88),
whose earlier template lineage is
[cloud-gov/pre-commit-templates](https://github.com/cloud-gov/pre-commit-templates).
The primary verified that source revision and supplied the source checkout;
the catalog was statically reconciled against its `.pre-commit-hooks.yaml`
and `scripts/toolchain.sh` (`toolchain_hook_formula`). The manifest, not the
broader ID-only toolchain switch, determines which IDs receive provider hints.
Python requirements for ambient YAML/JSON come from their manifest entries;
Go scanner runtime requirements and unresolved project/audit-target requirements
are conservative adaptations. No source bootstrap implementation is reused.
Retain those repositories' Git history and contributor attribution. No bootstrap,
package-manager execution, installer, TUI, or global-hook code is imported here.
The destination's existing [license](../LICENSE.md) is unchanged.

The catalog intentionally models only a subset of the reconciled source. The
source revision is provenance context, **not** a verified manifest for any
consumer or proof of legacy template compatibility. Unknown hooks
fail open only as data (exit 1), never as executable instructions. There is no
automatic installation path, and no current claim of toolchain completeness.

See [ADR-0001](adr/ADR-0001-provider-aware-toolchain-plan.md) for the proposed
decision and alternatives.
