#!/usr/bin/env python3
"""Run unit tests, Wine bridge checks, and headless Blender integration smoke tests."""

import argparse
import os
import shutil
import subprocess
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run_unit_tests():
    if REPO_ROOT not in sys.path:
        sys.path.insert(0, REPO_ROOT)
    loader = unittest.TestLoader()
    suite = loader.discover(os.path.join(REPO_ROOT, "tests"), pattern="test_*.py", top_level_dir=REPO_ROOT)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return result.wasSuccessful()


def run_wine_bridge_smoke():
    exe = os.path.join(REPO_ROOT, "hammer_link", "bin", "hammer_bridge.exe")
    wine = shutil.which("wine")
    if os.name == "nt" or not wine or not os.path.isfile(exe):
        print("Skipping Wine bridge check (wine or hammer_bridge.exe unavailable)")
        return True
    if REPO_ROOT not in sys.path:
        sys.path.insert(0, REPO_ROOT)
    from hammer_link import platform_paths

    ctx = platform_paths.detect_wine_context(allow_live_proc=False)
    proc = platform_paths.run_windows_tool(exe, ["--ping"], wine_ctx=ctx, timeout=30)
    out = (proc.stdout or "").strip()
    # exit 0 (connected) or exit 2 (no_window) proves the PE binary executed under Wine
    if proc.returncode not in (0, 2) or not (out.startswith("OK") or out.startswith("ERR no_window")):
        print(f"Wine bridge smoke failed: rc={proc.returncode}, out={out!r}, err={proc.stderr!r}")
        return False
    print(f"Wine bridge smoke passed ({out})")
    return True


def run_blender_smoke():
    blender = shutil.which("blender")
    if not blender:
        print("Skipping Blender smoke test (blender not found on PATH)")
        return True
    smoke_script = os.path.join(REPO_ROOT, "tests", "blender_smoke.py")
    proc = subprocess.run(
        [blender, "--background", "--factory-startup", "--python-exit-code", "1", "--python", smoke_script],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0:
        print(proc.stdout)
        print(proc.stderr, file=sys.stderr)
        return False
    for line in proc.stdout.splitlines():
        if line.startswith("BLENDER_SMOKE"):
            print(line)
    return True


def _run_blender_install_mode(blender, zip_path, use_extension=True):
    import tempfile

    if use_extension:
        expr = (
            "import bpy, sys; "
            "bpy.ops.extensions.package_install_files(filepath=sys.argv[-1], repo='user_default', enable_on_install=True); "
            "import bl_ext.user_default.hammer_link.context as hl_ctx; "
            "assert hl_ctx.addon_prefs(bpy.context) is not None; "
            "bpy.ops.preferences.addon_disable(module=hl_ctx.ADDON_ID); "
            "bpy.ops.preferences.addon_enable(module=hl_ctx.ADDON_ID); "
            "print('EXT_OK')"
        )
    else:
        expr = (
            "import bpy, sys; "
            "bpy.ops.preferences.addon_install(filepath=sys.argv[-1], overwrite=True); "
            "bpy.ops.preferences.addon_enable(module='hammer_link'); "
            "import hammer_link.context as hl_ctx; "
            "assert hl_ctx.addon_prefs(bpy.context) is not None; "
            "print('LEGACY_OK')"
        )

    with tempfile.TemporaryDirectory() as tmp:
        env = os.environ.copy()
        env["BLENDER_USER_RESOURCES"] = tmp
        proc = subprocess.run(
            [blender, "--background", "--factory-startup", "--python-exit-code", "1", "--python-expr", expr, "--", zip_path],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
    if proc.returncode != 0:
        print(proc.stdout)
        print(proc.stderr, file=sys.stderr)
        return False
    return True


def run_blender_package_smoke():
    blender = shutil.which("blender")
    if not blender:
        return True
    import zipfile

    dist_dir = os.path.join(REPO_ROOT, "dist")
    zips = sorted(f for f in os.listdir(dist_dir) if f.endswith(".zip") and f.startswith("hammer_link-")) if os.path.isdir(dist_dir) else []
    if not zips:
        from scripts import build

        ver = build.read_versions()
        zip_path = build.build_zip(ver)
    else:
        zip_path = os.path.join(dist_dir, zips[-1])

    if not _run_blender_install_mode(blender, zip_path, use_extension=True):
        return False
    if not _run_blender_install_mode(blender, zip_path, use_extension=False):
        return False

    # also verify github source archive layout (hammer-sync-main/hammer_link/...) installs cleanly
    import tempfile

    addon_dir = os.path.join(REPO_ROOT, "hammer_link")
    with tempfile.TemporaryDirectory() as tmp:
        src_zip = os.path.join(tmp, "hammer-sync-main.zip")
        with zipfile.ZipFile(src_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for root, dirs, files in os.walk(addon_dir):
                dirs[:] = sorted(d for d in dirs if d != "__pycache__")
                for fn in sorted(files):
                    if fn.endswith((".pyc", ".pyo", ".exe")):
                        continue
                    full = os.path.join(root, fn)
                    arc = os.path.join("hammer-sync-main", "hammer_link", os.path.relpath(full, addon_dir))
                    zf.write(full, arc)
        if not _run_blender_install_mode(blender, src_zip, use_extension=True):
            return False

    print("BLENDER_PACKAGE_SMOKE PASSED")
    return True


def main():
    parser = argparse.ArgumentParser(description="Run Hammer Link test suites.")
    parser.add_argument("--no-blender", action="store_true", help="Skip headless Blender smoke tests")
    args = parser.parse_args()

    ok = run_unit_tests()
    if ok:
        ok = run_wine_bridge_smoke()
    if ok and not args.no_blender:
        ok = run_blender_smoke()
    if ok and not args.no_blender:
        ok = run_blender_package_smoke()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
