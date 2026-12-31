"""Explicit, bounded validation of operator-selected IaC directories (POSIX)."""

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
import tempfile
import time

MAX_DIRECTORIES = 32
MAX_ENTRIES = 4096
MAX_OUTPUT = 1024 * 1024
TIMEOUT = 120
FLOORS = {"terraform": (1, 9, 8), "tofu": (1, 9, 0)}
PRODUCTS = {"terraform": "Terraform", "tofu": "OpenTofu"}


class Refusal(Exception):
    """An input, runtime, or protocol failure, never a clean validation."""


def targets(repo, directories, tool):
    if not 1 <= len(directories) <= MAX_DIRECTORIES:
        raise Refusal("select between 1 and 32 directories")
    root = Path(repo).resolve(strict=True)
    if not root.is_dir():
        raise Refusal("repository root is not a directory")
    selected = []
    seen = set()
    entries = 0
    suffixes = (".tf", ".tf.json")
    if tool == "tofu":
        suffixes += (".tofu", ".tofu.json")
    for name in directories:
        relative = Path(name)
        if not name or len(name) > 4096 or relative.is_absolute() or ".." in relative.parts:
            raise Refusal("directory must be a nonempty relative path without '..'")
        current = root
        for part in relative.parts:
            current = current / part
            if not stat.S_ISDIR(current.lstat().st_mode):
                raise Refusal("directory components must be real directories, not symlinks")
        if not current.is_relative_to(root):
            raise Refusal("directory escapes physical repository root")
        identity = (current.stat().st_dev, current.stat().st_ino)
        if identity in seen:
            raise Refusal("duplicate directory")
        seen.add(identity)
        found = False
        with os.scandir(current) as scan:
            for entry in scan:
                entries += 1
                if entries > MAX_ENTRIES:
                    raise Refusal("selected directories exceed 4096 total direct entries")
                if not entry.name.startswith(".") and entry.name.endswith(suffixes):
                    if not entry.is_file(follow_symlinks=False):
                        raise Refusal("configuration entry must be a direct regular file")
                    found = True
        if not found:
            raise Refusal("selected directory has no direct configuration files")
        selected.append((str(relative), current))
    return selected


def clean_environment(home):
    # Never copy inherited credentials, TF_*, proxy settings, loader settings,
    # XDG paths, or CLI overrides. PATH is operator authority (like --executable).
    config = home / "empty.tfrc"
    config.write_text("", encoding="utf-8")
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(home),
        "TMPDIR": str(home),
        "LANG": "C",
        "LC_ALL": "C",
        "TF_CLI_CONFIG_FILE": str(config),
        "TF_IN_AUTOMATION": "1",
        "TF_INPUT": "0",
        "CHECKPOINT_DISABLE": "1",
        "TOFU_TELEMETRY": "0",
    }


def capture(argv, cwd, env, deadline, budget):
    """Bound combined stdout/stderr across the invocation; kill the process group."""
    if time.monotonic() >= deadline:
        raise Refusal("invocation deadline exhausted")
    if budget[0] <= 0:
        raise Refusal("invocation output limit exhausted")
    chunks = {"stdout": bytearray(), "stderr": bytearray()}
    with subprocess.Popen(
        argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
    ) as child:
        try:
            with selectors.DefaultSelector() as selector:
                for label in chunks:
                    pipe = getattr(child, label)
                    os.set_blocking(pipe.fileno(), False)
                    selector.register(pipe, selectors.EVENT_READ, label)
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise Refusal("invocation timed out")
                    for key, _ in selector.select(min(remaining, 0.1)):
                        data = os.read(key.fileobj.fileno(), min(65536, budget[0] + 1))
                        if not data:
                            selector.unregister(key.fileobj)
                            continue
                        budget[0] -= len(data)
                        if budget[0] < 0:
                            raise Refusal("invocation output limit exceeded")
                        chunks[key.data].extend(data)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Refusal("invocation timed out")
                try:
                    code = child.wait(timeout=remaining)
                except subprocess.TimeoutExpired as exc:
                    raise Refusal("invocation timed out") from exc
        finally:
            # Includes descendants still holding pipes, even after parent exit.
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()
    return code, bytes(chunks["stdout"]), bytes(chunks["stderr"])


def qualified_version(tool, output):
    first = output.decode("utf-8", errors="strict").splitlines()
    match = re.fullmatch(
        re.escape(PRODUCTS[tool]) + r" v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)",
        first[0] if first else "",
    )
    if not match:
        raise Refusal("unrecognized product/version or prerelease")
    version = tuple(int(part) for part in match.groups())
    if version < FLOORS[tool] or version >= (2, 0, 0):
        raise Refusal("version outside supported 1.x range (see documented floor)")
    return ".".join(match.groups())


def validation_result(code, output):
    try:
        data = json.loads(output)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise Refusal("validation did not return JSON") from exc
    if not isinstance(data, dict):
        raise Refusal("validation JSON must be an object")
    valid, count, diagnostics = (data.get(k) for k in ("valid", "error_count", "diagnostics"))
    if type(valid) is not bool or type(count) is not int or count < 0 or not isinstance(diagnostics, list):
        raise Refusal("invalid validation JSON fields")
    if any(not isinstance(d, dict) or d.get("severity") not in ("error", "warning") for d in diagnostics):
        raise Refusal("invalid diagnostic severity")
    errors = sum(d["severity"] == "error" for d in diagnostics)
    if count != errors or valid != (count == 0):
        raise Refusal("inconsistent validation JSON")
    if valid and code != 0:
        raise Refusal("process failure despite valid JSON")
    return {
        "status": "valid" if valid and code == 0 else "invalid",
        "exit_code": code,
        "error_count": count,
        "diagnostics": [
            {"severity": d["severity"], "summary": str(d.get("summary", ""))[:256]}
            for d in diagnostics[:8]
        ],
        "diagnostics_truncated": len(diagnostics) > 8,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--tool", choices=tuple(FLOORS), required=True)
    parser.add_argument("--directory", action="append", required=True)
    parser.add_argument("--executable", help="operator-selected absolute installed executable")
    args = parser.parse_args()
    report = {"tool": args.tool, "results": []}
    deadline, budget = time.monotonic() + TIMEOUT, [MAX_OUTPUT]
    try:
        if os.name != "posix":
            raise Refusal("only POSIX platforms are supported")
        selected = targets(args.repo, args.directory, args.tool)
        if args.executable:
            if not Path(args.executable).is_absolute():
                raise Refusal("--executable must be absolute")
            executable = args.executable
        else:
            executable = shutil.which(args.tool)
        if not executable:
            raise Refusal("selected tool is not installed")
        executable = str(Path(executable).resolve(strict=True))
        if not Path(executable).is_file() or not os.access(executable, os.X_OK):
            raise Refusal("selected executable is not an executable regular file")
        with tempfile.TemporaryDirectory(prefix="iac-validation-") as temporary:
            home = Path(temporary)
            env = clean_environment(home)
            code, stdout, _ = capture([executable, "-version"], home, env, deadline, budget)
            if code:
                raise Refusal("tool version probe failed")
            report["version"] = qualified_version(args.tool, stdout)
            for name, directory in selected:
                result = {"directory": name[:256], "directory_truncated": len(name) > 256}
                try:
                    code, stdout, _ = capture(
                        [executable, f"-chdir={directory}", "validate", "-json", "-no-color"],
                        home, env, deadline, budget,
                    )
                    result.update(validation_result(code, stdout))
                except (Refusal, OSError, UnicodeError) as exc:
                    result.update(status="error", error=str(exc)[:256])
                report["results"].append(result)
    except (Refusal, OSError, ValueError) as exc:
        report.update(status="error", error=str(exc)[:256])
        print(json.dumps(report, ensure_ascii=True))
        return 2
    report["status"] = "valid" if all(r["status"] == "valid" for r in report["results"]) else "failed"
    print(json.dumps(report, ensure_ascii=True))
    return 0 if report["status"] == "valid" else 1


if __name__ == "__main__":
    raise SystemExit(main())
