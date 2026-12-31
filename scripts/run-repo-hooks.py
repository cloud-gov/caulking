"""Explicit, opt-in adapter for repository-owned pre-commit configuration.

Invoke with python -I. This executes trusted-by-the-operator hooks, not a sandbox.
"""

import argparse
import os
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path


CONFIG_LIMIT = 64 * 1024
OUTPUT_LIMIT = 1024 * 1024
FLOORS = {"prek": (0, 4, 0), "pre-commit": (4, 2, 0)}
CEILINGS = {"prek": (1, 0, 0), "pre-commit": (5, 0, 0)}


class RunnerError(Exception):
    """An adapter validation or execution failure (exit 2)."""


class Termination:
    """Defer termination until child ownership and cleanup are established."""

    def __init__(self):
        self.pending = None
        self.previous = {}

    def record(self, signum, _frame):
        # Never raise from a handler: Popen may have spawned a child but not
        # returned it yet, or cleanup may be in killpg/wait. Repeated signals
        # must not interrupt either critical section. No child mask is changed.
        if self.pending is None:
            self.pending = signum

    def install(self):
        for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            self.previous[signum] = signal.signal(signum, self.record)

    def restore(self):
        for signum, handler in self.previous.items():
            signal.signal(signum, handler)

    def check(self):
        if self.pending is not None:
            raise RunnerError(f"interrupted by {signal.Signals(self.pending).name}")


class Budget:
    """One deadline and combined stdout/stderr allowance for all subprocesses."""

    def __init__(self, seconds, termination):
        self.deadline = time.monotonic() + seconds
        self.remaining = OUTPUT_LIMIT
        self.termination = termination

    def time_left(self):
        self.termination.check()
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise RunnerError("shared execution deadline exceeded")
        return left

    def run(self, argv, cwd, env):
        captured = [bytearray(), bytearray()]
        self.time_left()
        with subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        ) as child:
            try:
                self.time_left()
                with selectors.DefaultSelector() as selector:
                    selector.register(child.stdout, selectors.EVENT_READ, 0)
                    selector.register(child.stderr, selectors.EVENT_READ, 1)
                    while selector.get_map():
                        left = self.time_left()
                        for key, _ in selector.select(min(left, 0.1)):
                            self.time_left()
                            chunk = os.read(key.fileobj.fileno(), 65536)
                            if not chunk:
                                selector.unregister(key.fileobj)
                                continue
                            allowed = chunk[: self.remaining]
                            self.remaining -= len(allowed)
                            captured[key.data].extend(allowed)
                            if len(allowed) != len(chunk):
                                raise RunnerError("combined subprocess output exceeds 1 MiB")
                    # A child may close both pipes and continue running. Keep
                    # observing termination even after there are no readable fds.
                    while True:
                        left = self.time_left()
                        try:
                            code = child.wait(timeout=min(left, 0.1))
                            break
                        except subprocess.TimeoutExpired:
                            continue
            finally:
                # Also stop descendants retaining pipes or outliving their leader.
                # This is POSIX process-group cleanup, not a security boundary.
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.wait()
        self.termination.check()
        return code, bytes(captured[0]), bytes(captured[1])


def executable(name, env):
    """Resolve in the caller's cwd, before switching to the target repository."""
    found = shutil.which(name, path=env.get("PATH", os.defpath))
    # Do not resolve symlinks: a venv executable's location can be significant.
    return os.path.abspath(found) if found else None


def configuration(repo):
    path = repo / ".pre-commit-config.yaml"
    # O_NONBLOCK prevents a substituted FIFO from blocking before fstat.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as config:
        metadata = os.fstat(config.fileno())
        if not stat.S_ISREG(metadata.st_mode):
            raise RunnerError("configuration must be a direct regular file")
        if metadata.st_size > CONFIG_LIMIT:
            raise RunnerError("configuration exceeds 64 KiB")
        data = config.read(CONFIG_LIMIT + 1)
    if len(data) > CONFIG_LIMIT or b"\0" in data:
        raise RunnerError("configuration exceeds 64 KiB or contains NUL")
    return path


def timeout_seconds(value):
    seconds = int(value)
    if not 1 <= seconds <= 300:
        raise argparse.ArgumentTypeError("timeout must be an integer from 1 to 300")
    return seconds


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true")
    mode.add_argument("--all-files", action="store_true")
    parser.add_argument("--runner", type=Path, help="absolute executable override")
    parser.add_argument("--timeout", type=timeout_seconds, default=120, metavar="SECONDS")
    args = parser.parse_args(argv)
    termination = Termination()
    try:
        if os.name != "posix":
            raise RunnerError("only POSIX (Linux/macOS) is supported")
        termination.install()
        # Ignore ambient Git routing/config injection, including indexed config
        # variables. Retain PATH verbatim and all other operator environment.
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        search_path = env.get("PATH")
        if search_path is None or any(
            not component or not os.path.isabs(component)
            for component in search_path.split(os.pathsep)
        ):
            raise RunnerError(
                "PATH must be set and contain only absolute, nonempty entries; "
                "replace relative/empty entries explicitly before invoking"
            )
        git = executable("git", env)
        if not git:
            raise RunnerError("git is required on the operator's trusted PATH")
        if args.runner is not None:
            if not args.runner.is_absolute():
                raise RunnerError("--runner must be an absolute executable path")
            runner = str(args.runner)
            if not args.runner.is_file() or not os.access(runner, os.X_OK):
                raise RunnerError("--runner must name an existing executable file")
            expected_identity = None
        else:
            runner = executable("prek", env)
            expected_identity = "prek"
            if runner is None:
                runner = executable("pre-commit", env)
                expected_identity = "pre-commit"
            if not runner:
                raise RunnerError("neither prek nor pre-commit is available on PATH")

        repo = args.repo.resolve(strict=True)
        if not repo.is_dir():
            raise RunnerError("--repo must be a repository root directory")
        budget = Budget(args.timeout, termination)
        code, stdout, _ = budget.run([git, "rev-parse", "--show-toplevel"], repo, env)
        root = stdout.removesuffix(b"\n")
        if code != 0 or not root or Path(os.fsdecode(root)).resolve() != repo:
            raise RunnerError("--repo must equal Git's physical working-tree root; parent lookup refused")
        config = configuration(repo)
        code, stdout, stderr = budget.run([runner, "--version"], repo, env)
        match = re.fullmatch(
            rb"(?P<identity>prek|pre-commit) (?P<major>[0-9]+)\."
            rb"(?P<minor>[0-9]+)\.(?P<patch>[0-9]+)"
            rb"(?P<build> \([0-9a-f]{7,40} [0-9]{4}-[0-9]{2}-[0-9]{2}\))?"
            rb"(?:\r?\n)?",
            stdout,
        )
        if code != 0 or match is None or (
            match["build"] is not None and match["identity"] != b"prek"
        ):
            raise RunnerError(
                "selected runner version probe failed or identity is unrecognized; no fallback; "
                f"status={code}, stdout(first 2048 bytes)={stdout[:2048]!r}, "
                f"stderr(first 2048 bytes)={stderr[:2048]!r}"
            )
        identity = match["identity"].decode("ascii")
        if expected_identity is not None and identity != expected_identity:
            raise RunnerError("selected runner reported a different identity; no fallback")
        version = tuple(int(match[part]) for part in ("major", "minor", "patch"))
        if not FLOORS[identity] <= version < CEILINGS[identity]:
            raise RunnerError(f"unsupported {identity} version {version}; no fallback")
        selected = f"repo-hook-runner: selected {runner!r} ({stdout.decode('ascii').strip()})"
        stage_option = "--stage" if identity == "prek" else "--hook-stage"
        command = [
            runner, "run", "--config", str(config), stage_option, "pre-commit",
            "--show-diff-on-failure",
        ]
        if args.all_files:
            command.append("--all-files")
        # Do not write to potentially blocked output pipes while a subprocess
        # group is alive. Replay only after group cleanup and direct-child wait.
        try:
            code, stdout, stderr = budget.run(command, repo, env)
        finally:
            print(selected, file=sys.stderr)
        sys.stdout.buffer.write(stdout)
        sys.stdout.buffer.flush()
        sys.stderr.buffer.write(stderr)
        sys.stderr.buffer.flush()
        termination.check()
        if not 0 <= code <= 125:
            raise RunnerError(f"selected runner exited with unsupported status {code}; no fallback")
        return code
    except (RunnerError, OSError, ValueError, KeyboardInterrupt) as exc:
        print(f"repo-hook-runner: {exc}", file=sys.stderr)
        return 2
    finally:
        termination.restore()


if __name__ == "__main__":
    sys.exit(main())
