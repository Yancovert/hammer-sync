"""Shared add-on preferences lookup, path helpers, and tool auto-detection."""

import os
import tempfile

import bpy

from . import platform_paths

ADDON_ID = __package__ or "hammer_link"
ADDON_VERSION = (0, 8, 0)


def addon_prefs(context=None):
    ctx = context or bpy.context
    if ctx is None:
        return None
    try:
        return ctx.preferences.addons[ADDON_ID].preferences
    except KeyError:
        return None


def abs_path(op, path):
    """Resolve a Blender path, rejecting '//' paths before the .blend is saved."""
    if path.startswith("//") and not bpy.data.filepath:
        if op is not None:
            op.report({"ERROR"}, "Save the .blend file first, or use a full path ('//' paths need a saved file)")
        return None
    return bpy.path.abspath(path)


def resolve_work_dir(path):
    """Resolve export work folder, falling back to temp when .blend is unsaved."""
    if path.startswith("//") and not bpy.data.filepath:
        sub = path[2:].strip("/\\") or "hammer_link_export"
        return os.path.join(tempfile.gettempdir(), sub)
    return bpy.path.abspath(path)


def auto_detect_paths(p):
    """Populate missing TF2/VTFCmd/studiomdl/Hammer++/Wine paths in add-on prefs."""
    if p is None:
        return []
    found = []

    cur_vtfcmd = bpy.path.abspath(p.vtfcmd) if p.vtfcmd else ""
    if not cur_vtfcmd or not os.path.isfile(cur_vtfcmd):
        cmd = platform_paths.detect_vtfcmd(cur_vtfcmd, getattr(bpy.app, "binary_path", ""))
        if cmd:
            p.vtfcmd = cmd
            found.append("VTFCmd")

    cur_game = bpy.path.abspath(p.game_dir) if p.game_dir else ""
    tf_dir = platform_paths.detect_tf2_dir(cur_game)
    if tf_dir:
        if not cur_game or not os.path.isfile(os.path.join(cur_game, "gameinfo.txt")):
            p.game_dir = tf_dir
            found.append("TF2 game folder")

        cur_mdl = bpy.path.abspath(p.studiomdl) if p.studiomdl else ""
        if not cur_mdl or not os.path.isfile(cur_mdl):
            mdl = platform_paths.detect_studiomdl(tf_dir, cur_mdl)
            if mdl:
                p.studiomdl = mdl
                found.append("studiomdl")

    cur_hpp = bpy.path.abspath(p.hammerpp) if getattr(p, "hammerpp", "") else ""
    if not cur_hpp or not os.path.isfile(cur_hpp):
        hpp = platform_paths.detect_hammerpp(tf_dir, cur_hpp)
        if hpp:
            p.hammerpp = hpp
            found.append("Hammer++")

    if os.name != "nt" and hasattr(p, "wine_prefix"):
        cur_pfx = bpy.path.abspath(p.wine_prefix) if p.wine_prefix else ""
        if not cur_pfx or not os.path.isdir(cur_pfx):
            ctx = platform_paths.detect_wine_context(cur_pfx)
            if ctx and ctx.get("prefix") and os.path.isdir(ctx["prefix"]):
                p.wine_prefix = ctx["prefix"]
                found.append("Wine prefix")

    return found


def wine_context_from_prefs(context=None):
    if os.name == "nt":
        return None
    p = addon_prefs(context)
    configured = bpy.path.abspath(p.wine_prefix) if (p and getattr(p, "wine_prefix", "")) else ""
    return platform_paths.detect_wine_context(configured_prefix=configured, allow_live_proc=True)
