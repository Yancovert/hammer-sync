"""Blender collision hull tools, SMD/QC exporter, and studiomdl compilation."""

import math
import os

import bmesh
import bpy
from mathutils import Euler

from . import brush_sync
from . import context as hl_ctx
from . import materials
from . import platform_paths
from . import smd


def mesh_is_convex(context, obj, tolerance=1e-6):
    """Return True when a closed manifold mesh matches its convex hull volume."""
    dg = context.evaluated_depsgraph_get()
    ob_eval = obj.evaluated_get(dg)
    me = ob_eval.to_mesh()
    source_bm = bmesh.new()
    try:
        source_bm.from_mesh(me)
        return brush_sync.bmesh_is_convex(source_bm, tolerance=tolerance)
    except Exception:
        return False
    finally:
        source_bm.free()
        ob_eval.to_mesh_clear()


def mesh_triangles(context, obj, scale, ref_inv, export_rotation):
    """Extract evaluated triangles relative to ref_inv with export transforms applied."""
    ob_eval = obj.evaluated_get(context.evaluated_depsgraph_get())
    me = ob_eval.to_mesh()
    try:
        if hasattr(me, "calc_normals_split"):
            me.calc_normals_split()
        me.calc_loop_triangles()
        uv_layer = me.uv_layers.active.data if me.uv_layers.active else None
        use_corner = hasattr(me, "corner_normals")
        m = ref_inv @ obj.matrix_world
        nm = m.to_3x3().inverted_safe().transposed()
        mats = [materials.mat_name(mt) for mt in me.materials]

        tris = []
        for tri in me.loop_triangles:
            mi = tri.material_index
            mat = mats[mi] if mi < len(mats) else "no_material"
            verts = []
            for li in tri.loops:
                co = export_rotation @ (m @ me.vertices[me.loops[li].vertex_index].co)
                raw = me.corner_normals[li].vector if use_corner else me.loops[li].normal
                n = (export_rotation @ (nm @ raw)).normalized()
                uv = tuple(uv_layer[li].uv) if uv_layer else (0.0, 0.0)
                verts.append(((co[0] * scale, co[1] * scale, co[2] * scale), tuple(n), uv))
            tris.append((mat, verts))
        return tris
    finally:
        ob_eval.to_mesh_clear()


def make_collision_mesh(op, context, shape):
    sel = [o for o in context.selected_objects if o.type == "MESH" and not smd.PHYS_RE.search(o.name)]
    if not sel:
        op.report({"ERROR"}, "Select the visual mesh(es) first")
        return {"CANCELLED"}
    ref = context.active_object if context.active_object in sel else sel[0]
    frame = ref.matrix_world.copy()
    inv = frame.inverted_safe()

    dg = context.evaluated_depsgraph_get()
    bm = bmesh.new()
    pts = []
    if shape == "CONCAVE":
        for o in sel:
            ev = o.evaluated_get(dg)
            me = ev.to_mesh()
            try:
                transform = inv @ ev.matrix_world
                new_verts = [bm.verts.new(transform @ v.co) for v in me.vertices]
                bm.verts.ensure_lookup_table()
                for poly in me.polygons:
                    face_verts = [new_verts[i] for i in poly.vertices]
                    if len(face_verts) >= 3:
                        try:
                            bm.faces.new(face_verts)
                        except ValueError:
                            pass
            finally:
                ev.to_mesh_clear()
        if len(bm.verts) < 3 or not bm.faces:
            bm.free()
            op.report({"ERROR"}, "Selected meshes have no usable faces")
            return {"CANCELLED"}
    else:
        for o in sel:
            ev = o.evaluated_get(dg)
            me = ev.to_mesh()
            try:
                transform = inv @ ev.matrix_world
                pts += [transform @ v.co for v in me.vertices]
            finally:
                ev.to_mesh_clear()
        if len(pts) < 4:
            bm.free()
            op.report({"ERROR"}, "Not enough geometry")
            return {"CANCELLED"}
        if shape == "BOX":
            lo = [min(p[i] for p in pts) for i in range(3)]
            hi = [max(p[i] for p in pts) for i in range(3)]
            for x in (lo[0], hi[0]):
                for y in (lo[1], hi[1]):
                    for z in (lo[2], hi[2]):
                        bm.verts.new((x, y, z))
        else:
            for point in pts:
                bm.verts.new(point)
        res = bmesh.ops.convex_hull(bm, input=bm.verts)
        unused = list({
            g for g in res.get("geom_interior", []) + res.get("geom_unused", [])
            if isinstance(g, bmesh.types.BMVert) and g.is_valid
        })
        if unused:
            bmesh.ops.delete(bm, geom=unused, context="VERTS")
        if not bm.faces:
            bm.free()
            op.report({"ERROR"}, "The mesh is flat, so no hull could be made")
            return {"CANCELLED"}
        bmesh.ops.dissolve_limit(bm, angle_limit=math.radians(1.0), verts=bm.verts, edges=bm.edges)

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)

    name = ref.name + "_phys"
    prefix = name.lower()
    for old in list(bpy.data.objects):
        if old is ref or old.type != "MESH":
            continue
        if old.parent == ref and smd.PHYS_RE.search(old.name) and old.name.lower().startswith(prefix):
            old_mesh = old.data
            bpy.data.objects.remove(old, do_unlink=True)
            if old_mesh is not None and old_mesh.users == 0:
                bpy.data.meshes.remove(old_mesh)

    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    (ref.users_collection[0] if ref.users_collection else context.scene.collection).objects.link(obj)
    obj.parent = ref
    obj.matrix_parent_inverse.identity()
    obj.matrix_basis.identity()
    obj.display_type = "WIRE"
    obj.select_set(True)
    op.report(
        {"INFO"},
        "Made %s (%d faces). Edit this hull; exporting either it or the visual mesh uses it automatically."
        % (name, len(mesh.polygons)),
    )
    return {"FINISHED"}


def export_model(op, context, do_compile=True, auto_hull=False):
    p = hl_ctx.addon_prefs(context)
    hl_ctx.auto_detect_paths(p)
    s = context.scene.hammerlink
    sel = [o for o in context.selected_objects if o.type == "MESH"]
    selected_phys = [o for o in sel if smd.PHYS_RE.search(o.name)]
    vis = [o for o in sel if not smd.PHYS_RE.search(o.name)]

    for hull in selected_phys:
        parent = hull.parent
        if parent is not None and parent.type == "MESH" and parent not in vis:
            vis.append(parent)
    if not vis and selected_phys:
        for hull in selected_phys:
            base = smd.PHYS_RE.sub("", hull.name)
            candidate = bpy.data.objects.get(base)
            if candidate is not None and candidate.type == "MESH" and candidate not in vis:
                vis.append(candidate)

    phys = list(selected_phys)
    for o in vis:
        for c in o.children:
            if c.type == "MESH" and smd.PHYS_RE.search(c.name) and c not in phys:
                phys.append(c)
        candidate = bpy.data.objects.get(o.name + "_phys")
        if candidate is not None and candidate.type == "MESH" and candidate not in phys:
            phys.append(candidate)
    phys = list(dict.fromkeys(phys))

    if len(phys) > 1:
        names = ", ".join(o.name for o in phys)
        op.report({"ERROR"}, "Multiple collision meshes found (%s). Keep one *_phys mesh per prop." % names)
        return {"CANCELLED"}
    if not vis:
        op.report({"ERROR"}, "Select the visual mesh or its *_phys collision hull")
        return {"CANCELLED"}
    if s.collision and not phys:
        if auto_hull:
            prev_active = context.view_layer.objects.active
            context.view_layer.objects.active = vis[0]
            if make_collision_mesh(op, context, "HULL") != {"FINISHED"}:
                return {"CANCELLED"}
            phys = [c for c in vis[0].children if c.type == "MESH" and smd.PHYS_RE.search(c.name)]
            if prev_active is not None:
                context.view_layer.objects.active = prev_active
        if not phys:
            op.report(
                {"ERROR"},
                "Collision export is enabled, but no *_phys mesh was found. Create or select <name>_phys.",
            )
            return {"CANCELLED"}

    ref_obj = context.active_object if context.active_object in vis else vis[0]
    model = s.model_path.strip().replace("\\", "/").strip("/")
    # if model_path is still the factory default, follow the object's tagged hl_model path
    if model.lower() == "custom/my_prop" and ref_obj.get("hl_model"):
        tagged_mdl = str(ref_obj["hl_model"]).strip().replace("\\", "/").strip("/")
        if tagged_mdl.lower().startswith("models/"):
            tagged_mdl = tagged_mdl[7:]
        if tagged_mdl:
            model = tagged_mdl
    if model.lower().endswith(".mdl"):
        model = model[:-4]
    if not model:
        op.report({"ERROR"}, "Set a model path first")
        return {"CANCELLED"}
    name = model.rsplit("/", 1)[-1]
    work = hl_ctx.resolve_work_dir(s.work_dir)
    out_dir = os.path.join(work, name)
    os.makedirs(out_dir, exist_ok=True)
    ref_inv = ref_obj.matrix_world.normalized().inverted()
    eff_scale = s.scale / context.scene.get("hammerlink_scale", 1.0)
    # studiomdl rotates raw smd geometry +90deg Z; +180deg align keeps blender +Y -> mdl +X at (0,0,0)
    export_rotation = Euler(
        (
            math.radians(s.export_rotate_x),
            math.radians(s.export_rotate_y),
            math.radians(s.export_rotate_z + 180.0),
        ),
        "XYZ",
    ).to_matrix()

    ref_tris = [t for o in vis for t in mesh_triangles(context, o, eff_scale, ref_inv, export_rotation)]
    if not ref_tris:
        op.report({"ERROR"}, "The selected meshes have no faces")
        return {"CANCELLED"}

    material_dir = smd.effective_cdmaterials(model, s.cdmaterials)
    ref_name = name + "_ref"
    phys_name = (name + "_phys") if s.collision else None
    with open(os.path.join(out_dir, ref_name + ".smd"), "w", newline="\n") as f:
        f.write(smd.smd_text(ref_tris))

    use_concave = False
    phys_tris = []
    if phys_name:
        phys_tris = [t for o in phys for t in mesh_triangles(context, o, eff_scale, ref_inv, export_rotation)]
        if not phys_tris:
            op.report({"ERROR"}, "The *_phys collision mesh has no exportable faces")
            return {"CANCELLED"}
        with open(os.path.join(out_dir, phys_name + ".smd"), "w", newline="\n") as f:
            f.write(smd.smd_text(phys_tris))
        use_concave = not all(mesh_is_convex(context, o) for o in phys)

    ver_str = ".".join(str(x) for x in hl_ctx.ADDON_VERSION)
    diagnostic_lines = [
        "Hammer Link %s export geometry report" % ver_str,
        "",
        "Export scale: %.8f" % eff_scale,
        "",
    ]
    ref_diag, _ref_stats = smd.analyze_smd_triangles(ref_tris, "VISUAL SMD")
    diagnostic_lines.extend(ref_diag)
    phys_stats = {"duplicates": 0, "degenerate": 0}
    if phys_name:
        diagnostic_lines.append("")
        phys_diag, phys_stats = smd.analyze_smd_triangles(phys_tris, "COLLISION SMD")
        diagnostic_lines.extend(phys_diag)
        diagnostic_lines.extend(["", "Collision mode: %s" % ("concave decomposition requested" if use_concave else "convex")])
    diagnostic_lines.extend(["", "Note: internal faces are not automatically removed; report is diagnostic only."])
    with open(os.path.join(out_dir, name + "_geometry_report.txt"), "w", newline="\n") as f:
        f.write("\n".join(diagnostic_lines) + "\n")

    if phys_stats.get("duplicates") or phys_stats.get("degenerate"):
        op.report(
            {"WARNING"},
            "Collision SMD has %d duplicate and %d degenerate triangles; see geometry report"
            % (phys_stats.get("duplicates", 0), phys_stats.get("degenerate", 0)),
        )

    base_mats = {}
    for o in vis:
        for slot in o.material_slots:
            if slot.material:
                base_mats.setdefault(materials.mat_name(slot.material), slot.material)

    tex_by_name = {mname: (mat.hl_texture if mat else "") for mname, mat in base_mats.items()}
    used = {}
    for t in ref_tris:
        if t[0] not in used:
            used[t[0]] = tex_by_name.get(t[0], "")

    base_names = list(used)
    skin_specs = []
    skinfamilies = []
    max_skins = max((len(getattr(base_mats.get(n), "hl_skins", ())) for n in base_names), default=0)
    if max_skins > 0:
        skinfamilies.append(list(base_names))
        used_names = set(base_names)
        for skin_idx in range(max_skins):
            row = []
            for bname in base_names:
                bmat = base_mats.get(bname)
                slots = list(getattr(bmat, "hl_skins", ())) if bmat else []
                if skin_idx < len(slots):
                    entry = slots[skin_idx]
                    smat = getattr(entry, "material", None)
                    stex = (getattr(entry, "texture", "") or "").strip()
                    if smat is not None:
                        sname = materials.mat_name(smat)
                        if sname == bname or sname in used_names:
                            sname = "%s_skin%d" % (bname, skin_idx + 1)
                        used_names.add(sname)
                        skin_specs.append((sname, smat, (smat.hl_texture or "").strip()))
                        row.append(sname)
                        continue
                    if stex:
                        sname = "%s_skin%d" % (bname, skin_idx + 1)
                        used_names.add(sname)
                        skin_specs.append((sname, None, stex))
                        row.append(sname)
                        continue
                row.append(bname)
            skinfamilies.append(row)

    qc_path = os.path.join(out_dir, name + ".qc")
    with open(qc_path, "w", newline="\n") as f:
        f.write(
            smd.qc_text(
                model,
                ref_name,
                phys_name,
                material_dir,
                s.surfaceprop,
                s.static_prop,
                use_concave,
                s.mass,
                skinfamilies=skinfamilies,
            )
        )

    ref_obj["hl_model"] = "models/%s.mdl" % model

    game_dir = os.path.normpath(bpy.path.abspath(p.game_dir)) if (p and p.game_dir) else ""
    wine_ctx = hl_ctx.wine_context_from_prefs(context)
    vmt_note = ""
    if game_dir and os.path.isfile(os.path.join(game_dir, "gameinfo.txt")):
        cd_parts = [x for x in material_dir.replace("\\", "/").split("/") if x]
        vt = platform_paths.detect_vtfcmd(p.vtfcmd if (p and p.vtfcmd) else "", getattr(bpy.app, "binary_path", ""))
        used_all = dict(used)
        mat_jobs = [(mname, base_mats.get(mname)) for mname in used]
        for sname, smat, stex in skin_specs:
            used_all[sname] = stex
            if smat is not None:
                mat_jobs.append((sname, smat))

        converted, failed, unconverted = 0, [], 0
        for mname, mat_obj in mat_jobs:
            img = materials.material_image(mat_obj) if (mat_obj is not None and not used_all.get(mname)) else None
            if img is None:
                continue
            if not vt:
                unconverted += 1
                continue
            custom_content = os.path.join(game_dir, "custom", "hammer_link")
            err = materials.convert_image_to_vtf(
                vt,
                img,
                mname,
                os.path.join(custom_content, "materials", *cd_parts),
                os.path.join(out_dir, "textures"),
                wine_ctx=wine_ctx,
            )
            if err:
                failed.append("%s: %s" % (mname, err))
            else:
                used_all[mname] = "/".join(cd_parts + [mname])
                converted += 1
        try:
            nvmt = materials.write_vmts(
                os.path.join(game_dir, "custom", "hammer_link"),
                material_dir,
                used_all,
                s.default_texture,
            )
            vmt_note += "; wrote %d material file%s to tf/custom/hammer_link" % (nvmt, "" if nvmt == 1 else "s")
        except OSError as exc:
            vmt_note += "; could not write material files (%s)" % exc
        if len(skinfamilies) > 1:
            vmt_note += "; %d skin families" % len(skinfamilies)
        if converted:
            vmt_note += "; converted %d image%s to VTF" % (converted, "" if converted == 1 else "s")
        if failed:
            vmt_note += "; texture conversion failed for " + ", ".join(failed)
        if unconverted:
            vmt_note += "; set the VTFCmd path to convert your images"
    elif not do_compile:
        vmt_note = "; no material files written (set the game folder)"

    if not do_compile:
        op.report({"INFO"}, "Wrote SMD + QC + geometry report to " + out_dir + vmt_note)
        return {"FINISHED"}

    if p is None:
        op.report({"ERROR"}, "Install Hammer Link as an add-on so its paths can be saved")
        return {"CANCELLED"}
    exe = bpy.path.abspath(p.studiomdl) if p.studiomdl else ""
    game = os.path.normpath(bpy.path.abspath(p.game_dir)) if p.game_dir else ""
    if not exe or not os.path.isfile(exe):
        op.report({"ERROR"}, "Set the path to studiomdl.exe")
        return {"CANCELLED"}
    if not game or not os.path.isfile(os.path.join(game, "gameinfo.txt")):
        op.report({"ERROR"}, "Game folder must be the folder that contains gameinfo.txt")
        return {"CANCELLED"}

    try:
        r = platform_paths.run_windows_tool(
            exe,
            ["-nop4", "-game", game, qc_path],
            wine_ctx=wine_ctx,
            path_arg_indices=(2, 3),
            timeout=600,
        )
    except (OSError, Exception) as exc:
        op.report({"ERROR"}, "Could not run studiomdl: %s" % exc)
        return {"CANCELLED"}

    log = (r.stdout or "") + (r.stderr or "")
    with open(os.path.join(out_dir, "compile.log"), "w") as f:
        f.write(log)
    mdl = os.path.join(game, "models", *model.split("/")) + ".mdl"
    if r.returncode == 0 and os.path.isfile(mdl):
        op.report({"INFO"}, "Compiled models/%s.mdl%s" % (model, vmt_note))
        return {"FINISHED"}
    lines = [l for l in log.splitlines() if l.strip()]
    op.report({"ERROR"}, "studiomdl failed: " + " | ".join(lines[-3:]) + " (see compile.log)")
    return {"CANCELLED"}
