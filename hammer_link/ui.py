"""Blender preferences, scene properties, FGD UI helpers, operators, and panels."""

import os
import subprocess
import uuid

import bpy
from bpy.props import BoolProperty, BoolVectorProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty, PointerProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

from . import bridge_client
from . import context as hl_ctx
from . import exporter
from . import fgd
from . import importer
from . import library
from . import live_sync
from . import materials
from . import platform_paths
from . import smd

_FGD_CACHE = {"key": None, "classes": {}}


def get_fgd_classes(context=None, force=False):
    ctx = context or getattr(bpy, "context", None)
    p = hl_ctx.addon_prefs(ctx)
    game_dir = bpy.path.abspath(p.game_dir) if (p and p.game_dir) else ""
    hpp = bpy.path.abspath(p.hammerpp) if (p and p.hammerpp) else ""
    paths = tuple(fgd.find_fgd_files(game_dir, hpp))
    mtimes = tuple((pth, os.path.getmtime(pth) if os.path.isfile(pth) else 0) for pth in paths)
    if not force and _FGD_CACHE["key"] == mtimes:
        return _FGD_CACHE["classes"]
    classes = fgd.load_fgd_files(paths) if paths else {}
    _FGD_CACHE["key"] = mtimes
    _FGD_CACHE["classes"] = classes
    return classes


def populate_fgd_scene_list(context, force=False):
    classes = get_fgd_classes(context, force=force)
    scene = getattr(context, "scene", None)
    if scene is None or not hasattr(scene, "hammerlink_fgd_classes"):
        return classes
    col = scene.hammerlink_fgd_classes
    point_names = sorted(c.name for c in classes.values() if c.kind == "pointclass")
    if not force and len(col) == len(point_names):
        return classes
    col.clear()
    for name in point_names:
        item = col.add()
        item.name = name
        item.description = classes[name].description[:120]
    return classes


def _active_fgd_class(context):
    ob = getattr(context, "active_object", None)
    if ob is None:
        return None, ""
    s = context.scene.hammerlink
    cls_name = str(ob.get("hl_classname") or (s.prop_class if ob.get("hl_model") else ""))
    if not cls_name:
        return None, ""
    classes = get_fgd_classes(context)
    return classes.get(cls_name), cls_name


class HammerLinkFgdItem(bpy.types.PropertyGroup):
    name: StringProperty()
    description: StringProperty()


class HammerLinkMaterialSkin(bpy.types.PropertyGroup):
    material: PointerProperty(
        name="Material",
        type=bpy.types.Material,
        description="Blender material used for this alternate prop skin",
    )
    texture: StringProperty(
        name="Texture",
        description="Optional game texture path under materials/ (no extension) when not using a Blender material",
    )


class HammerLinkPrefs(bpy.types.AddonPreferences):
    bl_idname = hl_ctx.ADDON_ID

    studiomdl: StringProperty(
        name="studiomdl.exe",
        subtype="FILE_PATH",
        description="studiomdl.exe from your game's bin or bin/x64 folder",
    )
    game_dir: StringProperty(
        name="Game folder",
        subtype="DIR_PATH",
        description="Folder containing gameinfo.txt (for TF2, the 'tf' folder)",
    )
    vtfcmd: StringProperty(
        name="VTFCmd.exe",
        subtype="FILE_PATH",
        description="VTFCmd.exe used to convert images to and from .vtf textures",
    )
    hammerpp: StringProperty(
        name="hammerplusplus.exe",
        subtype="FILE_PATH",
        description="Hammer++ executable for launching and live editing",
    )
    wine_prefix: StringProperty(
        name="Wine prefix (Linux)",
        subtype="DIR_PATH",
        description="Wine/Proton prefix used when running Hammer++, VTFCmd, and studiomdl on Linux",
    )
    model_lib: StringProperty(
        name="Model library",
        subtype="DIR_PATH",
        description="Folder of .blend files holding prop models (searched recursively)",
    )
    model_filter: StringProperty(
        name="Only files containing",
        description="Only use .blend files whose path contains this text",
    )

    def draw(self, context):
        col = self.layout.column(align=True)
        row = col.row(align=True)
        row.operator("hammerlink.detect_tools", text="Auto Detect TF2 + Tools", icon="VIEWZOOM")
        row.operator("hammerlink.ping_hammer", text="Test Hammer++ Connection", icon="LINKED")
        for prop in ("game_dir", "vtfcmd", "studiomdl", "hammerpp"):
            col.prop(self, prop)
        if os.name != "nt":
            col.prop(self, "wine_prefix")
        col.separator()
        col.prop(self, "model_lib")
        col.prop(self, "model_filter")


class HammerLinkSettings(bpy.types.PropertyGroup):
    work_dir: StringProperty(
        name="Work folder",
        subtype="DIR_PATH",
        default="//hammer_link_export/",
        description="Where SMD, QC, and compile logs are written (uses temp folder if .blend is unsaved)",
    )
    model_path: StringProperty(
        name="Model",
        default="custom/my_prop",
        description="Path under models/, without .mdl",
    )
    cdmaterials: StringProperty(
        name="Materials",
        default="",
        description="Optional override under materials/. Leave blank to match the model path",
    )
    surfaceprop: StringProperty(name="Surface", default="default")
    static_prop: BoolProperty(name="Static prop", default=True)
    collision: BoolProperty(name="Collision model", default=True)
    mass: FloatProperty(name="Mass", default=100.0, min=0.1)
    scale: FloatProperty(
        name="Scale",
        default=1.0,
        min=1e-6,
        description="Extra multiplier on top of the map's import scale",
    )
    export_rotate_x: FloatProperty(name="X", default=0.0, description="Export rotation around X (degrees)")
    export_rotate_y: FloatProperty(name="Y", default=0.0, description="Export rotation around Y (degrees)")
    export_rotate_z: FloatProperty(name="Z", default=0.0, description="Export rotation around Z (degrees)")
    instance_file: StringProperty(
        name="Instance VMF",
        subtype="FILE_PATH",
        default="//blender_props.vmf",
        description="Separate VMF written in Instance mode for func_instance",
    )
    brush_instance_file: StringProperty(
        name="Brush Instance VMF",
        subtype="FILE_PATH",
        default="",
        description="Optional override for generated brush func_instance VMF (defaults beside open VMF)",
    )
    prop_class: EnumProperty(
        name="Entity",
        default="prop_static",
        items=[
            ("prop_static", "prop_static", ""),
            ("prop_dynamic", "prop_dynamic", ""),
            ("prop_physics_override", "prop_physics_override", ""),
        ],
    )
    send_mode: EnumProperty(
        name="Send",
        default="LIVE",
        items=[
            ("LIVE", "Live Hammer++", "Create, update, and delete entities in the currently open Hammer++ map"),
            ("INSTANCE", "Separate instance file", "Write props to a separate, guarded VMF instance file"),
        ],
    )
    auto_live_sync: BoolProperty(
        name="Auto-Live Sync",
        default=True,
        description="Automatically push tagged Blender changes to Hammer++ after edits settle",
    )
    auto_brush_instance: BoolProperty(
        name="Sync Brush Blockouts",
        default=True,
        description="Export tagged Brush Blockouts to a func_instance VMF and register it in Hammer++",
    )
    sync_uncompiled_props: BoolProperty(
        name="Sync uncompiled props",
        default=False,
        description="Push custom prop_* entities even before their .mdl is compiled on disk",
    )
    watch_vmf: BoolProperty(
        name="Watch VMF Saves",
        default=True,
        description="Pull Hammer++ entity edits and mapversion when you save the VMF in Hammer++",
    )
    auto_reload_brushes: BoolProperty(
        name="Auto-Reload Brushes",
        default=False,
        description="Automatically rebuild VMF world brushes in Blender when Hammer++ saves brush edits",
    )
    live_debounce: FloatProperty(
        name="Debounce (s)",
        default=0.25,
        min=0.05,
        max=5.0,
        description="Delay after an edit before sending a live batch to Hammer++",
    )
    bridge_map_name: StringProperty(
        name="Open map name",
        description="VMF basename without .vmf; must match the map open in Hammer++",
    )
    bridge_map_version: IntProperty(
        name="Map version",
        default=1,
        min=0,
        description="Automatically refreshed from the imported VMF before live sync",
    )
    default_texture: StringProperty(
        name="Default texture",
        default="dev/dev_measuregeneric01",
        description="Texture (under materials/, no extension) for materials with none set",
    )
    model_scale: FloatProperty(
        name="Model scale",
        default=1.0,
        min=1e-6,
        description="Multiplier applied to placed library models",
    )
    auto_place: BoolProperty(name="Place models on import", default=True)
    scan_non_assets: BoolProperty(
        name="Include non-asset objects",
        default=True,
        description="Also match objects/collections in library .blend files that are not marked as Assets",
    )
    tag_classname: StringProperty(
        name="Entity classname",
        default="prop_static",
        description="Source entity classname used when tagging or updating selected objects",
    )
    show_fgd_kv: BoolProperty(
        name="FGD Keyvalues",
        default=False,
        description="Show FGD entity keyvalues and spawnflags for the active object",
    )
    show_advanced_export: BoolProperty(
        name="Advanced Options",
        default=False,
        description="Show work folder, scale, export rotation, QC flags, and SMD-only export",
    )


class HAMMERLINK_OT_detect_tools(bpy.types.Operator):
    bl_idname = "hammerlink.detect_tools"
    bl_label = "Auto Detect TF2 + Tools"
    bl_description = "Find the TF2 game folder, VTFCmd.exe, studiomdl.exe, Hammer++, Wine prefix, and FGD"

    def execute(self, context):
        found = hl_ctx.auto_detect_paths(hl_ctx.addon_prefs(context))
        classes = populate_fgd_scene_list(context, force=True)
        if classes:
            found.append("FGD (%d entities)" % len(classes))
        if found:
            self.report({"INFO"}, "Detected: " + ", ".join(found))
            return {"FINISHED"}
        self.report({"WARNING"}, "No new paths found. Check Preferences or install TF2/Hammer++.")
        return {"CANCELLED"}


class HAMMERLINK_OT_load_fgd(bpy.types.Operator):
    bl_idname = "hammerlink.load_fgd"
    bl_label = "Reload FGD"
    bl_description = "Parse tf.fgd and hammerplusplus_fgd.fgd from the configured game folder"

    def execute(self, context):
        classes = populate_fgd_scene_list(context, force=True)
        if not classes:
            self.report({"WARNING"}, "No .fgd files found; run Detect Tools or set Game folder")
            return {"CANCELLED"}
        self.report({"INFO"}, "Loaded %d FGD entity definitions" % len(classes))
        return {"FINISHED"}


class HAMMERLINK_OT_ping_hammer(bpy.types.Operator):
    bl_idname = "hammerlink.ping_hammer"
    bl_label = "Check Hammer++ Connection"
    bl_description = "Verify that Hammer++'s Worldcraft_ShellMessageWnd bridge is reachable"

    def execute(self, context):
        try:
            ok, msg = bridge_client.ping_hammer(wine_ctx=hl_ctx.wine_context_from_prefs(context))
        except Exception as exc:
            live_sync.set_live_ui_state(status=str(exc)[:96], connected=False)
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        live_sync.set_live_ui_state(status=msg[:96], connected=ok)
        self.report({"INFO"} if ok else {"WARNING"}, msg)
        return {"FINISHED"} if ok else {"CANCELLED"}


class HAMMERLINK_OT_launch_hammerpp(bpy.types.Operator):
    bl_idname = "hammerlink.launch_hammerpp"
    bl_label = "Launch Hammer++"
    bl_description = "Start hammerplusplus.exe in the configured Windows/Wine environment"

    def execute(self, context):
        p = hl_ctx.addon_prefs(context)
        hl_ctx.auto_detect_paths(p)
        exe = bpy.path.abspath(p.hammerpp) if (p and p.hammerpp) else ""
        if not exe or not os.path.isfile(exe):
            exe = platform_paths.detect_hammerpp(bpy.path.abspath(p.game_dir) if (p and p.game_dir) else "")
        if not exe or not os.path.isfile(exe):
            self.report({"ERROR"}, "hammerplusplus.exe not found. Set its path in Preferences.")
            return {"CANCELLED"}
        try:
            if os.name == "nt":
                subprocess.Popen([exe], cwd=os.path.dirname(exe), start_new_session=True)
            else:
                ctx = hl_ctx.wine_context_from_prefs(context)
                subprocess.Popen(
                    [ctx["wine"], exe],
                    cwd=os.path.dirname(exe),
                    env=platform_paths.build_wine_env(ctx),
                    start_new_session=True,
                )
        except OSError as exc:
            self.report({"ERROR"}, "Could not launch Hammer++: %s" % exc)
            return {"CANCELLED"}
        self.report({"INFO"}, "Launched Hammer++")
        return {"FINISHED"}


class HAMMERLINK_OT_tag_entity(bpy.types.Operator):
    bl_idname = "hammerlink.tag_entity"
    bl_label = "Link Selected to Hammer++ Sync"
    bl_description = "Link selected meshes, lights, or empties so Hammer Link syncs them into Hammer++"
    bl_options = {"REGISTER", "UNDO"}

    mode: EnumProperty(
        name="Mode",
        default="AUTO",
        items=[
            ("AUTO", "Auto (Mesh->Prop, Light->light)", ""),
            ("PROP", "Prop Base", ""),
            ("LIGHT", "Light Entity", ""),
            ("CUSTOM", "Custom Classname", ""),
            ("BRUSH", "Brush Blockout", ""),
        ],
    )

    def execute(self, context):
        s = context.scene.hammerlink
        populate_fgd_scene_list(context)
        cls_name = s.tag_classname.strip() or s.prop_class
        fgd_cls = get_fgd_classes(context).get(cls_name)
        mode = self.mode
        if mode == "AUTO" and cls_name and not cls_name.startswith("prop_") and s.tag_classname != "prop_static":
            if any(o.type == "EMPTY" for o in context.selected_objects):
                mode = "CUSTOM"
        count = live_sync.tag_selected_objects(
            context,
            mode=mode,
            classname=cls_name,
            model_path=fgd_cls.default_model if (fgd_cls and fgd_cls.default_model and mode == "CUSTOM") else "",
        )
        if not count:
            self.report({"ERROR"}, "Select at least one object first")
            return {"CANCELLED"}
        if s.auto_live_sync and s.send_mode == "LIVE":
            live_sync.schedule_auto_sync(s.live_debounce)
        self.report({"INFO"}, "Tagged %d object(s)" % count)
        return {"FINISHED"}


class HAMMERLINK_OT_untag_entity(bpy.types.Operator):
    bl_idname = "hammerlink.untag_entity"
    bl_label = "Unlink Selected"
    bl_description = "Unlink selected objects from Hammer++ live sync (removes them from Hammer++ on next sync)"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        removed = 0
        for obj in context.selected_objects:
            changed = False
            for k in ("hl_model", "hl_classname", "hl_brush", "hl_brush_material", "hammerlink_prop_id", "hl_skin"):
                if k in obj:
                    del obj[k]
                    changed = True
            for k in [key for key in obj.keys() if key.startswith("hl_kv_")]:
                del obj[k]
                changed = True
            if changed:
                removed += 1
        s = context.scene.hammerlink
        if removed and s.auto_live_sync and s.send_mode == "LIVE":
            live_sync.schedule_auto_sync(s.live_debounce)
        self.report({"INFO"}, "Unlinked %d object(s) from Hammer++ sync" % removed)
        return {"FINISHED"}


class HAMMERLINK_OT_apply_fgd_class(bpy.types.Operator):
    bl_idname = "hammerlink.apply_fgd_class"
    bl_label = "Apply FGD Class"
    bl_description = "Set selected object(s) classname from the FGD picker and fill missing defaults"
    bl_options = {"REGISTER", "UNDO"}

    fill_defaults: BoolProperty(default=False, options={"HIDDEN"})

    def execute(self, context):
        s = context.scene.hammerlink
        classes = populate_fgd_scene_list(context)
        cls_name = s.tag_classname.strip()
        fgd_cls = classes.get(cls_name)
        if not cls_name:
            self.report({"ERROR"}, "Pick an FGD classname first")
            return {"CANCELLED"}
        for obj in context.selected_objects:
            if not obj.get("hammerlink_prop_id"):
                import uuid
                obj["hammerlink_prop_id"] = uuid.uuid4().hex
            obj["hl_classname"] = cls_name
            if fgd_cls:
                if fgd_cls.default_model and not obj.get("hl_model") and cls_name.startswith("prop_"):
                    obj["hl_model"] = fgd_cls.default_model
                if self.fill_defaults:
                    for pname, pdef in fgd_cls.properties.items():
                        if pname in ("origin", "angles", "targetname", "spawnflags", "vscripts", "thinkfunction"):
                            continue
                        kv_key = "hl_kv_" + pname
                        if kv_key not in obj and pdef.default != "":
                            obj[kv_key] = str(pdef.default)
        if s.auto_live_sync and s.send_mode == "LIVE":
            live_sync.schedule_auto_sync(s.live_debounce)
        self.report({"INFO"}, "Applied FGD class %s" % cls_name)
        return {"FINISHED"}


def _fgd_kv_items(_self, context):
    fgd_cls, _name = _active_fgd_class(context)
    if not fgd_cls:
        return [("", "(No FGD class)", "")]
    skip = {"origin", "angles", "targetname", "spawnflags"}
    items = []
    for k, p in sorted(fgd_cls.properties.items()):
        if k in skip:
            continue
        label = "%s (%s)" % (p.display or k, k)
        items.append((k, label[:64], p.description[:120]))
    return items or [("", "(None)", "")]


class HAMMERLINK_OT_add_fgd_kv(bpy.types.Operator):
    bl_idname = "hammerlink.add_fgd_kv"
    bl_label = "Add Keyvalue from FGD"
    bl_property = "kv_name"
    bl_options = {"REGISTER", "UNDO"}

    kv_name: EnumProperty(name="Keyvalue", items=_fgd_kv_items)

    def invoke(self, context, _event):
        context.window_manager.invoke_search_popup(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        ob = context.active_object
        fgd_cls, _name = _active_fgd_class(context)
        if ob is None or not self.kv_name:
            return {"CANCELLED"}
        pdef = fgd_cls.properties.get(self.kv_name) if fgd_cls else None
        ob["hl_kv_" + self.kv_name] = str(pdef.default) if (pdef and pdef.default != "") else ""
        s = context.scene.hammerlink
        if s.auto_live_sync and s.send_mode == "LIVE":
            live_sync.schedule_auto_sync(s.live_debounce)
        return {"FINISHED"}


class HAMMERLINK_OT_remove_fgd_kv(bpy.types.Operator):
    bl_idname = "hammerlink.remove_fgd_kv"
    bl_label = "Remove Keyvalue"
    bl_options = {"REGISTER", "UNDO"}

    key: StringProperty()

    def execute(self, context):
        ob = context.active_object
        if ob is not None and self.key in ob:
            del ob[self.key]
            s = context.scene.hammerlink
            if s.auto_live_sync and s.send_mode == "LIVE":
                live_sync.schedule_auto_sync(s.live_debounce)
        return {"FINISHED"}


def _choice_items(self, context):
    fgd_cls, _name = _active_fgd_class(context)
    if not fgd_cls or self.prop_name not in fgd_cls.properties:
        return [("0", "Default", "")]
    choices = fgd_cls.properties[self.prop_name].choices
    return [(c.value, "%s: %s" % (c.value, c.label), "") for c in choices] or [("0", "Default", "")]


class HAMMERLINK_OT_pick_fgd_choice(bpy.types.Operator):
    bl_idname = "hammerlink.pick_fgd_choice"
    bl_label = "Pick FGD Choice"
    bl_property = "choice_value"
    bl_options = {"REGISTER", "UNDO"}

    prop_name: StringProperty()
    choice_value: EnumProperty(name="Value", items=_choice_items)

    def invoke(self, context, _event):
        context.window_manager.invoke_search_popup(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        ob = context.active_object
        if ob is not None and self.prop_name:
            ob["hl_kv_" + self.prop_name] = self.choice_value
            s = context.scene.hammerlink
            if s.auto_live_sync and s.send_mode == "LIVE":
                live_sync.schedule_auto_sync(s.live_debounce)
        return {"FINISHED"}


class HAMMERLINK_OT_pick_fgd_color(bpy.types.Operator):
    bl_idname = "hammerlink.pick_fgd_color"
    bl_label = "Pick FGD Color"
    bl_options = {"REGISTER", "UNDO"}

    prop_name: StringProperty()
    color: FloatVectorProperty(name="Color", subtype="COLOR", size=3, min=0.0, max=1.0, default=(1.0, 1.0, 1.0))
    intensity: IntProperty(name="Intensity / Alpha", default=200, min=0, max=10000)

    def invoke(self, context, _event):
        ob = context.active_object
        if ob is not None:
            raw = str(ob.get("hl_kv_" + self.prop_name, "255 255 255 200")).split()
            if len(raw) >= 3:
                try:
                    self.color = tuple(max(0.0, min(1.0, int(raw[i]) / 255.0)) for i in range(3))
                except ValueError:
                    pass
            if len(raw) >= 4:
                try:
                    self.intensity = int(raw[3])
                except ValueError:
                    pass
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        ob = context.active_object
        if ob is not None and self.prop_name:
            r, g, b = (max(0, min(255, int(round(c * 255)))) for c in self.color)
            fgd_cls, _name = _active_fgd_class(context)
            pdef = fgd_cls.properties.get(self.prop_name) if fgd_cls else None
            has_4th = bool(pdef and len(str(pdef.default).split()) >= 4) or self.prop_name.startswith("_light")
            val = "%d %d %d %d" % (r, g, b, self.intensity) if has_4th else "%d %d %d" % (r, g, b)
            ob["hl_kv_" + self.prop_name] = val
            s = context.scene.hammerlink
            if s.auto_live_sync and s.send_mode == "LIVE":
                live_sync.schedule_auto_sync(s.live_debounce)
        return {"FINISHED"}


class HAMMERLINK_OT_edit_fgd_flags(bpy.types.Operator):
    bl_idname = "hammerlink.edit_fgd_flags"
    bl_label = "Edit Spawnflags"
    bl_options = {"REGISTER", "UNDO"}

    flag_bits: BoolVectorProperty(name="Flags", size=24)

    def invoke(self, context, _event):
        ob = context.active_object
        fgd_cls, _name = _active_fgd_class(context)
        cur = 0
        if ob is not None and "hl_kv_spawnflags" in ob:
            try:
                cur = int(float(ob["hl_kv_spawnflags"]))
            except (TypeError, ValueError):
                cur = 0
        elif fgd_cls and "spawnflags" in fgd_cls.properties:
            for c in fgd_cls.properties["spawnflags"].choices:
                try:
                    bit = int(c.value)
                    if c.default_on and bit > 0:
                        cur |= bit
                except ValueError:
                    pass
        for b in range(24):
            self.flag_bits[b] = bool(cur & (1 << b))
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        fgd_cls, _name = _active_fgd_class(context)
        col = self.layout.column(align=True)
        if not fgd_cls or "spawnflags" not in fgd_cls.properties:
            col.label(text="No spawnflags defined for this FGD class")
            return
        for c in fgd_cls.properties["spawnflags"].choices:
            try:
                bit_val = int(c.value)
            except ValueError:
                continue
            if bit_val <= 0 or (bit_val & (bit_val - 1)) != 0:
                continue
            bit_idx = bit_val.bit_length() - 1
            if 0 <= bit_idx < 24:
                col.prop(self.flag_bits, "flag_bits", index=bit_idx, text="%d: %s" % (bit_val, c.label))

    def execute(self, context):
        ob = context.active_object
        if ob is None:
            return {"CANCELLED"}
        mask = 0
        for b in range(24):
            if self.flag_bits[b]:
                mask |= 1 << b
        ob["hl_kv_spawnflags"] = str(mask)
        s = context.scene.hammerlink
        if s.auto_live_sync and s.send_mode == "LIVE":
            live_sync.schedule_auto_sync(s.live_debounce)
        return {"FINISHED"}


class HAMMERLINK_OT_compile_and_sync(bpy.types.Operator):
    bl_idname = "hammerlink.compile_and_sync"
    bl_label = "Compile & Sync to Hammer++"
    bl_description = "Compile selected prop (auto-generating hull/temp work dir if needed) and sync live to Hammer++"

    def execute(self, context):
        sel = [o for o in context.selected_objects if o.type == "MESH" and not smd.PHYS_RE.search(o.name)]
        ref_obj = context.active_object if context.active_object in sel else (sel[0] if sel else None)
        res = exporter.export_model(self, context, do_compile=True, auto_hull=True)
        if res != {"FINISHED"}:
            return res
        if ref_obj is not None:
            if not ref_obj.get("hammerlink_prop_id"):
                import uuid
                ref_obj["hammerlink_prop_id"] = uuid.uuid4().hex
            if not ref_obj.get("hl_classname"):
                ref_obj["hl_classname"] = context.scene.hammerlink.prop_class
            live_sync.force_refresh_model_in_hammer(context, ref_obj)
        live_sync.sync_scene(context, sync_all=True, report=self.report, interactive=True)
        return {"FINISHED"}


class HAMMERLINK_OT_import_vmf(bpy.types.Operator, ImportHelper):
    bl_idname = "hammerlink.import_vmf"
    bl_label = "Import VMF (reference)"
    filename_ext = ".vmf"

    filter_glob: StringProperty(default="*.vmf", options={"HIDDEN"})
    scale: FloatProperty(name="Scale", default=1.0, min=1e-6, description="Blender units per Hammer unit")
    import_entities: BoolProperty(name="Point entities", default=True)
    per_brush: BoolProperty(
        name="Object per brush",
        default=False,
        description="One object per brush instead of one per group. Heavy on big maps",
    )

    def execute(self, context):
        populate_fgd_scene_list(context)
        return importer.do_import(
            self,
            context,
            self.filepath,
            self.scale,
            self.import_entities,
            self.per_brush,
        )


class HAMMERLINK_OT_reload(bpy.types.Operator):
    bl_idname = "hammerlink.reload"
    bl_label = "Reload VMF"

    def execute(self, context):
        path = context.scene.get("hammerlink_path")
        if not path:
            self.report({"ERROR"}, "No VMF imported yet")
            return {"CANCELLED"}
        return importer.do_import(
            self,
            context,
            path,
            context.scene.get("hammerlink_scale", 1.0),
            bool(context.scene.get("hammerlink_import_entities", True)),
            bool(context.scene.get("hammerlink_per_brush", False)),
        )


class HAMMERLINK_OT_export_model(bpy.types.Operator):
    bl_idname = "hammerlink.export_model"
    bl_label = "Export model"
    bl_description = "Write SMD + QC for the selected meshes, and optionally compile with studiomdl"

    compile: BoolProperty(default=True, options={"HIDDEN"})

    def execute(self, context):
        return exporter.export_model(self, context, do_compile=self.compile)


class HAMMERLINK_OT_make_collision(bpy.types.Operator):
    bl_idname = "hammerlink.make_collision"
    bl_label = "Make collision mesh"
    bl_description = "Create an editable <name>_phys mesh from the selected meshes"
    bl_options = {"REGISTER", "UNDO"}

    shape: EnumProperty(
        name="Shape",
        default="HULL",
        items=[
            ("HULL", "Convex hull", ""),
            ("CONCAVE", "Concave mesh", "Preserve selected surfaces instead of wrapping in a hull"),
            ("BOX", "Bounding box", ""),
        ],
    )

    def execute(self, context):
        return exporter.make_collision_mesh(self, context, self.shape)


class HAMMERLINK_OT_send_to_hammer(bpy.types.Operator):
    bl_idname = "hammerlink.send_to_hammer"
    bl_label = "Sync Props to Hammer"
    bl_description = "Create, update, or delete synced Blender props/entities/brushes in Hammer++"

    sync_all: BoolProperty(default=False, options={"HIDDEN"})

    def execute(self, context):
        ok, _msg = live_sync.sync_scene(context, sync_all=self.sync_all, report=self.report, interactive=True)
        return {"FINISHED"} if ok else {"CANCELLED"}


class HAMMERLINK_OT_reset_sync_cache(bpy.types.Operator):
    bl_idname = "hammerlink.reset_sync_cache"
    bl_label = "Resync All"
    bl_description = "Clear cached live-sync state and resync all tagged objects to Hammer++"

    def execute(self, context):
        ok, _msg = live_sync.reset_sync_cache(context, report=self.report, interactive=True)
        return {"FINISHED"} if ok else {"CANCELLED"}


class HAMMERLINK_OT_place_models(bpy.types.Operator):
    bl_idname = "hammerlink.place_models"
    bl_label = "Place models"
    bl_description = "Match each VMF prop's model name in your library and place it in the scene"

    def execute(self, context):
        return library.place_models(self, context)


class HAMMERLINK_OT_add_material_skin(bpy.types.Operator):
    bl_idname = "hammerlink.add_material_skin"
    bl_label = "Add Skin Slot"
    bl_description = "Add an alternate skin variant ($texturegroup) for this material"
    bl_options = {"REGISTER", "UNDO"}

    material_name: StringProperty()

    def execute(self, context):
        mat = bpy.data.materials.get(self.material_name)
        if mat is None:
            return {"CANCELLED"}
        mat.hl_skins.add()
        return {"FINISHED"}


class HAMMERLINK_OT_remove_material_skin(bpy.types.Operator):
    bl_idname = "hammerlink.remove_material_skin"
    bl_label = "Remove Skin Slot"
    bl_description = "Remove this alternate skin slot"
    bl_options = {"REGISTER", "UNDO"}

    material_name: StringProperty()
    index: IntProperty(default=-1)

    def execute(self, context):
        mat = bpy.data.materials.get(self.material_name)
        if mat is None or not (0 <= self.index < len(mat.hl_skins)):
            return {"CANCELLED"}
        mat.hl_skins.remove(self.index)
        return {"FINISHED"}


class HAMMERLINK_OT_scan_models(bpy.types.Operator):
    bl_idname = "hammerlink.scan_models"
    bl_label = "Rescan library"

    def execute(self, context):
        p = hl_ctx.addon_prefs(context)
        if p is None or not p.model_lib or not os.path.isdir(bpy.path.abspath(p.model_lib)):
            self.report({"ERROR"}, "Set the model library folder first")
            return {"CANCELLED"}
        s = context.scene.hammerlink
        assets_only = not s.scan_non_assets
        c = library.library_index(p, force=True, assets_only=assets_only)
        if not c["index"] and assets_only:
            c = library.library_index(p, force=True, assets_only=False)
        self.report(
            {"INFO"},
            "Library: %d models in %d .blend files (%d names appear in more than one file)"
            % (len(c["index"]), c["files"], len(c["dups"])),
        )
        return {"FINISHED"}


class HAMMERLINK_PT_panel(bpy.types.Panel):
    bl_label = "Hammer Link"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Hammer Link"

    def draw(self, context):
        col = self.layout.column()
        row = col.row(align=True)
        row.operator("hammerlink.detect_tools", text="Detect Tools", icon="VIEWZOOM")
        row.operator("hammerlink.launch_hammerpp", text="Hammer++", icon="PLAY")
        col.operator("hammerlink.import_vmf", text="Import VMF...", icon="IMPORT")
        path = context.scene.get("hammerlink_path")
        if path:
            col.label(text=os.path.basename(path))
            ui_state = live_sync.get_live_ui_state()
            if ui_state.get("brushes_dirty"):
                col.operator("hammerlink.reload", text="Map Changed - Reload VMF", icon="ERROR")
            else:
                col.operator("hammerlink.reload", icon="FILE_REFRESH")
            col.label(text="Textures loaded: %d" % materials.TEXTURE_IMPORT_STATS.get("loaded", 0), icon="IMAGE_DATA")
            issues = len(materials.TEXTURE_IMPORT_STATS["missing"]) + len(materials.TEXTURE_IMPORT_STATS["errors"])
            if issues:
                col.label(text="Texture lookup/conversion issues: %d" % issues, icon="ERROR")


class HAMMERLINK_PT_send(bpy.types.Panel):
    bl_label = "Send to Hammer"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Hammer Link"

    def draw(self, context):
        s = context.scene.hammerlink
        layout = self.layout
        col = layout.column(align=True)
        col.prop(s, "send_mode", text="")

        ui_state = live_sync.get_live_ui_state()
        if s.send_mode == "LIVE":
            live_box = layout.box()
            row = live_box.row(align=True)
            row.prop(s, "auto_live_sync")
            row.prop(s, "live_debounce")
            row2 = live_box.row(align=True)
            row2.prop(s, "watch_vmf")
            row2.prop(s, "auto_reload_brushes")
            live_box.prop(s, "auto_brush_instance")
            live_box.prop(s, "sync_uncompiled_props")
            live_box.operator("hammerlink.ping_hammer", text="Check Connection", icon="LINKED")
            live_box.label(text="Map: %s (v%d)" % (s.bridge_map_name or "Import a VMF first", s.bridge_map_version))
            icon = "CHECKMARK" if ui_state["connected"] else "INFO"
            live_box.label(text="Status: " + ui_state["status"], icon=icon)
            if ui_state["uncompiled"]:
                live_box.label(
                    text="Uncompiled (%d): %s" % (len(ui_state["uncompiled"]), ", ".join(ui_state["uncompiled"][:3])),
                    icon="ERROR",
                )
            for warn in ui_state.get("brush_warnings", [])[:2]:
                live_box.label(text=warn[:90], icon="ERROR")
            if ui_state["last_sync"]:
                live_box.label(text="Last sync: " + ui_state["last_sync"])
        else:
            col.prop(s, "instance_file")

        tag_box = layout.box()
        tag_box.label(text="Link Objects to Hammer++", icon="OBJECT_DATA")
        row = tag_box.row(align=True)
        if hasattr(context.scene, "hammerlink_fgd_classes") and len(context.scene.hammerlink_fgd_classes) > 0:
            row.prop_search(s, "tag_classname", context.scene, "hammerlink_fgd_classes", text="Class")
        else:
            row.prop(s, "tag_classname", text="Class")
        row.operator("hammerlink.apply_fgd_class", text="", icon="CHECKMARK")
        row.operator("hammerlink.load_fgd", text="", icon="FILE_REFRESH")

        row_t = tag_box.row(align=True)
        op = row_t.operator("hammerlink.tag_entity", text="Sync as Entity / Prop", icon="ADD")
        op.mode = "AUTO"
        op_b = row_t.operator("hammerlink.tag_entity", text="Sync as Brush", icon="MESH_CUBE")
        op_b.mode = "BRUSH"
        tag_box.operator("hammerlink.untag_entity", text="Unlink Selected", icon="X")

        ob = context.active_object
        if ob is not None:
            if ob.get("hl_classname"):
                tag_box.label(text="Active class: %s" % ob["hl_classname"], icon="INFO")
            if "hl_model" in ob:
                tag_box.prop(ob, '["hl_model"]', text="Model")
                tag_box.prop(ob, "hl_skin", text="Skin")
                if live_sync.is_object_uncompiled(ob, context):
                    tag_box.label(text="Uncompiled .mdl - use Compile & Sync below", icon="ERROR")
            if ob.get("hl_brush"):
                tag_box.label(text="Brush Blockout (func_instance)", icon="MOD_SOLIDIFY")
                if "hl_brush_material" in ob:
                    tag_box.prop(ob, '["hl_brush_material"]', text="Material")

            fgd_cls, _cls_name = _active_fgd_class(context)
            if fgd_cls and (ob.get("hl_classname") or ob.get("hl_model")):
                kv_box = tag_box.box()
                kv_hdr = kv_box.row(align=True)
                kv_hdr.prop(
                    s,
                    "show_fgd_kv",
                    text="FGD Keyvalues (%s)" % fgd_cls.name,
                    icon="TRIA_DOWN" if s.show_fgd_kv else "TRIA_RIGHT",
                    emboss=False,
                )
                if s.show_fgd_kv:
                    kv_btns = kv_box.row(align=True)
                    kv_btns.operator("hammerlink.add_fgd_kv", text="Add", icon="ADD")
                    kv_btns.operator("hammerlink.apply_fgd_class", text="Defaults", icon="PRESET").fill_defaults = True
                    if "spawnflags" in fgd_cls.properties and fgd_cls.properties["spawnflags"].choices:
                        kv_box.operator("hammerlink.edit_fgd_flags", text="Spawnflags...", icon="CHECKBOX_HLT")

                    kv_keys = sorted(k for k in ob.keys() if k.startswith("hl_kv_"))
                    for full_k in kv_keys:
                        short_k = full_k[6:]
                        pdef = fgd_cls.properties.get(short_k)
                        r = kv_box.row(align=True)
                        if pdef and pdef.kind == "choices" and pdef.choices:
                            cur_val = str(ob.get(full_k, ""))
                            cur_lbl = next((c.label for c in pdef.choices if c.value == cur_val), cur_val)
                            op_c = r.operator("hammerlink.pick_fgd_choice", text="%s: %s" % (pdef.display or short_k, cur_lbl))
                            op_c.prop_name = short_k
                        elif pdef and pdef.kind == "color255":
                            r.prop(ob, '["%s"]' % full_k, text=pdef.display or short_k)
                            op_col = r.operator("hammerlink.pick_fgd_color", text="", icon="COLOR")
                            op_col.prop_name = short_k
                        else:
                            r.prop(ob, '["%s"]' % full_k, text=(pdef.display if pdef else short_k))
                        op_rm = r.operator("hammerlink.remove_fgd_kv", text="", icon="X")
                        op_rm.key = full_k

        row = layout.row(align=True)
        op = row.operator("hammerlink.send_to_hammer", text="Sync Selected", icon="EXPORT")
        op.sync_all = False
        op = row.operator("hammerlink.send_to_hammer", text="Sync All", icon="FILE_REFRESH")
        op.sync_all = True
        row.operator("hammerlink.reset_sync_cache", text="Resync", icon="LOOP_BACK")
        layout.operator("hammerlink.compile_and_sync", text="Compile & Sync", icon="PLAY")


class HAMMERLINK_PT_export(bpy.types.Panel):
    bl_options = {"DEFAULT_CLOSED"}
    bl_label = "Export Model"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Hammer Link"

    def draw(self, context):
        s = context.scene.hammerlink
        layout = self.layout
        if hl_ctx.addon_prefs(context) is None:
            layout.label(text="Install as an add-on to save tool paths", icon="ERROR")

        model = layout.box()
        model.prop(s, "model_path", text="Model path")

        mats = layout.box()
        mats.label(text="Materials", icon="MATERIAL")
        mats.prop(s, "surfaceprop", text="Surface")
        objs = [o for o in context.selected_objects if o.type == "MESH" and not smd.PHYS_RE.search(o.name)]
        seen = set()
        for o in objs:
            for slot in o.material_slots:
                material = slot.material
                if material and material.name not in seen:
                    seen.add(material.name)
                    m_row = mats.row(align=True)
                    m_row.prop(material, "hl_texture", text=material.name)
                    m_row.operator("hammerlink.add_material_skin", text="", icon="ADD").material_name = material.name
                    tex_error = material.get("hammerlink_texture_error", "")
                    if tex_error:
                        mats.label(text=tex_error[:110], icon="ERROR")
                    else:
                        img = materials.material_image(material)
                        if img is not None:
                            prefix = "Loaded: " if material.hl_texture else "Uses image: "
                            mats.label(text=prefix + img.name, icon="IMAGE_DATA")
                    for sk_idx, sk in enumerate(getattr(material, "hl_skins", ())):
                        s_row = mats.row(align=True)
                        s_row.prop(sk, "material", text="Skin %d" % (sk_idx + 1))
                        if sk.material is None:
                            s_row.prop(sk, "texture", text="")
                        op_rm = s_row.operator("hammerlink.remove_material_skin", text="", icon="X")
                        op_rm.material_name = material.name
                        op_rm.index = sk_idx
        if objs and not seen:
            mats.label(text="Give the mesh a material to set its texture")

        physics = layout.box()
        physics.label(text="Collision mesh", icon="PHYSICS")
        row = physics.row(align=True)
        op = row.operator("hammerlink.make_collision", text="Convex Hull")
        op.shape = "HULL"
        op = row.operator("hammerlink.make_collision", text="Concave Mesh")
        op.shape = "CONCAVE"

        adv = layout.box()
        adv_hdr = adv.row(align=True)
        adv_hdr.prop(
            s,
            "show_advanced_export",
            icon="TRIA_DOWN" if s.show_advanced_export else "TRIA_RIGHT",
            emboss=False,
        )
        if s.show_advanced_export:
            adv.prop(s, "work_dir")
            adv.prop(s, "cdmaterials", text="Material folder")
            adv.prop(s, "scale")
            rotate = adv.box()
            rotate.label(text="Rotate on export (degrees)", icon="ORIENTATION_GIMBAL")
            r_row = rotate.row(align=True)
            r_row.prop(s, "export_rotate_x")
            r_row.prop(s, "export_rotate_y")
            r_row.prop(s, "export_rotate_z")
            adv.prop(s, "static_prop")
            adv.prop(s, "collision")
            op_files = adv.operator("hammerlink.export_model", text="Write SMD / QC Only")
            op_files.compile = False

        op_compile = layout.operator("hammerlink.export_model", text="Export + Compile", icon="EXPORT")
        op_compile.compile = True


class HAMMERLINK_PT_models(bpy.types.Panel):
    bl_options = {"DEFAULT_CLOSED"}
    bl_label = "Prop Models"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Hammer Link"

    def draw(self, context):
        s = context.scene.hammerlink
        col = self.layout.column(align=True)
        col.label(text="Swap imported VMF props with .blend assets", icon="INFO")
        p = hl_ctx.addon_prefs(context)
        if p:
            col.prop(p, "model_lib")
            col.prop(p, "model_filter")
        else:
            col.label(text="Install as an add-on to save paths", icon="ERROR")
        col.prop(s, "model_scale")
        col.prop(s, "auto_place")
        col.prop(s, "scan_non_assets")
        summary = library.library_summary()
        if summary.get("status"):
            col.label(text=summary["status"][:96])
        row = self.layout.row(align=True)
        row.operator("hammerlink.place_models", text="Place models")
        row.operator("hammerlink.scan_models", text="Rescan")


CLASSES = (
    HammerLinkFgdItem,
    HammerLinkMaterialSkin,
    HammerLinkPrefs,
    HammerLinkSettings,
    HAMMERLINK_OT_detect_tools,
    HAMMERLINK_OT_load_fgd,
    HAMMERLINK_OT_ping_hammer,
    HAMMERLINK_OT_launch_hammerpp,
    HAMMERLINK_OT_tag_entity,
    HAMMERLINK_OT_untag_entity,
    HAMMERLINK_OT_apply_fgd_class,
    HAMMERLINK_OT_add_fgd_kv,
    HAMMERLINK_OT_remove_fgd_kv,
    HAMMERLINK_OT_pick_fgd_choice,
    HAMMERLINK_OT_pick_fgd_color,
    HAMMERLINK_OT_edit_fgd_flags,
    HAMMERLINK_OT_compile_and_sync,
    HAMMERLINK_OT_import_vmf,
    HAMMERLINK_OT_reload,
    HAMMERLINK_OT_export_model,
    HAMMERLINK_OT_make_collision,
    HAMMERLINK_OT_send_to_hammer,
    HAMMERLINK_OT_reset_sync_cache,
    HAMMERLINK_OT_place_models,
    HAMMERLINK_OT_scan_models,
    HAMMERLINK_OT_add_material_skin,
    HAMMERLINK_OT_remove_material_skin,
    HAMMERLINK_PT_panel,
    HAMMERLINK_PT_send,
    HAMMERLINK_PT_export,
    HAMMERLINK_PT_models,
)
