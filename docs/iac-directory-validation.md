# Explicit Terraform and OpenTofu directory validation

This opt-in CLI validates exactly the directories an operator names. It does not
change hooks, discover repositories, or assume a successful root check covers
nested modules. Run it with Python 3.13 in isolated mode on Linux or macOS:

```sh
python -I scripts/validate-iac-directories.py \
  --repo /workspace/repository --tool terraform \
  --directory . --directory infrastructure/service --directory 'modules/with spaces'
```

Use `--tool tofu` for OpenTofu. The selected product must already be installed on
the operator-controlled `PATH`. An operator can instead supply
`--executable /absolute/path/to/terraform` (or `tofu`); repository configuration
cannot select a command. There are no arbitrary flags, shell commands, or tool
fallbacks. Invoke Python with `-I`, not via repository-controlled Python imports.

## Selection and limits

All selections are preflighted **before even the version probe runs**:

- One to 32 explicit relative directories; `.` is allowed. Absolute, empty,
  missing, duplicate (including normalized aliases), and `..` paths fail.
- The operator-selected repository root is resolved physically. Below that root,
  every selected directory component must be an actual directory, not a symlink.
  Symlinks in the operator's root path are resolved, not used as extra targets.
- Each selected directory must have a direct regular `.tf` or `.tf.json` file.
  OpenTofu additionally accepts `.tofu` and `.tofu.json`; this is documented in
  [OpenTofu 1.9 files](https://opentofu.org/docs/v1.9/language/files/) and
  [JSON syntax](https://opentofu.org/docs/v1.9/language/syntax/json/).
  Hidden files do not qualify. A configuration-suffixed symlink or directory is
  refused, even alongside a regular configuration. No recursive discovery.
- At most 4,096 direct directory entries are scanned **in total**, counting
  non-configuration entries too. Nested files are not scanned by the wrapper.
- Tool stdout plus stderr has a shared 1 MiB budget, including the version probe.
  All tool execution shares one 120-second deadline. After exhaustion, remaining
  targets receive errors without starting new commands. A target failure otherwise
  does not prevent later targets from being checked.

The probe is the fixed `-version` command in a fresh temporary working directory.
It requires exactly `Terraform vX.Y.Z` or `OpenTofu vX.Y.Z` on the first line.
The products' JSON version field is not sufficient to distinguish them:
OpenTofu 1.9.0 also emits `terraform_version`. Terraform 1.9.8 and OpenTofu 1.9.0
are the minimum-qualified versions, not claims about the earliest versions with
these flags. Older versions, prereleases, build suffixes, unknown products and
major versions 2 or above fail closed. Stable newer 1.x versions are admitted,
but only the pinned floors are exercised by the genuine integration fixtures;
synthetic version-boundary tests are not genuine compatibility evidence.

For each selection, the only command is:

```text
<installed executable> -chdir=<absolute selected directory> validate -json -no-color
```

No `init`, plan, apply, download, backend operation, recursive search, or
automatic remediation is invoked by this wrapper. Missing initialization is a
validation failure: review and prepare dependencies separately. Existing
`.terraform` data is preserved; the wrapper does **not** set `TF_DATA_DIR` to a
fresh directory that would discard initialization.

## Execution boundary: not a sandbox or a read-only guarantee

Validation can execute installed provider plugins and follow configured module
references. Configurations can read files, and tools/plugins can write files,
use network access or spawn descendants. Selected-directory containment does not
confine everything a tool reads. The wrapper is **not** a security sandbox and
does not promise read-only execution, no network traffic, or safety of untrusted
code. Use an independently justified isolated workspace, a reviewed installed
executable and reviewed providers, no credentials, bounded resources and a network
policy appropriate to validation (normally denied). Never run unreviewed PR code
on a trusted host or self-hosted runner with secrets.

The child environment is built from an allowlist: operator `PATH`, replacement
`HOME` and `TMPDIR`, fixed C locale, an empty `TF_CLI_CONFIG_FILE`,
`TF_IN_AUTOMATION=1`, `TF_INPUT=0`, `CHECKPOINT_DISABLE=1`, and
`TOFU_TELEMETRY=0`. Inherited `TF_CLI_ARGS*`, `TF_DATA_DIR`, cloud credentials,
proxy, dynamic-loader, XDG, and alternate CLI configuration variables are not
passed. No user CLI configuration is intentionally inherited. This limits
ambient authority; it does not prevent a plugin reading credentials from disk
or an instance metadata service. PATH and `--executable` are operator authority,
not a cryptographic attestation of the tool.

The wrapper starts a POSIX process session, kills the group on completion or
failure, and reaps the direct child. It also handles descendants holding output
pipes after parent exit. Deliberately detached processes can escape a process
group; use sandbox process lifecycle enforcement. Stop concurrent repository,
executable and installer-destination writers: preflight is **not** an atomic
filesystem snapshot or protection against concurrent symlink replacement.
Filesystem operations themselves cannot be time-bounded against a hung mount.

## Results

Standard output is one bounded JSON report (not the tools' raw output). Results
remain in selection order. Exit status is:

| Code | Meaning |
| --- | --- |
| 0 | Every selected directory returned consistent valid JSON and exited zero |
| 1 | One or more selected validations failed or could not complete |
| 2 | Input, platform, executable or version-probe refusal; no validation ran |

Argument-parser usage errors also exit 2, with usage text on stderr. `valid`,
`error_count` and diagnostic severities must agree. Malformed or inconsistent
JSON and nonzero exit with valid JSON never become success. Diagnostics are
reduced to severity and a 256-character summary, at most eight per directory;
`diagnostics_truncated` indicates omitted diagnostics. Directory labels and
runtime errors are capped at 256 characters (`directory_truncated` marks labels).
Raw stderr is counted against the budget but not echoed. Reports can contain
configuration-derived names or text; review them before sharing. This is
configuration validation, not a security audit, plan or infrastructure check.

## Tests and fixture provisioning

Inside the reviewed sandbox, offline synthetic contracts need only Python:

```sh
python -I tests/test_iac_directories.py
```

The genuine suite is skipped unless `IAC_TEST_BIN_DIR` is explicitly set; it
requires **both** exact pinned versions and fails rather than skips if a binary
is missing. To use existing qualified tools in the sandbox:

```sh
IAC_TEST_BIN_DIR=/usr/local/bin python -I tests/test_iac_directories.py
```

The separate installer is the **only** download entry point. In a disposable
network-enabled provisioning environment, choose a new temporary destination:

```sh
python -I scripts/install-iac-test-tools.py --tool terraform --tool tofu \
  --destination "$RUNNER_TEMP/iac-fixture-tools"
IAC_TEST_BIN_DIR="$RUNNER_TEMP/iac-fixture-tools" python -I tests/test_iac_directories.py
```

It uses standard-library HTTPS with certificate verification, refuses HTTP
redirects, verifies pinned archive SHA-256 values, bounds compressed and binary
sizes, and copies only the single expected binary (never `extractall`). It
requires a new destination, uses private staging and user-only executable modes,
does not execute downloaded tools and does not install on the host PATH. Treat
the manifest and installer as reviewed code. Do not bypass TLS or checksum checks
if provisioning fails. Download reads have socket and elapsed-time bounds; this
is not the validator's strict shared subprocess deadline.

`tools/iac-test-versions.json` records operator-provided checksums verified against
upstream SHA256SUMS on 2026-12-31 for Linux/macOS amd64/arm64 archives:

- `https://releases.hashicorp.com/terraform/1.9.8/terraform_1.9.8_SHA256SUMS`
- `https://github.com/opentofu/opentofu/releases/download/v1.9.0/tofu_1.9.0_SHA256SUMS`

These older fixture pins establish minimum-version compatibility; they are **not**
recommendations for current production deployment or assertions of vulnerability
status. Security-driven production version selection and refreshing test pins
are separate reviews.

CI uses disposable GitHub-hosted Ubuntu/macOS jobs, read-only repository
permissions, pinned checkout/setup-python actions, and Python 3.13.17. Downloads
are an explicit provisioning step, not validation. CI's network is not a sandbox
network-denial demonstration. Genuine fixtures use no providers or network:
valid root, selected nested error, clean nested module, paths with spaces,
JSON configurations, missing module initialization, poisoned CLI environment
with an unchanged sentinel, and OpenTofu-specific extensions. Existing shell
hook suites remain unchanged and should also be run before integration.
