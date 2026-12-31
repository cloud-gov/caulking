# ADR-0002: Explicit consumer Python audit targets

- Status: Proposed
- Date: 2026-12-31
- Deciders: Pending maintainer decision
- Tracking: Issue #127 (neutral reference; no closure authority)

## Context

Auditing whichever packages happen to be installed alongside a hook runner can
produce convincing results about the wrong environment. Inferring a target from
the current directory also hides which consumer dependencies were checked.
Installing or resolving arbitrary consumer projects introduces build execution,
index configuration and dependency-resolution behavior outside this initial
audit's trust boundary.

## Proposed decision

Provide a separate opt-in CLI requiring both an explicit consumer repository
root and one or more explicit relative requirements paths. Accept only bounded,
fully enumerated, exactly pinned names/versions. Validate with pinned `packaging`,
reject unsupported pip syntax and unsafe paths, and construct a private normalized
snapshot from descriptor-captured bytes. Run the explicitly installed pinned
`pip-audit` under the same isolated interpreter with pip/dependency resolution
disabled, using fixed arguments and OSV. Require complete, matching results;
failure or incomplete evidence cannot be treated as clean.

Use real-scanner loopback OSV fixtures for reproducible clean/vulnerable and
service-error tests without installing vulnerable consumer packages or relying
on a live advisory database. Test both query identity and output identity so the
tool environment cannot masquerade as the consumer. Keep integration separate
from existing hook manifests and `make audit` pending a future scoped decision.

## Alternatives

- **Audit the runner environment:** rejected; answers a different question.
- **Discover dependency files automatically:** deferred; ambiguous target and
  format semantics undermine explicit coverage claims.
- **Resolve/install consumer projects:** deferred; substantially larger execution
  and network trust surface, with different reproducibility requirements.
- **Accept arbitrary pip requirements syntax or scanner flags:** rejected for
  this initial subset; includes, options, markers and paths can alter what is
  scanned or cause execution/network side effects.
- **Mock scanner success as the primary proof:** rejected; does not establish
  that the real scanner queries the explicit consumer list.

## Consequences and limits

Operators must export complete deployment-specific transitive pins and provision
the trusted scanner environment themselves. This costs setup and excludes common
requirements syntax intentionally. Limits, normalization and duplicate handling
are documented in the [operator guide](../python-consumer-audit.md).

This does not prove dependency completeness, artifact integrity, hash locking,
absence of undisclosed vulnerabilities, or live database correctness. Direct tool
version pins do not lock all transitive tools. Proxy/CA configuration and explicit
HTTPS endpoint overrides remain operator trust inputs. Concurrent writes across
multiple selected files do not yield an atomic repository snapshot. Supported
execution platforms are Linux and macOS, with resource/process isolation supplied
by the operator's sandbox rather than this CLI.

This ADR records a proposal, not approval, activation of global hooks, or authority
to merge. Rollback is removal/non-use of this standalone opt-in command; existing
hook and audit behavior is unchanged.
