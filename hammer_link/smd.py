"""Pure-Python SMD, QC, and export geometry diagnostics."""

import re

from .vmf import Vec3

PHYS_RE = re.compile(r"_phys(\.\d+)?$", re.IGNORECASE)


def smd_text(tris):
    """Format [(material, [(pos, normal, uv) x3]), ...] into Valve SMD text."""
    out = [
        "version 1",
        "nodes",
        '0 "root" -1',
        "end",
        "skeleton",
        "time 0",
        "0 0 0 0 0 0 0",
        "end",
        "triangles",
    ]
    for mat, verts in tris:
        out.append(mat)
        for p, n, uv in verts:
            out.append("0 %.6f %.6f %.6f %.6f %.6f %.6f %.6f %.6f 1 0 1.0" % (*p, *n, *uv))
    out.append("end")
    return "\n".join(out) + "\n"


def effective_cdmaterials(model, configured):
    """Return the shared $cdmaterials path for QC, VMT, and VTF outputs."""
    model = model.replace("\\", "/").strip("/")
    configured = (configured or "").replace("\\", "/").strip().strip("/")
    if not configured or configured.lower() == "models/custom/my_prop":
        return "models/" + model + "/"
    return configured + "/"


def qc_text(model, ref, phys, cdmaterials, surfaceprop, static, concave, mass, skinfamilies=None):
    """Generate a Source QC script for studiomdl compilation."""
    lines = ['$modelname "%s.mdl"' % model]
    if static:
        lines.append("$staticprop")
    lines += [
        '$surfaceprop "%s"' % surfaceprop,
        '$body "body" "%s"' % ref,
        '$cdmaterials "%s"' % cdmaterials.replace("\\", "/"),
        '$sequence idle "%s" loop fps 1' % ref,
    ]
    if skinfamilies and len(skinfamilies) > 1:
        lines.append('$texturegroup "skinfamilies"')
        lines.append("{")
        for row in skinfamilies:
            cols = " ".join('"%s"' % str(item).replace('"', "") for item in row)
            lines.append("\t{ %s }" % cols)
        lines.append("}")
    if phys:
        lines += ['$collisionmodel "%s" {' % phys]
        if concave:
            lines += ["\t$concave", "\t$maxconvexpieces 32"]
        lines += ["\t$mass %g" % mass, "}"]
    return "\n".join(lines) + "\n"


def analyze_smd_triangles(tris, label):
    """Inspect exported triangles for duplicates, degenerate faces, and thin bounds."""
    points = [v[0] for _mat, verts in tris for v in verts]
    if not points:
        return [label + ": no triangles"], {"triangles": 0, "duplicates": 0, "degenerate": 0}
    mins = [min(float(p[i]) for p in points) for i in range(3)]
    maxs = [max(float(p[i]) for p in points) for i in range(3)]
    dims = [maxs[i] - mins[i] for i in range(3)]
    seen, duplicates, degenerate = set(), 0, 0
    for _mat, verts in tris:
        coords = [tuple(round(float(c), 6) for c in v[0]) for v in verts]
        # preserve winding so adjacent opposite-facing $concave hulls don't flag as dupes
        key = min(
            (coords[0], coords[1], coords[2]),
            (coords[1], coords[2], coords[0]),
            (coords[2], coords[0], coords[1]),
        )
        if key in seen:
            duplicates += 1
        else:
            seen.add(key)
        a, b, c = (Vec3(v[0]) for v in verts)
        cross = (b - a).cross(c - a)
        if cross.dot(cross) < 1e-12:
            degenerate += 1
    lines = [
        "%s:" % label,
        "  triangles: %d" % len(tris),
        "  exported bounds (Source units): X %.4f, Y %.4f, Z %.4f" % tuple(dims),
        "  duplicate triangles: %d" % duplicates,
        "  zero/near-zero-area triangles: %d" % degenerate,
        "  smallest overall axis: %.4f Source units" % min(dims),
    ]
    thin = [axis for axis, size in zip("XYZ", dims) if size < 0.5]
    if thin:
        lines.append("  WARNING: overall bounds below 0.5 on axis: %s" % ", ".join(thin))
    if duplicates:
        lines.append("  WARNING: duplicate triangles may indicate overlapping geometry")
    if degenerate:
        lines.append("  WARNING: degenerate triangles may confuse studiomdl")
    return lines, {
        "triangles": len(tris),
        "duplicates": duplicates,
        "degenerate": degenerate,
        "dimensions": dims,
    }
