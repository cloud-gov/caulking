# ADR-0005: Resolve installed direct package managers without Corepack

- Status: Proposed
- Date: 2026-12-31
- Deciders: Pending
- Reference: #135

## Context

An explicit consumer `packageManager` pin should identify an already-installed
tool without downloading a replacement, changing PATH or running consumer code.
Corepack and version-manager wrappers can select or provision another executable;
Yarn Classic can redirect through consumer configuration. A bare `yarn --version`
inside the consumer repository therefore does not provide the required boundary.

## Decision

Provide a standalone, opt-in, read-only resolution CLI invoked with isolated
Python. Require an exact stable Yarn Classic 1 or pnpm 9 pin from bounded strict
`package.json` input; never infer selection from lockfiles. Support Node 22 only
with conservative floors of Yarn 1.22.22 and pnpm 9.15.9. Reject Berry explicitly.

Resolve executable symlinks to the known direct npm package layout, verify the
installed name/version/bin metadata, reject Corepack and unknown wrappers before
execution, then compare actual bounded `--version` output with the exact pin.
Use a trusted absolute Node executable, a private non-consumer cwd and clean
environment. Preserve a validated absolute/nonempty PATH exactly. Bound the whole
probe pair by time/output, clean process groups, and emit a small JSON result.

Document the trust boundary: installed Node and manager trees are trusted input
code, and external isolation remains mandatory. There is no fetch, install,
Corepack enablement, global hook modification, consumer lifecycle invocation or
automatic dispatch from existing caulking entrypoints.

## Alternatives

- **Corepack selection:** rejected because implicit provisioning is outside this
  installed-only contract.
- **Arbitrary shell/version-manager wrappers:** rejected because package identity
  and offline behavior cannot be inferred from a wrapper name.
- **Lockfile inference or silently using Classic for Berry:** rejected because
  ambiguity must be visible rather than selecting a different tool.
- **All upstream-compatible Node releases:** deferred; tested Node 22 is a narrow
  support promise, not a general compatibility certification.

## Consequences

Operators provision packages separately. Unsupported layouts need a direct
entrypoint override, not a permissive fallback. Tests include genuine pinned npm
packages as well as adversarial fixtures, with online provisioning explicitly
separated from installed-only resolution. Manifest validation is not provenance
verification and cannot make a hostile installation safe; the sandbox owns that
boundary. Later majors/layouts require a deliberate contract and fixture update.

The feature is additive and standalone. Rollback removes this CLI and its six-file
delivery; existing install/hook behavior is unchanged. Acceptance of this proposed
ADR requires a maintainer decision; the document does not grant merge authority.
