# Opt-in repository hook runner

This is a separate, explicit command, not part of caulking's installed global
hooks. It does not install hooks, edit Git configuration, change `core.hooksPath`,
install packages, or replace the existing staged-file audit. Existing installation,
verification, and audit commands are unchanged. Roll back by ceasing to invoke it.

## Invocation and prerequisites

Use an operator-selected Python (3.13 in the qualification workflow) in isolated
mode, Git, and an already installed supported runner on trusted `PATH`:

```sh
python3 -I /absolute/path/to/caulking/scripts/run-repo-hooks.py \
  --repo '/absolute/path/to/repository' --staged

python3 -I /absolute/path/to/caulking/scripts/run-repo-hooks.py \
  --repo '/absolute/path/to/repository' --all-files \
  --runner /absolute/path/to/venv/bin/pre-commit --timeout 120
```

Exactly one of `--staged` and `--all-files` is required. Staged mode uses the
framework's normal index behavior, including temporarily stashing unstaged
changes; all-files mode checks the framework's tracked-file selection against
working-tree contents. Neither mode promises inspection of every filesystem file.

The repository argument must identify Git's physical working-tree root. A symlink
alias of that root is accepted; a nested directory, unrelated directory, or bare
repository is not. This prevents accidentally discovering a parent repository.
The root must contain a direct regular `.pre-commit-config.yaml` file, no larger
than 64 KiB and without NUL bytes. Symlinks, FIFOs, missing files, and directories
are rejected. YAML semantics and hook selection remain the framework's job.
At the tested versions, `repos: []` returns 0 in pre-commit 4.2.0 and 1 with
"No hooks found after filtering" in prek 0.4.0. Neither executes a hook; the
adapter preserves these different framework statuses rather than normalizing them.

## Runner selection and version policy

**prek is the intended default.** pre-commit remains a compatibility path for
existing installations during migration, not a second required user dependency.
Users need only one supported runner. Both are pinned in the test requirements
solely to qualify both execution paths; that file is not a user installation
requirement.

1. An explicit `--runner` must be an absolute existing executable file. Its
   `--version` output, not its filename, establishes its framework identity.
2. Otherwise select executable `prek` on `PATH`; only if absent, select
   executable `pre-commit`. Git is also selected from the operator's trusted PATH.
3. Capture executable paths as absolute paths before changing to the repository
   cwd. Preserve symlink locations (important for virtual environments).
4. Probe the selected runner exactly once. Accept stable numeric versions
   `prek >= 0.4.0, < 1.0.0` or `pre-commit >= 4.2.0, < 5.0.0`.
   A PATH-selected name must report that same identity. Unknown identities,
   prereleases, unsupported versions, probe failure, execution failure, and
   hook failure never trigger a retry or fallback to a different framework.

Version banners must contain the identity and stable numeric version, optionally
followed by one LF or CRLF. For prek only, an optional build suffix is accepted:
` (LOWERCASE_HEX_COMMIT YYYY-MM-DD)`, with a 7–40 character commit and fixed-width
numeric date. This covers the observed macOS banner
`prek 0.4.0 (b570c73d2 2026-05-14)` as well as Linux's bare `prek 0.4.0`.
The suffix is metadata, not a version override or provenance attestation; the
same version bounds apply. pre-commit build suffixes, prereleases, arbitrary
trailing text, and additional lines are rejected.

The real-framework fixture pins **prek 0.4.0** and **pre-commit 4.2.0**. These
are qualification baselines, not evidence that every admitted version has been
tested. Qualification on both CI platforms is required before release; changing
the baseline requires re-running the fixtures. There is no Homebrew/formula map
or automatic package installation.

Execution is a fixed argument list with no shell interpolation:

```text
prek run --config ABSOLUTE_CONFIG --stage pre-commit --show-diff-on-failure
pre-commit run --config ABSOLUTE_CONFIG --hook-stage pre-commit --show-diff-on-failure
```

`--all-files` adds that single argument. A diagnostic on stderr records the
selected absolute executable and reported identity/version. A wrapper executable
is permitted, but its version report is not cryptographic attestation.

## Authority, environment, and limits

**Invoking this command authorizes execution of repository-owned hooks. It is not
a sandbox.** Hooks/frameworks can modify files, execute commands, fetch their
configured dependencies, access network and credentials, and use configured
global tool settings. Review the repository configuration and use an independently
approved isolated workspace for untrusted code. Do not invoke this automatically
from global hooks or against an arbitrary checkout. `python -I` protects this
adapter's Python import bootstrap, not child interpreters or hooks.

The operator's environment is deliberately retained, including `PATH` byte for
byte, custom BOSH/jq/Ruby tool locations, proxies, framework cache variables,
`SKIP`, `PYTHONPATH`, `PYTHONHOME`, `BASH_ENV`, and `ENV`. These are operator
execution authority, not sanitized untrusted inputs; review them too. Explicit
framework opt-outs can skip hooks, so exit zero does not guarantee all configured
hooks ran. When `SKIP` excludes the fixture's only hook, the tested pre-commit
4.2.0 returns 0 and prek 0.4.0 returns 1 ("No hooks found after filtering"); both
execute no hooks. Missing configuration is always an adapter error, even when
`PRE_COMMIT_ALLOW_NO_CONFIG` or a corresponding prek opt-out is set.

All inherited `GIT_*` environment variables are removed for Git, probes, and hook
execution to prevent repository/index/config routing overrides. This also removes
environment-based author, tracing, and Git config overrides; it does **not** disable
normal system/global/repository Git configuration or edit any of those files.
Use isolated HOME/system configuration in a sandbox when those settings are not
trusted. Git itself, the selected runner, and their execution environment must be
trusted by the operator.

PATH must be set and contain only absolute, nonempty entries. Unset PATH, relative
entries, and empty entries are refused before any subprocess executes, with an
actionable diagnostic; PATH is never silently rewritten. This prevents cwd changes
from changing the meaning of Git, runner, or hook-tool lookup. Supported PATH values
are retained byte for byte, including duplicates and nonexistent absolute entries.
Configuration/executable concurrent replacement is not defended against; do not
allow concurrent untrusted writers.

One shared wall-clock budget covers Git validation, the version probe, and the
hook run: default 120 seconds, `--timeout` integer range 1–300. All subprocess
stdout/stderr shares a 1 MiB cap. Hook output is captured in bounded memory and
replayed as raw bytes to the corresponding stdout/stderr stream **only after
subprocess cleanup**, not streamed live. Relative inter-stream timing is not
preserved. Treat logs and terminal escape sequences as untrusted. Probe output is
captured within the same bound. Timeout/output-limit failures report diagnostics
without replaying partial captured hook output.
On timeout, output overflow, interruption, or completion the subprocess group is
killed and the direct child is waited for. This is POSIX cleanup, not containment:
a deliberately detached descendant can escape a process group. Linux and macOS
are supported; Windows is not. Output delivery after child cleanup is outside the
execution deadline: a blocked downstream consumer can delay adapter exit, but
cannot keep the managed subprocess group alive through output backpressure.

SIGTERM, SIGHUP, and SIGINT request controlled termination with exit 2. Handlers
record the first signal without raising asynchronously, including while spawning
a child. The execution loop observes the request at bounded polling intervals
(up to 0.1 seconds between checks, excluding OS scheduling/spawn delays), then
kills the group and waits for the direct child before reporting interruption.
Repeated termination signals cannot interrupt that cleanup. Child signal masks
are not changed. SIGKILL, interpreter/OS crashes, and detached descendants are
outside this guarantee; use sandbox-level containment for those cases.

Runner statuses 0–125 are returned unchanged. Adapter validation, I/O, timeout,
output limit, interruption, signal termination, and statuses above 125 return 2
with an adapter diagnostic. Framework exit 2 is intentionally ambiguous by status
alone; inspect diagnostics. No failure is converted to success or retried.

## Offline hook fixtures

In an approved disposable sandbox, provision dependencies first:

```sh
python3 -m venv .hook-runner-venv
.hook-runner-venv/bin/python -m pip install -r tools/hook-runner-test-requirements.txt
PATH="$PWD/.hook-runner-venv/bin:$PATH" \
  .hook-runner-venv/bin/python -I -m unittest discover -s tests -p test_repo_hook_runner.py -v
```

Ensure `.hook-runner-venv/bin` is on PATH for test discovery of the installed
executables. The dedicated workflow does this explicitly. Dependency provisioning
requires package access; fixture execution uses only local `language: system`
hooks and does not download external hooks. The suite requires both real runners
(missing dependencies fail rather than skip), wraps them only to log selection,
and isolates PATH from ambient frameworks while preserving a custom tool command.
Fault-injection wrappers separately exercise errors, output bounds, status
propagation, and process-group cleanup. This does not replace the existing suite.
