#!/usr/bin/env bash
# Check every pre-commit filename, rather than treating later files as $@.
set -euo pipefail

status=0
for file in "$@"; do
  case "$file" in
    -*) path="./$file" ;;
    *) path="$file" ;;
  esac
  if ! bash -n -- "$path"; then
    printf 'ERROR: Bash syntax check failed: %s\n' "$file" >&2
    status=1
  fi
done
exit "$status"
