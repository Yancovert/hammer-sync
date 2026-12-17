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


def main():
    parser = argparse.ArgumentParser(description="Run Hammer Link test suites.")
    parser.add_argument("--no-blender", action="store_true", help="Skip headless Blender smoke tests")
    args = parser.parse_args()

    ok = run_unit_tests()
    if ok:
        ok = run_wine_bridge_smoke()
    if ok and not args.no_blender:
        ok = run_blender_smoke()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
