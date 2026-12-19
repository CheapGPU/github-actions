"""Install the pinned Rust coverage tools on Linux x86-64."""
import argparse
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request

VERSION = "0.9.1"
ARCHIVE = "cargo-llvm-cov-x86_64-unknown-linux-gnu.tar.gz"
SHA256 = "b3f68e625481fed9b16444174f3fa5ebcdbde4a1878803a35eabe2dcefcdc41a"
URL = f"https://github.com/taiki-e/cargo-llvm-cov/releases/download/v{VERSION}/{ARCHIVE}"


def unpack(archive, destination):
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise ValueError("cargo-llvm-cov archive checksum mismatch")
    with tarfile.open(archive, "r:gz") as package:
        entry = package.getmember("cargo-llvm-cov")
        if not entry.isfile() or not 0 < entry.size <= 32 * 1024 * 1024:
            raise ValueError("invalid cargo-llvm-cov binary")
        destination.mkdir(parents=True, exist_ok=True)
        with package.extractfile(entry) as source, tempfile.NamedTemporaryFile(dir=destination, delete=False) as target:
            temporary = Path(target.name)
            shutil.copyfileobj(source, target)
        try:
            temporary.chmod(0o755)
            temporary.replace(destination / "cargo-llvm-cov")
        finally:
            temporary.unlink(missing_ok=True)


def setup(workspace, tools):
    workspace = Path(workspace).resolve(strict=True)
    tools = Path(tools).resolve()
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise ValueError("coverage setup currently supports Linux x86_64")
    subprocess.run(["rustup", "show", "active-toolchain"], cwd=workspace, check=True)
    subprocess.run(["rustup", "component", "add", "llvm-tools-preview"], cwd=workspace, check=True)
    tools.mkdir(parents=True, exist_ok=True)
    archive = tools / ARCHIVE
    if not archive.is_file():
        with urllib.request.urlopen(URL, timeout=60) as response, tempfile.NamedTemporaryFile(dir=tools, delete=False) as target:
            temporary = Path(target.name)
            shutil.copyfileobj(response, target)
        try:
            if hashlib.sha256(temporary.read_bytes()).hexdigest() != SHA256:
                raise ValueError("downloaded cargo-llvm-cov archive checksum mismatch")
            temporary.replace(archive)
        finally:
            temporary.unlink(missing_ok=True)
    # Re-extract from the verified archive even on a cache hit.
    unpack(archive, tools / "bin")
    executable = tools / "bin/cargo-llvm-cov"
    version = subprocess.check_output([str(executable), "llvm-cov", "--version"], text=True).strip()
    if version != f"cargo-llvm-cov {VERSION}":
        raise ValueError("unexpected coverage binary version")
    print(f"Verified cargo-llvm-cov {VERSION}")
    return tools / "bin"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("tools", type=Path)
    args = parser.parse_args()
    binary_directory = setup(args.workspace, args.tools)
    with open(os.environ["GITHUB_PATH"], "a") as output:
        output.write(str(binary_directory) + "\n")
