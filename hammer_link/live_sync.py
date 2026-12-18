"""Live Hammer++ synchronization, brush instance sync, and two-way VMF watcher."""

import json
import math
import os
import time
import uuid

import bpy

from . import bridge_client
from . import brush_sync
from . import context as hl_ctx
from . import platform_paths
from . import vmf
from . import vpk

_SYNC_IN_PROGRESS = False
_TIMER_SCHEDULED = False
_WATCH_RUNNING = False
_LAST_CHANGE_TS = 0.0

_WATCH_STATE = {
    "path": "",
    "mtime_ns": 0,
    "solid_sig": None,
    "disk_ids": set(),
}

_LIVE_UI_STATE = {
    "status": "Idle",
    "last_sync": "",
    "connected": False,
    "uncompiled": [],
    "brushes_dirty": False,
    "brush_warnings": [],
}


def get_live_ui_state():
    return {
        "status": _LIVE_UI_STATE["status"],
        "last_sync": _LIVE_UI_STATE["last_sync"],
        "connected": _LIVE_UI_STATE["connected"],
        "uncompiled": list(_LIVE_UI_STATE["uncompiled"]),
        "brushes_dirty": _LIVE_UI_STATE["brushes_dirty"],
        "brush_warnings": list(_LIVE_UI_STATE["brush_warnings"]),
    }


def set_live_ui_state(**kwargs):
    for key, val in kwargs.items():
        if val is not None and key in _LIVE_UI_STATE:
            _LIVE_UI_STATE[key] = val


def is_syncable_object(obj):
    if obj is None:
        return False
    return bool(obj.get("hl_model") or obj.get("hl_classname"))


def _load_registry(scene):
    raw = scene.get("hammerlink_registry", "")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _save_registry(scene, registry):
    scene["hammerlink_registry"] = json.dumps(registry, separators=(",", ":"), sort_keys=True)


def _dedupe_scene_prop_ids(scene):
    """Give Shift+D duplicated objects their own hammerlink_prop_id so they never collide."""
    global _SYNC_IN_PROGRESS
    seen = set()
    fixed = 0
    was_syncing = _SYNC_IN_PROGRESS
    _SYNC_IN_PROGRESS = True
    try:
        for obj in scene.objects:
            if not is_syncable_object(obj):
                continue
            pid = obj.get("hammerlink_prop_id")
            if not pid:
                continue
            pid_str = str(pid)
            if pid_str in seen:
                new_pid = uuid.uuid4().hex
                obj["hammerlink_prop_id"] = new_pid
                for stale in ("hammerlink_live_id", "hammerlink_live_origin", "hammerlink_live_class"):
                    if stale in obj:
                        del obj[stale]
                seen.add(new_pid)
                fixed += 1
            else:
                seen.add(pid_str)
    finally:
        _SYNC_IN_PROGRESS = was_syncing
    return fixed


def reset_sync_cache(context, report=None, interactive=True):
    """Clear the cached live-sync registry and force a clean sync against Hammer++."""
    scene = context.scene
    _save_registry(scene, {})
    for obj in scene.objects:
        for stale in ("hammerlink_live_id", "hammerlink_live_origin", "hammerlink_live_class"):
            if stale in obj:
                del obj[stale]
    return sync_scene(context, sync_all=True, report=report, interactive=interactive)


def _extract_light_kv(obj):
    light = getattr(obj, "data", None)
    if light is None or obj.type != "LIGHT":
        return {}
    r = max(0, min(255, int(round(light.color[0] * 255.0))))
    g = max(0, min(255, int(round(light.color[1] * 255.0))))
    b = max(0, min(255, int(round(light.color[2] * 255.0))))
    brightness = max(1, int(round(float(getattr(light, "energy", 100.0)) * 2.0)))
    kv = {"_light": "%d %d %d %d" % (r, g, b, brightness)}
    if light.type == "SPOT":
        outer = max(1, min(90, int(round(math.degrees(light.spot_size) * 0.5))))
        inner = max(1, min(outer, int(round(outer * (1.0 - float(light.spot_blend))))))
        kv["_cone"] = str(outer)
        kv["_inner_cone"] = str(inner)
    return kv


def extract_entity_payload(obj, settings, inv_scale):
    """Build a Hammer entity payload dict from a syncable Blender object."""
    prop_id = obj.get("hammerlink_prop_id")
    if not prop_id:
        prop_id = uuid.uuid4().hex
        obj["hammerlink_prop_id"] = prop_id

    model = str(obj["hl_model"]).strip() if obj.get("hl_model") else ""
    explicit_cls = str(obj["hl_classname"]).strip() if obj.get("hl_classname") else ""
    classname = explicit_cls or settings.prop_class

    m = obj.matrix_world
    _loc, rot_q, _scl = m.decompose()
    e = rot_q.to_euler("XYZ")
    origin = tuple(c * inv_scale for c in m.translation)
    angles = vmf.blender_rad_to_source_angles((e.x, e.y, e.z), apply_model_offset=bool(model))

    extra_kv = {}
    if obj.type == "LIGHT":
        extra_kv.update(_extract_light_kv(obj))
    if getattr(obj, "hl_model", None) or obj.get("hl_model"):
        if hasattr(obj, "hl_skin") and ("skin" not in obj or int(obj.hl_skin) != 0):
            extra_kv["skin"] = str(max(0, int(obj.hl_skin)))
        elif obj.get("skin") not in (None, ""):
            extra_kv["skin"] = str(obj["skin"])
    elif obj.get("skin") not in (None, ""):
        extra_kv["skin"] = str(obj["skin"])
    for key in obj.keys():
        if key.startswith("hl_kv_") and len(key) > 6:
            val = obj.get(key)
            if val is not None:
                extra_kv[key[6:]] = str(val)

    return {
        "obj": obj,
        "label": obj.name,
        "prop_id": str(prop_id),
        "classname": classname,
        "origin": origin,
        "angles": angles,
        "model": model,
        "extra_kv": extra_kv,
    }


def _resolved_game_dir(context):
    p = hl_ctx.addon_prefs(context)
    if not p or not p.game_dir:
        return ""
    game_dir = os.path.normpath(bpy.path.abspath(p.game_dir))
    return game_dir if os.path.isfile(os.path.join(game_dir, "gameinfo.txt")) else ""


def is_object_uncompiled(obj, context):
    """Return True if obj uses a custom hl_model path not yet compiled in game_dir."""
    if obj is None or not obj.get("hl_model"):
        return False
    game_dir = _resolved_game_dir(context)
    if not game_dir:
        return False
    return not vpk.model_exists_in_game(str(obj["hl_model"]), game_dir)


def collect_sync_entities(context, selected_only=False):
    scene = context.scene
    settings = scene.hammerlink
    _dedupe_scene_prop_ids(scene)
    inv_scale = 1.0 / scene.get("hammerlink_scale", 1.0)
    game_dir = _resolved_game_dir(context)
    source = getattr(context, "selected_objects", ()) if selected_only else scene.objects
    seen = set()
    entities = []
    uncompiled = []
    for obj in source:
        if obj.name in seen or not is_syncable_object(obj):
            continue
        seen.add(obj.name)
        payload = extract_entity_payload(obj, settings, inv_scale)
        model = payload["model"]
        if (
            model
            and not settings.sync_uncompiled_props
            and game_dir
            and not vpk.model_exists_in_game(model, game_dir)
        ):
            uncompiled.append(obj.name)
            continue
        entities.append(payload)
    return entities, uncompiled


def refresh_live_map_state(settings, scene):
    path = scene.get("hammerlink_path", "")
    if not path:
        return {}, None
    abs_vmf = bpy.path.abspath(path)
    if not os.path.isfile(abs_vmf):
        return {}, None
    stem = os.path.splitext(os.path.basename(abs_vmf))[0]
    settings.bridge_map_name = stem
    by_targetname, map_version = vmf.read_live_map_entities(abs_vmf)
    if map_version is not None:
        settings.bridge_map_version = max(0, map_version)
    return by_targetname, map_version


def seed_watch_baseline(filepath):
    """Record disk mtime, solid signature, and tracked IDs for two-way VMF watching."""
    if not filepath:
        return
    abs_vmf = bpy.path.abspath(filepath)
    if not os.path.isfile(abs_vmf):
        return
    try:
        st = os.stat(abs_vmf)
        by_targetname, _ver = vmf.read_live_map_entities(abs_vmf)
        solid_sig = vmf.world_solid_signature(abs_vmf)
    except OSError:
        return
    _WATCH_STATE["path"] = abs_vmf
    _WATCH_STATE["mtime_ns"] = st.st_mtime_ns
    _WATCH_STATE["solid_sig"] = solid_sig
    _WATCH_STATE["disk_ids"] = {t[len(vmf.HL_PREFIX):] for t in by_targetname if t.startswith(vmf.HL_PREFIX)}
    set_live_ui_state(brushes_dirty=False)


def _brush_instance_entity(context, brush_path):
    abs_vmf = bpy.path.abspath(context.scene.get("hammerlink_path", "")) if context.scene.get("hammerlink_path") else ""
    rel_file = brush_path
    if abs_vmf:
        try:
            rel_file = os.path.relpath(brush_path, os.path.dirname(abs_vmf))
        except ValueError:
            rel_file = brush_path
    rel_file = rel_file.replace("\\", "/")
    return {
        "obj": None,
        "label": "Brush Instance",
        "prop_id": vmf.BRUSH_INSTANCE_ID,
        "classname": "func_instance",
        "origin": (0.0, 0.0, 0.0),
        "angles": (0.0, 0.0, 0.0),
        "model": "",
        "extra_kv": {"file": rel_file},
    }


def sync_scene(context, sync_all=False, report=None, interactive=True, include_brushes=True):
    """Synchronize tagged Blender props, entities, and brush instances to Hammer++."""
    global _SYNC_IN_PROGRESS
    scene = context.scene
    settings = scene.hammerlink

    _SYNC_IN_PROGRESS = True
    try:
        vl = getattr(context, "view_layer", None)
        if vl is not None:
            vl.update()

        entities, uncompiled = collect_sync_entities(context, selected_only=not sync_all)
        set_live_ui_state(uncompiled=uncompiled)

        registry = _load_registry(scene)
        brush_count = 0
        brush_path = ""
        brush_warnings = []
        if include_brushes and settings.auto_brush_instance:
            brush_count, brush_path, brush_warnings, brush_err = brush_sync.export_brush_instance(context)
            set_live_ui_state(brush_warnings=brush_warnings)
            if brush_err:
                set_live_ui_state(status=brush_err[:96])
                if interactive and report:
                    report({"ERROR"}, brush_err)
                return False, brush_err
            if brush_count > 0 and brush_path and settings.send_mode == "LIVE":
                entities.append(_brush_instance_entity(context, brush_path))

        present_all = {
            str(o.get("hammerlink_prop_id"))
            for o in scene.objects
            if is_syncable_object(o) and o.get("hammerlink_prop_id")
        }
        if brush_count > 0 and settings.auto_brush_instance:
            present_all.add(vmf.BRUSH_INSTANCE_ID)
        deletions = [pid for pid in registry if pid not in present_all] if sync_all else []

        if not entities and not deletions:
            if uncompiled:
                msg = "%d uncompiled prop(s) waiting for Compile & Sync" % len(uncompiled)
                set_live_ui_state(status=msg)
                if interactive and report:
                    report({"WARNING"}, msg)
                return False, msg
            if interactive and report:
                report({"ERROR"}, "No tagged props, entities, or brush blockouts found")
            set_live_ui_state(status="No tagged entities in scene")
            return False, "No tagged entities"

        if settings.send_mode == "LIVE":
            if not settings.bridge_map_name:
                imported_path = scene.get("hammerlink_path", "")
                if imported_path:
                    settings.bridge_map_name = os.path.splitext(os.path.basename(imported_path))[0]
            saved_entities, saved_version = refresh_live_map_state(settings, scene)
            wine_ctx = hl_ctx.wine_context_from_prefs(context)
            try:
                updated, deleted, new_registry, errors = bridge_client.apply_live_sync_batch(
                    settings.bridge_map_name.strip(),
                    saved_version,
                    entities,
                    saved_entities,
                    registry,
                    deletions=deletions,
                    wine_ctx=wine_ctx,
                )
            except Exception as exc:
                msg = str(exc)
                set_live_ui_state(status=msg[:96], connected=("Could not find Hammer++" not in msg))
                if interactive and report:
                    report({"ERROR"}, "Live sync: " + msg)
                return False, msg

            _save_registry(scene, new_registry)
            for ent in entities:
                pid = ent["prop_id"]
                obj = ent.get("obj")
                if obj is not None and pid in new_registry:
                    rec = new_registry[pid]
                    obj["hammerlink_live_origin"] = list(rec["origin"])
                    obj["hammerlink_live_class"] = rec["classname"]
                    obj["hammerlink_live_id"] = pid

            stamp = time.strftime("%H:%M:%S")
            if errors:
                summary = "%d updated, %d deleted; issues: %s" % (updated, deleted, "; ".join(errors))
                set_live_ui_state(status=summary[:96], last_sync=stamp, connected=True)
                if interactive and report:
                    report({"ERROR"}, "Live sync: " + summary)
                return False, summary

            if updated == 0 and deleted == 0:
                status_msg = "In sync"
                if uncompiled:
                    status_msg += " (%d uncompiled)" % len(uncompiled)
                set_live_ui_state(status=status_msg, connected=True)
                if interactive and report:
                    report({"INFO"}, "Hammer++ is already up to date")
                return True, status_msg

            summary = "Live-synced %d updated, %d deleted" % (updated, deleted)
            if brush_count:
                summary += " (%d brush solids)" % brush_count
            if uncompiled:
                summary += " (%d uncompiled skipped)" % len(uncompiled)
            set_live_ui_state(status=summary[:96], last_sync=stamp, connected=True)
            if interactive and report:
                report({"INFO"}, summary)
            return True, summary

        # INSTANCE fallback for props/entities
        imported = scene.get("hammerlink_path", "")
        target = hl_ctx.resolve_work_dir(settings.instance_file)
        if imported and os.path.normcase(os.path.realpath(os.path.abspath(target))) == os.path.normcase(
            os.path.realpath(os.path.abspath(imported))
        ):
            msg = "Safety stop: instance output points at your imported map; choose a separate filename."
            if interactive and report:
                report({"ERROR"}, msg)
            return False, msg

        err = vmf.write_instance_file(
            target,
            [
                (e["model"], e["origin"], e["angles"], e["prop_id"], e["classname"], e["extra_kv"])
                for e in entities
            ],
            settings.prop_class,
        )
        if err:
            if interactive and report:
                report({"ERROR"}, err)
            return False, err

        action = "Synced all" if sync_all else "Synced selected"
        summary = "%s: %d entity/prop(s) written to %s" % (action, len(entities), target)
        set_live_ui_state(status=summary[:96], last_sync=time.strftime("%H:%M:%S"))
        if interactive and report:
            report({"INFO"}, summary)
        return True, summary
    finally:
        _SYNC_IN_PROGRESS = False


def force_refresh_model_in_hammer(context, obj):
    """Toggle a synced prop's model keyvalue in Hammer++ so a recompiled .mdl reloads."""
    scene = context.scene
    settings = scene.hammerlink
    if settings.send_mode != "LIVE" or obj is None or not obj.get("hl_model"):
        return
    prop_id = obj.get("hammerlink_prop_id")
    registry = _load_registry(scene)
    if not prop_id or str(prop_id) not in registry:
        return
    if os.name != "nt" and platform_paths.detect_running_hammer_env() is None:
        return
    rec = registry[str(prop_id)]
    saved_entities, saved_version = refresh_live_map_state(settings, scene)
    if saved_version is None or not settings.bridge_map_name:
        return
    targetname = vmf.HL_PREFIX + str(prop_id)
    matches = saved_entities.get(targetname, [])
    lookup_org = tuple(matches[0]["origin"]) if len(matches) == 1 else tuple(rec["origin"])
    cls = rec["classname"]
    model = str(obj["hl_model"])
    wine_ctx = hl_ctx.wine_context_from_prefs(context)

    sess = bridge_client.open_session(wine_ctx=wine_ctx)
    session_open = False
    try:
        ok, _m = sess.ping()
        if not ok:
            return
        ok, _m = sess.send("session_begin %s %d" % (settings.bridge_map_name.strip(), int(saved_version)))
        if not ok:
            return
        session_open = True
        sess.send(bridge_client.format_kv_command(cls, lookup_org, "model", ""))
        sess.send(bridge_client.format_kv_command(cls, lookup_org, "model", model))
    finally:
        if session_open:
            sess.send("session_end")
        sess.close()


def tag_selected_objects(context, mode="AUTO", classname="prop_static", model_path=""):
    """Tag selected objects so live sync tracks them as Hammer props, entities, or brushes."""
    global _SYNC_IN_PROGRESS
    tagged = 0
    _SYNC_IN_PROGRESS = True
    try:
        for obj in getattr(context, "selected_objects", ()):
            if mode == "BRUSH":
                if obj.type == "MESH":
                    obj["hl_brush"] = True
                    tagged += 1
                continue
            if not obj.get("hammerlink_prop_id"):
                obj["hammerlink_prop_id"] = uuid.uuid4().hex
            if mode == "PROP" or (mode == "AUTO" and obj.type == "MESH"):
                if model_path:
                    obj["hl_model"] = model_path
                elif not obj.get("hl_model"):
                    safe_name = obj.name.lower().replace(" ", "_")
                    obj["hl_model"] = "models/custom/%s.mdl" % safe_name
                if classname:
                    obj["hl_classname"] = classname
            elif mode == "LIGHT" or (mode == "AUTO" and obj.type == "LIGHT"):
                light = getattr(obj, "data", None)
                cls = "light_spot" if (light and light.type == "SPOT") else "light"
                obj["hl_classname"] = cls
            else:
                obj["hl_classname"] = classname or (obj.get("classname") or "info_target")
                if obj.get("model") and not obj.get("hl_model"):
                    obj["hl_model"] = str(obj["model"])
            tagged += 1
    finally:
        _SYNC_IN_PROGRESS = False
    return tagged


def _reconcile_from_disk(context):
    """Pull updated Hammer++ transforms, deletions, and mapversion after disk VMF save."""
    global _SYNC_IN_PROGRESS
    scene = context.scene
    settings = scene.hammerlink
    path = scene.get("hammerlink_path", "")
    if not path:
        return
    abs_vmf = bpy.path.abspath(path)
    if not os.path.isfile(abs_vmf):
        return
    try:
        st = os.stat(abs_vmf)
    except OSError:
        return

    if abs_vmf == _WATCH_STATE["path"] and st.st_mtime_ns == _WATCH_STATE["mtime_ns"]:
        return

    try:
        saved_entities, map_version = vmf.read_live_map_entities(abs_vmf)
        solid_sig = vmf.world_solid_signature(abs_vmf)
    except OSError:
        return

    _SYNC_IN_PROGRESS = True
    pulled = 0
    removed = 0
    try:
        if map_version is not None:
            settings.bridge_map_version = max(0, map_version)

        scale = float(scene.get("hammerlink_scale", 1.0))
        registry = _load_registry(scene)
        new_disk_ids = {t[len(vmf.HL_PREFIX):] for t in saved_entities if t.startswith(vmf.HL_PREFIX)}
        prev_disk_ids = _WATCH_STATE["disk_ids"] if abs_vmf == _WATCH_STATE["path"] else set()

        for obj in list(scene.objects):
            if not is_syncable_object(obj):
                continue
            pid = str(obj.get("hammerlink_prop_id") or "")
            if not pid:
                continue
            matches = saved_entities.get(vmf.HL_PREFIX + pid, [])
            if len(matches) == 1:
                disk = matches[0]
                rec = registry.get(pid, {})
                disk_org = tuple(round(float(v), 4) for v in disk["origin"])
                disk_ang = tuple(round(float(v), 4) for v in disk["angles"])
                rec_org = tuple(round(float(v), 4) for v in rec.get("origin", ()))
                rec_ang = tuple(round(float(v), 4) for v in rec.get("angles", ()))
                if disk_org != rec_org or disk_ang != rec_ang:
                    obj.location = tuple(c * scale for c in disk["origin"])
                    obj.rotation_euler = vmf.source_angles_to_blender_rad(
                        disk["angles"], apply_model_offset=bool(obj.get("hl_model"))
                    )
                    registry[pid] = {
                        "classname": disk["classname"] or rec.get("classname", settings.prop_class),
                        "origin": [float(vmf.fmt_num(v)) for v in disk["origin"]],
                        "angles": [float(vmf.fmt_num(v)) for v in disk["angles"]],
                        "model": disk["model"] or rec.get("model", ""),
                        "extra_kv": rec.get("extra_kv", {}),
                        "targetname_set": True,
                    }
                    pulled += 1
            elif pid in prev_disk_ids and pid not in new_disk_ids:
                registry.pop(pid, None)
                bpy.data.objects.remove(obj, do_unlink=True)
                removed += 1

        _save_registry(scene, registry)
        brushes_changed = (
            abs_vmf == _WATCH_STATE["path"]
            and _WATCH_STATE["solid_sig"] is not None
            and solid_sig != _WATCH_STATE["solid_sig"]
        )
        _WATCH_STATE["path"] = abs_vmf
        _WATCH_STATE["mtime_ns"] = st.st_mtime_ns
        _WATCH_STATE["solid_sig"] = solid_sig
        _WATCH_STATE["disk_ids"] = new_disk_ids

        if brushes_changed:
            if settings.auto_reload_brushes:
                bpy.ops.hammerlink.reload()
                set_live_ui_state(brushes_dirty=False, status="Reloaded VMF from Hammer++ save")
            else:
                set_live_ui_state(brushes_dirty=True, status="Map brushes changed - click Reload VMF")
        elif pulled or removed:
            set_live_ui_state(
                status="Pulled %d moved, %d deleted from VMF" % (pulled, removed),
                last_sync=time.strftime("%H:%M:%S"),
            )
    finally:
        _SYNC_IN_PROGRESS = False


def _watch_vmf_tick():
    global _WATCH_RUNNING
    ctx = getattr(bpy, "context", None)
    scene = getattr(ctx, "scene", None) if ctx else None
    if scene is None:
        _WATCH_RUNNING = False
        return None
    settings = getattr(scene, "hammerlink", None)
    if settings is None or not settings.watch_vmf:
        _WATCH_RUNNING = False
        return None
    if not _SYNC_IN_PROGRESS and scene.get("hammerlink_path"):
        _reconcile_from_disk(ctx)
    return 1.0


def ensure_vmf_watcher(context=None):
    global _WATCH_RUNNING
    if _WATCH_RUNNING:
        return
    ctx = context or getattr(bpy, "context", None)
    scene = getattr(ctx, "scene", None) if ctx else None
    settings = getattr(scene, "hammerlink", None) if scene else None
    if settings is not None and settings.watch_vmf:
        _WATCH_RUNNING = True
        bpy.app.timers.register(_watch_vmf_tick, first_interval=1.0)


def _flush_auto_sync():
    global _TIMER_SCHEDULED
    ctx = getattr(bpy, "context", None)
    scene = getattr(ctx, "scene", None) if ctx else None
    if scene is None:
        _TIMER_SCHEDULED = False
        return None
    settings = getattr(scene, "hammerlink", None)
    if settings is None or not settings.auto_live_sync or settings.send_mode != "LIVE":
        _TIMER_SCHEDULED = False
        return None

    elapsed = time.monotonic() - _LAST_CHANGE_TS
    wait = max(0.05, float(settings.live_debounce)) - elapsed
    if wait > 0.01:
        return wait

    _TIMER_SCHEDULED = False
    if os.name != "nt" and platform_paths.detect_running_hammer_env() is None:
        set_live_ui_state(status="Waiting for Hammer++ (not running)", connected=False)
        return None
    sync_scene(ctx, sync_all=True, report=None, interactive=False)
    for window in getattr(ctx.window_manager, "windows", ()):
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()
    return None


def schedule_auto_sync(debounce_seconds=0.25):
    global _TIMER_SCHEDULED, _LAST_CHANGE_TS
    _LAST_CHANGE_TS = time.monotonic()
    if not _TIMER_SCHEDULED:
        _TIMER_SCHEDULED = True
        bpy.app.timers.register(_flush_auto_sync, first_interval=max(0.05, float(debounce_seconds)))


@bpy.app.handlers.persistent
def on_depsgraph_update(scene, depsgraph):
    if _SYNC_IN_PROGRESS or scene is None:
        return
    settings = getattr(scene, "hammerlink", None)
    if settings is None:
        return
    if settings.watch_vmf and scene.get("hammerlink_path"):
        ensure_vmf_watcher()
    if not settings.auto_live_sync or settings.send_mode != "LIVE":
        return

    relevant = False
    for update in depsgraph.updates:
        uid = update.id
        if isinstance(uid, bpy.types.Object):
            if is_syncable_object(uid) or brush_sync.is_brush_object(uid):
                relevant = True
                break
        elif isinstance(uid, (bpy.types.Collection, bpy.types.Light, bpy.types.Mesh)):
            if any(is_syncable_object(o) or brush_sync.is_brush_object(o) for o in scene.objects):
                relevant = True
                break

    if not relevant:
        registry = _load_registry(scene)
        if registry:
            present = {
                str(o.get("hammerlink_prop_id"))
                for o in scene.objects
                if is_syncable_object(o) and o.get("hammerlink_prop_id")
            }
            if any(pid not in present and pid != vmf.BRUSH_INSTANCE_ID for pid in registry):
                relevant = True

    if relevant:
        schedule_auto_sync(settings.live_debounce)


@bpy.app.handlers.persistent
def on_save_post(_dummy):
    ctx = getattr(bpy, "context", None)
    scene = getattr(ctx, "scene", None) if ctx else None
    if scene is None:
        return
    settings = getattr(scene, "hammerlink", None)
    if settings and settings.auto_brush_instance and any(brush_sync.is_brush_object(o) for o in scene.objects):
        sync_scene(ctx, sync_all=True, report=None, interactive=False, include_brushes=True)


@bpy.app.handlers.persistent
def on_load_post(_dummy):
    global _TIMER_SCHEDULED, _WATCH_RUNNING
    _TIMER_SCHEDULED = False
    _WATCH_RUNNING = False
    set_live_ui_state(status="Idle", last_sync="", connected=False, uncompiled=[], brushes_dirty=False, brush_warnings=[])
    ctx = getattr(bpy, "context", None)
    scene = getattr(ctx, "scene", None) if ctx else None
    if scene and scene.get("hammerlink_path"):
        seed_watch_baseline(scene.get("hammerlink_path"))
        ensure_vmf_watcher(ctx)
