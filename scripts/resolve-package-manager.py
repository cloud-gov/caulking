"""Resolve an operator-trusted, already-installed Yarn Classic or pnpm package.

Invoke with isolated Python (-I). This is not a sandbox for installed programs.
"""

import argparse
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time


MAX_JSON_BYTES = 262144
MAX_JSON_DEPTH = 32
MAX_OUTPUT_BYTES = 65536
PROBE_SECONDS = 10
ENTRYPOINTS = {"yarn": "bin/yarn.js", "pnpm": "bin/pnpm.cjs"}


class ResolutionError(Exception):
    """A bounded, non-sensitive diagnostic for a failed resolution."""


def fail(message):
    raise ResolutionError(message)


def pairs_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            fail("JSON contains duplicate object keys")
        result[key] = value
    return result


def invalid_constant(_value):
    fail("JSON contains a non-standard numeric constant")


def read_json(path):
    """Bound reads, reject links/special files, and bound depth before decoding."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                fail("package.json must be a regular non-symlink file")
            if info.st_size > MAX_JSON_BYTES:
                fail("package.json exceeds the byte limit")
            raw = stream.read(MAX_JSON_BYTES + 1)
    except OSError:
        fail("cannot read a regular non-symlink package.json")
    if len(raw) > MAX_JSON_BYTES:
        fail("package.json exceeds the byte limit")
    depth = 0
    quoted = escaped = False
    for byte in raw:
        if quoted:
            if escaped:
                escaped = False
            elif byte == 92:
                escaped = True
            elif byte == 34:
                quoted = False
        elif byte == 34:
            quoted = True
        elif byte in (91, 123):
            depth += 1
            if depth > MAX_JSON_DEPTH:
                fail("package.json exceeds the nesting limit")
        elif byte in (93, 125):
            depth -= 1
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs_object,
                           parse_constant=invalid_constant)
    except (UnicodeError, ValueError, RecursionError):
        fail("package.json is not valid strict UTF-8 JSON")
    if not isinstance(value, dict):
        fail("package.json must contain an object")
    return value


def selected_manager(manifest):
    selection = manifest.get("packageManager")
    if not isinstance(selection, str):
        fail("packageManager must explicitly pin yarn or pnpm; no lockfile inference")
    match = re.fullmatch(r"(yarn|pnpm)@(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", selection)
    if match is None:
        fail("packageManager must be an exact stable yarn@X.Y.Z or pnpm@X.Y.Z pin")
    manager = match[1]
    try:
        version = tuple(int(part) for part in match.groups()[1:])
    except ValueError:
        fail("packageManager version is too large")
    if manager == "yarn" and version[0] >= 2:
        fail("Yarn Berry is unsupported; it is never treated as Yarn Classic")
    floor = (1, 22, 22) if manager == "yarn" else (9, 15, 9)
    ceiling = (2, 0, 0) if manager == "yarn" else (10, 0, 0)
    if not floor <= version < ceiling:
        fail("packageManager is outside the supported Yarn Classic 1 / pnpm 9 range")
    return manager, selection.split("@", 1)[1]


def validated_path():
    path = os.environ.get("PATH", "")
    if not path or any(not part or not os.path.isabs(part) for part in path.split(os.pathsep)):
        fail("PATH must contain only absolute, nonempty entries")
    return path


def executable_path(override, name, path):
    if override is not None:
        if not os.path.isabs(override):
            fail("executable overrides must be absolute paths")
        candidate = override
    else:
        candidate = shutil.which(name, path=path)
        if candidate is None:
            fail("required executable is missing from PATH; provision it separately")
    try:
        resolved = Path(candidate).resolve(strict=True)
        if not resolved.is_file():
            fail("selected executable must resolve to a regular file")
    except (OSError, RuntimeError):
        fail("selected executable cannot be resolved")
    return resolved


def installed_entry(candidate, manager, requested):
    # Corepack entrypoints are disallowed before either Node or the shim runs.
    if any("corepack" in part.lower() for part in candidate.parts):
        fail("Corepack shims are unsupported; select a direct installed package")
    package_root = candidate.parent.parent
    manifest_path = package_root / "package.json"
    if manifest_path.exists() or manifest_path.is_symlink():
        manifest = read_json(manifest_path)
        if manifest.get("name") == "corepack":
            fail("Corepack shims are unsupported; select a direct installed package")
    else:
        fail("unknown manager layout or wrapper; select a direct installed package entrypoint")
    relative = ENTRYPOINTS[manager]
    if candidate != package_root / relative:
        fail("unknown manager layout or wrapper; expected the direct package entrypoint")
    if manifest.get("name") != manager or manifest.get("version") != requested:
        fail("installed package name/version does not match packageManager")
    bins = manifest.get("bin")
    if not isinstance(bins, dict) or bins.get(manager) not in (relative, "./" + relative):
        fail("installed package bin manifest does not match the expected entrypoint")
    return manifest_path


def clean_environment(path, home):
    # Allowlist rather than attempting to enumerate every injection variable.
    return {
        "PATH": path,
        "HOME": home,
        "TMPDIR": home,
        "XDG_CONFIG_HOME": home,
        "XDG_CACHE_HOME": home,
        "LC_ALL": "C",
        "COREPACK_ENABLE_NETWORK": "0",
        "YARN_IGNORE_PATH": "1",
    }


def outside_protected_trees(candidate, protected):
    if any(candidate.is_relative_to(tree) for tree in protected):
        fail("temporary directory must be outside the consumer and selected installation directories")


def temporary_base(protected):
    # Do not call gettempdir(): its writability probe creates files before we
    # could check containment. An explicit dir also avoids its cached choice.
    selected = next((os.environ[key] for key in ("TMPDIR", "TEMP", "TMP")
                     if key in os.environ), "/tmp")
    if not selected or not os.path.isabs(selected):
        fail("temporary base must be an absolute existing directory")
    try:
        base = Path(selected).resolve(strict=True)
    except (OSError, RuntimeError):
        fail("temporary base must be an absolute existing directory")
    if not base.is_dir():
        fail("temporary base must be an absolute existing directory")
    outside_protected_trees(base, protected)
    return base


class Termination:
    """Record signals without interrupting Popen ownership or group cleanup."""

    def __init__(self):
        self.pending = False
        self.previous = {}

    def record(self, _signum, _frame):
        self.pending = True

    def install(self):
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            self.previous[sig] = signal.signal(sig, self.record)

    def restore(self):
        for sig, handler in self.previous.items():
            signal.signal(sig, handler)

    def check(self):
        if self.pending:
            fail("version probe interrupted")


def probe(argv, cwd, env, deadline, budget, termination):
    process = None
    chunks = []
    try:
        termination.check()
        if time.monotonic() >= deadline:
            fail("version probes exceeded the ten-second total timeout")
        process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   start_new_session=True)
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ, True)
            selector.register(process.stderr, selectors.EVENT_READ, False)
            while selector.get_map():
                termination.check()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    fail("version probes exceeded the ten-second total timeout")
                for key, _events in selector.select(min(remaining, 0.1)):
                    termination.check()
                    chunk = os.read(key.fileobj.fileno(), 8192)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    budget[0] -= len(chunk)
                    if budget[0] < 0:
                        fail("version probes exceeded the 64 KiB combined output limit")
                    if key.data:
                        chunks.append(chunk)
            while True:
                termination.check()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    fail("version probes exceeded the ten-second total timeout")
                try:
                    code = process.wait(timeout=min(remaining, 0.1))
                    break
                except subprocess.TimeoutExpired:
                    continue
            if code != 0:
                fail("version probe failed; installed executable is unexpected or unusable")
    except OSError:
        fail("version probe could not execute the selected program")
    finally:
        if process is not None:
            # Also terminate descendants that outlive their parent or close pipes.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            process.stdout.close()
            process.stderr.close()
    termination.check()
    try:
        return b"".join(chunks).decode("ascii").strip()
    except UnicodeError:
        fail("version probe returned unexpected non-ASCII output")


def resolve(args):
    if os.name != "posix":
        fail("this resolver requires POSIX process groups and no-follow file access")
    try:
        root = Path(args.repo).resolve(strict=True)
    except (OSError, RuntimeError):
        fail("consumer repository directory cannot be resolved")
    if not root.is_dir():
        fail("consumer repository must be a directory")
    manager, requested = selected_manager(read_json(root / "package.json"))
    path = validated_path()
    entry = executable_path(args.manager_executable, manager, path)
    metadata = installed_entry(entry, manager, requested)
    node = executable_path(args.node, "node", path)
    if not os.access(node, os.X_OK):
        fail("Node must be an executable regular file")
    protected = (root, metadata.parent, node.parent)
    base = temporary_base(protected)
    termination = Termination()
    termination.install()
    try:
        with tempfile.TemporaryDirectory(prefix="caulking-manager-", dir=base) as private:
            physical = Path(private).resolve(strict=True)
            outside_protected_trees(physical, protected)
            private = str(physical)
            env = clean_environment(path, private)
            deadline = time.monotonic() + PROBE_SECONDS
            budget = [MAX_OUTPUT_BYTES]
            node_version = probe([str(node), "--version"], private, env, deadline, budget, termination)
            if re.fullmatch(r"v22\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", node_version) is None:
                fail("unsupported Node version; provision stable Node 22.x (>=22.0.0)")
            observed = probe([str(node), str(entry), "--version"], private, env, deadline, budget, termination)
            if observed != requested:
                fail("observed manager version does not match packageManager and installed metadata")
        termination.check()
    finally:
        termination.restore()
    return {
        "root": str(root),
        "manager": manager,
        "requested": requested,
        "observed": observed,
        "node": {"path": str(node), "observed": node_version},
        "entry": str(entry),
        "package_json": str(metadata),
        "path_preserved": True,
        "mode": "installed-direct-package-version-only",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--manager-executable")
    parser.add_argument("--node")
    args = parser.parse_args()
    try:
        result = resolve(args)
    except ResolutionError as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError):
        print(json.dumps({"error": "resolution failed; check trusted installation and filesystem access"}), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
