#!/usr/bin/env bash
# check-large-files.sh - Check for files larger than specified size
# Adapted from cloud-gov/pre-commit-templates; see docs/provenance/hook-foundation.md.
# Usage: check-large-files.sh [--maxkb=SIZE] -- FILE [FILE...]
# Default: 500 KiB. No files means nothing to check.

set -euo pipefail

MAX_KB=500
while [[ $# -gt 0 ]]; do
  case "$1" in
    --maxkb=*)
      MAX_KB="${1#*=}"
      # Bound arithmetic and use decimal even for leading-zero input.
      if [[ ! "$MAX_KB" =~ ^[0-9]{1,9}$ ]]; then
        printf 'ERROR: --maxkb must be an integer from 0 to 999999999, got: %s\n' "$MAX_KB" >&2
        exit 1
      fi
      shift
      ;;
    --)
      shift
      break
      ;;
    *) break ;;
  esac
done
MAX_BYTES=$((10#$MAX_KB * 1024))
EXIT_CODE=0

for file in "$@"; do
  # Match the original symlink exclusion, but fail closed on read errors.
  [[ -L "$file" ]] && continue
  if [[ ! -f "$file" ]] || ! size=$(LC_ALL=C wc -c < "$file"); then
    printf 'ERROR: Cannot read %s\n' "$file" >&2
    EXIT_CODE=1
  elif ((size > MAX_BYTES)); then
    printf 'ERROR: %s is %sKB (max: %sKB)\n' "$file" "$((size / 1024))" "$MAX_KB" >&2
    EXIT_CODE=1
  fi
done
exit "$EXIT_CODE"
