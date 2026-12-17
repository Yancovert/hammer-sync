#!/usr/bin/env python3
"""CLI wrapper for Source compilation (VTF, MDL, VMF->BSP) and Hammer++ launch/setup."""

import argparse
import os
import shutil
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from hammer_link import platform_paths


def _find_tool(tf_dir, name):
    parent = os.path.dirname(tf_dir) if tf_dir else ""
    for base in (parent, tf_dir):
        if not base:
            continue
        for rel in (("bin", "x64", name), ("bin", name)):
            cand = os.path.join(base, *rel)
            if os.path.isfile(cand):
                return cand
    return ""


def cmd_vtf(args):
    vtfcmd = platform_paths.detect_vtfcmd(args.vtfcmd)
    if not vtfcmd:
        raise RuntimeError("VTFCmd.exe not found")
    os.makedirs(args.output, exist_ok=True)
    ctx = platform_paths.detect_wine_context(args.wine_prefix, allow_live_proc=False)
    proc = platform_paths.run_windows_tool(
        vtfcmd,
        [
            "-file",
            args.input,
            "-output",
            args.output,
            "-format",
            args.format,
            "-alphaformat",
            args.alphaformat,
            "-silent",
        ],
        wine_ctx=ctx,
        path_arg_indices=(1, 3),
        timeout=180,
    )
    sys.stdout.write(proc.stdout or "")
    sys.stderr.write(proc.stderr or "")
    return proc.returncode


def cmd_mdl(args):
    tf_dir = platform_paths.detect_tf2_dir(args.game)
    if not tf_dir:
        raise RuntimeError("TF2 game folder (gameinfo.txt) not found")
    studiomdl = platform_paths.detect_studiomdl(tf_dir, args.studiomdl)
    if not studiomdl:
        raise RuntimeError("studiomdl.exe not found")
    ctx = platform_paths.detect_wine_context(args.wine_prefix, allow_live_proc=False)
    proc = platform_paths.run_windows_tool(
        studiomdl,
        ["-nop4", "-game", tf_dir, args.qc],
        wine_ctx=ctx,
        path_arg_indices=(2, 3),
        timeout=600,
    )
    sys.stdout.write(proc.stdout or "")
    sys.stderr.write(proc.stderr or "")
    return proc.returncode


def cmd_map(args):
    tf_dir = platform_paths.detect_tf2_dir(args.game)
    if not tf_dir:
        raise RuntimeError("TF2 game folder (gameinfo.txt) not found")
    vmf_abs = os.path.abspath(args.vmf)
    if not os.path.isfile(vmf_abs):
        raise RuntimeError(f"VMF file not found: {vmf_abs}")

    vbsp = _find_tool(tf_dir, "vbsp.exe")
    vvis = _find_tool(tf_dir, "vvis.exe")
    vrad = _find_tool(tf_dir, "vrad.exe")
    missing = [n for n, p in (("vbsp.exe", vbsp), ("vvis.exe", vvis), ("vrad.exe", vrad)) if not p]
    if missing:
        raise RuntimeError("Missing Source map compilers in TF2 bin/: " + ", ".join(missing))

    ctx = platform_paths.detect_wine_context(args.wine_prefix, allow_live_proc=False)
    stages = [
        (vbsp, ["-game", tf_dir, vmf_abs], (1, 2)),
        (vvis, (["-fast"] if args.fast else []) + ["-game", tf_dir, vmf_abs], (2 if args.fast else 1, 3 if args.fast else 2)),
        (
            vrad,
            (["-fast"] if args.fast else ["-final"] if args.final else []) + ["-game", tf_dir, vmf_abs],
            (2 if (args.fast or args.final) else 1, 3 if (args.fast or args.final) else 2),
        ),
    ]
    for exe, s_args, path_idx in stages:
        print("Running", os.path.basename(exe), "...")
        proc = platform_paths.run_windows_tool(exe, s_args, wine_ctx=ctx, path_arg_indices=path_idx, timeout=1800)
        sys.stdout.write(proc.stdout or "")
        sys.stderr.write(proc.stderr or "")
        if proc.returncode != 0:
            return proc.returncode

    bsp_src = os.path.splitext(vmf_abs)[0] + ".bsp"
    if os.path.isfile(bsp_src) and args.copy_to_maps:
        maps_dir = os.path.join(tf_dir, "maps")
        os.makedirs(maps_dir, exist_ok=True)
        shutil.copy2(bsp_src, os.path.join(maps_dir, os.path.basename(bsp_src)))
        print("Copied BSP to", os.path.join(maps_dir, os.path.basename(bsp_src)))
    return 0


def cmd_setup_hammerpp(args):
    tf_dir = platform_paths.detect_tf2_dir(args.game)
    if not tf_dir:
        raise RuntimeError("TF2 game folder not found. Finish installing TF2 under Proton first.")
    src_base = os.path.expanduser("~/mnt/extra/SourceTools/hammerplusplus_tf2/hammerplusplus_tf2_build8873/bin/x64")
    if not os.path.isdir(src_base):
        raise RuntimeError(f"Hammer++ source directory not found: {src_base}")
    dest_bin = os.path.join(os.path.dirname(tf_dir), "bin", "x64")
    if not os.path.isdir(dest_bin):
        raise RuntimeError(
            f"Expected Windows TF2 bin/x64 directory at {dest_bin}. Make sure Steam TF2 uses Proton Experimental."
        )
    shutil.copytree(src_base, dest_bin, dirs_exist_ok=True)
    print("Installed Hammer++ into", dest_bin)
    return 0


def cmd_hammerpp(args):
    tf_dir = platform_paths.detect_tf2_dir(args.game)
    exe = platform_paths.detect_hammerpp(tf_dir, args.hammerpp)
    if not exe:
        raise RuntimeError("hammerplusplus.exe not found. Run 'setup-hammerpp' after TF2 installs.")
    if os.name == "nt":
        subprocess.Popen([exe], cwd=os.path.dirname(exe), start_new_session=True)
        return 0
    ctx = platform_paths.detect_wine_context(args.wine_prefix, allow_live_proc=False)
    subprocess.Popen(
        [ctx["wine"], exe],
        cwd=os.path.dirname(exe),
        env=platform_paths.build_wine_env(ctx),
        start_new_session=True,
    )
    print("Launched Hammer++ in Wine prefix:", ctx["prefix"])
    return 0


def main():
    parser = argparse.ArgumentParser(description="Compile Source assets/maps and manage Hammer++.")
    parser.add_argument("--game", default="", help="Path to tf/ folder containing gameinfo.txt")
    parser.add_argument("--wine-prefix", default="", help="Wine/Proton prefix path on Linux")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_vtf = sub.add_parser("vtf", help="Convert image to .vtf via VTFCmd.exe")
    p_vtf.add_argument("input")
    p_vtf.add_argument("--output", required=True)
    p_vtf.add_argument("--format", default="dxt1")
    p_vtf.add_argument("--alphaformat", default="dxt5")
    p_vtf.add_argument("--vtfcmd", default="")
    p_vtf.set_defaults(func=cmd_vtf)

    p_mdl = sub.add_parser("mdl", help="Compile .qc to .mdl via studiomdl.exe")
    p_mdl.add_argument("qc")
    p_mdl.add_argument("--studiomdl", default="")
    p_mdl.set_defaults(func=cmd_mdl)

    p_map = sub.add_parser("map", help="Compile .vmf -> .bsp via vbsp/vvis/vrad")
    p_map.add_argument("vmf")
    p_map.add_argument("--fast", action="store_true")
    p_map.add_argument("--final", action="store_true")
    p_map.add_argument("--copy-to-maps", action="store_true")
    p_map.set_defaults(func=cmd_map)

    p_setup = sub.add_parser("setup-hammerpp", help="Install downloaded Hammer++ files into TF2 bin/x64")
    p_setup.set_defaults(func=cmd_setup_hammerpp)

    p_run = sub.add_parser("hammerpp", help="Launch Hammer++ under Wine/Proton")
    p_run.add_argument("--hammerpp", default="")
    p_run.set_defaults(func=cmd_hammerpp)

    args = parser.parse_args()
    try:
        return args.func(args)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
