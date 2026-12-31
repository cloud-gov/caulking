#!/usr/bin/env bash
# Exercise the installer without real package managers or ambient runners.
set -euo pipefail

# shellcheck source=lib/test-helpers.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/test-helpers.sh"
test_init "runner-preservation"

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

# Copy the entrypoint and its inputs: install.sh chmods its wrapper source.
# Even that write must stay inside the temporary fixture, not the checkout.
fixture="$TEST_TMP/source"
mkdir -p "$fixture/scripts" "$fixture/hooks"
cp "$TEST_ROOT/install.sh" "$fixture/install.sh"
cp "$TEST_ROOT/scripts/lib.sh" "$fixture/scripts/lib.sh"
cp "$WRAPPER_SRC" "$fixture/hooks/hook-wrapper.sh"

run_case() (
  local name="$1" existing="$2" brew_result="$3" expected_calls="$4" expected_runners="$5"
  local dir="$TEST_TMP/$name" cmd runner output actual_calls hookspath
  echo "=== Test: $name ==="
  mkdir -p "$dir/bin" "$dir/home" "$dir/xdg"
  : > "$dir/packages.log"

  # A closed PATH exposes only installer prerequisites and our stubs. Never
  # append the caller's PATH: it may contain either runner or a real manager.
  for cmd in bash git dirname date cat mkdir chmod install rm cp grep; do
    ln -s "$(type -P "$cmd")" "$dir/bin/$cmd"
  done

  cat > "$dir/runner" << 'EOF'
#!/usr/bin/env bash
# User-managed runner sentinel; the installer should not execute or alter it.
exit 97
EOF
  chmod +x "$dir/runner"
  for runner in $existing; do
    cp "$dir/runner" "$dir/bin/$runner"
  done

  cat > "$dir/bin/gitleaks" << 'EOF'
#!/usr/bin/env bash
exit 0
EOF
  chmod +x "$dir/bin/gitleaks"

  for cmd in brew pip pipx; do
    cat > "$dir/bin/$cmd" << 'EOF'
#!/usr/bin/env bash
set -euo pipefail
manager="${0##*/}"
printf '%s %s\n' "$manager" "$*" >> "$CASE_DIR/packages.log"
if [[ "$manager" != "brew" || "$#" -ne 2 || "$1" != "install" ]]; then
  exit 1
fi
case "$BREW_RESULT:$2" in
  prek:prek | fallback:pre-commit)
    cp "$CASE_DIR/runner" "$CASE_DIR/bin/$2"
    ;;
  *) exit 1 ;;
esac
EOF
    chmod +x "$dir/bin/$cmd"
  done
  if [[ "$brew_result" == "no-brew" ]]; then
    rm "$dir/bin/brew"
  fi

  # env -i also removes BASH_ENV, exported functions, and inherited Git
  # overrides. Both global and system config are isolated, not just HOME.
  cd "$dir"
  if ! output="$(env -i HOME="$dir/home" XDG_CONFIG_HOME="$dir/xdg" \
    GIT_CONFIG_GLOBAL="$dir/home/.gitconfig" GIT_CONFIG_NOSYSTEM=1 \
    PATH="$dir/bin" CASE_DIR="$dir" BREW_RESULT="$brew_result" \
    bash "$fixture/install.sh" 2>&1)"; then
    printf '%s\n' "$output" >&2
    fail "$name: installer must succeed (runners are optional)"
  fi

  actual_calls="$(cat "$dir/packages.log")"
  if [[ "$actual_calls" != "$expected_calls" ]]; then
    printf 'Expected package calls:\n%s\nActual package calls:\n%s\n' \
      "$expected_calls" "$actual_calls" >&2
    fail "$name: unexpected package mutation or fallback order"
  fi

  for runner in prek pre-commit; do
    if [[ " $expected_runners " == *" $runner "* ]]; then
      [[ -x "$dir/bin/$runner" ]] || fail "$name: missing $runner"
      cmp "$dir/runner" "$dir/bin/$runner" || fail "$name: changed $runner"
    else
      [[ ! -e "$dir/bin/$runner" ]] || fail "$name: unexpected $runner"
    fi
  done

  hookspath="$(env -i HOME="$dir/home" XDG_CONFIG_HOME="$dir/xdg" \
    GIT_CONFIG_GLOBAL="$dir/home/.gitconfig" GIT_CONFIG_NOSYSTEM=1 \
    PATH="$dir/bin" git config --global --get core.hooksPath)"
  [[ "$hookspath" == "$dir/xdg/git/hooks" ]] || fail "$name: wrong hooks path"
  [[ -x "$hookspath/pre-commit" && -x "$hookspath/pre-push" ]] || fail "$name: hooks not installed"
  [[ -f "$dir/xdg/gitleaks/config.toml" ]] || fail "$name: missing gitleaks config"
  [[ "$output" == *"INFO: Done."* ]] || fail "$name: installer did not finish"
  if [[ -z "$expected_runners" ]]; then
    [[ "$output" == *"prek not found."* ]] || fail "$name: missing prek warning"
    [[ "$output" == *"pre-commit not found."* ]] || fail "$name: missing pre-commit warning"
  fi
  echo "PASS: $name"
)

run_case "existing-prek" "prek" "fail" "" "prek"
run_case "existing-non-homebrew-precommit" "pre-commit" "fail" "" "pre-commit"
run_case "both-installed" "prek pre-commit" "fail" "" "prek pre-commit"
run_case "install-prek" "" "prek" "brew install prek" "prek"
run_case "fallback-precommit" "" "fallback" $'brew install prek\nbrew install pre-commit' "pre-commit"
run_case "both-unavailable" "" "fail" $'brew install prek\nbrew install pre-commit' ""
run_case "no-homebrew" "" "no-brew" "" ""

echo "All runner preservation tests passed!"
