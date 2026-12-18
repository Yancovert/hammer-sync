#!/usr/bin/env python3
"""Build bridge binary, validate add-on consistency, package zip, and install to Blender."""

import argparse
import os
import re
import shutil
import subprocess
import sys
import zipfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADDON_DIR = os.path.join(REPO_ROOT, "hammer_link")
BRIDGE_SRC = os.path.join(REPO_ROOT, "bridge", "hammer_bridge.c")
BRIDGE_EXE = os.path.join(ADDON_DIR, "bin", "hammer_bridge.exe")
DIST_DIR = os.path.join(REPO_ROOT, "dist")


def read_versions():
    with open(os.path.join(ADDON_DIR, "__init__.py"), "r", encoding="utf-8") as f:
        init_src = f.read()
    m_ver = re.search(r'"version"\s*:\s*\((\d+),\s*(\d+),\s*(\d+)\)', init_src)
    if not m_ver:
        raise RuntimeError("Could not parse bl_info['version'] in hammer_link/__init__.py")
    init_ver = ".".join(m_ver.groups())

    with open(os.path.join(ADDON_DIR, "blender_manifest.toml"), "r", encoding="utf-8") as f:
        manifest_src = f.read()
    m_man = re.search(r'^version\s*=\s*"([^"]+)"', manifest_src, re.M)
    if not m_man:
        raise RuntimeError("Could not parse version in hammer_link/blender_manifest.toml")
    man_ver = m_man.group(1)

    with open(os.path.join(ADDON_DIR, "context.py"), "r", encoding="utf-8") as f:
        ctx_src = f.read()
    m_ctx = re.search(r"ADDON_VERSION\s*=\s*\((\d+),\s*(\d+),\s*(\d+)\)", ctx_src)
    if not m_ctx:
        raise RuntimeError("Could not parse ADDON_VERSION in hammer_link/context.py")
    ctx_ver = ".".join(m_ctx.groups())

    if len({init_ver, man_ver, ctx_ver}) != 1:
        raise RuntimeError(
            f"Version mismatch: __init__={init_ver}, manifest={man_ver}, context={ctx_ver}"
        )
    changelog_path = os.path.join(REPO_ROOT, "CHANGELOG.md")
    if os.path.isfile(changelog_path):
        with open(changelog_path, "r", encoding="utf-8") as f:
            if not re.search(rf"^##\s+{re.escape(init_ver)}\b", f.read(), re.M):
                raise RuntimeError(
                    f"CHANGELOG.md has no entry for {init_ver}; run scripts/bump_version.py or update CHANGELOG.md"
                )
    return init_ver


def check_case_collisions():
    seen = {}
    for root, dirs, files in os.walk(REPO_ROOT):
        rel_root = os.path.relpath(root, REPO_ROOT)
        if rel_root.startswith(".git") or rel_root.startswith("dist"):
            dirs[:] = []
            continue
        for name in dirs + files:
            key = (rel_root.lower(), name.lower())
            if key in seen:
                raise RuntimeError(
                    f"Case-colliding paths in {rel_root}: {seen[key]!r} vs {name!r}"
                )
            seen[key] = name


def compile_bridge():
    gcc = shutil.which("x86_64-w64-mingw32-gcc")
    if not gcc:
        print("WARN: x86_64-w64-mingw32-gcc not found; skipping hammer_bridge.exe compile")
        return False
    os.makedirs(os.path.dirname(BRIDGE_EXE), exist_ok=True)
    cmd = [
        gcc,
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-s",
        "-o",
        BRIDGE_EXE,
        BRIDGE_SRC,
        "-luser32",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Bridge compile failed:\n{proc.stdout}\n{proc.stderr}")
    print(f"Compiled {os.path.relpath(BRIDGE_EXE, REPO_ROOT)}")
    return True


def verify_syntax():
    proc = subprocess.run(
        [sys.executable, "-m", "compileall", "-q", ADDON_DIR, os.path.join(REPO_ROOT, "tests"), os.path.join(REPO_ROOT, "scripts")],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Bytecode compilation failed:\n{proc.stdout}\n{proc.stderr}")
    print("Python syntax check passed")


def build_zip(version):
    os.makedirs(DIST_DIR, exist_ok=True)
    zip_path = os.path.join(DIST_DIR, f"hammer_link-{version}.zip")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(ADDON_DIR):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            for fn in sorted(files):
                if fn.endswith((".pyc", ".pyo")):
                    continue
                full = os.path.join(root, fn)
                arc = os.path.join("hammer_link", os.path.relpath(full, ADDON_DIR))
                zf.write(full, arc)
    print(f"Packaged {os.path.relpath(zip_path, REPO_ROOT)}")
    return zip_path


def find_blender_addons_dir(blender_ver=""):
    config_root = os.path.expanduser("~/.config/blender")
    if blender_ver:
        return os.path.join(config_root, blender_ver, "scripts", "addons")
    if os.path.isdir(config_root):
        versions = sorted(
            (d for d in os.listdir(config_root) if re.match(r"^\d+\.\d+$", d)),
            key=lambda v: tuple(int(x) for x in v.split(".")),
            reverse=True,
        )
        if versions:
            return os.path.join(config_root, versions[0], "scripts", "addons")
    return os.path.join(config_root, "5.3", "scripts", "addons")


def install_into_blender(symlink=False, enable=True, blender_ver=""):
    addons_dir = find_blender_addons_dir(blender_ver)
    os.makedirs(addons_dir, exist_ok=True)
    target = os.path.join(addons_dir, "hammer_link")

    if os.path.islink(target) or os.path.isfile(target):
        os.unlink(target)
    elif os.path.isdir(target):
        shutil.rmtree(target)

    if symlink:
        os.symlink(ADDON_DIR, target)
        print(f"Symlinked {target} -> {ADDON_DIR}")
    else:
        shutil.copytree(
            ADDON_DIR,
            target,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
        )
        print(f"Installed add-on copy to {target}")

    if enable:
        blender = shutil.which("blender")
        if not blender:
            print("WARN: blender binary not found on PATH; enable hammer_link manually in Preferences")
            return
        expr = (
            "import bpy; "
            "bpy.ops.preferences.addon_enable(module='hammer_link'); "
            "bpy.ops.wm.save_userpref()"
        )
        proc = subprocess.run(
            [blender, "--background", "--python-expr", expr],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Failed enabling add-on in Blender:\n{proc.stdout}\n{proc.stderr}")
        print("Enabled hammer_link in Blender user preferences")


def validate_extension_manifest():
    blender = shutil.which("blender")
    if not blender:
        return
    import tempfile

    env = os.environ.copy()
    with tempfile.TemporaryDirectory() as tmp:
        env["BLENDER_USER_RESOURCES"] = tmp
        proc = subprocess.run(
            [blender, "--command", "extension", "validate", ADDON_DIR],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    if proc.returncode != 0:
        out = (proc.stdout + "\n" + proc.stderr).strip()
        # skip only when blender lacks extension cli (pre-4.2)
        if "unknown argument" in out.lower() or "no module" in out.lower():
            return
        raise RuntimeError(f"Blender extension validation failed:\n{out}")
    print("Blender extension manifest check passed")


def main():
    parser = argparse.ArgumentParser(description="Build and install Hammer Link.")
    parser.add_argument("--check", action="store_true", help="Verify versions, syntax, case collisions, and compile bridge")
    parser.add_argument("--zip", action="store_true", help="Build release zip under dist/")
    parser.add_argument("--install", action="store_true", help="Copy add-on into Blender addons/ and enable it")
    parser.add_argument("--symlink", action="store_true", help="Symlink repo add-on into Blender addons/ and enable it")
    parser.add_argument("--blender-version", default="", help="Target Blender version directory (e.g. 5.3)")
    args = parser.parse_args()

    version = read_versions()
    check_case_collisions()
    verify_syntax()
    validate_extension_manifest()
    compile_bridge()

    if args.zip or (not args.check and not args.install and not args.symlink):
        build_zip(version)
    if args.install or args.symlink:
        install_into_blender(symlink=args.symlink, enable=True, blender_ver=args.blender_version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
