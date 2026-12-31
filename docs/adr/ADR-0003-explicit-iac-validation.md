# ADR-0003: Explicit directory-scoped IaC validation

Status: Proposed

## Context

A repository-root Terraform/OpenTofu validation does not automatically validate
independent nested directories. Recursive discovery would broaden command
execution without an operator's reviewed target list. Existing hook behavior
must remain unchanged, and validation must not implicitly initialize modules,
download providers or perform infrastructure operations.

## Decision

Provide a standalone Python isolated-mode CLI requiring an explicit repository,
tool and repeatable relative directory list. Validate every selection before any
tool command; reject symlink directory components, duplicate/empty targets and
unbounded scans. Resolve an already-installed operator-selected executable,
verify its product/version with the human version banner, and invoke only fixed
`-chdir=... validate -json -no-color` arguments. A clean result requires consistent
JSON plus a successful process exit. Continue independently selected directories
after failures within a shared output budget and deadline.

Use a clean child environment, empty CLI configuration, isolated temporary HOME,
and no inherited argument or credential variables, while preserving existing
directory-local initialization. This reduces ambient authority but is not a
sandbox. Execution requires reviewed tools and an independently isolated
workspace; plugins, file reads and concurrent mutations remain explicit risks.

Qualify Terraform 1.9.8 and OpenTofu 1.9.0 using genuine provider-free fixtures,
separately from synthetic boundary/protocol tests. An explicit HTTPS and
checksum-pinned test-tool installer supports disposable CI only; the validator
never calls it. Fixture minimums do not endorse old versions for production.

## Alternatives and consequences

- Reject recursive discovery: it silently expands scope and can miss the
  operator's intended module boundaries.
- Reject automatic `init`: downloads and initialization are separate reviewed
  actions, not a remedy hidden in validation.
- Reject inherited `TF_CLI_ARGS*`: ambient flags can change the intended command.
- Reject version JSON as product identity: OpenTofu also uses the
  `terraform_version` field. Human first-line parsing distinguishes the products.
- Reject tool substitution: a missing Terraform must not silently run OpenTofu.
- Defer hook-provider changes, production version policy, module preparation,
  Windows process handling, and a general-purpose sandbox.

Operators own target selection and dependency preparation. Stable newer 1.x
versions are admitted but not all qualified by the floor fixtures; unknown majors
and prereleases fail closed. See [the usage and safety contract](../iac-directory-validation.md)
for bounds, exits, tests and residual risks.
