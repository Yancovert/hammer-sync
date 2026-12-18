"""Convert tagged Blender blockout meshes into convex VMF solids for func_instance."""

from collections import deque
import math
import os

import bmesh
import bpy

from . import context as hl_ctx
from . import vmf


def is_brush_object(obj):
    return obj is not None and obj.type == "MESH" and bool(obj.get("hl_brush"))


def resolve_brush_instance_path(context):
    """Return the path for the generated brush func_instance VMF."""
    settings = context.scene.hammerlink
    configured = (settings.brush_instance_file or "").strip()
    map_path = context.scene.get("hammerlink_path", "")

    if configured and not configured.startswith("//"):
        return bpy.path.abspath(configured)
    if map_path:
        abs_map = bpy.path.abspath(map_path)
        stem = os.path.splitext(os.path.basename(abs_map))[0]
        return os.path.join(os.path.dirname(abs_map), stem + "_brushes.vmf")
    if configured:
        return hl_ctx.resolve_work_dir(configured)
    return os.path.join(hl_ctx.resolve_work_dir("//hammer_link_export"), "blender_brushes.vmf")


def _object_face_material(obj, mat_index):
    default_mat = str(obj.get("hl_brush_material") or "DEV/DEV_MEASUREGENERIC01")
    if mat_index < 0 or mat_index >= len(obj.material_slots):
        return default_mat
    mat = obj.material_slots[mat_index].material
    if mat is None:
        return default_mat
    if mat.get("hammerlink_vtf_source"):
        return str(mat["hammerlink_vtf_source"])
    if getattr(mat, "hl_texture", ""):
        return str(mat.hl_texture)
    return default_mat


def _split_face_islands(bm):
    """Split a BMesh into connected face-island BMeshes."""
    bm.faces.ensure_lookup_table()
    visited = set()
    islands = []
    for start in bm.faces:
        if start.index in visited:
            continue
        comp_faces = []
        queue = deque([start])
        visited.add(start.index)
        while queue:
            f = queue.popleft()
            comp_faces.append(f)
            for edge in f.edges:
                for linked in edge.link_faces:
                    if linked.index not in visited:
                        visited.add(linked.index)
                        queue.append(linked)

        sub = bmesh.new()
        vmap = {}
        for f in comp_faces:
            verts = []
            for v in f.verts:
                nv = vmap.get(v.index)
                if nv is None:
                    nv = sub.verts.new(v.co)
                    vmap[v.index] = nv
                verts.append(nv)
            try:
                nf = sub.faces.new(verts)
                nf.material_index = f.material_index
            except ValueError:
                pass
        if len(sub.faces) >= 4:
            islands.append(sub)
        else:
            sub.free()
    return islands


def _build_hull_bmesh(bm):
    hull = bmesh.new()
    for v in bm.verts:
        hull.verts.new(v.co)
    hull.verts.ensure_lookup_table()
    res = bmesh.ops.convex_hull(hull, input=hull.verts)
    unused = list(
        dict.fromkeys(
            g
            for g in res.get("geom_interior", []) + res.get("geom_unused", [])
            if isinstance(g, bmesh.types.BMVert) and g.is_valid
        )
    )
    if unused:
        bmesh.ops.delete(hull, geom=unused, context="VERTS")
    return hull


def bmesh_is_convex(bm, tolerance=1e-6):
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    if len(bm.verts) < 4 or len(bm.faces) < 4:
        return False
    if not bm.edges or not all(e.is_manifold for e in bm.edges):
        return False
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    vol = abs(bm.calc_volume(signed=True))
    if vol <= tolerance:
        return False

    hull = _build_hull_bmesh(bm)
    try:
        if len(hull.faces) < 4:
            return False
        bmesh.ops.recalc_face_normals(hull, faces=hull.faces)
        hull_vol = abs(hull.calc_volume(signed=True))
        return hull_vol > tolerance and vol >= hull_vol * 0.999
    finally:
        hull.free()


def _wrap_convex_hull(bm):
    hull = _build_hull_bmesh(bm)
    bmesh.ops.dissolve_limit(hull, angle_limit=math.radians(0.5), verts=hull.verts, edges=hull.edges)
    bmesh.ops.recalc_face_normals(hull, faces=hull.faces)
    return hull


def _best_plane_triplet(face):
    pts = [v.co.copy() for v in face.verts]
    if len(pts) < 3:
        return None
    best = None
    best_area = 0.0
    p0 = pts[0]
    for i in range(1, len(pts) - 1):
        for j in range(i + 1, len(pts)):
            cross = (pts[i] - p0).cross(pts[j] - p0)
            area2 = cross.length_squared
            if area2 > best_area:
                best_area = area2
                best = (p0, pts[i], pts[j], cross)
    if best is None or best_area < 1e-10:
        return None
    a, b, c, cross = best
    if cross.dot(face.normal) < 0:
        return (tuple(a), tuple(c), tuple(b), tuple(face.normal))
    return (tuple(a), tuple(b), tuple(c), tuple(face.normal))


def object_to_vmf_solids(context, obj, inv_scale):
    """Extract VMF convex solids and any concavity warnings from a Blender mesh."""
    dg = context.evaluated_depsgraph_get()
    ev = obj.evaluated_get(dg)
    me = ev.to_mesh()
    bm = bmesh.new()
    solids = []
    warnings = []
    try:
        bm.from_mesh(me)
        m = ev.matrix_world
        for v in bm.verts:
            v.co = (m @ v.co) * inv_scale
        islands = _split_face_islands(bm)
        for idx, island in enumerate(islands, start=1):
            work_bm = island
            try:
                bmesh.ops.dissolve_limit(
                    work_bm,
                    angle_limit=math.radians(0.5),
                    verts=work_bm.verts,
                    edges=work_bm.edges,
                )
                if not bmesh_is_convex(work_bm):
                    warnings.append(
                        "%s (island %d): non-convex mesh wrapped in convex hull" % (obj.name, idx)
                    )
                    wrapped = _wrap_convex_hull(work_bm)
                    work_bm.free()
                    work_bm = wrapped
                else:
                    bmesh.ops.recalc_face_normals(work_bm, faces=work_bm.faces)

                faces_data = []
                for face in work_bm.faces:
                    tri = _best_plane_triplet(face)
                    if tri is None:
                        continue
                    p1, p2, p3, norm = tri
                    mat = _object_face_material(obj, face.material_index)
                    faces_data.append((p1, p2, p3, norm, mat))
                if len(faces_data) >= 4:
                    solids.append(faces_data)
            finally:
                work_bm.free()
    finally:
        bm.free()
        ev.to_mesh_clear()
    return solids, warnings


def export_brush_instance(context):
    """Write all tagged hl_brush objects to the brush func_instance VMF.

    Returns (solid_count, out_path, warnings, error_message).
    """
    scene = context.scene
    inv_scale = 1.0 / scene.get("hammerlink_scale", 1.0)
    brush_objs = [o for o in scene.objects if is_brush_object(o)]
    if not brush_objs:
        return 0, "", [], None

    out_path = resolve_brush_instance_path(context)
    all_solids = []
    warnings = []
    for obj in brush_objs:
        solids, obj_warn = object_to_vmf_solids(context, obj, inv_scale)
        all_solids.extend(solids)
        warnings.extend(obj_warn)

    if not all_solids:
        return 0, out_path, warnings, "Tagged brush objects produced no valid convex solids"

    err = vmf.write_brush_instance_file(out_path, all_solids)
    return len(all_solids), out_path, warnings, err
