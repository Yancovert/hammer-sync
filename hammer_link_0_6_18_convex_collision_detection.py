bl_info = {
    "name": "Hammer Link (Prop Bases)",
    "author": "",
    "version": (0, 6, 18),
    "blender": (3, 6, 0),
    "location": "File > Import > Source VMF (reference), View3D sidebar > Hammer Link",
    "description": "Imports VMF reference geometry and syncs Blender Prop Bases to Hammer++",
    "category": "Import-Export",
}

import colorsys
import struct
import tempfile
import difflib
import math
import os
import re
import shutil
import subprocess
import zlib
import uuid

import bmesh
import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty, StringProperty
from bpy_extras.io_utils import ImportHelper
from mathutils import Euler, Vector

# --------------------------------------------------------------------------
# VMF (KeyValues) parsing
# --------------------------------------------------------------------------

_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([{}])|([^\s{}"]+)')
_NUM = re.compile(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")


class Block:
    __slots__ = ("name", "props", "children")

    def __init__(self, name):
        self.name = name
        self.props = {}
        self.children = []

    def get(self, key, default=""):
        return self.props.get(key, default)

    def blocks(self, name):
        return [c for c in self.children if c.name == name]


def parse_vmf(text):
    toks = []
    for m in _TOKEN.finditer(text):
        if m.group(1) is not None:
            toks.append(("s", m.group(1)))
        elif m.group(2):
            toks.append((m.group(2), m.group(2)))
        else:
            toks.append(("w", m.group(3)))

    root = Block("root")
    stack = [root]
    i = 0
    while i < len(toks):
        kind, val = toks[i]
        nxt = toks[i + 1] if i + 1 < len(toks) else (None, None)
        if kind == "}":
            if len(stack) > 1:
                stack.pop()
            i += 1
        elif kind in ("s", "w") and nxt[0] == "{":
            blk = Block(val)
            stack[-1].children.append(blk)
            stack.append(blk)
            i += 2
        elif kind == "s" and nxt[0] == "s":
            stack[-1].props[val] = nxt[1]
            i += 2
        else:
            i += 1
    return root


def floats(s):
    return [float(x) for x in _NUM.findall(s or "")]


# --------------------------------------------------------------------------
# Brush geometry: planes -> convex polygons
# --------------------------------------------------------------------------

def _base_quad(n, d, size=131072.0):
    up = Vector((0, 0, 1)) if abs(n.z) < 0.9 else Vector((1, 0, 0))
    u = n.cross(up).normalized()
    v = n.cross(u)
    c = n * d
    return [c - u * size - v * size, c + u * size - v * size,
            c + u * size + v * size, c - u * size + v * size]


def _clip(poly, n, d, eps=1e-3):
    """Keep the part of poly where n.x - d <= 0."""
    out = []
    for i, a in enumerate(poly):
        b = poly[(i + 1) % len(poly)]
        da, db = n.dot(a) - d, n.dot(b) - d
        a_in, b_in = da <= eps, db <= eps
        if a_in:
            out.append(a)
        if a_in != b_in:
            out.append(a + (b - a) * (da / (da - db)))
    return out


def _dedupe(poly, eps=1e-3):
    out = []
    for p in poly:
        if not out or (p - out[-1]).length > eps:
            out.append(p)
    if len(out) > 1 and (out[0] - out[-1]).length <= eps:
        out.pop()
    return out


def _grid(block, key, per, n, default):
    """Read the rowN keys of a dispinfo sub-block into n*n items (float or Vector)."""
    out = [default] * (n * n)
    sub = block.blocks(key)
    if not sub:
        return out
    for r in range(n):
        vals = floats(sub[0].get("row%d" % r))
        for c in range(n):
            chunk = vals[c * per:(c + 1) * per]
            if len(chunk) == per:
                out[r * n + c] = chunk[0] if per == 1 else Vector(chunk)
    return out


def displaced_quads(side, poly, face_normal, mat):
    """Turn one displacement side into a grid of quads, following Valve's
    CCoreDispInfo::GenerateDispSurf (source-sdk-2013, builddisp.cpp)."""
    disp = side.blocks("dispinfo")[0]
    poly = _dedupe(poly)
    try:
        power = int(float(disp.get("power", "2")))
    except ValueError:
        power = 2
    if len(poly) != 4 or not 2 <= power <= 4:
        return [(poly, mat, side)]
    n = (1 << power) + 1

    start = Vector((floats(disp.get("startposition")) + [0.0, 0.0, 0.0])[:3])
    corners = list(reversed(poly))          # Source winds faces clockwise
    s = min(range(4), key=lambda k: (corners[k] - start).length)
    c = corners[s:] + corners[:s]           # c[0] is the start corner

    normals = _grid(disp, "normals", 3, n, Vector((0, 0, 1)))
    dists = _grid(disp, "distances", 1, n, 0.0)
    offsets = _grid(disp, "offsets", 3, n, Vector((0, 0, 0)))
    elevation = (floats(disp.get("elevation")) or [0.0])[0]
    elev = face_normal * elevation

    inv = 1.0 / (n - 1)
    e0 = (c[1] - c[0]) * inv
    e1 = (c[2] - c[3]) * inv
    grid = []
    for i in range(n):
        a = c[0] + e0 * i
        b = c[3] + e1 * i
        seg = (b - a) * inv
        for j in range(n):
            k = i * n + j
            grid.append(a + seg * j + elev + normals[k] * dists[k] + offsets[k])

    quads = []
    for i in range(n - 1):
        for j in range(n - 1):
            k = i * n + j
            quads.append(([grid[k], grid[k + 1], grid[k + n + 1], grid[k + n]], mat, side))
    return quads


def solid_polygons(solid):
    """Return [(polygon_points, material_name, source_side), ...] for one VMF solid.
    Displacement sides come back as quad grids; a solid that holds a
    displacement skips its other (hidden) sides."""
    raw, pts = [], []
    for side in solid.blocks("side"):
        nums = floats(side.get("plane"))
        if len(nums) < 9:
            continue
        p1, p2, p3 = (Vector(nums[i:i + 3]) for i in (0, 3, 6))
        n = (p3 - p1).cross(p2 - p1)
        if n.length < 1e-9:
            continue
        raw.append((n.normalized(), p1, side.get("material", ""), side))
        pts += [p1, p2, p3]
    if len(raw) < 4:
        return []

    # Orient every normal outward using a point inside the brush.
    center = sum(pts, Vector()) / len(pts)
    planes = []
    for n, p1, mat, side in raw:
        if n.dot(center - p1) > 0:
            n = -n
        planes.append((n, n.dot(p1), mat, side))
    has_disp = any(p[3].blocks("dispinfo") for p in planes)

    result = []
    for i, (n, d, mat, side) in enumerate(planes):
        poly = _base_quad(n, d)
        for j, (n2, d2, _m, _s) in enumerate(planes):
            if j != i and len(poly) >= 3:
                poly = _clip(poly, n2, d2)
        if len(poly) < 3:
            continue
        if side.blocks("dispinfo"):
            result.extend(displaced_quads(side, poly, n, mat))
        elif not has_disp:
            result.append((poly, mat, side))
    return result


# --------------------------------------------------------------------------
# Colors: tools get fixed colors, everything else a stable pastel per name
# --------------------------------------------------------------------------

TOOL_COLORS = {
    "toolsnodraw": (0.35, 0.35, 0.38),
    "toolsskybox": (0.35, 0.65, 1.00),
    "toolsskybox2d": (0.35, 0.65, 1.00),
    "toolsskip": (1.00, 0.50, 0.10),
    "toolshint": (1.00, 0.90, 0.10),
    "toolsclip": (0.80, 0.20, 0.80),
    "toolsplayerclip": (0.20, 0.35, 1.00),
    "toolsnpcclip": (0.50, 0.20, 0.90),
    "toolsinvisible": (0.90, 0.50, 0.70),
    "toolsinvisibleladder": (0.20, 0.90, 0.50),
    "toolstrigger": (1.00, 0.15, 0.15),
    "toolsareaportal": (0.10, 0.80, 0.80),
    "toolsblock_los": (0.60, 0.40, 0.10),
    "toolsblocklight": (0.15, 0.15, 0.15),
    "toolsblockbullets": (0.70, 0.70, 0.20),
    "toolsblack": (0.00, 0.00, 0.00),
    "toolsfog": (0.70, 0.80, 0.90),
    "toolsdotted": (0.80, 0.80, 0.80),
    "toolsoccluder": (0.40, 0.90, 0.20),
}


def material_color(name):
    low = name.lower().replace("\\", "/")
    base = low.rsplit("/", 1)[-1]
    if low.startswith("tools/") and base in TOOL_COLORS:
        return (*TOOL_COLORS[base], 1.0)
    if "water" in low:
        return (0.10, 0.30, 0.90, 1.0)
    hue = (zlib.crc32(low.encode()) % 360) / 360.0
    r, g, b = colorsys.hsv_to_rgb(hue, 0.25, 0.80)
    return (r, g, b, 1.0)


_VPK_INDEX = {}
_VPK_MAGIC = 0x55AA1234
_VPK_DIRS_BY_ROOT = {}
_VPK_FILE_CACHE = {}
_VPK_LAST_ERROR = ""


def _read_cstring(data, pos):
    end = data.find(b"\0", pos)
    if end < 0:
        return "", len(data)
    return data[pos:end].decode("utf-8", "replace"), end + 1


def _vpk_index(vpk_path):
    """Read a Source VPK directory tree and cache its normalized file index."""
    vpk_path = os.path.normpath(vpk_path)
    cached = _VPK_INDEX.get(vpk_path)
    if cached is not None:
        return cached
    result = {}
    try:
        with open(vpk_path, "rb") as f:
            data = f.read()
        magic, version, tree_size = struct.unpack_from("<III", data, 0)
        if magic != _VPK_MAGIC or version not in (1, 2):
            _VPK_INDEX[vpk_path] = result
            return result
        tree_start = 12 if version == 1 else 28
        tree_end = tree_start + tree_size
        if tree_end > len(data):
            _VPK_INDEX[vpk_path] = result
            return result
        pos = tree_start
        while pos < tree_end:
            ext, pos = _read_cstring(data, pos)
            if not ext:
                break
            while pos < tree_end:
                folder, pos = _read_cstring(data, pos)
                if not folder:
                    break
                while pos < tree_end:
                    filename, pos = _read_cstring(data, pos)
                    if not filename:
                        break
                    if pos + 18 > tree_end:
                        raise ValueError("truncated VPK directory entry")
                    crc, preload, archive, offset, length, terminator = struct.unpack_from("<IHHIIH", data, pos)
                    pos += 18
                    pre = data[pos:pos + preload]
                    pos += preload
                    if terminator != 0xFFFF:
                        raise ValueError("invalid VPK directory-entry terminator")
                    rel = filename + ("." + ext if ext else "")
                    if folder != " ":
                        rel = folder + "/" + rel
                    result[rel.replace("\\", "/").lower()] = (archive, offset, length, pre, tree_end)
        _VPK_INDEX[vpk_path] = result
    except (OSError, ValueError, struct.error):
        _VPK_INDEX[vpk_path] = result
    return result


def _vpk_read(vpk_path, entry):
    """Read an entry from its numbered chunk or the directory VPK itself."""
    archive, offset, length, preload, data_start = entry
    if archive == 0x7FFF:
        with open(vpk_path, "rb") as f:
            f.seek(data_start + offset)
            payload = f.read(length)
    else:
        base = vpk_path[:-8]  # *_dir.vpk -> *
        chunk = base + "_%03d.vpk" % archive
        if not os.path.isfile(chunk):
            raise FileNotFoundError("VPK entry is indexed, but its chunk is missing: " + chunk)
        with open(chunk, "rb") as f:
            f.seek(offset)
            payload = f.read(length)
    if len(payload) != length:
        raise IOError("VPK chunk ended before the indexed file was complete")
    return preload + payload


def _material_search_roots(game):
    """Return TF2 mounted content roots, including loose/VPK content in tf/custom."""
    game = os.path.normpath(game)
    roots = [game]
    parent = os.path.dirname(game)
    leaf = os.path.basename(game).lower()
    tf_dir = game if leaf == "tf" else (os.path.join(game, "tf") if os.path.isdir(os.path.join(game, "tf")) else "")
    if tf_dir:
        custom = os.path.join(tf_dir, "custom")
        # Source custom content is commonly packaged as custom/<addon>/materials/...
        # Search the custom root and each immediate addon folder before mounted HL2.
        if os.path.isdir(custom):
            roots.append(custom)
            try:
                for entry in sorted(os.listdir(custom), key=str.lower):
                    addon_root = os.path.join(custom, entry)
                    if os.path.isdir(addon_root):
                        roots.append(addon_root)
            except OSError:
                pass
    if leaf == "tf":
        roots.append(os.path.join(parent, "hl2"))
    elif os.path.isdir(os.path.join(game, "tf")):
        roots.append(os.path.join(game, "hl2"))
    # Deduplicate while preserving TF2/custom-first search order.
    result, seen = [], set()
    for root in roots:
        key = os.path.normcase(os.path.abspath(root))
        if key not in seen and os.path.isdir(root):
            seen.add(key)
            result.append(root)
    return result


def _vpk_dirs_for_root(root):
    key = os.path.normcase(os.path.abspath(root))
    if key not in _VPK_DIRS_BY_ROOT:
        found = []
        for walk_root, _dirs, files in os.walk(root):
            for fn in files:
                if fn.lower().endswith("_dir.vpk"):
                    found.append(os.path.join(walk_root, fn))
        _VPK_DIRS_BY_ROOT[key] = sorted(found, key=lambda x: ("textures" not in x.lower(), x.lower()))
    return _VPK_DIRS_BY_ROOT[key]


def _find_material_file(game, relpath):
    """Find loose or VPK-packed material files across TF2 and mounted HL2 content."""
    global _VPK_LAST_ERROR
    rel = relpath.replace("\\", "/").strip("/")
    if not rel.lower().startswith("materials/"):
        rel = "materials/" + rel
    cache_key = (os.path.normcase(os.path.abspath(game)), rel.lower())
    cached = _VPK_FILE_CACHE.get(cache_key)
    if cached and os.path.isfile(cached):
        return cached
    _VPK_LAST_ERROR = ""
    for root in _material_search_roots(game):
        direct = os.path.join(root, *rel.split("/"))
        if os.path.isfile(direct):
            _VPK_FILE_CACHE[cache_key] = direct
            return direct
        for vp in _vpk_dirs_for_root(root):
            ent = _vpk_index(vp).get(rel.lower())
            if ent:
                try:
                    payload = _vpk_read(vp, ent)
                    cache = os.path.join(tempfile.gettempdir(), "hammer_link_vpk_cache")
                    out = os.path.join(cache, os.path.basename(root), *rel.split("/"))
                    os.makedirs(os.path.dirname(out), exist_ok=True)
                    with open(out, "wb") as f:
                        f.write(payload)
                    _VPK_FILE_CACHE[cache_key] = out
                    return out
                except (OSError, IOError) as exc:
                    _VPK_LAST_ERROR = str(exc)
                    continue
    return None

def _vmt_basetexture(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            data = f.read()
    except OSError:
        return ""
    data = re.sub(r"//[^\r\n]*|/\*.*?\*/", "", data, flags=re.S)
    m = re.search(r'"\$basetexture"\s+"([^"]+)"', data, re.I)
    if not m:
        m = re.search(r'\$basetexture\s+([^\s{}]+)', data, re.I)
    return m.group(1).strip().strip('"') if m else ""


def _discover_vtfcmd(configured=""):
    candidates = [bpy.path.abspath(configured) if configured else "",
                  r"D:\VTFEdit++\VTFCmd.exe",
                  os.path.join(os.path.dirname(bpy.app.binary_path), "VTFCmd.exe")]
    return next((x for x in candidates if x and os.path.isfile(x)), "")


_TEXTURE_IMPORT_STATS = {"loaded": 0, "missing": [], "errors": []}


def _vtf_to_image(vtfcmd, vtf_path, material_key):
    """Convert a VTF to a Blender-readable image and retain converter diagnostics."""
    vtfcmd = _discover_vtfcmd(vtfcmd)
    if not vtfcmd:
        _TEXTURE_IMPORT_STATS["errors"].append("VTFCmd.exe was not found")
        return None
    if not os.path.isfile(vtf_path):
        _TEXTURE_IMPORT_STATS["errors"].append("VTF file does not exist: " + vtf_path)
        return None
    out_dir = os.path.join(tempfile.gettempdir(), "hammer_link_vtf_import")
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(vtf_path))[0]
    # VTFCmd builds differ slightly; try the documented export-format variants
    # and only accept a real output file (never silently mark a failed texture loaded).
    attempts = (["png", "tga"], ["tga", "png"])
    diagnostics = []
    for formats in attempts:
        for fmt in formats:
            for ext in (".png", ".tga", ".jpg", ".bmp"):
                stale = os.path.join(out_dir, stem + ext)
                if os.path.isfile(stale):
                    try:
                        os.remove(stale)
                    except OSError:
                        pass
            cmd = [vtfcmd, "-file", vtf_path, "-output", out_dir, "-exportformat", fmt, "-silent"]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
                diagnostics.append((proc.stdout or "") + (proc.stderr or ""))
            except (OSError, subprocess.SubprocessError) as exc:
                diagnostics.append(str(exc))
                continue
            candidates = [os.path.join(out_dir, stem + ext) for ext in (".png", ".tga", ".jpg", ".bmp")]
            image_path = next((x for x in candidates if os.path.isfile(x)), None)
            if image_path:
                try:
                    image = bpy.data.images.load(image_path, check_existing=True)
                    image.name = "HL_" + re.sub(r"[^A-Za-z0-9_]+", "_", material_key)[:48]
                    return image
                except Exception as exc:
                    diagnostics.append("Blender image load failed: " + str(exc))
    detail = " | ".join(x.strip() for x in diagnostics if x.strip())
    _TEXTURE_IMPORT_STATS["errors"].append("VTFCmd could not convert %s%s" % (vtf_path, (": " + detail[-700:]) if detail else " (no output image created)"))
    return None


def _load_vmf_texture(name):
    """Resolve VMF material -> VMT -> VTF -> Blender image, including TF2 VPK assets."""
    p = prefs(bpy.context)
    if not p or not p.game_dir:
        _TEXTURE_IMPORT_STATS["missing"].append(name + " (TF2 game folder not configured)")
        return None
    game = os.path.normpath(bpy.path.abspath(p.game_dir))
    if os.path.isfile(os.path.join(game, "gameinfo.txt")):
        materials_root = game
    elif os.path.isfile(os.path.join(game, "tf", "gameinfo.txt")):
        materials_root = os.path.join(game, "tf")
    else:
        _TEXTURE_IMPORT_STATS["missing"].append(name + " (gameinfo.txt not found under configured folder)")
        return None
    rel = name.replace("\\", "/").strip("/")
    if rel.lower().startswith("materials/"):
        rel = rel[10:]
    rel = re.sub(r"\.vmt$", "", rel, flags=re.I)
    vmt = _find_material_file(materials_root, "materials/" + rel + ".vmt")
    if not vmt:
        detail = " | VPK read issue: " + _VPK_LAST_ERROR if _VPK_LAST_ERROR else ""
        searched = ", ".join(os.path.basename(x) for x in _material_search_roots(materials_root))
        _TEXTURE_IMPORT_STATS["missing"].append(name + " (VMT not found in loose files or VPKs; searched " + searched + ")" + detail)
        return None
    base = _vmt_basetexture(vmt)
    if not base:
        _TEXTURE_IMPORT_STATS["missing"].append(name + " (VMT has no $basetexture)")
        return None
    base = re.sub(r"\.vtf$", "", base, flags=re.I)
    vtf = _find_material_file(materials_root, "materials/" + base + ".vtf")
    if not vtf:
        detail = " | VPK read issue: " + _VPK_LAST_ERROR if _VPK_LAST_ERROR else ""
        _TEXTURE_IMPORT_STATS["missing"].append(name + " (VTF not found: " + base + ")" + detail)
        return None
    cmd = _discover_vtfcmd(p.vtfcmd if p.vtfcmd else "")
    image = _vtf_to_image(cmd, vtf, name)
    if image is None:
        _TEXTURE_IMPORT_STATS["missing"].append(name + " (VTF conversion failed)")
    return image


def get_material(name):
    key = ("VMF_" + name.lower())[:60]
    mat = bpy.data.materials.get(key)
    if mat is None:
        mat = bpy.data.materials.new(key)
        mat.diffuse_color = material_color(name)
    if not name.lower().startswith("tools/") and not mat.get("hammerlink_texture_loaded"):
        image = _load_vmf_texture(name)
        if image and _apply_image_to_material(mat, image, name):
            _TEXTURE_IMPORT_STATS["loaded"] += 1
    return mat


def _apply_image_to_material(mat, image, source_label=""):
    if mat is None or image is None:
        return False
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    bsdf = next((n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        return False
    tex = next((n for n in nodes if n.type == "TEX_IMAGE" and
                (n.get("hammerlink_imported") or n.image == image)), None)
    if tex is None:
        tex = nodes.new("ShaderNodeTexImage")
    tex.image = image
    tex.label = source_label or "Hammer Link texture"
    tex["hammerlink_imported"] = True
    tex.location = (bsdf.location.x - 280, bsdf.location.y)
    # Replace any previous Base Color link so the newly chosen texture is visible.
    for link in list(bsdf.inputs["Base Color"].links):
        mat.node_tree.links.remove(link)
    mat.node_tree.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    mat.diffuse_color = (1, 1, 1, 1)
    mat["hammerlink_texture_loaded"] = True
    if source_label:
        mat["hammerlink_vtf_source"] = source_label
    return True


def _on_material_texture_changed(mat, context):
    if mat is None:
        return
    key = (mat.hl_texture or "").strip()
    mat["hammerlink_texture_error"] = ""
    if not key:
        return
    before_missing = len(_TEXTURE_IMPORT_STATS["missing"])
    before_errors = len(_TEXTURE_IMPORT_STATS["errors"])
    image = _load_vmf_texture(key)
    if image and _apply_image_to_material(mat, image, key):
        mat["hammerlink_texture_error"] = ""
        for area in getattr(getattr(context, "screen", None), "areas", []):
            if area.type == "VIEW_3D":
                area.spaces.active.shading.type = "MATERIAL"
        return
    details = _TEXTURE_IMPORT_STATS["missing"][before_missing:] + _TEXTURE_IMPORT_STATS["errors"][before_errors:]
    mat["hammerlink_texture_error"] = details[-1] if details else ("Could not load texture: " + key)


# --------------------------------------------------------------------------
# Building Blender data
# --------------------------------------------------------------------------

def _source_face_uv(side, point, image_size=(512, 512)):
    """Convert VMF uaxis/vaxis texture-space coordinates into normalized UVs."""
    def axis_value(key):
        vals = floats(side.get(key))
        if len(vals) < 5:
            return None
        axis = Vector(vals[:3])
        tex_scale = vals[4]
        if abs(tex_scale) < 1e-9:
            return None
        return (axis.dot(point) + vals[3]) / tex_scale
    u = axis_value("uaxis")
    v = axis_value("vaxis")
    if u is None or v is None:
        return (0.0, 0.0)
    w, h = image_size
    # Source V grows down from the top edge; Blender's image UV convention grows up.
    return (u / max(1, w), 1.0 - (v / max(1, h)))


def build_mesh(name, solids, scale):
    verts, faces, face_mat, face_uv = [], [], [], []
    mat_index = {}
    material_images = {}
    for solid in solids:
        for poly, mat, side in solid_polygons(solid):
            key = mat.lower()
            idx = mat_index.setdefault(key, len(mat_index))
            base = len(verts)
            verts.extend(tuple(v * scale) for v in poly)
            faces.append(tuple(range(base, base + len(poly))))
            face_mat.append(idx)
            image = material_images.get(key)
            if key not in material_images:
                image = None
                # get_material performs VMT/VTF resolution and node setup.
                material = get_material(mat)
                image = material_image(material)
                material_images[key] = image
            size = tuple(image.size[:]) if image and image.size[0] and image.size[1] else (512, 512)
            face_uv.append([_source_face_uv(side, v, size) for v in poly])
    if not faces:
        return None
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    for m in mat_index:
        me.materials.append(get_material(m))
    for poly, i in zip(me.polygons, face_mat):
        poly.material_index = i
    uv_layer = me.uv_layers.new(name="HammerUV")
    for poly, uvs in zip(me.polygons, face_uv):
        for loop_index, uv in zip(poly.loop_indices, uvs):
            uv_layer.data[loop_index].uv = uv
    me.update()
    return me


def solid_kind(solid):
    """'world', 'displacements', or the tool name for brushes made only of tools/ materials."""
    sides = solid.blocks("side")
    if any(s.blocks("dispinfo") for s in sides):
        return "displacements"
    tools = []
    for s in sides:
        low = s.get("material", "").lower().replace("\\", "/")
        if not low.startswith("tools/"):
            return "world"
        tools.append(low.split("/", 1)[1])
    if not tools:
        return "world"
    specific = [t for t in tools if t not in ("toolsnodraw", "toolsskip")]
    name = specific[0] if specific else ("toolsskip" if "toolsskip" in tools else "toolsnodraw")
    return name[5:] if name.startswith("tools") else name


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


# Source prop models use +X as their forward axis; Blender prop assets in
# Hammer Link use +Y as their forward axis. Keep positions untouched and
# convert only yaw at the Source/Blender boundary.
SOURCE_MODEL_YAW_OFFSET = math.radians(90.0)


def _source_angles_to_blender(angles):
    vals = (list(angles) + [0.0, 0.0, 0.0])[:3]
    pitch, yaw, roll = (math.radians(float(a)) for a in vals)
    return Euler((roll, pitch, yaw - SOURCE_MODEL_YAW_OFFSET), "XYZ")


def _blender_angles_to_source(rotation):
    e = rotation.to_euler("XYZ") if hasattr(rotation, "to_euler") else rotation
    return (math.degrees(e.y),
            math.degrees(e.z + SOURCE_MODEL_YAW_OFFSET),
            math.degrees(e.x))


def point_entity(ent, scale, col):
    origin = floats(ent.get("origin"))
    if len(origin) < 3:
        return None
    cls = ent.get("classname", "entity")
    model = ent.get("model")
    base = os.path.splitext(os.path.basename(model.replace("\\", "/")))[0] if model else ""
    obj = bpy.data.objects.new(base or cls, None)
    obj.location = Vector(origin[:3]) * scale

    ang = floats(ent.get("angles")) + [0.0, 0.0, 0.0]
    obj.rotation_euler = _source_angles_to_blender(ang)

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
            # Texture images need Material Preview; solid/material-color mode only
            # displays the fallback diffuse tint and makes a successful import look blank.
            space.shading.type = "MATERIAL" if _TEXTURE_IMPORT_STATS.get("loaded", 0) else "SOLID"
            if space.shading.type == "SOLID":
                space.shading.color_type = "MATERIAL"


def do_import(op, context, filepath, scale, import_entities, per_brush=False):
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError as e:
        op.report({"ERROR"}, str(e))
        return {"CANCELLED"}

    _TEXTURE_IMPORT_STATS.update({"loaded": 0, "missing": [], "errors": []})
    _auto_detect_paths(prefs(context))
    root = parse_vmf(text)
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
            kind = solid_kind(sd)
            if kind == "displacements":
                n_disp += sum(1 for s in sd.blocks("side") if s.blocks("dispinfo"))
            groups.setdefault(kind, []).append(sd)
    for kind, solids in groups.items():
        is_tool = kind not in ("world", "displacements")
        add_brush_objects(tools_col if is_tool else world_col,
                          ("tool_" + kind) if is_tool else kind, solids, scale, per_brush)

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
    # The imported VMF is the map identity source. Refresh its saved mapversion
    # before every live sync as well, because Hammer may have advanced it.
    settings = context.scene.hammerlink
    settings.bridge_map_name = stem
    version_blocks = root.blocks("versioninfo")
    if version_blocks:
        try:
            settings.bridge_map_version = max(0, int(version_blocks[0].get("mapversion", "0")))
        except (TypeError, ValueError):
            pass
    setup_viewports(context, scale)
    summary = "VMF: %d brushes (%d displacements), %d brush entities, %d point entities; %d textures loaded"
    op.report({"INFO"}, summary % (n_solids, n_disp, n_brush_ents, n_points, _TEXTURE_IMPORT_STATS["loaded"]))
    if _TEXTURE_IMPORT_STATS["missing"] or _TEXTURE_IMPORT_STATS["errors"]:
        details = (_TEXTURE_IMPORT_STATS["missing"] + _TEXTURE_IMPORT_STATS["errors"])[:4]
        op.report({"WARNING"}, "Texture issues: " + "; ".join(details))
    st = context.scene.hammerlink
    p = prefs(context)
    if import_entities and st.auto_place and p and p.model_lib:
        place_models(op, context)
    return {"FINISHED"}


# --------------------------------------------------------------------------
# Model export: SMD + QC + studiomdl (no Blender Source Tools needed)
# --------------------------------------------------------------------------

_PHYS_RE = re.compile(r"_phys(\.\d+)?$", re.IGNORECASE)
_DUP_RE = re.compile(r"\.\d{3}$")


def smd_text(tris):
    """tris: [(material, [(pos, normal, uv) x3]), ...] -> SMD text, one root bone."""
    out = ["version 1", "nodes", '0 "root" -1', "end",
           "skeleton", "time 0", "0 0 0 0 0 0 0", "end", "triangles"]
    for mat, verts in tris:
        out.append(mat)
        for p, n, uv in verts:
            out.append("0 %.6f %.6f %.6f %.6f %.6f %.6f %.6f %.6f 1 0 1.0"
                       % (*p, *n, *uv))
    out.append("end")
    return "\n".join(out) + "\n"


def effective_cdmaterials(model, configured):
    """Return the one material search path shared by QC, VMT, and VTF output.

    An empty value means follow the model path: custom/thing ->
    models/custom/thing/. The old factory default is treated as automatic too,
    so existing projects do not keep pointing at models/custom/my_prop/ after
    the model is renamed.
    """
    model = model.replace("\\", "/").strip("/")
    configured = (configured or "").replace("\\", "/").strip()
    configured = configured.strip("/")
    if not configured or configured.lower() == "models/custom/my_prop":
        return "models/" + model + "/"
    return configured + "/"


def qc_text(model, ref, phys, cdmaterials, surfaceprop, static, concave, mass):
    """model: path under models/ without extension. ref/phys: SMD base names (phys may be None)."""
    lines = ['$modelname "%s.mdl"' % model]
    if static:
        lines.append("$staticprop")
    lines += ['$surfaceprop "%s"' % surfaceprop,
              '$body "body" "%s"' % ref,
              '$cdmaterials "%s"' % cdmaterials.replace("\\", "/"),
              '$sequence idle "%s" loop fps 1' % ref]
    if phys:
        lines += ['$collisionmodel "%s" {' % phys]
        if concave:
            lines += ["\t$concave", "\t$maxconvexpieces 16"]
        lines += ["\t$mass %g" % mass, "}"]
    return "\n".join(lines) + "\n"


def _mat_name(m):
    base = _DUP_RE.sub("", m.name) if m else "no_material"
    return re.sub(r"[^a-z0-9_\-]", "_", base.lower())


_VMT_MARK = "// generated by Hammer Link"


def vmt_text(texture):
    tex = re.sub(r"\.(vtf|vmt)$", "", texture.strip().replace("\\", "/"), flags=re.IGNORECASE)
    return '%s\n"VertexLitGeneric"\n{\n\t"$basetexture" "%s"\n}\n' % (_VMT_MARK, tex)


def write_vmts(game, cdmaterials, used, default_tex):
    """Write one VMT per material into <game>/materials/<cdmaterials>/. Never overwrites a hand-made VMT."""
    parts = [p for p in cdmaterials.replace("\\", "/").split("/") if p]
    folder = os.path.join(game, "materials", *parts)
    os.makedirs(folder, exist_ok=True)
    written = 0
    for name, tex in used.items():
        vmt = os.path.join(folder, name + ".vmt")
        if os.path.exists(vmt):
            with open(vmt, "r", errors="replace") as f:
                if not f.readline().startswith(_VMT_MARK):
                    continue
        with open(vmt, "w", newline="\n") as f:
            f.write(vmt_text(tex or default_tex))
        written += 1
    return written


def material_image(mat):
    """The image on a material's Base Color (or any image node), or None."""
    if mat is None or not getattr(mat, "use_nodes", False) or mat.node_tree is None:
        return None
    nodes = mat.node_tree.nodes
    for node in nodes:
        if node.type == "BSDF_PRINCIPLED":
            links = node.inputs["Base Color"].links
            if links and links[0].from_node.type == "TEX_IMAGE" and links[0].from_node.image:
                return links[0].from_node.image
    for node in nodes:
        if node.type == "TEX_IMAGE" and node.image:
            return node.image
    return None


def convert_image_to_vtf(vtfcmd, image, name, out_dir, tmp_dir):
    """Convert a material image with VTFCmd without changing its original file.

    File-backed images are copied byte-for-byte to a temporary staging file and
    passed directly to VTFCmd. Blender pixel export is only used for generated,
    packed, or otherwise file-less images.
    """
    if image is None:
        return "no Blender image is assigned to this material"
    if not vtfcmd or not os.path.isfile(vtfcmd):
        return "VTFCmd.exe was not found"

    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(tmp_dir, exist_ok=True)
    vtf = os.path.join(out_dir, name + ".vtf")
    stamp = os.path.getmtime(vtf) if os.path.exists(vtf) else 0
    staged_input = ""
    temp_image = None
    source = ""
    try:
        # Prefer the original disk image. Stage a byte-for-byte copy under the
        # material name so VTFCmd emits the VTF filename expected by the VMT.
        for raw_path in (getattr(image, "filepath", ""),
                         getattr(image, "filepath_raw", "")):
            if raw_path:
                candidate = bpy.path.abspath(raw_path)
                if candidate and os.path.isfile(candidate):
                    source = candidate
                    break

        supported = {".png", ".tga", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}
        if source and os.path.splitext(source)[1].lower() in supported:
            ext = os.path.splitext(source)[1].lower()
            staged_input = os.path.join(tmp_dir, name + ext)
            shutil.copy2(source, staged_input)
        else:
            # Generated/packed images have no usable source file. Export only
            # these through Blender; never write over the user's original.
            if image.size[0] < 1 or image.size[1] < 1:
                return "the image has zero dimensions"
            staged_input = os.path.join(tmp_dir, name + ".png")
            if getattr(image, "has_data", False):
                temp_image = image.copy()
            elif getattr(image, "packed_file", None):
                try:
                    temp_image = bpy.data.images.new(
                        name + "_hammerlink_temp", width=image.size[0],
                        height=image.size[1], alpha=True)
                    temp_image.pixels = list(image.pixels[:])
                except Exception as exc:
                    return "packed/generated image pixels could not be read (%s)" % exc
            else:
                return ("image has no accessible source file or pixel data; "
                        "relink/reload it in Blender")
            if not getattr(temp_image, "has_data", False):
                return "Blender could not provide pixel data for this generated image"
            temp_image.filepath_raw = staged_input
            temp_image.file_format = "PNG"
            temp_image.save()
            if not os.path.isfile(staged_input) or os.path.getsize(staged_input) <= 0:
                return "Blender did not create a valid temporary PNG"

        cmd = [vtfcmd, "-file", staged_input, "-output", out_dir,
               "-format", "dxt1", "-alphaformat", "dxt5",
               "-resize", "-rclampwidth", "2048", "-rclampheight", "2048", "-silent"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        except (OSError, subprocess.SubprocessError) as exc:
            return "could not run VTFCmd (%s)" % exc
        if not os.path.isfile(vtf) or os.path.getmtime(vtf) <= stamp:
            tail = " ".join(((r.stdout or "") + (r.stderr or "")).split())[-180:]
            return "VTFCmd made no .vtf (%s)" % (tail or "no output")
        if os.path.getsize(vtf) <= 0:
            return "VTFCmd created an empty VTF"
        return None
    except Exception as exc:
        return "texture staging/conversion failed (%s)" % exc
    finally:
        if temp_image is not None:
            try:
                bpy.data.images.remove(temp_image)
            except Exception:
                pass
        if staged_input and os.path.isfile(staged_input):
            try:
                os.remove(staged_input)
            except OSError:
                pass


def mesh_is_convex(context, obj, tolerance=1e-6):
    """Return True when the evaluated collision solid fills its convex hull.

    Comparing each triangle plane against every vertex is fragile for
    triangulated/non-planar n-gons. Instead compare the enclosed volume of
    the closed evaluated mesh with the volume of its convex hull. A genuinely
    convex, watertight solid has the same volume as its hull, regardless of
    how its faces are triangulated.
    """
    dg = context.evaluated_depsgraph_get()
    ob_eval = obj.evaluated_get(dg)
    me = ob_eval.to_mesh()
    source_bm = bmesh.new()
    hull_bm = bmesh.new()
    try:
        source_bm.from_mesh(me)
        source_bm.verts.ensure_lookup_table()
        source_bm.edges.ensure_lookup_table()
        source_bm.faces.ensure_lookup_table()
        if len(source_bm.verts) < 4 or len(source_bm.faces) < 4:
            return False
        # Volume comparison is meaningful only for a closed manifold solid.
        if not source_bm.edges or not all(e.is_manifold for e in source_bm.edges):
            return False
        bmesh.ops.recalc_face_normals(source_bm, faces=source_bm.faces)
        source_volume = abs(source_bm.calc_volume(signed=True))
        if source_volume <= tolerance:
            return False

        for v in source_bm.verts:
            hull_bm.verts.new(v.co)
        hull_bm.verts.ensure_lookup_table()
        result = bmesh.ops.convex_hull(hull_bm, input=hull_bm.verts)
        interior = [g for g in result.get("geom_interior", []) + result.get("geom_unused", [])
                    if isinstance(g, bmesh.types.BMVert) and g.is_valid]
        if interior:
            bmesh.ops.delete(hull_bm, geom=interior, context="VERTS")
        if not hull_bm.faces:
            return False
        bmesh.ops.recalc_face_normals(hull_bm, faces=hull_bm.faces)
        hull_volume = abs(hull_bm.calc_volume(signed=True))
        if hull_volume <= tolerance:
            return False

        # Allow tiny floating-point/triangulation differences, but don't
        # classify visibly recessed geometry as convex.
        return source_volume >= hull_volume * 0.999
    except Exception:
        # If topology/volume cannot be trusted, conservatively retain concave
        # handling rather than silently filling a recess.
        return False
    finally:
        source_bm.free()
        hull_bm.free()
        ob_eval.to_mesh_clear()



def analyze_smd_triangles(tris, label):
    """Inspect exported-space triangles without modifying the source mesh.

    Duplicate detection ignores winding. This is diagnostic only: internal
    faces are not automatically removed because valid concave collision meshes
    need their inner walls.
    """
    points = [v[0] for _mat, verts in tris for v in verts]
    if not points:
        return [label + ": no triangles"], {"triangles": 0, "duplicates": 0, "degenerate": 0}
    mins = [min(float(p[i]) for p in points) for i in range(3)]
    maxs = [max(float(p[i]) for p in points) for i in range(3)]
    dims = [maxs[i] - mins[i] for i in range(3)]
    seen, duplicates, degenerate = set(), 0, 0
    for _mat, verts in tris:
        coords = [tuple(round(float(c), 6) for c in v[0]) for v in verts]
        key = tuple(sorted(coords))
        if key in seen:
            duplicates += 1
        else:
            seen.add(key)
        a, b, c = (Vector(v[0]) for v in verts)
        if (b - a).cross(c - a).length_squared < 1e-12:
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
    return lines, {"triangles": len(tris), "duplicates": duplicates, "degenerate": degenerate, "dimensions": dims}

def mesh_triangles(context, obj, scale, ref_inv, export_rotation):
    """Evaluated, triangulated mesh -> [(material, [(pos, normal, uv) x3])].
    Positions are relative to the reference object's frame (ref_inv is the inverse of
    its world matrix with scale removed), so several meshes keep their relative layout."""
    ob_eval = obj.evaluated_get(context.evaluated_depsgraph_get())
    me = ob_eval.to_mesh()
    try:
        if hasattr(me, "calc_normals_split"):      # Blender < 4.1
            me.calc_normals_split()
        me.calc_loop_triangles()
        uv_layer = me.uv_layers.active.data if me.uv_layers.active else None
        use_corner = hasattr(me, "corner_normals")  # Blender 4.1+
        m = ref_inv @ obj.matrix_world
        nm = m.to_3x3().inverted_safe().transposed()
        mats = [_mat_name(mt) for mt in me.materials]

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


ADDON_ID = __package__ or __name__


def _auto_detect_paths(p):
    """Fill missing TF2 build-tool paths from common Steam locations and the known VTFCmd path."""
    if p is None:
        return []
    found = []
    if not p.vtfcmd or not os.path.isfile(bpy.path.abspath(p.vtfcmd)):
        cmd = _discover_vtfcmd(p.vtfcmd)
        if cmd:
            p.vtfcmd = cmd
            found.append("VTFCmd")
    roots = []
    configured = bpy.path.abspath(p.game_dir) if p.game_dir else ""
    if configured:
        roots.append(configured)
    roots.extend([
        r"C:\Program Files (x86)\Steam\steamapps\common\Team Fortress 2",
        r"C:\Program Files\Steam\steamapps\common\Team Fortress 2",
        r"D:\SteamLibrary\steamapps\common\Team Fortress 2",
        r"D:\games\SteamLibrary\steamapps\common\Team Fortress 2",
        r"Q:\games\SteamLibrary\steamapps\common\Team Fortress 2",
    ])
    tf_dir = ""
    for root in roots:
        for candidate in (root, os.path.join(root, "tf")):
            if os.path.isfile(os.path.join(candidate, "gameinfo.txt")):
                tf_dir = candidate
                break
        if tf_dir:
            break
    if tf_dir:
        if not p.game_dir or not os.path.isfile(os.path.join(bpy.path.abspath(p.game_dir), "gameinfo.txt")):
            p.game_dir = tf_dir
            found.append("TF2 game folder")
        if not p.studiomdl or not os.path.isfile(bpy.path.abspath(p.studiomdl)):
            for candidate in (os.path.join(tf_dir, "bin", "studiomdl.exe"),
                              os.path.join(os.path.dirname(tf_dir), "bin", "studiomdl.exe")):
                if os.path.isfile(candidate):
                    p.studiomdl = candidate
                    found.append("studiomdl")
                    break
    return found


def prefs(context):
    """The add-on preferences (saved in Blender's user settings), or None if not installed as an add-on."""
    try:
        return context.preferences.addons[ADDON_ID].preferences
    except KeyError:
        return None


def _abs(op, path):
    """Absolute path, or None (with an error) if it is relative to a .blend that isn't saved yet."""
    if path.startswith("//") and not bpy.data.filepath:
        op.report({"ERROR"}, "Save the .blend file first, or use a full path ('//' paths need a saved file)")
        return None
    return bpy.path.abspath(path)


class HammerLinkPrefs(bpy.types.AddonPreferences):
    bl_idname = ADDON_ID

    studiomdl: StringProperty(name="studiomdl.exe", subtype="FILE_PATH",
                              description="studiomdl.exe from your game's bin folder")
    game_dir: StringProperty(name="Game folder", subtype="DIR_PATH",
                             description="The folder that contains gameinfo.txt (for TF2, the 'tf' folder)")
    vtfcmd: StringProperty(name="VTFCmd.exe", subtype="FILE_PATH",
                           description="VTFCmd.exe, used to convert material image files into .vtf textures")
    model_lib: StringProperty(name="Model library", subtype="DIR_PATH",
                              description="Folder of .blend files that hold your prop models (searched recursively)")
    model_filter: StringProperty(name="Only files containing",
                                 description="Only use .blend files whose path contains this text")

    def draw(self, context):
        col = self.layout.column(align=True)
        col.operator("hammerlink.detect_tools", text="Auto Detect TF2 + Tools", icon="VIEWZOOM")
        for prop in ("game_dir", "vtfcmd", "studiomdl", "model_lib", "model_filter"):
            col.prop(self, prop)


class HammerLinkSettings(bpy.types.PropertyGroup):
    work_dir: StringProperty(name="Work folder", subtype="DIR_PATH", default="//hammer_link_export/",
                             description="Where the SMD and QC files are written")
    model_path: StringProperty(name="Model", default="custom/my_prop",
                               description="Path under models/, without .mdl")
    cdmaterials: StringProperty(name="Materials", default="",
                                description="Optional override under materials/. Leave blank to match the model path automatically")
    surfaceprop: StringProperty(name="Surface", default="default")
    static_prop: BoolProperty(name="Static prop", default=True)
    collision: BoolProperty(name="Collision model", default=True)
    mass: FloatProperty(name="Mass", default=100.0, min=0.1)
    scale: FloatProperty(name="Scale", default=1.0, min=1e-6,
                         description="Extra multiplier on top of the map's import scale")
    export_rotate_x: FloatProperty(name="X", default=0.0, description="Export rotation around the X axis, in degrees")
    export_rotate_y: FloatProperty(name="Y", default=0.0, description="Export rotation around the Y axis, in degrees")
    export_rotate_z: FloatProperty(name="Z", default=0.0, description="Export rotation around the Z axis, in degrees")
    instance_file: StringProperty(name="Instance VMF", subtype="FILE_PATH", default="//blender_props.vmf",
                                  description="The VMF that Send to Hammer writes. Use it as a func_instance in Hammer")
    prop_class: EnumProperty(name="Entity", default="prop_static",
                             items=[("prop_static", "prop_static", ""),
                                    ("prop_dynamic", "prop_dynamic", ""),
                                    ("prop_physics_override", "prop_physics_override", "")])
    send_mode: EnumProperty(name="Send", default="INSTANCE",
                            items=[("INSTANCE", "Separate instance file", "Write props to a separate, protected VMF instance file"),
                                   ("LIVE", "Live Hammer++", "Create/update entities in the currently open Hammer++ map")])
    bridge_map_name: StringProperty(name="Open map name", description="VMF basename without .vmf; must match the map open in Hammer++")
    bridge_map_version: IntProperty(name="Map version", default=1, min=0, description="Automatically refreshed from the imported VMF before live sync")
    default_texture: StringProperty(name="Default texture", default="dev/dev_measuregeneric01",
                                    description="Texture (path under materials/, no extension) for materials with none set")
    model_scale: FloatProperty(name="Model scale", default=1.0, min=1e-6,
                               description="Multiplier applied to placed models")
    auto_place: BoolProperty(name="Place models on import", default=True)


class HAMMERLINK_OT_export_model(bpy.types.Operator):
    bl_idname = "hammerlink.export_model"
    bl_label = "Export model"
    bl_description = "Write SMD + QC for the selected meshes, and optionally compile with studiomdl"

    compile: BoolProperty(default=True, options={"HIDDEN"})

    def execute(self, context):
        _auto_detect_paths(prefs(context))
        s = context.scene.hammerlink
        sel = [o for o in context.selected_objects if o.type == "MESH"]
        # Either the visual mesh OR its collision hull may be selected. Resolve
        # the pair automatically so users never have to multi-select both.
        selected_phys = [o for o in sel if _PHYS_RE.search(o.name)]
        vis = [o for o in sel if not _PHYS_RE.search(o.name)]
        for hull in selected_phys:
            parent = hull.parent
            if parent is not None and parent.type == "MESH" and parent not in vis:
                vis.append(parent)
        if not vis and selected_phys:
            # Recover the visual by the generated naming convention if parenting
            # was removed by an edit/duplicate operation.
            for hull in selected_phys:
                base = _PHYS_RE.sub("", hull.name)
                candidate = bpy.data.objects.get(base)
                if candidate is not None and candidate.type == "MESH" and candidate not in vis:
                    vis.append(candidate)
        phys = list(selected_phys)
        for o in vis:
            # Prefer the exact editable hull child; never silently use a stale
            # duplicate if the selected hull is explicitly identified.
            for c in o.children:
                if c.type == "MESH" and _PHYS_RE.search(c.name) and c not in phys:
                    phys.append(c)
            base = o.name + "_phys"
            candidate = bpy.data.objects.get(base)
            if candidate is not None and candidate.type == "MESH" and candidate not in phys:
                phys.append(candidate)
        # Deduplicate while preserving selection/child discovery order.
        phys = list(dict.fromkeys(phys))
        if len(phys) > 1:
            names = ", ".join(o.name for o in phys)
            self.report({"ERROR"}, "Multiple collision meshes found (%s). Keep one *_phys mesh per prop before exporting." % names)
            return {"CANCELLED"}
        if not vis:
            self.report({"ERROR"}, "Select the visual mesh or its *_phys collision hull")
            return {"CANCELLED"}
        if s.collision and not phys:
            self.report({"ERROR"}, "Collision export is enabled, but no *_phys mesh was found. Create or select Cube_phys; visual geometry will not be substituted.")
            return {"CANCELLED"}

        model = s.model_path.strip().replace("\\", "/").strip("/")
        if model.lower().endswith(".mdl"):
            model = model[:-4]
        if not model:
            self.report({"ERROR"}, "Set a model path first")
            return {"CANCELLED"}
        name = model.rsplit("/", 1)[-1]
        work = _abs(self, s.work_dir)
        if work is None:
            return {"CANCELLED"}
        out_dir = os.path.join(work, name)
        os.makedirs(out_dir, exist_ok=True)

        ref_obj = context.active_object if context.active_object in vis else vis[0]
        ref_inv = ref_obj.matrix_world.normalized().inverted()
        eff_scale = s.scale / context.scene.get("hammerlink_scale", 1.0)
        # Apply export-only rotation around the model origin. Values are degrees;
        # XYZ Euler order is used and the same transform is applied to normals.
        export_rotation = Euler((math.radians(s.export_rotate_x),
                                 math.radians(s.export_rotate_y),
                                 math.radians(s.export_rotate_z)), "XYZ").to_matrix()
        ref_tris = [t for o in vis for t in mesh_triangles(context, o, eff_scale, ref_inv, export_rotation)]
        if not ref_tris:
            self.report({"ERROR"}, "The selected meshes have no faces")
            return {"CANCELLED"}
        # Resolve this once. The exact same path drives QC $cdmaterials,
        # VMT basetexture references, and VTF/VMT installation folders.
        material_dir = effective_cdmaterials(model, s.cdmaterials)
        ref_name, phys_name = name + "_ref", (name + "_phys") if s.collision else None
        with open(os.path.join(out_dir, ref_name + ".smd"), "w", newline="\n") as f:
            f.write(smd_text(ref_tris))
        use_concave = False
        if phys_name:
            # Export only the designated editable collision mesh. Never replace
            # it with the visual mesh, which can create an unexpected second hull.
            phys_tris = [t for o in phys
                         for t in mesh_triangles(context, o, eff_scale, ref_inv, export_rotation)]
            if not phys_tris:
                self.report({"ERROR"}, "The *_phys collision mesh has no exportable faces")
                return {"CANCELLED"}
            with open(os.path.join(out_dir, phys_name + ".smd"), "w", newline="\n") as f:
                f.write(smd_text(phys_tris))
            # Detect the edited collision mesh automatically. Convex meshes
            # are exported as-is; concave meshes request studiomdl's convex
            # decomposition without a manual UI toggle.
            hull_is_convex = all(mesh_is_convex(context, o) for o in phys)
            use_concave = not hull_is_convex
        # Analyze the exact SMD-space triangles after export transforms/scaling.
        # This is read-only and does not alter or cull any mesh faces.
        diagnostic_lines = ["Hammer Link 0.6.18 export geometry report", "",
                            "Export scale: %.8f" % eff_scale, ""]
        ref_diag, ref_stats = analyze_smd_triangles(ref_tris, "VISUAL SMD")
        diagnostic_lines.extend(ref_diag)
        phys_stats = {"duplicates": 0, "degenerate": 0}
        if phys_name:
            diagnostic_lines.append("")
            phys_diag, phys_stats = analyze_smd_triangles(phys_tris, "COLLISION SMD")
            diagnostic_lines.extend(phys_diag)
            diagnostic_lines.extend(["", "Collision mode: %s" % ("concave decomposition requested" if use_concave else "convex")])
        diagnostic_lines.extend(["", "Note: internal faces are not automatically removed; report is diagnostic only."])
        report_path = os.path.join(out_dir, name + "_geometry_report.txt")
        with open(report_path, "w", newline="\n") as f:
            f.write("\n".join(diagnostic_lines) + "\n")
        if phys_stats.get("duplicates") or phys_stats.get("degenerate"):
            self.report({"WARNING"}, "Collision SMD has %d duplicate and %d degenerate triangles; see geometry report" % (phys_stats.get("duplicates", 0), phys_stats.get("degenerate", 0)))
        qc_path = os.path.join(out_dir, name + ".qc")
        with open(qc_path, "w", newline="\n") as f:
            f.write(qc_text(model, ref_name, phys_name, material_dir, s.surfaceprop,
                            s.static_prop, use_concave, s.mass))

        ref_obj["hl_model"] = "models/%s.mdl" % model   # lets Send to Hammer place it

        # one VMT per material, so the model is not pink/black
        tex_by_name = {}
        for o in vis:
            for slot in o.material_slots:
                tex_by_name.setdefault(_mat_name(slot.material),
                                       slot.material.hl_texture if slot.material else "")
        used = {n: tex_by_name.get(n, "") for n in {t[0] for t in ref_tris}}
        p = prefs(context)
        game_dir = os.path.normpath(bpy.path.abspath(p.game_dir)) if (p and p.game_dir) else ""
        vmt_note = ""
        if game_dir and os.path.isfile(os.path.join(game_dir, "gameinfo.txt")):
            cd_parts = [x for x in material_dir.replace("\\", "/").split("/") if x]
            vt = _discover_vtfcmd(p.vtfcmd if (p and p.vtfcmd) else "")
            if vt and not os.path.isfile(vt):
                vmt_note += "; the VTFCmd path is not valid"
                vt = ""
            mats = {}
            for o in vis:
                for slot in o.material_slots:
                    if slot.material:
                        mats.setdefault(_mat_name(slot.material), slot.material)
            converted, failed, unconverted = 0, [], 0
            for mname in list(used):
                img = material_image(mats.get(mname)) if not used[mname] else None
                if img is None:
                    continue
                if not vt:
                    unconverted += 1
                    continue
                custom_content = os.path.join(game_dir, "custom", "hammer_link")
                err = convert_image_to_vtf(vt, img, mname,
                                           os.path.join(custom_content, "materials", *cd_parts),
                                           os.path.join(out_dir, "textures"))
                if err:
                    failed.append("%s: %s" % (mname, err))
                else:
                    used[mname] = "/".join(cd_parts + [mname])
                    converted += 1
            try:
                nvmt = write_vmts(os.path.join(game_dir, "custom", "hammer_link"),
                                  material_dir, used, s.default_texture)
                vmt_note += "; wrote %d material file%s to tf/custom/hammer_link" % (nvmt, "" if nvmt == 1 else "s")
            except OSError as e:
                vmt_note += "; could not write material files (%s)" % e
            if converted:
                vmt_note += "; converted %d image%s to VTF" % (converted, "" if converted == 1 else "s")
            if failed:
                vmt_note += "; texture conversion failed for " + ", ".join(failed)
            if unconverted:
                vmt_note += "; set the VTFCmd path to convert your images"
        elif not self.compile:
            vmt_note = "; no material files written (set the game folder)"

        if not self.compile:
            self.report({"INFO"}, "Wrote SMD + QC + geometry report to " + out_dir + vmt_note)
            return {"FINISHED"}

        if p is None:
            self.report({"ERROR"}, "Install Hammer Link as an add-on so its paths can be saved")
            return {"CANCELLED"}
        exe = bpy.path.abspath(p.studiomdl)
        game = os.path.normpath(bpy.path.abspath(p.game_dir)) if p.game_dir else ""
        if not os.path.isfile(exe):
            self.report({"ERROR"}, "Set the path to studiomdl.exe")
            return {"CANCELLED"}
        if not os.path.isfile(os.path.join(game, "gameinfo.txt")):
            self.report({"ERROR"}, "Game folder must be the folder that contains gameinfo.txt")
            return {"CANCELLED"}
        try:
            r = subprocess.run([exe, "-nop4", "-game", game, qc_path],
                               capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as e:
            self.report({"ERROR"}, "Could not run studiomdl: %s" % e)
            return {"CANCELLED"}

        log = (r.stdout or "") + (r.stderr or "")
        with open(os.path.join(out_dir, "compile.log"), "w") as f:
            f.write(log)
        mdl = os.path.join(game, "models", *model.split("/")) + ".mdl"
        if r.returncode == 0 and os.path.isfile(mdl):
            self.report({"INFO"}, "Compiled models/%s.mdl%s" % (model, vmt_note))
            return {"FINISHED"}
        lines = [l for l in log.splitlines() if l.strip()]
        self.report({"ERROR"}, "studiomdl failed: " + " | ".join(lines[-3:]) + " (see compile.log)")
        return {"CANCELLED"}


class HAMMERLINK_OT_make_collision(bpy.types.Operator):
    bl_idname = "hammerlink.make_collision"
    bl_label = "Make collision mesh"
    bl_description = ("Create an editable <name>_phys mesh from the selected meshes. "
                      "Edit it in Blender; export uses it as the collision model")
    bl_options = {"REGISTER", "UNDO"}

    shape: EnumProperty(name="Shape", default="HULL",
                        items=[("HULL", "Convex hull", ""),
                               ("CONCAVE", "Concave mesh", "Preserve the selected mesh surfaces instead of wrapping them in a convex hull"),
                               ("BOX", "Bounding box", "")])

    def execute(self, context):
        sel = [o for o in context.selected_objects
               if o.type == "MESH" and not _PHYS_RE.search(o.name)]
        if not sel:
            self.report({"ERROR"}, "Select the visual mesh(es) first")
            return {"CANCELLED"}
        ref = context.active_object if context.active_object in sel else sel[0]
        # Preserve the reference object's complete transform, including scale.
        # Using Matrix.normalized() here discarded object scale, which made the
        # generated collider's local vertices and its parent transform disagree.
        frame = ref.matrix_world.copy()
        inv = frame.inverted_safe()

        dg = context.evaluated_depsgraph_get()
        bm = bmesh.new()
        pts = []
        if self.shape == "CONCAVE":
            # Copy the selected evaluated mesh topology into reference-local
            # space. Do NOT run convex_hull here: that would fill every recess.
            for o in sel:
                ev = o.evaluated_get(dg)
                me = ev.to_mesh()
                try:
                    transform = inv @ ev.matrix_world
                    base = len(bm.verts)
                    new_verts = [bm.verts.new(transform @ v.co) for v in me.vertices]
                    bm.verts.ensure_lookup_table()
                    for poly in me.polygons:
                        face_verts = [new_verts[i] for i in poly.vertices]
                        if len(face_verts) >= 3:
                            try:
                                bm.faces.new(face_verts)
                            except ValueError:
                                # Coincident/overlapping faces can occur when
                                # several selected meshes share a boundary.
                                pass
                finally:
                    ev.to_mesh_clear()
            if len(bm.verts) < 3 or not bm.faces:
                bm.free()
                self.report({"ERROR"}, "Selected meshes have no usable faces")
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
                self.report({"ERROR"}, "Not enough geometry")
                return {"CANCELLED"}
            if self.shape == "BOX":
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
            unused = list({g for g in res.get("geom_interior", []) + res.get("geom_unused", [])
                           if isinstance(g, bmesh.types.BMVert) and g.is_valid})
            if unused:
                bmesh.ops.delete(bm, geom=unused, context="VERTS")
            if not bm.faces:
                bm.free()
                self.report({"ERROR"}, "The mesh is flat, so no hull could be made")
                return {"CANCELLED"}
            bmesh.ops.dissolve_limit(bm, angle_limit=math.radians(1.0), verts=bm.verts, edges=bm.edges)
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)

        name = ref.name + "_phys"
        # Blender may have auto-suffixed older copies (.001, .002, ...).
        # Remove all collision siblings for this visual object so the new
        # editable collision mesh is the sole designated hull.
        prefix = name.lower()
        for old in list(bpy.data.objects):
            if old is ref or old.type != "MESH":
                continue
            if old.parent == ref and _PHYS_RE.search(old.name) and old.name.lower().startswith(prefix):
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
        # The mesh vertices are already expressed in the reference object's
        # local coordinates, so identity parent/basis transforms are correct.
        obj.matrix_parent_inverse.identity()
        obj.matrix_basis.identity()
        obj.display_type = "WIRE"
        obj.select_set(True)
        self.report({"INFO"}, "Made %s (%d faces). Edit this hull; exporting either it or the visual mesh uses it automatically." % (name, len(mesh.polygons)))
        return {"FINISHED"}


# --------------------------------------------------------------------------
# Send to Hammer: add props to the map VMF, or write a separate instance VMF
# --------------------------------------------------------------------------

HL_PREFIX = "hammerlink_"
INSTANCE_MARKER = "// HAMMER LINK GENERATED PROPS INSTANCE - SAFE TO REBUILD"


def _fmt(v):
    s = ("%.4f" % v).rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def _entity_lines(eid, classname, model, org, ang, name):
    return ["entity", "{", '\t"id" "%d"' % eid, '\t"classname" "%s"' % classname,
            '\t"angles" "%s"' % " ".join(_fmt(a) for a in ang),
            '\t"fademindist" "-1"', '\t"fadescale" "1"',
            '\t"model" "%s"' % model.replace("\\", "/"),
            '\t"skin" "0"', '\t"solid" "6"', '\t"targetname" "%s"' % name,
            '\t"origin" "%s"' % " ".join(_fmt(c) for c in org),
            "\teditor", "\t{", '\t\t"color" "0 200 120"', '\t\t"visgroupshown" "1"',
            '\t\t"visgroupautoshown" "1"', "\t}", "}"]


def _prop_name(model, i):
    base = os.path.splitext(os.path.basename(model.replace("\\", "/")))[0]
    return "%s%s_%d" % (HL_PREFIX, re.sub(r"[^A-Za-z0-9_]", "_", base), i + 1)


def instance_vmf(props, classname="prop_static"):
    """props: [(model, (x, y, z), (pitch, yaw, roll)), ...] -> VMF text with only those entities."""
    out = [INSTANCE_MARKER, "versioninfo", "{", '\t"editorversion" "400"', '\t"editorbuild" "8864"',
           '\t"mapversion" "1"', '\t"formatversion" "100"', '\t"prefab" "0"', "}",
           "visgroups", "{", "}",
           "viewsettings", "{", '\t"bSnapToGrid" "1"', '\t"bShowGrid" "1"',
           '\t"bShowLogicalGrid" "0"', '\t"nGridSpacing" "64"', '\t"bShow3DGrid" "0"', "}",
           "world", "{", '\t"id" "1"', '\t"mapversion" "1"', '\t"classname" "worldspawn"',
           '\t"skyname" "sky_day01_01"', '\t"maxpropscreenwidth" "-1"',
           '\t"detailvbsp" "detail.vbsp"', '\t"detailmaterial" "detail/detailsprites"', "}"]
    for i, item in enumerate(props):
        model, org, ang = item[:3]
        prop_id = item[3] if len(item) > 3 else uuid.uuid4().hex
        out += _entity_lines(i + 2, classname, model, org, ang, HL_PREFIX + prop_id)
    out += ["cameras", "{", '\t"activecamera" "-1"', "}", "cordons", "{", '\t"active" "0"', "}"]
    return "\n".join(out) + "\n"


def top_level_blocks(text):
    """[(name, start, end)] for each top-level block of a VMF, honoring quoted strings."""
    out, depth, pending, cur = [], 0, None, None
    for m in _TOKEN.finditer(text):
        br = m.group(2)
        if br == "{":
            if depth == 0 and pending:
                cur = [pending[0], pending[1]]
            depth += 1
        elif br == "}":
            depth -= 1
            if depth == 0 and cur:
                out.append((cur[0], cur[1], m.end()))
                cur = None
        elif depth == 0:
            pending = (m.group(1) if m.group(1) is not None else m.group(3), m.start())
    return out


def merge_entities(text, props, classname):
    """Upsert only the supplied Prop Base IDs; leave all other entities untouched."""
    blocks = top_level_blocks(text)
    existing = {}
    used_ids = set()
    for name, start, end in blocks:
        if name != "entity":
            continue
        chunk = text[start:end]
        target = re.search(r'"targetname"\s+"([^"]+)"', chunk)
        ent_id = re.search(r'"id"\s+"(\d+)"', chunk)
        if ent_id:
            used_ids.add(int(ent_id.group(1)))
        if target and target.group(1).startswith(HL_PREFIX):
            existing[target.group(1)] = (start, end, int(ent_id.group(1)) if ent_id else None)

    replacements, additions = [], []
    next_id = max(used_ids or {1}) + 1
    for model, org, ang, prop_id in props:
        targetname = HL_PREFIX + prop_id
        old = existing.get(targetname)
        if old and old[2] is not None:
            ent_id = old[2]
        else:
            ent_id = next_id
            next_id += 1
        entity_text = "\n".join(_entity_lines(ent_id, classname, model, org, ang, targetname))
        if old:
            replacements.append((old[0], old[1], entity_text))
        else:
            additions.append(entity_text)

    for start, end, replacement in sorted(replacements, reverse=True):
        text = text[:start] + replacement + text[end:]
    if additions:
        pos = next((s for n, s, _e in top_level_blocks(text) if n == "cameras"), len(text))
        prefix = "" if pos == 0 or text[pos - 1] == "\n" else "\n"
        text = text[:pos] + prefix + "\n".join(additions) + "\n" + text[pos:]
    return text


def _vmf_stats(root):
    solids = sum(len(w.blocks("solid")) for w in root.blocks("world"))
    foreign = sum(1 for e in root.blocks("entity")
                  if not e.get("targetname", "").startswith(HL_PREFIX))
    return solids, foreign


def _read_vmf(path):
    with open(path, "rb") as f:
        text = f.read().decode("utf-8", errors="surrogateescape")
    return text.replace("\r\n", "\n"), "\r\n" in text


def _write_vmf(path, text, crlf):
    if os.path.exists(path):
        shutil.copy2(path, path + ".bak")
    if crlf:
        text = text.replace("\n", "\r\n")
    tmp = path + ".hammerlink.tmp"
    with open(tmp, "wb") as f:
        f.write(text.encode("utf-8", errors="surrogateescape"))
    os.replace(tmp, path)


def merge_into_file(path, props, classname):
    """Add/update props inside an existing map VMF. Returns an error string, or None on success."""
    try:
        text, crlf = _read_vmf(path)
    except OSError as e:
        return "Could not read %s: %s" % (path, e)
    before = parse_vmf(text)
    if not before.blocks("world"):
        return "%s does not look like a VMF map" % os.path.basename(path)
    new_text = merge_entities(text, props, classname)
    if _vmf_stats(parse_vmf(new_text)) != _vmf_stats(before):
        return "Safety check failed, so the map was left untouched"
    try:
        _write_vmf(path, new_text, crlf)
    except OSError as e:
        return "Could not write %s: %s" % (path, e)
    return None


def write_instance_file(path, props, classname):
    """Create/update only an explicitly marked Hammer Link props-only VMF.

    An existing unmarked VMF is never overwritten, even if it appears empty:
    it may be a real Hammer map whose contents the parser cannot recognize.
    """
    if os.path.exists(path):
        try:
            text, _crlf = _read_vmf(path)
        except OSError as e:
            return "Could not read %s: %s" % (path, e)

        if INSTANCE_MARKER not in text.splitlines()[:5]:
            return ("%s already exists and is not a verified Hammer Link instance. "
                    "It was NOT overwritten. Choose a new filename for the props instance."
                    % os.path.basename(path))

        solids, foreign = _vmf_stats(parse_vmf(text))
        if solids or foreign:
            return ("%s contains map geometry or non-Hammer-Link entities. "
                    "It was NOT overwritten." % os.path.basename(path))

    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        _write_vmf(path, instance_vmf(props, classname), False)
    except OSError as e:
        return "Could not write %s: %s" % (path, e)
    return None


def _same_file(a, b):
    return os.path.normcase(os.path.realpath(os.path.abspath(a))) == os.path.normcase(os.path.realpath(os.path.abspath(b)))


def _hammer_send_command(hwnd, command):
    """Send one original Hammer shell command through WM_COPYDATA."""
    import ctypes
    from ctypes import wintypes
    WM_COPYDATA = 0x004A
    SMTO_ABORTIFHUNG = 0x0002
    TIMEOUT_MS = 7000

    class COPYDATASTRUCT(ctypes.Structure):
        _fields_ = [("dwData", ctypes.c_size_t),
                    ("cbData", wintypes.DWORD),
                    ("lpData", ctypes.c_void_p)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    payload = command.encode("mbcs") + b"\0"
    buf = ctypes.create_string_buffer(payload)
    cds = COPYDATASTRUCT(0, len(payload), ctypes.cast(buf, ctypes.c_void_p).value)
    result = ctypes.c_size_t(0)
    send = user32.SendMessageTimeoutA
    send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                     wintypes.LPARAM, wintypes.UINT, wintypes.UINT,
                     ctypes.POINTER(ctypes.c_size_t)]
    send.restype = wintypes.LPARAM
    ok = send(hwnd, WM_COPYDATA, 0,
              ctypes.cast(ctypes.byref(cds), ctypes.c_void_p).value,
              SMTO_ABORTIFHUNG, TIMEOUT_MS, ctypes.byref(result))
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    return bool(result.value)


def _hammer_window():
    if os.name != "nt":
        raise RuntimeError("The live Hammer++ bridge currently requires Windows.")
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    find = user32.FindWindowA
    find.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    find.restype = wintypes.HWND
    hwnd = find(b"Worldcraft_ShellMessageWnd", b"Worldcraft_ShellMessageWnd")
    if not hwnd:
        raise RuntimeError("Could not find Hammer++. Open the target VMF in Hammer++ first.")
    return hwnd


def _xyz_text(values):
    return " ".join(_fmt(v) for v in values)


def _refresh_live_map_state(settings, scene):
    """Refresh map basename/version and saved Hammer entity origins from the imported VMF.

    Hammer's stock WM_COPYDATA protocol cannot search by targetname. Reading the
    saved VMF gives us a safe ID->origin lookup after the user saves a move in Hammer.
    Unsaved Hammer-side moves cannot be discovered through this legacy interface.
    """
    path = scene.get("hammerlink_path", "")
    if not path or not os.path.isfile(bpy.path.abspath(path)):
        return {}, None
    path = bpy.path.abspath(path)
    text, _crlf = _read_vmf(path)
    root = parse_vmf(text)
    stem = os.path.splitext(os.path.basename(path))[0]
    settings.bridge_map_name = stem
    versions = root.blocks("versioninfo")
    map_version = None
    if versions:
        try:
            map_version = int(versions[0].get("mapversion", "0"))
            settings.bridge_map_version = max(0, map_version)
        except (TypeError, ValueError):
            map_version = None
    by_targetname = {}
    for ent in root.blocks("entity"):
        target = ent.get("targetname", "")
        origin = floats(ent.get("origin"))
        angles = floats(ent.get("angles")) + [0.0, 0.0, 0.0]
        classname = ent.get("classname", "")
        model = ent.get("model", "")
        if target.startswith(HL_PREFIX) and len(origin) >= 3:
            by_targetname.setdefault(target, []).append({
                "classname": classname,
                "origin": tuple(origin[:3]),
                "angles": tuple(angles[:3]),
                "model": model,
            })
    return by_targetname, map_version


def _live_sync_props(props, settings, scene, report):
    """Upsert by remembered classname+last origin; original Hammer protocol has no UUID lookup."""
    saved_entities, saved_version = _refresh_live_map_state(settings, scene)
    map_name = settings.bridge_map_name.strip()
    if not map_name:
        raise RuntimeError("Import the target VMF first so Hammer Link knows which map to sync.")
    if any(ch.isspace() for ch in map_name):
        raise RuntimeError("The original Hammer command protocol does not support spaces in map names.")
    if saved_version is None:
        raise RuntimeError("Could not read versioninfo/mapversion from the imported VMF. Save a valid VMF and try again.")
    # The SDK locator is classname + origin. Refuse same-class props sharing
    # a spawn position in one batch rather than risk updating the wrong entity.
    occupied = set()
    for _obj, _model, _org, _ang, _pid, _class in props:
        key = (_class, tuple(round(float(v), 4) for v in _org))
        if key in occupied:
            raise RuntimeError("Two synced props share the same classname and origin; move one slightly before live syncing.")
        occupied.add(key)

    hwnd = _hammer_window()
    begin = "session_begin %s %d" % (map_name, saved_version)
    if not _hammer_send_command(hwnd, begin):
        raise RuntimeError("Hammer++ rejected session_begin. Check map name and mapversion.")

    completed = 0
    errors = []
    try:
        for obj, model, org, ang, prop_id, classname in props:
            org_now = tuple(org)
            old_org_raw = obj.get("hammerlink_live_origin")
            old_class = obj.get("hammerlink_live_class")
            targetname = HL_PREFIX + prop_id
            matches = saved_entities.get(targetname, [])
            if len(matches) > 1:
                errors.append("ID lookup ambiguous for %s: duplicate targetname %s in saved VMF" % (obj.name, targetname))
                continue
            saved_state = None
            if matches:
                saved_state = matches[0]
                saved_class = saved_state["classname"]
                if saved_class and saved_class != classname:
                    errors.append("Class changed for %s (Hammer: %s, Blender: %s); refusing unsafe update" % (obj.name, saved_class, classname))
                    continue
                locator = tuple(saved_state["origin"])
                is_existing = True
            else:
                is_existing = bool(old_org_raw and old_class == classname)
                locator = tuple(float(v) for v in old_org_raw) if is_existing else org_now
            if not is_existing:
                cmd = "entity_create %s %s" % (classname, _xyz_text(org_now))
                if not _hammer_send_command(hwnd, cmd):
                    errors.append("Create rejected for %s" % obj.name)
                    continue
                locator = org_now
                obj["hammerlink_live_origin"] = list(org_now)
                obj["hammerlink_live_class"] = classname
                obj["hammerlink_live_id"] = prop_id

            def set_kv(key, value, lookup=locator):
                cmd = 'entity_set_keyvalue %s %s "%s" "%s"' % (
                    classname, _xyz_text(lookup), key, str(value).replace('"', "\\\\\\\"")
                )
                return _hammer_send_command(hwnd, cmd)

            # The persistent targetname is the lookup key. Do not rewrite it on
            # every sync: Hammer's command can report an unchanged keyvalue as
            # a failed/no-op operation, which previously aborted all later edits.
            # Set it only for newly-created entities or legacy remembered entities
            # that have not yet been recorded in the saved VMF.
            if not matches:
                if not set_kv("targetname", targetname):
                    errors.append("Could not assign Prop Base ID to %s at Hammer origin %s" % (obj.name, _xyz_text(locator)))
                    continue

            # Likewise, avoid sending unchanged model/angle values when the saved
            # VMF gives us a reliable comparison. For an entity found only through
            # Blender's remembered locator, send the model to re-establish state.
            model_changed = (saved_state is None or saved_state["model"] != model)
            if model_changed and not set_kv("model", model):
                errors.append("Model update rejected for %s at Hammer origin %s" % (obj.name, _xyz_text(locator)))
                continue

            moved = tuple(round(float(a), 4) for a in locator) != tuple(round(float(a), 4) for a in org_now)
            if moved:
                if not set_kv("origin", _xyz_text(org_now)):
                    errors.append("Move rejected for %s; stored locator retained" % obj.name)
                    continue
                obj["hammerlink_live_origin"] = list(org_now)

            saved_angles = saved_state["angles"] if saved_state is not None else None
            angles_changed = (saved_angles is None or
                              tuple(round(float(a), 4) for a in saved_angles) !=
                              tuple(round(float(a), 4) for a in ang))
            if angles_changed and not set_kv("angles", _xyz_text(ang), org_now):
                errors.append("Angle update rejected for %s" % obj.name)
                continue
            # Persist locator only after the corresponding entity update succeeds.
            obj["hammerlink_live_origin"] = list(org_now)
            obj["hammerlink_live_class"] = classname
            obj["hammerlink_live_id"] = prop_id
            completed += 1
    finally:
        try:
            if not _hammer_send_command(hwnd, "session_end"):
                errors.append("Hammer++ rejected session_end; check editor session state")
        except Exception as exc:
            errors.append("Could not end Hammer++ session: %s" % exc)
    if errors:
        raise RuntimeError("%d prop(s) updated; issues: %s" % (completed, "; ".join(errors)))
    return completed


class HAMMERLINK_OT_send_to_hammer(bpy.types.Operator):
    bl_idname = "hammerlink.send_to_hammer"
    bl_label = "Sync Props to Hammer"
    bl_description = "Create or update Blender props by persistent Prop Base ID"

    sync_all: BoolProperty(default=False, options={"HIDDEN"})

    def execute(self, context):
        s = context.scene.hammerlink
        cands = ([o for o in context.scene.objects if o.get("hl_model")]
                 if self.sync_all else
                 [o for o in context.selected_objects if o.get("hl_model")])
        if not cands:
            self.report({"ERROR"}, "No tagged props found")
            return {"CANCELLED"}

        inv = 1.0 / context.scene.get("hammerlink_scale", 1.0)
        props = []
        for o in cands:
            prop_id = o.get("hammerlink_prop_id")
            if not prop_id:
                prop_id = uuid.uuid4().hex
                o["hammerlink_prop_id"] = prop_id
            m = o.matrix_world
            e = m.normalized().to_euler("XYZ")
            props.append((o, str(o["hl_model"]),
                          tuple(c * inv for c in m.translation),
                          _blender_angles_to_source(e),
                          str(prop_id), s.prop_class))

        if s.send_mode == "LIVE":
            # If the map was imported into Blender, offer its basename as a starting point.
            if not s.bridge_map_name:
                imported_path = context.scene.get("hammerlink_path", "")
                if imported_path:
                    s.bridge_map_name = os.path.splitext(os.path.basename(imported_path))[0]
            try:
                count = _live_sync_props(props, s, context.scene, self.report)
            except Exception as exc:
                self.report({"ERROR"}, "Live sync: %s" % exc)
                return {"CANCELLED"}
            self.report({"INFO"}, "Live-synced %d Prop Base(s) into the open Hammer++ map" % count)
            return {"FINISHED"}

        imported = context.scene.get("hammerlink_path", "")
        target = _abs(self, s.instance_file)
        if target is None:
            return {"CANCELLED"}
        if imported and _same_file(target, imported):
            self.report({"ERROR"}, "Safety stop: the instance output points at your imported map. Choose a separate filename; the map will not be overwritten.")
            return {"CANCELLED"}
        err = write_instance_file(target, [(m, org, ang, pid) for _o, m, org, ang, pid, _cls in props], s.prop_class)
        if err:
            self.report({"ERROR"}, err)
            return {"CANCELLED"}
        action = "Synced all" if self.sync_all else "Synced selected"
        self.report({"INFO"}, "%s: %d Prop Base(s) written to %s. Hammer++ may need a reload to see disk changes."
                    % (action, len(props), target))
        return {"FINISHED"}


# --------------------------------------------------------------------------
# Prop model library: match prop_* model names to models already in your .blend files
# --------------------------------------------------------------------------

_LIB_CACHE = {"key": None, "index": {}, "dups": set(), "files": 0, "per_file": [], "norm": {}}


def _library_index(p, force=False):
    root = bpy.path.abspath(p.model_lib)
    filt = p.model_filter.strip().lower()
    key = (root, filt)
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
                    ctx = bpy.data.libraries.load(full, link=False, assets_only=True)
                except TypeError:                      # Blender < 3.0
                    ctx = bpy.data.libraries.load(full, link=False)
                with ctx as (data_from, _data_to):
                    found = (("collection", list(data_from.collections)),
                             ("object", list(data_from.objects)))
            except Exception:
                continue
            nfiles += 1
            per_file.append((os.path.relpath(full, root), sum(len(n) for _k, n in found)))
            for kind, names in found:
                for nm in names:
                    low = nm.lower()
                    if low in index and index[low][0] != full:
                        dups.add(low)
                    index.setdefault(low, (full, kind, nm))
    norm = {}
    for low in index:
        norm.setdefault(_norm(low), low)
    _LIB_CACHE.update(key=key, index=index, dups=dups, files=nfiles, per_file=per_file, norm=norm)
    return _LIB_CACHE


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _lookup(cache, key):
    """Exact name, then ignoring punctuation/case, then a library name that ends with the key."""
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
    lines = ["Model names from the map that were not found in the library", "",
             "Library files scanned (%d):" % len(cache["per_file"])]
    lines += ["  %5d  %s" % (n, rel) for rel, n in cache["per_file"]]
    lines += ["", "Sample names in the library:", "  " + ", ".join(names[:25]), "",
              "Missing (closest library names in brackets, first 40 only):"]
    for i, (key, model) in enumerate(sorted(missing.items())):
        close = difflib.get_close_matches(key, names, n=3, cutoff=0.7) if i < 40 else []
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
    p = prefs(context)
    if p is None or not p.model_lib or not os.path.isdir(bpy.path.abspath(p.model_lib)):
        op.report({"ERROR"}, "Set the model library folder first")
        return {"CANCELLED"}
    cache = _library_index(p)
    index = cache["index"]
    if not index:
        op.report({"WARNING"}, "No models found in the library folder (are they marked as assets?)")
        return {"CANCELLED"}

    templates, placed, missing = {}, 0, {}
    ms = s.model_scale
    hl_scale = context.scene.get("hammerlink_scale", 1.0)
    for obj in list(bpy.data.objects):
        model = obj.get("model")
        if (obj.type != "EMPTY" or not model or not obj.get("classname")
                or obj.get("hl_placed")
                or not any(c.name.startswith("VMF_") for c in obj.users_collection)):
            continue
        key = _model_key(model)
        entry = _lookup(cache, key)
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
            inst = tmpl.copy()                   # shares mesh data
            inst.parent = obj
            inst.location = (0.0, 0.0, 0.0)
            inst.scale = tuple(c * ms for c in tmpl.scale)
            obj.users_collection[0].objects.link(inst)
        obj.empty_display_type = "PLAIN_AXES"
        obj.empty_display_size = 8 * hl_scale
        obj.show_name = False
        obj["hl_placed"] = True
        placed += 1

    msg = "Placed %d props (%d different models); %d model names not found" % (
        placed, len(templates), len(missing))
    if cache["dups"]:
        msg += "; %d names exist in several files (first one used, try the file filter)" % len(cache["dups"])
    if missing:
        _write_report(cache, missing)
        msg += ". Details in the 'HammerLink_model_report' text (Text Editor)"
        if placed == 0:
            msg += ". Nothing matched, so check the folder is the one holding the map props"
    op.report({"INFO"}, msg)
    return {"FINISHED"}


class HAMMERLINK_OT_place_models(bpy.types.Operator):
    bl_idname = "hammerlink.place_models"
    bl_label = "Place models"
    bl_description = "Find each prop's model by name in your library and put it at the prop's position"

    def execute(self, context):
        return place_models(self, context)


class HAMMERLINK_OT_scan_models(bpy.types.Operator):
    bl_idname = "hammerlink.scan_models"
    bl_label = "Rescan library"

    def execute(self, context):
        p = prefs(context)
        if p is None or not p.model_lib or not os.path.isdir(bpy.path.abspath(p.model_lib)):
            self.report({"ERROR"}, "Set the model library folder first")
            return {"CANCELLED"}
        c = _library_index(p, force=True)
        self.report({"INFO"}, "Library: %d models in %d .blend files (%d names appear in more than one file)"
                    % (len(c["index"]), c["files"], len(c["dups"])))
        return {"FINISHED"}


# --------------------------------------------------------------------------
# Operators, panel, registration
# --------------------------------------------------------------------------


class HAMMERLINK_OT_detect_tools(bpy.types.Operator):
    bl_idname = "hammerlink.detect_tools"
    bl_label = "Auto Detect TF2 + Tools"
    bl_description = "Find the TF2 game folder, VTFCmd.exe and studiomdl.exe"

    def execute(self, context):
        found = _auto_detect_paths(prefs(context))
        if found:
            self.report({"INFO"}, "Detected: " + ", ".join(found))
            return {"FINISHED"}
        self.report({"WARNING"}, "No new paths found. Set your TF2 folder manually; VTFCmd is also checked at D:\\VTFEdit++\\VTFCmd.exe")
        return {"CANCELLED"}


class HAMMERLINK_OT_import_vmf(bpy.types.Operator, ImportHelper):
    bl_idname = "hammerlink.import_vmf"
    bl_label = "Import VMF (reference)"
    filename_ext = ".vmf"

    filter_glob: StringProperty(default="*.vmf", options={"HIDDEN"})
    scale: FloatProperty(name="Scale", default=1.0, min=1e-6,
                         description="Blender units per Hammer unit")
    import_entities: BoolProperty(name="Point entities", default=True)
    per_brush: BoolProperty(name="Object per brush", default=False,
                            description="One object per brush instead of one per group. Heavy on big maps")

    def execute(self, context):
        return do_import(self, context, self.filepath, self.scale,
                         self.import_entities, self.per_brush)


class HAMMERLINK_OT_reload(bpy.types.Operator):
    bl_idname = "hammerlink.reload"
    bl_label = "Reload VMF"

    def execute(self, context):
        path = context.scene.get("hammerlink_path")
        if not path:
            self.report({"ERROR"}, "No VMF imported yet")
            return {"CANCELLED"}
        return do_import(self, context, path,
                         context.scene.get("hammerlink_scale", 1.0), True,
                         bool(context.scene.get("hammerlink_per_brush", False)))


class HAMMERLINK_PT_panel(bpy.types.Panel):
    bl_label = "Hammer Link"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Hammer Link"

    def draw(self, context):
        col = self.layout.column()
        col.operator("hammerlink.detect_tools", text="Auto Detect TF2 + Tools", icon="VIEWZOOM")
        col.operator("hammerlink.import_vmf", text="Import VMF...", icon="IMPORT")
        path = context.scene.get("hammerlink_path")
        if path:
            col.label(text=os.path.basename(path))
            col.operator("hammerlink.reload", icon="FILE_REFRESH")
            col.label(text="Textures loaded: %d" % _TEXTURE_IMPORT_STATS.get("loaded", 0), icon="IMAGE_DATA")
            if _TEXTURE_IMPORT_STATS.get("missing") or _TEXTURE_IMPORT_STATS.get("errors"):
                col.label(text="Texture lookup/conversion issues: %d" % (len(_TEXTURE_IMPORT_STATS["missing"]) + len(_TEXTURE_IMPORT_STATS["errors"])), icon="ERROR")


class HAMMERLINK_PT_export(bpy.types.Panel):
    bl_options = {"DEFAULT_CLOSED"}
    bl_label = "Export Model"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Hammer Link"

    def draw(self, context):
        s = context.scene.hammerlink
        layout = self.layout
        prefs_box = layout.box()
        p = prefs(context)
        if p:
            prefs_box.label(text="Build tools are configured in Add-on Preferences", icon="INFO")
        else:
            prefs_box.label(text="Install as an add-on to save tool paths", icon="ERROR")

        model = layout.box()
        model.label(text="Model identity", icon="OUTLINER_OB_MESH")
        model.prop(s, "model_path", text="Model path")
        model.prop(s, "work_dir")
        model.prop(s, "scale")
        rotate = model.box()
        rotate.label(text="Rotate on export (degrees)", icon="ORIENTATION_GIMBAL")
        row = rotate.row(align=True)
        row.prop(s, "export_rotate_x")
        row.prop(s, "export_rotate_z")
        row.prop(s, "export_rotate_y")
        if s.work_dir.startswith("//") and not bpy.data.filepath:
            model.label(text="Save the .blend or use a full path", icon="ERROR")

        mats = layout.box()
        mats.label(text="Materials", icon="MATERIAL")
        mats.prop(s, "cdmaterials", text="Material folder (blank = auto)")
        mats.prop(s, "surfaceprop", text="Surface property")
        mats.label(text="Example: models/custom/props/ and metal")
        mats.separator()
        mats.label(text="Texture assignments", icon="TEXTURE")
        mats.prop(s, "default_texture")
        objs = [o for o in context.selected_objects
                if o.type == "MESH" and not _PHYS_RE.search(o.name)]
        seen = set()
        for o in objs:
            for slot in o.material_slots:
                material = slot.material
                if material and material.name not in seen:
                    seen.add(material.name)
                    mats.prop(material, "hl_texture", text=material.name)
                    tex_error = material.get("hammerlink_texture_error", "")
                    if tex_error:
                        mats.label(text=tex_error[:110], icon="ERROR")
                    elif material.hl_texture:
                        img = material_image(material)
                        if img is not None:
                            mats.label(text="Loaded: " + img.name, icon="IMAGE_DATA")
                    else:
                        img = material_image(material)
                        if img is not None:
                            mats.label(text="uses image: " + img.name, icon="IMAGE_DATA")
        if objs and not seen:
            mats.label(text="Give the mesh a material to set its texture")
        mats.label(text="Enter a game texture path, or leave blank to use its image (VTFCmd). ")

        physics = layout.box()
        physics.label(text="Physics / collision", icon="PHYSICS")
        physics.prop(s, "static_prop")
        physics.prop(s, "collision")
        if s.collision:
            physics.prop(s, "mass")
            physics.label(text="Convex / concave detected automatically", icon="INFO")
            physics.label(text="Create once, then edit the *_phys mesh", icon="INFO")
            row = physics.row(align=True)
            op = row.operator("hammerlink.make_collision", text="Create Convex Hull")
            op.shape = "HULL"
            op = row.operator("hammerlink.make_collision", text="Create Concave Mesh")
            op.shape = "CONCAVE"
            op = physics.operator("hammerlink.make_collision", text="Create Box")
            op.shape = "BOX"
            physics.label(text="Convex hull fills recesses; concave mesh preserves the selected shape.")
            physics.label(text="Export either the visual mesh or its *_phys mesh.")

        actions = layout.box()
        actions.label(text="Write model files / compile", icon="EXPORT")
        actions.label(text="Exports reference SMD, collision SMD (if enabled), and QC.")
        row = actions.row(align=True)
        op = row.operator("hammerlink.export_model", text="Export Files")
        op.compile = False
        op = row.operator("hammerlink.export_model", text="Export + Compile")
        op.compile = True


class HAMMERLINK_PT_models(bpy.types.Panel):
    bl_options = {"DEFAULT_CLOSED"}
    bl_label = "Prop Models"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Hammer Link"

    def draw(self, context):
        s = context.scene.hammerlink
        col = self.layout.column(align=True)
        p = prefs(context)
        if p:
            col.prop(p, "model_lib")
            col.prop(p, "model_filter")
        else:
            col.label(text="Install as an add-on to save paths", icon="ERROR")
        col.prop(s, "model_scale")
        col.prop(s, "auto_place")
        row = self.layout.row(align=True)
        row.operator("hammerlink.place_models", text="Place models")
        row.operator("hammerlink.scan_models", text="Rescan")


class HAMMERLINK_PT_send(bpy.types.Panel):
    bl_options = {"DEFAULT_CLOSED"}
    bl_label = "Send to Hammer"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Hammer Link"

    def draw(self, context):
        s = context.scene.hammerlink
        col = self.layout.column(align=True)
        col.prop(s, "send_mode", text="")
        if s.send_mode == "INSTANCE":
            col.prop(s, "instance_file")
            if s.instance_file.startswith("//") and not bpy.data.filepath:
                col.label(text="Save the .blend or use a full path", icon="ERROR")
        else:
            col.label(text="Map: " + (s.bridge_map_name or "Import a VMF first"))
            col.label(text="Map version refreshes from the imported VMF")
            col.label(text="Save Hammer-side moves before syncing", icon="INFO")
            col.label(text="Requires the matching map open in Hammer++", icon="INFO")
        col.prop(s, "prop_class")
        ob = context.active_object
        if ob is not None and "hl_model" in ob:
            col.prop(ob, '["hl_model"]', text="Prop model")
        row = col.row(align=True)
        op = row.operator("hammerlink.send_to_hammer", text="Sync Selected", icon="EXPORT")
        op.sync_all = False
        op = row.operator("hammerlink.send_to_hammer", text="Sync All", icon="FILE_REFRESH")
        op.sync_all = True
        if s.send_mode == "INSTANCE":
            self.layout.label(text="Hammer: func_instance > File = this VMF")
        else:
            self.layout.label(text="Blender is authoritative; saved VMF targetname locates moved props")


def _menu(self, context):
    self.layout.operator("hammerlink.import_vmf", text="Source VMF (reference)")


_classes = (HammerLinkPrefs, HammerLinkSettings, HAMMERLINK_OT_detect_tools, HAMMERLINK_OT_import_vmf, HAMMERLINK_OT_reload,
            HAMMERLINK_OT_export_model, HAMMERLINK_OT_place_models, HAMMERLINK_OT_scan_models,
            HAMMERLINK_OT_make_collision, HAMMERLINK_OT_send_to_hammer, HAMMERLINK_PT_panel,
            HAMMERLINK_PT_models, HAMMERLINK_PT_export, HAMMERLINK_PT_send)


def register():
    for c in _classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.hammerlink = PointerProperty(type=HammerLinkSettings)
    bpy.types.Material.hl_texture = StringProperty(
        name="Texture", description="Game texture path under materials/, no extension; loads it into this material",
        update=_on_material_texture_changed)
    bpy.types.TOPBAR_MT_file_import.append(_menu)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(_menu)
    del bpy.types.Material.hl_texture
    del bpy.types.Scene.hammerlink
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)


if __name__ == "__main__":
    register()
