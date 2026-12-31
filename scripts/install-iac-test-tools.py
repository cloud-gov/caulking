"""Explicit network-enabled fixture provisioning; never called by validation."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import re
import shutil
import stat
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile

MAX_ARCHIVE = 64 * 1024 * 1024
MAX_BINARY = 256 * 1024 * 1024
MANIFEST = Path(__file__).resolve().parents[1] / "tools" / "iac-test-versions.json"


class HTTPSRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise ValueError("refusing non-HTTPS redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url, archive):
    if urllib.parse.urlsplit(url).scheme != "https":
        raise ValueError("archive URL must use HTTPS")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), HTTPSRedirect())
    size, digest, deadline = 0, hashlib.sha256(), time.monotonic() + 120
    with opener.open(url, timeout=30) as response, archive.open("xb") as output:
        while True:
            if time.monotonic() > deadline:
                raise ValueError("download deadline exceeded")
            chunk = response.read(65536)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_ARCHIVE:
                raise ValueError("archive exceeds size limit")
            digest.update(chunk)
            output.write(chunk)
    return digest.hexdigest()


def extract_binary(archive, name, destination):
    if archive.stat().st_size > MAX_ARCHIVE:
        raise ValueError("archive exceeds size limit")
    with zipfile.ZipFile(archive) as bundle:
        members = [member for member in bundle.infolist() if member.filename == name]
        if len(members) != 1:
            raise ValueError("archive must contain exactly one expected binary")
        member = members[0]
        mode = member.external_attr >> 16
        if stat.S_IFMT(mode) not in (0, stat.S_IFREG) or not 0 < member.file_size <= MAX_BINARY:
            raise ValueError("binary must be a bounded regular file")
        # Never extractall: license files and paths in the archive are not destinations.
        with bundle.open(member) as source, destination.open("xb") as output:
            size = 0
            while chunk := source.read(65536):
                size += len(chunk)
                if size > MAX_BINARY:
                    raise ValueError("expanded binary exceeds size limit")
                output.write(chunk)
        destination.chmod(0o700)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", required=True, help="new disposable directory, never a host installation")
    parser.add_argument("--tool", choices=("terraform", "tofu"), action="append", required=True)
    args = parser.parse_args()
    try:
        system = platform.system().lower()
        arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
        if system not in ("linux", "darwin") or arch is None:
            raise ValueError("unsupported test platform")
        if len(set(args.tool)) != len(args.tool):
            raise ValueError("duplicate tool selection")
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        destination = Path(args.destination).absolute()
        if destination.exists() or destination.is_symlink():
            raise ValueError("destination must not already exist")
        # Verify and stage both binaries before creating the chosen destination.
        with tempfile.TemporaryDirectory(prefix="iac-install-", dir=destination.parent) as temporary:
            staging = Path(temporary)
            binaries = staging / "bin"
            binaries.mkdir(mode=0o700)
            for tool in args.tool:
                fixture = manifest["tools"][tool]
                expected = fixture["sha256"][f"{system}_{arch}"]
                if not re.fullmatch(r"[0-9a-f]{64}", expected):
                    raise ValueError("invalid pinned checksum")
                archive = staging / f"{tool}.zip"
                actual = download(fixture["url"].format(os=system, arch=arch), archive)
                if actual != expected:
                    raise ValueError(f"{tool} archive checksum mismatch")
                extract_binary(archive, tool, binaries / tool)
            # mkdir (not replace) refuses a concurrently created destination.
            destination.mkdir(mode=0o700)
            try:
                for tool in args.tool:
                    shutil.copyfile(binaries / tool, destination / tool)
                    (destination / tool).chmod(0o700)
            except OSError:
                shutil.rmtree(destination)
                raise
        print(json.dumps({"destination": str(destination), "tools": args.tool}))
        return 0
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"test-tool installation failed: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
