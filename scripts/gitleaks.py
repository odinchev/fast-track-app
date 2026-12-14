"""Run a pinned, checksum-verified gitleaks binary (downloaded once into .cache/gitleaks/).

    python scripts/gitleaks.py git --redact --verbose                          # history (CI)
    python scripts/gitleaks.py git --pre-commit --redact --staged --verbose    # pre-commit

Arguments are passed through to gitleaks. A checksum mismatch aborts (supply chain, OWASP LLM04).
Standard library only.
"""

from __future__ import annotations

import hashlib
import io
import os
import platform
import stat
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

VERSION = "8.30.1"
SHA256 = {
    "linux_x64.tar.gz": "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb",
    "linux_arm64.tar.gz": "e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080",
    "darwin_x64.tar.gz": "dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709",
    "darwin_arm64.tar.gz": "b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5",
    "windows_x64.zip": "d29144deff3a68aa93ced33dddf84b7fdc26070add4aa0f4513094c8332afc4e",
}
CACHE = Path(__file__).resolve().parents[1] / ".cache" / "gitleaks" / VERSION


def asset_name() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = "arm64" if machine in {"arm64", "aarch64"} else "x64"
    if system == "windows":
        return "windows_x64.zip"
    if system in {"linux", "darwin"}:
        return f"{system}_{arch}.tar.gz"
    raise SystemExit(f"gitleaks: unsupported platform {system}/{machine}")


def ensure_binary() -> Path:
    exe = CACHE / ("gitleaks.exe" if os.name == "nt" else "gitleaks")
    if exe.exists():
        return exe
    asset = asset_name()
    url = (
        f"https://github.com/gitleaks/gitleaks/releases/download/v{VERSION}/"
        f"gitleaks_{VERSION}_{asset}"
    )
    with urllib.request.urlopen(url, timeout=60) as response:
        payload = response.read()
    digest = hashlib.sha256(payload).hexdigest()
    if digest != SHA256[asset]:
        raise SystemExit(f"gitleaks: checksum mismatch for {asset}; refusing to run")
    CACHE.mkdir(parents=True, exist_ok=True)
    if asset.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            exe.write_bytes(archive.read("gitleaks.exe"))
    else:
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
            member = archive.extractfile("gitleaks")
            if member is None:
                raise SystemExit("gitleaks: binary missing from archive")
            exe.write_bytes(member.read())
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return exe


def main(argv: list[str]) -> int:
    exe = ensure_binary()
    return subprocess.run([str(exe), *argv], check=False).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
