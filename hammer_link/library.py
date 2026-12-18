"""Prop model .blend library scanner and VMF empty placement."""

import difflib
import os
import re

import bpy

from . import context as hl_ctx

_LIB_CACHE = {
    "key": None,
    "index": {},
    "dups": set(),
    "files": 0,
    "per_file": [],
    "norm": {},
    "status": "",
}
_SUFFIX_RE = re.compile(r"(?:_lod\d+|_ref|\.mdl|\.\d{3})+$", re.IGNORECASE)


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _candidate_norms(name):
    low = name.lower()
    stripped = _SUFFIX_RE.sub("", low)
    out = [_norm(low)]
    ns = _norm(stripped)
    if ns and ns not in out:
        out.append(ns)
    return [k for k in out if k]


def library_summary():
    return {
        "files": _LIB_CACHE.get("files", 0),
        "count": len(_LIB_CACHE.get("index", {})),
        "status": _LIB_CACHE.get("status", ""),
    }


def library_index(p, force=False, assets_only=False):
    root = bpy.path.abspath(p.model_lib)
    filt = p.model_filter.strip().lower()
    key = (root, filt, bool(assets_only))
    if not force and _LIB_CACHE["key"] == key:
        return _LIB_CACHE

    index, dups, nfiles, per_file = {}, set(), 0, []
    for dirpath, _dirs, files in os.walk(root):
        for fn in sorted(files):
            full = os.path.join(dirpath, fn)
            if not fn.lower().endswith(".blend") or (filt and filt not in full.lower()):
                continue
            try:
                try:
                    ctx = bpy.data.libraries.load(full, link=False, assets_only=assets_only)
                except TypeError:
                    ctx = bpy.data.libraries.load(full, link=False)
                with ctx as (data_from, _data_to):
                    found = (
                        ("collection", list(data_from.collections)),
                        ("object", list(data_from.objects)),
                    )
            except Exception:
                continue
            nfiles += 1
            total_items = sum(len(n) for _k, n in found)
            per_file.append((os.path.relpath(full, root), total_items))
            for kind, names in found:
                for nm in names:
                    low = nm.lower()
                    if low in index and index[low][0] != full:
                        dups.add(low)
                    index.setdefault(low, (full, kind, nm))
            # if a .blend contains a single prop under a generic name like Cube/Mesh, alias the file stem
            file_stem = os.path.splitext(fn)[0].lower()
            if file_stem not in index:
                fallback_kind, fallback_names = found[0] if found[0][1] else found[1]
                if len(fallback_names) == 1:
                    index.setdefault(file_stem, (full, fallback_kind, fallback_names[0]))

    norm = {}
    for low in index:
        for nk in _candidate_norms(low):
            norm.setdefault(nk, low)
    status = "Indexed %d entries across %d .blend file%s" % (
        len(index),
        nfiles,
        "" if nfiles == 1 else "s",
    )
    _LIB_CACHE.update(key=key, index=index, dups=dups, files=nfiles, per_file=per_file, norm=norm, status=status)
    return _LIB_CACHE


def lookup(cache, key):
    index = cache["index"]
    if key in index:
        return index[key]
    nk = _norm(key)
    norm = cache["norm"]
    if nk in norm:
        return index[norm[nk]]
    if len(nk) >= 5:
        hits = [n for n in norm if n.endswith(nk)]
        if hits:
            return index[norm[min(hits, key=len)]]
    return None


def _write_report(cache, missing):
    txt = bpy.data.texts.get("HammerLink_model_report") or bpy.data.texts.new("HammerLink_model_report")
    txt.clear()
    names = sorted(cache["index"])
    lines = [
        "Model names from the map that were not found in the library",
        "",
        "Library files scanned (%d):" % len(cache["per_file"]),
    ]
    lines += ["  %5d  %s" % (n, rel) for rel, n in cache["per_file"]]
    lines += [
        "",
        "Sample names in the library:",
        "  " + ", ".join(names[:25]),
        "",
        "Missing (closest library names in brackets, first 40 only):",
    ]
    for i, (_key, model) in enumerate(sorted(missing.items())):
        close = difflib.get_close_matches(_key, names, n=3, cutoff=0.7) if i < 40 else []
        lines.append("  %s%s" % (model, ("   [" + ", ".join(close) + "]") if close else ""))
    txt.write("\n".join(lines) + "\n")


def _model_key(model):
    base = os.path.basename(model.replace("\\", "/"))
    return os.path.splitext(base)[0].lower()


def _append(entry):
    blend, kind, name = entry
    with bpy.data.libraries.load(blend, link=False) as (_df, data_to):
        if kind == "collection":
            data_to.collections = [name]
        else:
            data_to.objects = [name]
    got = data_to.collections if kind == "collection" else data_to.objects
    return got[0] if got else None


def place_models(op, context):
    s = context.scene.hammerlink
    p = hl_ctx.addon_prefs(context)
    if p is None or not p.model_lib or not os.path.isdir(bpy.path.abspath(p.model_lib)):
        op.report({"ERROR"}, "Set the model library folder first")
        return {"CANCELLED"}
    assets_only = not getattr(s, "scan_non_assets", False)
    cache = library_index(p, assets_only=assets_only)
    if not cache["index"] and assets_only:
        cache = library_index(p, force=True, assets_only=False)
    if not cache["index"]:
        op.report({"WARNING"}, "No models found in the library folder")
        return {"CANCELLED"}

    templates, placed, missing = {}, 0, {}
    ms = s.model_scale
    hl_scale = context.scene.get("hammerlink_scale", 1.0)
    for obj in list(bpy.data.objects):
        model = obj.get("model")
        if (
            obj.type != "EMPTY"
            or not model
            or not obj.get("classname")
            or obj.get("hl_placed")
            or not any(c.name.startswith("VMF_") for c in obj.users_collection)
        ):
            continue
        key = _model_key(model)
        entry = lookup(cache, key)
        if entry is None:
            missing[key] = model
            continue
        if key not in templates:
            templates[key] = _append(entry)
        tmpl = templates[key]
        if tmpl is None:
            missing[key] = model
            continue
        if isinstance(tmpl, bpy.types.Collection):
            obj.instance_type = "COLLECTION"
            obj.instance_collection = tmpl
            obj.scale = (ms, ms, ms)
        else:
            inst = tmpl.copy()
            inst.parent = obj
            inst.location = (0.0, 0.0, 0.0)
            inst.rotation_euler = (0.0, 0.0, 0.0)
            inst.scale = tuple(c * ms for c in tmpl.scale)
            obj.users_collection[0].objects.link(inst)
        obj.empty_display_type = "PLAIN_AXES"
        obj.empty_display_size = 8 * hl_scale
        obj.show_name = False
        obj["hl_placed"] = True
        placed += 1

    msg = "Placed %d props (%d different models); %d model names not found" % (
        placed,
        len(templates),
        len(missing),
    )
    if cache["dups"]:
        msg += "; %d names exist in several files (first one used, try the file filter)" % len(cache["dups"])
    if missing:
        _write_report(cache, missing)
        msg += ". Details in 'HammerLink_model_report' (Text Editor)"
        if placed == 0:
            msg += ". Nothing matched; check the library folder or toggle 'Include non-asset objects'"
    _LIB_CACHE["status"] = msg
    op.report({"INFO"}, msg)
    return {"FINISHED"}
