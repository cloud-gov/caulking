# Explicit consumer Python dependency audit

This opt-in CLI audits **only explicitly named consumer requirements files**.
It does not audit the interpreter's installed packages, discover targets, run a
resolver, install consumer packages, build projects, or change global hooks.
It is not called by `make audit`, existing hooks, or the root pre-commit manifest.
See [proposed ADR-0002](adr/ADR-0002-explicit-python-audit-targets.md).

## Operator prerequisites and invocation

Use a trusted Python 3.13 interpreter and a dedicated virtual environment outside
the consumer repository. CI tests Python 3.13.17 on Linux and macOS. Windows is
not supported: secure descriptor-relative reads and pipe polling use POSIX APIs.
Install prerequisites intentionally, before auditing (installation requires a
trusted package index/network). For example, from a reviewed Caulking checkout:

```sh
python3 -I -m venv /trusted/operator/venvs/consumer-audit
/trusted/operator/venvs/consumer-audit/bin/python -I -m pip install -r tools/python-audit-requirements.txt
/trusted/operator/venvs/consumer-audit/bin/python -I scripts/audit-python-requirements.py \
  --repo /path/to/consumer \
  --requirements requirements.txt \
  --requirements locks/production.txt
```

Use actual operator-owned paths in place of these examples. The script checks
installed distribution metadata for `pip-audit==2.10.1` and `packaging==24.2`;
it does not auto-install or upgrade anything. Missing or wrong versions refuse
the audit. These pins specify direct prerequisites, **not a hash-verified or
fully locked transitive tool environment**. Review that environment separately.
Use `-I` for both the CLI and tests; the scanner is always started with the same
interpreter and `-I -m pip_audit`.

Both `--repo` and at least one `--requirements` are mandatory. No argument means
usage failure, never an ambient environment audit. Multiple files are combined;
identical normalized pins are deduplicated and conflicting versions are refused.
Every selected file must have at least one pin. The root is resolved to a physical
directory; it need not be a Git checkout. Target paths must be relative to that
root, with no empty, `.` or `..` components. Target symlinks (including directory
components and symlinks pointing inside the root), non-regular files, unreadable
or missing files, and invalid UTF-8 are refused. A symlink used as the repository
root itself is resolved once to the physical anchor.

## Supported input, deliberately narrow

```text
# Fully enumerated direct AND transitive dependencies for this deployment
example-package==1.2.3
another_package==4.5.6
```

Only valid Python distribution names, one exact PEP 440 `==` version per line,
blank lines and whole-line `#` comments are supported. Names and versions are
validated with `packaging`, then normalized into a fresh private requirements
snapshot. Extras, environment markers, version ranges/wildcards, `===`, URLs,
VCS/direct paths, editable installs, includes/constraints, index directives,
hash/options syntax, inline comments and continuations are refused, not silently
ignored. Export the dependency set for the intended platform/environment first;
do not pass an arbitrary pip requirements file and assume unsupported semantics
were preserved.

Support is defined by content, not the filename or extension. Native
`pyproject.toml`, `poetry.lock`, `uv.lock`, `Pipfile`, `Pipfile.lock` and `setup.py`
formats are unsupported and rejected before queries; they are not parsed as
projects or executed. Export them to the pinned-line subset first. An explicitly
selected file containing only that subset is accepted regardless of its name.
Nested relative paths and filenames containing spaces are supported; quote each
path as a single command-line argument.

**The operator must enumerate the full transitive dependency set.** No resolver
checks completeness, validates dependency relationships or expands extras. A
clean result for an incomplete list is not a clean result for the application.
This is an audit of names/versions, not a lockfile or artifact/hash verification,
license review, reachability analysis, or assurance against undisclosed flaws.

Bounds: 16 files; 64 KiB per file; 256 KiB aggregate; 1,024 non-comment pins
(including duplicates); 1,024 characters per pin line. Descriptor reads enforce
the byte limit even if a file grows. Once captured, only the normalized snapshot
is scanned, not a path that the consumer can later replace. This is not an atomic
repository snapshot: stop concurrent consumer writers if a consistent revision
across files is required.

## Scanner boundary, network and result

The fixed scanner arguments are `--requirement SNAPSHOT --no-deps --disable-pip
--strict --format json --progress-spinner off --vulnerability-service osv
--osv-url ENDPOINT`. There is no arbitrary scanner-argument passthrough. Consumer
source/configuration is never executed; the scanner's working directory, home,
configuration and cache directories are private temporary directories. Caller
`PYTHONPATH`, `PYTHONHOME`, `PIP_*`, and `PIP_AUDIT_*` settings are not inherited.
Operator proxy and CA settings are retained intentionally; these settings and
the installed scanner/interpreter are trusted inputs, not a sandbox boundary.

The default network endpoint is `https://api.osv.dev/v1/query`. Selected package
names and versions are disclosed to that service. `--osv-url` is an intentional
trust override: use only a service you trust to receive those names/versions and
provide vulnerability evidence. HTTPS URLs are allowed; HTTP is allowed only for
literal `127.0.0.1` or `::1` loopback fixtures, not `localhost` or other hosts.
Credentials, query strings and fragments in endpoint URLs are rejected. Proxy
configuration and service redirects remain part of the trusted service/network
boundary; this option is not an SSRF-safe API for untrusted callers.

The scanner has a 120-second wall-clock deadline; `--timeout` may lower it to
1–120 seconds. Combined stdout/stderr is read through pipes with a 1 MiB cap,
not unbounded capture or spool files; excessive output or timeout kills and
reaps the scanner. Temporary snapshots/cache are removed on normal/error exit.
The final serialized JSON report, including its trailing newline, must also fit
within 1 MiB; expansion during JSON escaping fails before any report is printed.
This limits emitted output, not the scanner's total memory or network use. Run
reviewed code only in your approved sandbox when repository policy requires it.

| Exit | Meaning |
| --- | --- |
| 0 | Complete matching JSON report, no reported vulnerabilities |
| 1 | Complete matching JSON report, vulnerabilities reported |
| 2 | Usage/refused input, missing prerequisite, scanner/service error, timeout, oversized output, or incomplete/inconsistent report |

Only complete reports with exactly the selected normalized names/versions are
written to stdout. Errors have a bounded diagnostic on stderr and no report;
raw scanner errors and consumer lines are not echoed. A nonzero status must not
be relabeled clean. Live service availability and database coverage/freshness
are not guaranteed. A successful offline fixture run is not a live audit.

## Offline validation

After prerequisite installation, in an approved workspace sandbox:

```sh
/trusted/operator/venvs/consumer-audit/bin/python -I -m unittest discover \
  -s tests -p test_consumer_python_audit.py -v
```

The real pinned scanner calls a loopback HTTP OSV fixture. Synthetic clean and
vulnerable packages prove both exit behavior and exact queried/output package
identity, including a fully enumerated transitive pin. No vulnerable package is
installed, and no live vulnerability database is used. Malformed/missing/unsafe
targets are refused before queries. Sentinel files test that consumer Python
files/build metadata cannot execute or shadow the scanner. A real HTTP 500
tests service failure. Clearly labeled synthetic subprocess/report tests cover
output/timeout and malformed-report boundaries, not scanner correctness. CI's
prerequisite installation is online; fixture audit calls are loopback-only.
