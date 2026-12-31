# ADR-0001: Provider-aware, read-only toolchain planning

- Status: **Proposed**
- Deciders: Maintainer/colleague decision pending; this proposal records no acceptance.
- Date: 2026-12-31
- Tracking: [cloud-gov/caulking#125](https://github.com/cloud-gov/caulking/issues/125)

## Context

The user-reviewed goal is a bounded dependency plan from a consumer's
`.pre-commit-config.yaml`, independent of global hook installation and the
larger consolidation in PR #118. A hook ID alone is not a dependency contract:
providers can reuse IDs, language overrides change provisioning, and local
entries can run arbitrary code. Configuration is untrusted data. A plan must not
execute it or claim that a tool is ready merely because it has a recognizable
name.

This record proposes an implementation choice. It does not assert colleague
acceptance, permission to merge, release approval, or acceptance of the larger
PR #118 design.

## Proposed decision

Use a standalone Python CLI and explicitly provisioned `PyYAML==6.0.3` to parse
one bounded, strict subset of real YAML. Reject duplicates, aliases, anchors,
merges, explicit tags, unsupported shapes and unknown keys. Accept normal
comments/quotes/flow forms without shell parsing or line-oriented guesses.
Bound aggregate repository/hook counts and echoed string lengths before plan
construction, not only input bytes. Incrementally encode into a capped 1 MiB
buffer before emitting any plan bytes; reject output expansion with a compact
error. This prevents repeated shared fields from amplifying a small input into
an unbounded serialized plan.

Recognize only exact Caulking and legacy template HTTPS provider URLs. Treat a
small catalog as historical, advisory contract hints rather than a fetched
manifest. Require a revision string for remote repositories, without claiming
that arbitrary tags, branches, or SHAs prove the contract. Expose that limitation
in every plan. Respect language overrides and distinguish framework environment
management from runtime provision and external/project-local requirements.

Emit JSON and exits 0 (mapping complete), 1 (valid but unresolved), or 2
(invalid input/prerequisite). Keep unresolved hooks visible. Produce formula
names only; do not install, fetch, resolve executables, spawn processes, run
hooks, mutate repositories, or inspect global hook state.

## Alternatives considered

- **Parse YAML with shell/regular expressions:** fewer dependencies, but cannot
  reliably distinguish quoted strings, comments, nested keys, or flow syntax.
- **Infer tools from hook IDs alone:** simple but incorrectly conflates local,
  managed remote, and external-command implementations.
- **Fetch provider manifests or execute framework discovery:** could resolve
  more contracts, but adds network/trust/cache/execution behavior outside this
  read-only slice. A separate design would need explicit authorization and
  isolation boundaries.
- **Automatically provision tools:** outside this issue; mixes an advisory
  mapping with state-changing policy and platform-specific installation.

## Consequences

The CLI is useful offline and fails visibly on uncertainty. No pre-commit/prek
dependency or existing installer/Makefile integration is required. Exact-head
review and Ubuntu/macOS subprocess CLI tests can cover its small surface.

The parser must be manually installed in a venv. The catalog is reconciled to
the observed PR #118 manifest and tool-name mapping, not issue #121's separate
foundation changes. Legacy template hints remain shared-lineage advice, not
independently verified manifests. The catalog needs maintenance and renewed
source reconciliation when changed; new provider IDs and framework configuration keys
may initially be unresolved or unsupported. Managed runtime availability,
package versions, project-local JavaScript tools, and Python audit targets are
not verified. Exit 0 deliberately does not certify installation, compatibility,
readiness, security, or manifest validity. See the [usage contract](../toolchain-plan.md)
for supported keys and precise limitations.
