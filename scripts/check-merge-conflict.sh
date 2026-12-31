#!/usr/bin/env bash
# check-merge-conflict.sh - Prevents committing unresolved merge conflicts
# Adapted from cloud-gov/pre-commit-templates; see docs/provenance/hook-foundation.md.

set -euo pipefail

EXIT_CODE=0
for file in "$@"; do
  # Prefix option-like paths, including the special stdin name "-".
  case "$file" in
    -*) path="./$file" ;;
    *) path="$file" ;;
  esac
  rc=0
  LC_ALL=C grep -nE '^(<{7}|={7}|>{7})' -- "$path" || rc=$?
  case "$rc" in
    0)
      printf 'ERROR: Found merge conflict markers in %s\n' "$file" >&2
      EXIT_CODE=1
      ;;
    1) ;; # No markers, not a read failure.
    *)
      printf 'ERROR: Cannot check merge conflict markers in %s (grep exit %s)\n' "$file" "$rc" >&2
      EXIT_CODE=1
      ;;
  esac
done
exit "$EXIT_CODE"
