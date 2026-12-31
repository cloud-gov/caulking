# ADR-0004: Explicit opt-in repository hook runner

Status: Proposed implementation; qualification and maintainer review required.
Date: 2026-12-31.
Deciders: Pending maintainer review.
References: Issue #133.
Scope: Independent opt-in CLI, its fixtures, documentation, and dedicated CI;
no changes to existing global hooks, installation, or package pinning.

## Context

Caulking's global hooks provide a staged-file audit and already invoke the
repository-owned hook suite through `run_repo_precommit_suite` when a runner is
discoverable. Repository hook execution is therefore existing behavior, not a
new authority introduced by this CLI. Maintainers also need an explicit way to
run project hooks with either prek or pre-commit, with a bounded and documented
command contract. This change adds that independent opt-in path without modifying
the existing global-hook behavior. Any future global-hook integration or installed
package-pinning changes require a separate decision and implementation.

## Decision

Add an independent Python CLI invoked with `python -I`, an explicit repository
root, and an explicit staged/all-files mode. Do not modify global hooks, installed
hook chaining, existing manifests, Git configuration, or installation scripts.
Require a bounded direct configuration file at the physical Git root. Let the
chosen framework parse YAML and implement its own file-selection semantics.

Prefer an installed prek; use pre-commit only if prek is absent. An absolute
operator override is supported. Resolve paths before changing cwd and identify
the executable through a bounded version probe. Never switch implementations
after a selected runner fails. Use each framework's canonical stage flag.

Admit prek versions from 0.4.0 to below 1.0.0 and pre-commit from 4.2.0 to below
5.0.0. Pin real integration fixtures at the lower bounds, without claiming that
the entire interval is qualified. Test local-only hooks on Linux and macOS in a
dedicated pinned-action workflow; no automatic package/formula substitution.

Require absolute, nonempty PATH entries, refusing ambiguous cwd-dependent lookup
rather than rewriting PATH. Preserve supported PATH and intentional operator hook
environment; strip inherited GIT_* routing/config overrides. This is execution
authority, not sandboxing. Apply a shared deadline, bounded combined output, and
process-group cleanup. Preserve
ordinary runner exit statuses. See [the command contract](../repo-hook-runner.md)
for exact flags, bounds, opt-outs, trust assumptions, and qualification commands.

## Alternatives rejected

- Replacing the existing global-hook suite invocation with this CLI: changes
  established behavior and is outside this independent opt-in command's scope.
- Falling back after failure: can conceal broken hooks or incompatible semantics.
- A replacement minimal PATH or tool-name/formula mapping: breaks custom operator
  tools and adds installation policy unrelated to hook execution.
- Stub-only compatibility tests: cannot demonstrate actual framework arguments,
  index/stash behavior, local hook execution, or PATH inheritance.
- Parsing YAML ourselves: duplicates framework policy without adding containment.

## Consequences and rollback

Operators must install a compatible framework, review repository hooks and their
environment, and choose isolation appropriate to those hooks. Framework opt-outs
and empty configurations remain valid framework policy. This command cannot
certify that every hook ran, prevent concurrent replacement, or confine detached
processes. A passing fixture is compatibility evidence, not a security boundary.

Existing caulking behavior is unchanged. Rollback is to stop invoking the command
and remove its six independent implementation/documentation/fixture/workflow
assets; no global Git configuration migration or hook reinstall is necessary.
