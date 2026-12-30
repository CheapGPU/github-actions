"""Select the Azure archive on disposable Ubuntu CI runners."""

import re
from pathlib import Path

AZURE = "https://azure.archive.ubuntu.com/ubuntu"
ARCHIVE = re.compile(
    r"(?<!\S)(?:https?://(?:[\w-]+\.)?(?:archive|security)\.ubuntu\.com/ubuntu/?"
    r"|mirror\+file:/etc/apt/apt-mirrors(?:-[\w-]+)?\.txt)(?!\S)"
)
# Change only URI tokens. Preserve signing keys, suites and all other APT options.
DEB822_URIS = re.compile(r"^(URIs:)([^\n]*(?:\n[ \t]+[^\n]*)*)", re.I | re.M)
DEB_URI = re.compile(r"^([ \t]*deb(?:-src)?[ \t]+(?:\[[^\]\n]+\][ \t]+)?)(\S+)", re.M)


def configure(root):
    parts = root / "sources.list.d"
    files = [root / "sources.list", *parts.glob("*.list"), *parts.glob("*.sources")]
    found = False

    def select(match):
        nonlocal found
        uris, count = ARCHIVE.subn(AZURE, match[2])
        found |= bool(count)
        return match[1] + uris

    for path in files:
        if path.is_file():
            original = path.read_text()
            pattern = DEB822_URIS if path.suffix == ".sources" else DEB_URI
            content = pattern.sub(select, original)
            if content != original:
                path.write_text(content)
    if not found:
        raise SystemExit("Expected an Ubuntu archive in the runner's APT sources")


if __name__ == "__main__":
    configure(Path("/etc/apt"))
