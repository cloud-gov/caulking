# Installed package-manager resolution

This opt-in POSIX CLI resolves a consumer's explicit `packageManager` pin to an
**already-installed, operator-trusted direct npm package**. It reports a checked
version; it does not install dependencies, run project commands, modify hooks,
infer a manager from lockfiles, or participate in normal caulking installation.
Reference: issue #135 and [ADR-0005](adr/ADR-0005-installed-package-manager-resolution.md).

## Invocation

Use a trusted Python 3.13.17 interpreter in isolated mode, from outside the consumer
repository, inside an independently justified execution sandbox:

```sh
/absolute/path/to/python3 -I /absolute/path/to/caulking/scripts/resolve-package-manager.py \
  --repo '/absolute/path/to/consumer with spaces' \
  --node /absolute/path/to/node
```

The resolver reads only the consumer's `package.json`; `--repo` is required.
`--node` and `--manager-executable` are optional **absolute** overrides. Otherwise
Node and the selected manager are located on the caller's PATH. All PATH entries
must be nonempty and absolute; relative entries, empty entries, and an unset PATH
fail closed. The child receives that validated PATH byte-for-byte: entries are
not inserted, reordered, deduplicated or normalized. Node is invoked directly,
so a manager's `#!/usr/bin/env node` does not require altering PATH.

An explicit manager override may point at an entrypoint outside PATH, including
a non-executable JavaScript entrypoint. A PATH candidate must be discoverable as
an executable, and may be an npm-created symlink. Examples of resolved layouts:

```text
PREFIX/node_modules/yarn/package.json
PREFIX/node_modules/yarn/bin/yarn.js
PREFIX/node_modules/pnpm/package.json
PREFIX/node_modules/pnpm/bin/pnpm.cjs
```

Symlinks on the selected executable are resolved. The package root is exactly
the entrypoint's grandparent; its bounded, non-symlink `package.json` must name the
selected manager and exact requested version. Its `bin` object must map that
manager to the expected relative entrypoint (with an optional `./` prefix).
Other layouts, shell wrappers, version-manager shims and Corepack are rejected,
not executed speculatively. Corepack is rejected by resolved path or package
name before any version probe. Install direct packages separately or provide a
direct entrypoint; this resolver never invokes Corepack, npm, npx or a downloader.

## Supported contract versus tested fixtures

| Tool | Accepted stable versions | Real fixture |
| --- | --- | --- |
| Node | `>=22.0.0 <23.0.0` | `22.23.2` |
| Yarn Classic | `>=1.22.22 <2.0.0` | `1.22.22` |
| pnpm | `>=9.15.9 <10.0.0` | `9.15.9` |

The consumer must use an exact stable pin, for example `yarn@1.22.22` or
`pnpm@9.15.9`. Ranges, prereleases, build/integrity suffixes, missing pins,
other managers, and unsupported majors are errors. Yarn Berry (2+) gets an
explicit unsupported diagnostic and is never interpreted as Classic. Both
installed metadata and observed output must equal the consumer's exact pin.

These are conservative supported floors and major ceilings, **not** a claim that
every compatible Node/package-manager combination was tested. Node 18 or 20 may
meet an upstream manager's engines but are not supported by this adapter.
Likewise, acceptance of a later release within these majors is not fixture
coverage. Pins for the actual fixture tools live in
`tools/package-manager-test-versions.json` and the provisioning workflow.

## Probe and trust boundaries

Node is really probed with `[node, '--version']`; the selected package is then
probed with `[node, entrypoint, '--version']`. There is no shell interpolation.
Both execute in a newly created private temporary directory, never the consumer
cwd, with a clean HOME/config/cache directory. Only PATH, HOME, TMPDIR,
XDG_CONFIG_HOME, XDG_CACHE_HOME, LC_ALL and these prevention guards are supplied:

```text
COREPACK_ENABLE_NETWORK=0
YARN_IGNORE_PATH=1
```

The allowlist drops caller credentials and injection/configuration variables,
including NODE_OPTIONS, NODE_PATH, npm_config*, NPM_CONFIG*, YARN*, PNPM*, and
COREPACK* (apart from the two fixed guards). Consumer lifecycle scripts,
`.npmrc`, `.yarnrc`, and `.yarnrc.yml` are not run or used as the probe cwd.
No repository scripts or configuration are copied to the private directory.
The resolver never invokes lifecycle handlers or mutates the consumer checkout
or selected installation; private temporary probe state is cleaned afterward.

Before creating any temporary file or executing any probe, the resolver selects
the first set variable in `TMPDIR`, `TEMP`, `TMP` order, or `/tmp` if none is set.
An explicitly empty, relative, missing or non-directory base is rejected rather
than silently falling back. The base is resolved physically, including symlinks,
and must be outside the consumer root, selected manager package root and selected
Node executable's parent directory. A shared ancestor such as `/tmp` is allowed:
the fresh directory is a sibling, not a descendant of the protected trees. The
new directory's physical location is checked again before execution. This path
does not call `tempfile.gettempdir()`, whose discovery probe can itself write into
an unsafe inherited base. Concurrent hostile filesystem mutation remains outside
the guarantee; external isolation must prevent it.

Consumer and installed JSON files are limited to 256 KiB and 32 nesting levels,
must be regular non-symlink files, and must be strict UTF-8 JSON objects with no
duplicate keys or nonstandard NaN/Infinity constants. Nonblocking no-follow file
opens reject special files without waiting on a FIFO. Ordinary symlinked parent
directories are allowed; this is not a directory-race containment mechanism.

The two subprocesses share a ten-second deadline and a 64 KiB combined
stdout/stderr allowance. Unexpected version output or nonzero exits fail closed;
raw subprocess output is not printed. Child process groups are killed and reaped
on completion, failure, timeout, INT, TERM and HUP. Signal handling records pending
termination rather than raising during process creation/cleanup. A process that
escapes its group, SIGKILL of the resolver, or hostile filesystem mutation is
outside this cleanup guarantee.

**Installed programs and their full installation trees remain operator-trusted.**
Matching a manifest is not signature verification, and an attacker can forge it.
The Node override is also trusted executable code. This resolver is not a sandbox
and cannot stop hostile installed code from reading files, writing files or using
the network. Use an external sandbox, read-only mounts and network denial as
appropriate; a Git worktree alone is not sufficient. For the supported legitimate
direct packages, version probing does not implicitly download or install anything.
Online fixture provisioning is a separate explicit step, never a resolver action.

## Result and failures

Success exits zero and emits one JSON object containing `root`, `manager`,
`requested`, `observed`, `entry`, installed `package_json`, `node` (absolute path
and observed version), `path_preserved: true`, and
`mode: "installed-direct-package-version-only"`. PATH and the rest of the caller
environment are not echoed. Absolute paths are operational output; do not publish
them if they contain private information. Expected resolution errors exit 1,
with a bounded JSON `error` on stderr and no stdout. Invalid CLI arguments use
argparse's conventional exit 2 and usage message.

## Validation

Provision only in an approved disposable sandbox/CI worker. The online step is
explicit and disables lifecycle scripts; do not run this as a global install or
inside a consumer checkout:

```sh
cd /sandbox/provisioning
npm install --ignore-scripts --no-audit --no-fund \
  --prefix /sandbox/managers yarn@1.22.22 pnpm@9.15.9
```

Then in the approved sandbox (preferably network-disabled), with caulking mounted
read-only and a private writable temporary directory:

```sh
PACKAGE_MANAGER_TEST_BIN_DIR=/sandbox/managers/node_modules/.bin \
PACKAGE_MANAGER_TEST_NODE=/absolute/path/to/node \
  /absolute/path/to/python3 -I /caulking/tests/test_package_manager_resolution.py -v
```

Without overrides the suite locates Node/yarn/pnpm on PATH. Missing real fixtures
fail setup rather than silently skipping integration coverage. Tests execute
both real packages and synthetic adversarial fixtures; they check direct layouts,
selection errors, metadata and JSON bounds, wrapper/Corepack rejection, PATH with
spaces, competing tools, and same-name candidates in different PATH directories
(reject an earlier invalid candidate without falling back; reversing the order
or explicitly overriding with the real package succeeds). They also check
environment/config/script sentinels,
output/timeout bounds and signal cleanup. The workflow provisions tools separately
and runs on both Ubuntu and macOS disposable hosted CI workers with pinned Python
3.13.17 and Node 22.23.2; its test step is not a network firewall.

No command here authorizes host execution of unreviewed checkout code. The primary
orchestrator must review the exact diff and use the approved workspace sandbox.
