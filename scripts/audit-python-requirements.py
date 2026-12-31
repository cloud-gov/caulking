"""Audit explicitly selected, fully pinned consumer requirements without installing them."""

import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import re
import selectors
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit


MAX_FILES = 16
MAX_FILE_BYTES = 64 * 1024
MAX_TOTAL_BYTES = 256 * 1024
MAX_PINS = 1024
MAX_OUTPUT_BYTES = 1024 * 1024
DEFAULT_OSV_URL = "https://api.osv.dev/v1/query"
PREREQUISITES = {"pip-audit": "2.10.1", "packaging": "24.2"}


class AuditError(Exception):
    """A refused target or an incomplete audit (never a clean result)."""


def check_prerequisites():
    for package, expected in PREREQUISITES.items():
        try:
            actual = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError as exc:
            raise AuditError(f"install the pinned prerequisite {package}=={expected}") from exc
        if actual != expected:
            raise AuditError(f"requires {package}=={expected}; install tools/python-audit-requirements.txt")


def read_target(root_fd, relative):
    """Walk from a physical repository descriptor, never following target symlinks."""
    parts = relative.split("/")
    if (
        not relative
        or any(part in ("", ".", "..") for part in parts)
        or "\\" in relative
        or "\x00" in relative
    ):
        raise AuditError("requirements paths must be direct relative paths without traversal")
    directory = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
                raise AuditError("each target must be a regular file of at most 64 KiB")
            data = source.read(MAX_FILE_BYTES + 1)
            if len(data) > MAX_FILE_BYTES:
                raise AuditError("requirements file exceeds 64 KiB")
            return data
    finally:
        os.close(directory)


def collect_pins(repo, targets):
    # Imported only after the explicit prerequisite/version check in main.
    from packaging.requirements import InvalidRequirement, Requirement
    from packaging.utils import canonicalize_name
    from packaging.version import InvalidVersion, Version

    if not 1 <= len(targets) <= MAX_FILES:
        raise AuditError("select between 1 and 16 requirements files")
    root = Path(repo).resolve(strict=True)
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    pins = {}
    total_bytes = 0
    pin_count = 0
    try:
        for target in targets:
            data = read_target(root_fd, target)
            total_bytes += len(data)
            if total_bytes > MAX_TOTAL_BYTES:
                raise AuditError("selected requirements exceed 256 KiB in aggregate")
            text = data.decode("utf-8")
            file_count = 0
            for line in text.splitlines():
                # Only whole-line comments are supported; no pip directives or continuations.
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if len(line) > 1024 or not re.fullmatch(
                    r"[A-Za-z0-9][A-Za-z0-9._-]*\s*==\s*[A-Za-z0-9][A-Za-z0-9.!+_-]*", line
                ):
                    raise AuditError("only name==version pins and whole-line comments are supported")
                try:
                    requirement = Requirement(line)
                    specs = list(requirement.specifier)
                    if requirement.extras or requirement.marker or requirement.url or len(specs) != 1:
                        raise AuditError("unsupported requirement")
                    spec = specs[0]
                    if spec.operator != "==" or "*" in spec.version:
                        raise AuditError("each requirement needs one exact version")
                    name = str(canonicalize_name(requirement.name, validate=True))
                    version = str(Version(spec.version))
                except (InvalidRequirement, InvalidVersion, ValueError) as exc:
                    raise AuditError("invalid package name or pinned version") from exc
                if name in pins and pins[name] != version:
                    raise AuditError("conflicting versions for a selected package")
                pins[name] = version
                file_count += 1
                pin_count += 1
                if pin_count > MAX_PINS:
                    raise AuditError("selected requirements exceed 1024 pins (including duplicates)")
            if not file_count:
                raise AuditError("every selected requirements file must contain at least one pin")
    finally:
        os.close(root_fd)
    return pins


def validate_osv_url(value):
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError as exc:
        raise AuditError("invalid OSV endpoint") from exc
    if (
        not url.hostname
        or url.username is not None
        or url.password is not None
        or url.fragment
        or url.query
        or any(character.isspace() or ord(character) < 32 for character in value)
        or (port is not None and port == 0)
        or not (url.scheme == "https" or (url.scheme == "http" and url.hostname in ("127.0.0.1", "::1")))
    ):
        raise AuditError("OSV endpoint must be trusted HTTPS or literal loopback HTTP, without credentials/query/fragment")
    return value


def scanner_environment(directory):
    # Deliberately do not inherit Python/pip settings or caller home/config/cache.
    # Proxy and CA settings are operator trust inputs, not read from the consumer.
    allowed = {
        "PATH", "SYSTEMROOT", "LANG", "LC_ALL", "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY",
        "NO_PROXY", "https_proxy", "http_proxy", "all_proxy", "no_proxy",
        "REQUESTS_CA_BUNDLE", "SSL_CERT_FILE", "SSL_CERT_DIR",
    }
    env = {key: value for key, value in os.environ.items() if key in allowed}
    env.update({
        "HOME": str(directory), "XDG_CONFIG_HOME": str(directory),
        "XDG_CACHE_HOME": str(directory), "TMPDIR": str(directory),
    })
    return env


def bounded_run(command, directory, environment, timeout):
    """Drain both pipes with a combined byte cap and a wall-clock deadline; no output files."""
    deadline = time.monotonic() + timeout
    output = {"stdout": bytearray(), "stderr": bytearray()}
    total = 0
    with subprocess.Popen(
        command, cwd=directory, env=environment, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False,
    ) as process:
        try:
            with selectors.DefaultSelector() as selector:
                for name, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
                    selector.register(stream, selectors.EVENT_READ, name)
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise AuditError("scanner exceeded its wall-clock timeout")
                    for key, _ in selector.select(remaining):
                        chunk = os.read(key.fd, min(65536, MAX_OUTPUT_BYTES - total + 1))
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        total += len(chunk)
                        if total > MAX_OUTPUT_BYTES:
                            raise AuditError("scanner output exceeded 1 MiB")
                        output[key.data].extend(chunk)
                try:
                    status = process.wait(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired as exc:
                    raise AuditError("scanner exceeded its wall-clock timeout") from exc
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
    return status, bytes(output["stdout"])


def audit(pins, endpoint, timeout):
    with tempfile.TemporaryDirectory(prefix="caulking-python-audit-") as temporary:
        directory = Path(temporary)
        snapshot = directory / "requirements.txt"
        snapshot.write_text("".join(f"{name}=={version}\n" for name, version in sorted(pins.items())), encoding="ascii")
        command = [
            sys.executable, "-I", "-m", "pip_audit", "--requirement", str(snapshot),
            "--no-deps", "--disable-pip", "--strict", "--format", "json",
            "--progress-spinner", "off", "--vulnerability-service", "osv", "--osv-url", endpoint,
        ]
        status, output = bounded_run(command, directory, scanner_environment(directory), timeout)
    if status not in (0, 1):
        raise AuditError("scanner failed; no complete audit result")
    try:
        result = json.loads(output)
        dependencies = result["dependencies"]
        actual = {}
        vulnerable = False
        for dependency in dependencies:
            name, version = dependency["name"], dependency["version"]
            if name in actual or not isinstance(dependency["vulns"], list):
                raise ValueError("duplicate or invalid scanner dependency")
            actual[name] = version
            vulnerable |= bool(dependency["vulns"])
        if actual != pins or status != int(vulnerable):
            raise ValueError("incomplete or inconsistent scanner result")
    except (ValueError, KeyError, TypeError) as exc:
        raise AuditError("scanner did not return a complete matching JSON report") from exc
    return status, result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo", required=True, help="explicit consumer repository root")
    parser.add_argument("--requirements", required=True, action="append", help="relative pinned requirements file; repeatable")
    parser.add_argument("--osv-url", default=DEFAULT_OSV_URL, help="intentional trusted OSV query endpoint override")
    parser.add_argument("--timeout", type=int, default=120, help="scanner wall-clock seconds (1-120)")
    args = parser.parse_args(argv)
    try:
        if not 1 <= args.timeout <= 120:
            raise AuditError("timeout must be between 1 and 120 seconds")
        endpoint = validate_osv_url(args.osv_url)
        check_prerequisites()
        pins = collect_pins(args.repo, args.requirements)
        status, result = audit(pins, endpoint, args.timeout)
        report = json.dumps(result, sort_keys=True)
        if len(report.encode("utf-8")) + 1 > MAX_OUTPUT_BYTES:
            raise AuditError("serialized report exceeded 1 MiB")
    except (AuditError, OSError, ValueError, RuntimeError) as exc:
        # Do not echo raw consumer text or scanner output into the operator terminal.
        message = str(exc) if isinstance(exc, AuditError) else "cannot safely read targets or run scanner"
        print(f"audit error: {message}", file=sys.stderr)
        return 2
    print(report)
    return status


if __name__ == "__main__":
    sys.exit(main())
