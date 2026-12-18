#!/usr/bin/env python3
"""Bump or verify Hammer Porter add-on version across __init__.py, manifest, context, and CHANGELOG."""

import argparse
import datetime
import os
import re
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INIT_PATH = os.path.join(REPO_ROOT, "hammer_link", "__init__.py")
MANIFEST_PATH = os.path.join(REPO_ROOT, "hammer_link", "blender_manifest.toml")
CONTEXT_PATH = os.path.join(REPO_ROOT, "hammer_link", "context.py")
CHANGELOG_PATH = os.path.join(REPO_ROOT, "CHANGELOG.md")


def read_current_version():
    with open(INIT_PATH, "r", encoding="utf-8") as f:
        src = f.read()
    m = re.search(r'"version"\s*:\s*\((\d+),\s*(\d+),\s*(\d+)\)', src)
    if not m:
        raise RuntimeError("Cannot find bl_info['version'] in hammer_link/__init__.py")
    return tuple(int(x) for x in m.groups())


def compute_next(cur, kind=None, explicit=None):
    if explicit:
        m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", explicit.strip())
        if not m:
            raise ValueError(f"Invalid version format {explicit!r}; expected X.Y.Z")
        return tuple(int(x) for x in m.groups())
    maj, min_, pat = cur
    if kind == "major":
        return (maj + 1, 0, 0)
    if kind == "minor":
        return (maj, min_ + 1, 0)
    if kind == "patch":
        return (maj, min_, pat + 1)
    return cur


def write_version(ver, note=""):
    ver_str = "%d.%d.%d" % ver
    ver_tuple = "(%d, %d, %d)" % ver

    with open(INIT_PATH, "r", encoding="utf-8") as f:
        init_src = f.read()
    new_init = re.sub(
        r'("version"\s*:\s*)\(\d+,\s*\d+,\s*\d+\)',
        r"\g<1>" + ver_tuple,
        init_src,
        count=1,
    )
    with open(INIT_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write(new_init)

    with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
        man_src = f.read()
    new_man = re.sub(
        r'^(version\s*=\s*)"[^"]+"',
        r'\g<1>"' + ver_str + '"',
        man_src,
        count=1,
        flags=re.M,
    )
    with open(MANIFEST_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write(new_man)

    with open(CONTEXT_PATH, "r", encoding="utf-8") as f:
        ctx_src = f.read()
    new_ctx = re.sub(
        r"(ADDON_VERSION\s*=\s*)\(\d+,\s*\d+,\s*\d+\)",
        r"\g<1>" + ver_tuple,
        ctx_src,
        count=1,
    )
    with open(CONTEXT_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write(new_ctx)

    today = datetime.date.today().isoformat()
    if os.path.isfile(CHANGELOG_PATH):
        with open(CHANGELOG_PATH, "r", encoding="utf-8") as f:
            ch = f.read()
    else:
        ch = "# Changelog\n"
    if not re.search(rf"^##\s+{re.escape(ver_str)}\b", ch, re.M):
        bullet = f"- {note}\n" if note else "- Release {ver_str}.\n".format(ver_str=ver_str)
        entry = f"\n## {ver_str} ({today})\n\n{bullet}"
        if ch.startswith("# Changelog"):
            head, _, rest = ch.partition("\n")
            ch = head + "\n" + entry + rest.lstrip("\n")
        else:
            ch = "# Changelog\n" + entry + ch
        with open(CHANGELOG_PATH, "w", encoding="utf-8", newline="\n") as f:
            f.write(ch)

    print(f"Updated version to {ver_str}")


def verify_tag(tag):
    cur = "%d.%d.%d" % read_current_version()
    clean = tag.strip()
    if clean.startswith("refs/tags/"):
        clean = clean[len("refs/tags/"):]
    m = re.fullmatch(r"v?(\d+\.\d+\.\d+)(?:-[A-Za-z0-9.]+)?", clean)
    if not m:
        raise RuntimeError(f"Tag {tag!r} does not follow vX.Y.Z or vX.Y.Z-suffix")
    tag_base = m.group(1)
    if tag_base != cur:
        raise RuntimeError(f"Tag version {tag_base} does not match add-on version {cur}")
    if os.path.isfile(CHANGELOG_PATH):
        with open(CHANGELOG_PATH, "r", encoding="utf-8") as f:
            if not re.search(rf"^##\s+{re.escape(cur)}\b", f.read(), re.M):
                raise RuntimeError(f"CHANGELOG.md has no section for {cur}")
    print(f"Verified tag {clean} matches add-on version {cur}")


def main():
    parser = argparse.ArgumentParser(description="Bump or verify Hammer Link SemVer version.")
    parser.add_argument("kind", nargs="?", choices=("patch", "minor", "major"), help="SemVer bump kind")
    parser.add_argument("--set", dest="explicit", default="", help="Set explicit version X.Y.Z")
    parser.add_argument("--note", default="", help="Changelog bullet for newly created version section")
    parser.add_argument("--verify-tag", default="", help="Verify git tag matches current add-on version")
    args = parser.parse_args()

    if args.verify_tag:
        verify_tag(args.verify_tag)
        return 0
    if not args.kind and not args.explicit:
        print("%d.%d.%d" % read_current_version())
        return 0

    nxt = compute_next(read_current_version(), kind=args.kind, explicit=args.explicit)
    write_version(nxt, note=args.note)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
