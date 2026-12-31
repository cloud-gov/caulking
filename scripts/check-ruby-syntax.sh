#!/usr/bin/env bash
# Check every pre-commit filename, rather than treating later files as ARGV.
set -euo pipefail

status=0
for file in "$@"; do
  case "$file" in
    -*) path="./$file" ;;
    *) path="$file" ;;
  esac
  if ! ruby -c -- "$path"; then
    printf 'ERROR: Ruby syntax check failed: %s\n' "$file" >&2
    status=1
  fi
done
exit "$status"
