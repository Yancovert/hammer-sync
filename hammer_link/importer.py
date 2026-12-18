"""VMF scene importer: brush geometry, displacements, entities, and materials."""

import os

import bpy

from . import context as hl_ctx
from . import materials
from . import vmf


def build_mesh(name, solids, scale):
    verts, faces, face_mat, face_uv = [], [], [], []
    mat_index = {}
    resolved_materials = {}
    material_images = {}

    for solid in solids:
        for poly, mat_key, side in vmf.solid_polygons(solid):
            key = mat_key.lower()
            idx = mat_index.setdefault(key, len(mat_index))
            base = len(verts)
            verts.extend(tuple(v * scale) for v in poly)
            faces.append(tuple(range(base, base + len(poly))))
            face_mat.append(idx)
            if key not in resolved_materials:
                material = materials.get_material(mat_key)
                resolved_materials[key] = material
                material_images[key] = materials.material_image(material)
            image = material_images[key]
            size = tuple(image.size[:]) if image and image.size[0] and image.size[1] else (512, 512)
            face_uv.append([vmf.source_face_uv(side, v, size) for v in poly])

    if not faces:
        return None

    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    # reuse cached material handles so failed lookups are never retried twice
    for key in mat_index:
        me.materials.append(resolved_materials[key])
    for poly, i in zip(me.polygons, face_mat):
        poly.material_index = i
    uv_layer = me.uv_layers.new(name="HammerUV")
    for poly, uvs in zip(me.polygons, face_uv):
        for loop_index, uv in zip(poly.loop_indices, uvs):
            uv_layer.data[loop_index].uv = uv
    me.update()
    return me


def add_brush_objects(col, base, solids, scale, per_brush):
    if per_brush:
        groups = [("%s_%s" % (base, sd.get("id", i)), [sd]) for i, sd in enumerate(solids)]
    else:
        groups = [(base, solids)]
    for name, sols in groups:
        me = build_mesh(name, sols, scale)
        if me:
            obj = bpy.data.objects.new(name, me)
            col.objects.link(obj)


def clear_collection(col):
    for child in list(col.children):
        clear_collection(child)
    for obj in list(col.objects):
        data = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if isinstance(data, bpy.types.Mesh) and data.users == 0:
            bpy.data.meshes.remove(data)
    bpy.data.collections.remove(col)


def new_child(parent, name):
    col = bpy.data.collections.new(name)
    parent.children.link(col)
    return col


def point_entity(ent, scale, col):
    origin = vmf.floats(ent.get("origin"))
    if len(origin) < 3:
        return None
    cls = ent.get("classname", "entity")
    model = ent.get("model")
    base = os.path.splitext(os.path.basename(model.replace("\\", "/")))[0] if model else ""
    obj = bpy.data.objects.new(base or cls, None)
    obj.location = (origin[0] * scale, origin[1] * scale, origin[2] * scale)

    ang = vmf.floats(ent.get("angles")) + [0.0, 0.0, 0.0]
    obj.rotation_euler = vmf.source_angles_to_blender_rad(ang, apply_model_offset=bool(model))

    if cls.startswith("prop_"):
        obj.empty_display_type = "CUBE"
        obj.empty_display_size = 24 * scale
        obj.show_name = True
    elif cls.startswith("light"):
        obj.empty_display_type = "SPHERE"
        obj.empty_display_size = 12 * scale
    else:
        obj.empty_display_type = "ARROWS"
        obj.empty_display_size = 16 * scale

    for key in ("classname", "targetname", "model", "skin", "id"):
        if ent.get(key):
            obj[key] = ent.get(key)
    if ent.get("skin") not in (None, "") and hasattr(obj, "hl_skin"):
        try:
            obj.hl_skin = max(0, int(float(ent.get("skin"))))
        except (TypeError, ValueError):
            pass
    col.objects.link(obj)
    return obj


def setup_viewports(context, scale):
    screen = getattr(context, "screen", None)
    if screen is None:
        return
    for area in screen.areas:
        if area.type == "VIEW_3D":
            space = area.spaces[0]
            space.clip_end = max(space.clip_end, 100000.0 * scale)
            space.shading.type = "MATERIAL" if materials.TEXTURE_IMPORT_STATS.get("loaded", 0) else "SOLID"
            if space.shading.type == "SOLID":
                space.shading.color_type = "MATERIAL"


def do_import(op, context, filepath, scale, import_entities, per_brush=False):
    from . import library
    from . import live_sync

    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError as exc:
        op.report({"ERROR"}, str(exc))
        return {"CANCELLED"}

    materials.reset_texture_stats()
    hl_ctx.auto_detect_paths(hl_ctx.addon_prefs(context))
    root = vmf.parse_vmf(text)
    stem = os.path.splitext(os.path.basename(filepath))[0]
    parent_name = "VMF_" + stem

    old = bpy.data.collections.get(parent_name)
    if old:
        clear_collection(old)
    parent = bpy.data.collections.new(parent_name)
    context.scene.collection.children.link(parent)

    n_solids = n_brush_ents = n_points = n_disp = 0

    world_col = new_child(parent, parent_name + "_world")
    tools_col = new_child(parent, parent_name + "_tools")
    groups = {}
    for w in root.blocks("world"):
        for sd in w.blocks("solid"):
            n_solids += 1
            kind = vmf.solid_kind(sd)
            if kind == "displacements":
                n_disp += sum(1 for s in sd.blocks("side") if s.blocks("dispinfo"))
            groups.setdefault(kind, []).append(sd)
    for kind, solids in groups.items():
        is_tool = kind not in ("world", "displacements")
        add_brush_objects(
            tools_col if is_tool else world_col,
            ("tool_" + kind) if is_tool else kind,
            solids,
            scale,
            per_brush,
        )

    brush_col = new_child(parent, parent_name + "_brush_entities")
    point_col = new_child(parent, parent_name + "_entities")
    for ent in root.blocks("entity"):
        cls = ent.get("classname", "entity")
        solids = ent.blocks("solid")
        if solids:
            n_solids += len(solids)
            me = build_mesh(cls, solids, scale)
            if me:
                obj = bpy.data.objects.new("%s_%s" % (cls, ent.get("id", "?")), me)
                obj["classname"] = cls
                if ent.get("targetname"):
                    obj["targetname"] = ent.get("targetname")
                if cls.startswith("trigger_"):
                    obj.display_type = "WIRE"
                brush_col.objects.link(obj)
                n_brush_ents += 1
        elif import_entities and point_entity(ent, scale, point_col):
            n_points += 1

    context.scene["hammerlink_path"] = filepath
    context.scene["hammerlink_scale"] = scale
    context.scene["hammerlink_per_brush"] = per_brush
    context.scene["hammerlink_import_entities"] = import_entities

    settings = context.scene.hammerlink
    settings.bridge_map_name = stem
    version_blocks = root.blocks("versioninfo")
    if version_blocks:
        try:
            settings.bridge_map_version = max(0, int(version_blocks[0].get("mapversion", "0")))
        except (TypeError, ValueError):
            pass

    setup_viewports(context, scale)
    live_sync.seed_watch_baseline(filepath)
    live_sync.ensure_vmf_watcher(context)
    summary = "VMF: %d brushes (%d displacements), %d brush entities, %d point entities; %d textures loaded"
    op.report(
        {"INFO"},
        summary % (n_solids, n_disp, n_brush_ents, n_points, materials.TEXTURE_IMPORT_STATS["loaded"]),
    )
    if materials.TEXTURE_IMPORT_STATS["missing"] or materials.TEXTURE_IMPORT_STATS["errors"]:
        details = (materials.TEXTURE_IMPORT_STATS["missing"] + materials.TEXTURE_IMPORT_STATS["errors"])[:4]
        op.report({"WARNING"}, "Texture issues: " + "; ".join(details))

    p = hl_ctx.addon_prefs(context)
    if import_entities and settings.auto_place and p and p.model_lib:
        library.place_models(op, context)
    return {"FINISHED"}
