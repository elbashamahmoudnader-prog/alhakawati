#!/usr/bin/env python3
"""Build the .nvda-addon from this repository.

    python3 tools/build_addon.py

Zips the add-on tree (everything except the repository's own files) into
dist/alhakawati-<version>.nvda-addon, the file NVDA installs. The version comes
from manifest.ini, so there is one place to bump it.
"""
import os
import re
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT, "dist")

# Repository files that are not part of the installed add-on.
SKIP_DIRS = {"__pycache__", ".git", "dist", "tools", "docs", ".github"}
SKIP_FILES = {"README.md", ".gitignore", "PACK.md", "STORE-SUBMISSION.md"}


def version():
    with open(os.path.join(ROOT, "manifest.ini"), "r", encoding="utf-8") as handle:
        for line in handle:
            match = re.match(r"\s*version\s*=\s*(\S+)", line)
            if match:
                return match.group(1)
    raise SystemExit("manifest.ini has no version")


def main():
    ver = version()
    os.makedirs(DIST, exist_ok=True)
    target = os.path.join(DIST, "alhakawati-%s.nvda-addon" % ver)
    files = []
    for root, dirs, names in os.walk(ROOT):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(names):
            if name in SKIP_FILES or name.endswith(".pyc") or name == "haka-debug.log":
                continue
            full = os.path.join(root, name)
            files.append((full, os.path.relpath(full, ROOT).replace(os.sep, "/")))
    # A fixed timestamp on every entry makes the build reproducible: the same
    # source always produces the same bytes, so the sha256 published with a
    # release can be checked against a rebuild.
    stamp = (2026, 12, 14, 0, 0, 0)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for full, rel in files:
            info = zipfile.ZipInfo(rel, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            with open(full, "rb") as handle:
                archive.writestr(info, handle.read())
    print("wrote %s (%d bytes, %d files)" % (target, os.path.getsize(target), len(files)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
