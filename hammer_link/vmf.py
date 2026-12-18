"""VMF KeyValues parser, brush geometry reconstruction, and instance writer."""

import math
import os
import re
import shutil
import uuid

_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|//[^\r\n]*|([{}])|([^\s{}"]+)')
_NUM = re.compile(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")

HL_PREFIX = "hammerlink_"
INSTANCE_MARKER = "// HAMMER LINK GENERATED PROPS INSTANCE - SAFE TO REBUILD"
BRUSH_INSTANCE_MARKER = "// HAMMER LINK GENERATED BRUSHES INSTANCE - SAFE TO REBUILD"
BRUSH_INSTANCE_ID = "brushes_instance"

# source props face +X while blender prop assets face +Y
SOURCE_MODEL_YAW_OFFSET = math.radians(90.0)


class Vec3:
    """Minimal 3D vector so VMF geometry code runs cleanly without Blender."""

    __slots__ = ("x", "y", "z")

    def __init__(self, coords=(0.0, 0.0, 0.0), y=None, z=None):
        if y is not None:
            self.x = float(coords)
            self.y = float(y)
            self.z = float(0.0 if z is None else z)
        else:
            vals = tuple(coords)
            self.x = float(vals[0]) if len(vals) > 0 else 0.0
            self.y = float(vals[1]) if len(vals) > 1 else 0.0
            self.z = float(vals[2]) if len(vals) > 2 else 0.0

    def __iter__(self):
        yield self.x
        yield self.y
        yield self.z

    def __len__(self):
        return 3

    def __getitem__(self, idx):
        return (self.x, self.y, self.z)[idx]

    def __add__(self, other):
        return Vec3(self.x + other[0], self.y + other[1], self.z + other[2])

    def __sub__(self, other):
        return Vec3(self.x - other[0], self.y - other[1], self.z - other[2])

    def __neg__(self):
        return Vec3(-self.x, -self.y, -self.z)

    def __mul__(self, scalar):
        s = float(scalar)
        return Vec3(self.x * s, self.y * s, self.z * s)

    def __truediv__(self, scalar):
        s = float(scalar)
        return Vec3(self.x / s, self.y / s, self.z / s)

    def dot(self, other):
        return self.x * other[0] + self.y * other[1] + self.z * other[2]

    def cross(self, other):
        ox, oy, oz = other[0], other[1], other[2]
        return Vec3(
            self.y * oz - self.z * oy,
            self.z * ox - self.x * oz,
            self.x * oy - self.y * ox,
        )

    @property
    def length(self):
        return math.sqrt(self.x * self.x + self.y * self.y + self.z * self.z)

    def normalized(self):
        n = self.length
        if n < 1e-12:
            return Vec3(0.0, 0.0, 0.0)
        return Vec3(self.x / n, self.y / n, self.z / n)

    def __repr__(self):
        return f"Vec3({self.x:.6g}, {self.y:.6g}, {self.z:.6g})"


class Block:
    """Single KeyValues block node parsed from a Source VMF file."""

    __slots__ = ("name", "props", "prop_list", "children")

    def __init__(self, name):
        self.name = name
        self.props = {}
        self.prop_list = []
        self.children = []

    def get(self, key, default=""):
        return self.props.get(key, default)

    def get_all(self, key):
        return [v for k, v in self.prop_list if k == key]

    def blocks(self, name):
        return [c for c in self.children if c.name == name]


def parse_vmf(text):
    """Parse VMF KeyValues text into a tree of Block instances."""
    toks = []
    for m in _TOKEN.finditer(text):
        if m.group(1) is not None:
            toks.append(("s", m.group(1)))
        elif m.group(2):
            toks.append((m.group(2), m.group(2)))
        elif m.group(3):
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
            stack[-1].prop_list.append((val, nxt[1]))
            i += 2
        else:
            i += 1
    return root


def floats(s):
    return [float(x) for x in _NUM.findall(s or "")]


def _base_quad(n, d, size=131072.0):
    up = Vec3(0, 0, 1) if abs(n.z) < 0.9 else Vec3(1, 0, 0)
    u = n.cross(up).normalized()
    v = n.cross(u)
    c = n * d
    return [
        c - u * size - v * size,
        c + u * size - v * size,
        c + u * size + v * size,
        c - u * size + v * size,
    ]


def _clip(poly, n, d, eps=1e-3):
    """Keep the half-space of poly where n.dot(x) - d <= 0."""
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
    """Read rowN keys of a dispinfo sub-block into n*n scalars or vectors."""
    out = [default] * (n * n)
    sub = block.blocks(key)
    if not sub:
        return out
    for r in range(n):
        vals = floats(sub[0].get("row%d" % r))
        for c in range(n):
            chunk = vals[c * per:(c + 1) * per]
            if len(chunk) == per:
                out[r * n + c] = chunk[0] if per == 1 else Vec3(chunk)
    return out


def displaced_quads(side, poly, face_normal, mat):
    """Expand one displacement side into quads per Valve's GenerateDispSurf layout."""
    disp = side.blocks("dispinfo")[0]
    poly = _dedupe(poly)
    try:
        power = int(float(disp.get("power", "2")))
    except ValueError:
        power = 2
    if len(poly) != 4 or not 2 <= power <= 4:
        return [(poly, mat, side)]
    n = (1 << power) + 1

    start = Vec3((floats(disp.get("startposition")) + [0.0, 0.0, 0.0])[:3])
    # source winds brush faces clockwise
    corners = list(reversed(poly))
    s = min(range(4), key=lambda k: (corners[k] - start).length)
    c = corners[s:] + corners[:s]

    normals = _grid(disp, "normals", 3, n, Vec3(0, 0, 1))
    dists = _grid(disp, "distances", 1, n, 0.0)
    offsets = _grid(disp, "offsets", 3, n, Vec3(0, 0, 0))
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
    """Build [(polygon_points, material_name, source_side), ...] for one VMF solid."""
    raw, pts = [], []
    for side in solid.blocks("side"):
        nums = floats(side.get("plane"))
        if len(nums) < 9:
            continue
        p1, p2, p3 = (Vec3(nums[i:i + 3]) for i in (0, 3, 6))
        n = (p3 - p1).cross(p2 - p1)
        if n.length < 1e-9:
            continue
        raw.append((n.normalized(), p1, side.get("material", ""), side))
        pts += [p1, p2, p3]
    if len(raw) < 4:
        return []

    center = sum(pts, Vec3()) / len(pts)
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


def solid_kind(solid):
    """Classify a solid as 'world', 'displacements', or a specific tools/* name."""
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


def source_face_uv(side, point, image_size=(512, 512)):
    """Convert VMF uaxis/vaxis texture-space coordinates into Blender UVs."""
    def axis_value(key):
        vals = floats(side.get(key))
        if len(vals) < 5:
            return None
        axis = Vec3(vals[:3])
        tex_scale = vals[4]
        if abs(tex_scale) < 1e-9:
            return None
        return (axis.dot(point) + vals[3]) / tex_scale

    u = axis_value("uaxis")
    v = axis_value("vaxis")
    if u is None or v is None:
        return (0.0, 0.0)
    w, h = image_size
    # source v runs top-down while blender uv runs bottom-up
    return (u / max(1, w), 1.0 - (v / max(1, h)))


def _mat_mul(a, b):
    return (
        (
            a[0][0] * b[0][0] + a[0][1] * b[1][0] + a[0][2] * b[2][0],
            a[0][0] * b[0][1] + a[0][1] * b[1][1] + a[0][2] * b[2][1],
            a[0][0] * b[0][2] + a[0][1] * b[1][2] + a[0][2] * b[2][2],
        ),
        (
            a[1][0] * b[0][0] + a[1][1] * b[1][0] + a[1][2] * b[2][0],
            a[1][0] * b[0][1] + a[1][1] * b[1][1] + a[1][2] * b[2][1],
            a[1][0] * b[0][2] + a[1][1] * b[1][2] + a[1][2] * b[2][2],
        ),
        (
            a[2][0] * b[0][0] + a[2][1] * b[1][0] + a[2][2] * b[2][0],
            a[2][0] * b[0][1] + a[2][1] * b[1][1] + a[2][2] * b[2][1],
            a[2][0] * b[0][2] + a[2][1] * b[1][2] + a[2][2] * b[2][2],
        ),
    )


def _rot_z(rad):
    c, s = math.cos(rad), math.sin(rad)
    return ((c, -s, 0.0), (s, c, 0.0), (0.0, 0.0, 1.0))


def _euler_xyz_to_mat(rx, ry, rz):
    """Build Rz(rz) * Ry(ry) * Rx(rx), matching Blender XYZ Euler and Source AngleMatrix."""
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    return (
        (cy * cz, sy * sx * cz - cx * sz, sy * cx * cz + sx * sz),
        (cy * sz, sy * sx * sz + cx * cz, sy * cx * sz - sx * cz),
        (-sy, sx * cy, cx * cy),
    )


def _mat_to_euler_xyz(m):
    """Extract (rx, ry, rz) for Rz(rz) * Ry(ry) * Rx(rx) == m."""
    sy = max(-1.0, min(1.0, -m[2][0]))
    ry = math.asin(sy)
    if abs(math.cos(ry)) > 1e-6:
        rx = math.atan2(m[2][1], m[2][2])
        rz = math.atan2(m[1][0], m[0][0])
    else:
        rx = 0.0
        rz = math.atan2(-m[0][1], m[1][1])
    return (rx, ry, rz)


def source_angles_to_blender_rad(angles, apply_model_offset=True):
    """Convert Source (pitch, yaw, roll) degrees to Blender XYZ radians."""
    vals = (list(angles) + [0.0, 0.0, 0.0])[:3]
    pitch, yaw, roll = (math.radians(float(a)) for a in vals)
    mat = _euler_xyz_to_mat(roll, pitch, yaw)
    if apply_model_offset:
        # blender +Y forward maps to source +X via R_source @ Rz(-90)
        mat = _mat_mul(mat, _rot_z(-SOURCE_MODEL_YAW_OFFSET))
    return _mat_to_euler_xyz(mat)


def blender_rad_to_source_angles(xyz_rad, apply_model_offset=True):
    """Convert Blender XYZ Euler radians back to Source (pitch, yaw, roll) degrees."""
    rx, ry, rz = xyz_rad
    mat = _euler_xyz_to_mat(rx, ry, rz)
    if apply_model_offset:
        mat = _mat_mul(mat, _rot_z(SOURCE_MODEL_YAW_OFFSET))
    roll, pitch, yaw = _mat_to_euler_xyz(mat)
    return (
        math.degrees(pitch),
        math.degrees(yaw),
        math.degrees(roll),
    )


def fmt_num(v):
    s = ("%.4f" % v).rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def entity_lines(eid, classname, model, org, ang, name, extra_kv=None):
    lines = [
        "entity",
        "{",
        '\t"id" "%d"' % eid,
        '\t"classname" "%s"' % classname,
        '\t"angles" "%s"' % " ".join(fmt_num(a) for a in ang),
    ]
    if model:
        lines.extend([
            '\t"fademindist" "-1"',
            '\t"fadescale" "1"',
            '\t"model" "%s"' % model.replace("\\", "/"),
            '\t"skin" "0"',
            '\t"solid" "6"',
        ])
    if extra_kv:
        for k, v in sorted(extra_kv.items()):
            if k in ("id", "classname", "angles", "model", "targetname", "origin"):
                continue
            lines.append('\t"%s" "%s"' % (k, str(v).replace('"', "'")))
    lines.extend([
        '\t"targetname" "%s"' % name,
        '\t"origin" "%s"' % " ".join(fmt_num(c) for c in org),
        "\teditor",
        "\t{",
        '\t\t"color" "0 200 120"',
        '\t\t"visgroupshown" "1"',
        '\t\t"visgroupautoshown" "1"',
        "\t}",
        "}",
    ])
    return lines


def instance_vmf(props, classname="prop_static"):
    """Build a standalone VMF containing only Hammer Link generated entities."""
    out = [
        INSTANCE_MARKER,
        "versioninfo",
        "{",
        '\t"editorversion" "400"',
        '\t"editorbuild" "8873"',
        '\t"mapversion" "1"',
        '\t"formatversion" "100"',
        '\t"prefab" "0"',
        "}",
        "visgroups",
        "{",
        "}",
        "viewsettings",
        "{",
        '\t"bSnapToGrid" "1"',
        '\t"bShowGrid" "1"',
        '\t"bShowLogicalGrid" "0"',
        '\t"nGridSpacing" "64"',
        '\t"bShow3DGrid" "0"',
        "}",
        "world",
        "{",
        '\t"id" "1"',
        '\t"mapversion" "1"',
        '\t"classname" "worldspawn"',
        '\t"skyname" "sky_day01_01"',
        '\t"maxpropscreenwidth" "-1"',
        '\t"detailvbsp" "detail.vbsp"',
        '\t"detailmaterial" "detail/detailsprites"',
        "}",
    ]
    for i, item in enumerate(props):
        model, org, ang = item[:3]
        prop_id = item[3] if len(item) > 3 else uuid.uuid4().hex
        ent_cls = item[4] if len(item) > 4 and item[4] else classname
        extra_kv = item[5] if len(item) > 5 else None
        out += entity_lines(i + 2, ent_cls, model, org, ang, HL_PREFIX + prop_id, extra_kv=extra_kv)
    out += ["cameras", "{", '\t"activecamera" "-1"', "}", "cordons", "{", '\t"active" "0"', "}"]
    return "\n".join(out) + "\n"


def vmf_stats(root):
    solids = sum(len(w.blocks("solid")) for w in root.blocks("world"))
    foreign = sum(
        1 for e in root.blocks("entity")
        if not e.get("targetname", "").startswith(HL_PREFIX)
    )
    return solids, foreign


def read_vmf(path):
    with open(path, "rb") as f:
        text = f.read().decode("utf-8", errors="surrogateescape")
    return text.replace("\r\n", "\n"), "\r\n" in text


def write_vmf(path, text, crlf=False):
    if os.path.exists(path):
        shutil.copy2(path, path + ".bak")
    if crlf:
        text = text.replace("\n", "\r\n")
    tmp = path + ".hammerlink.tmp"
    with open(tmp, "wb") as f:
        f.write(text.encode("utf-8", errors="surrogateescape"))
    os.replace(tmp, path)


def write_instance_file(path, props, classname="prop_static"):
    """Write a guarded Hammer Link instance VMF, refusing to clobber non-instance VMFs."""
    if os.path.exists(path):
        try:
            text, _crlf = read_vmf(path)
        except OSError as exc:
            return "Could not read %s: %s" % (path, exc)

        if INSTANCE_MARKER not in text.splitlines()[:5]:
            return (
                "%s already exists and is not a verified Hammer Link instance. "
                "It was NOT overwritten. Choose a new filename for the props instance."
                % os.path.basename(path)
            )

        solids, foreign = vmf_stats(parse_vmf(text))
        if solids or foreign:
            return (
                "%s contains map geometry or non-Hammer-Link entities. "
                "It was NOT overwritten." % os.path.basename(path)
            )

    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        write_vmf(path, instance_vmf(props, classname), False)
    except OSError as exc:
        return "Could not write %s: %s" % (path, exc)
    return None


def _face_uv_axes(normal):
    """Return Hammer-safe orthogonal (uaxis, vaxis) aligned to dominant face normal."""
    nx, ny, nz = abs(normal[0]), abs(normal[1]), abs(normal[2])
    if nz >= nx and nz >= ny:
        return (1, 0, 0), (0, -1, 0)
    if nx >= ny:
        return (0, 1, 0), (0, 0, -1)
    return (1, 0, 0), (0, 0, -1)


def brush_instance_vmf(solids):
    """Build a standalone VMF containing world solids from [(faces, ...)] tuples.

    Each solid is [(p1, p2, p3, outward_normal, material), ...] where (p1, p2, p3)
    are ordered CCW when viewed from outside (outward_normal ~ (p2-p1)x(p3-p1)).
    """
    out = [
        BRUSH_INSTANCE_MARKER,
        "versioninfo",
        "{",
        '\t"editorversion" "400"',
        '\t"editorbuild" "8873"',
        '\t"mapversion" "1"',
        '\t"formatversion" "100"',
        '\t"prefab" "0"',
        "}",
        "visgroups",
        "{",
        "}",
        "viewsettings",
        "{",
        '\t"bSnapToGrid" "1"',
        '\t"bShowGrid" "1"',
        '\t"bShowLogicalGrid" "0"',
        '\t"nGridSpacing" "64"',
        '\t"bShow3DGrid" "0"',
        "}",
        "world",
        "{",
        '\t"id" "1"',
        '\t"mapversion" "1"',
        '\t"classname" "worldspawn"',
        '\t"skyname" "sky_day01_01"',
        '\t"maxpropscreenwidth" "-1"',
        '\t"detailvbsp" "detail.vbsp"',
        '\t"detailmaterial" "detail/detailsprites"',
    ]

    next_id = 2
    for faces in solids:
        if len(faces) < 4:
            continue
        solid_id = next_id
        next_id += 1
        out.extend(["\tsolid", "\t{", '\t\t"id" "%d"' % solid_id])
        for p1, p2, p3, normal, material in faces:
            side_id = next_id
            next_id += 1
            # swap p2/p3 so source clockwise plane winding points outward
            plane = "(%s) (%s) (%s)" % (
                " ".join(fmt_num(c) for c in p1),
                " ".join(fmt_num(c) for c in p3),
                " ".join(fmt_num(c) for c in p2),
            )
            u_ax, v_ax = _face_uv_axes(normal)
            mat = (material or "DEV/DEV_MEASUREGENERIC01").replace("\\", "/").strip("/")
            out.extend([
                "\t\tside",
                "\t\t{",
                '\t\t\t"id" "%d"' % side_id,
                '\t\t\t"plane" "%s"' % plane,
                '\t\t\t"material" "%s"' % mat,
                '\t\t\t"uaxis" "[%d %d %d 0] 0.25"' % u_ax,
                '\t\t\t"vaxis" "[%d %d %d 0] 0.25"' % v_ax,
                '\t\t\t"rotation" "0"',
                '\t\t\t"lightmapscale" "16"',
                '\t\t\t"smoothing_groups" "0"',
                "\t\t}",
            ])
        out.append("\t}")

    out.extend(["}", "cameras", "{", '\t"activecamera" "-1"', "}", "cordons", "{", '\t"active" "0"', "}"])
    return "\n".join(out) + "\n"


def write_brush_instance_file(path, solids):
    """Write a guarded Hammer Link brush-instance VMF, never clobbering user maps."""
    if os.path.exists(path):
        try:
            text, _crlf = read_vmf(path)
        except OSError as exc:
            return "Could not read %s: %s" % (path, exc)
        if BRUSH_INSTANCE_MARKER not in text.splitlines()[:5]:
            return (
                "%s already exists and is not a verified Hammer Link brush instance. "
                "It was NOT overwritten." % os.path.basename(path)
            )
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        write_vmf(path, brush_instance_vmf(solids), False)
    except OSError as exc:
        return "Could not write %s: %s" % (path, exc)
    return None


def world_solid_signature(path):
    """Return a lightweight fingerprint of world brushes in a VMF file."""
    text, _crlf = read_vmf(path)
    root = parse_vmf(text)
    sig = []
    for w in root.blocks("world"):
        for sd in w.blocks("solid"):
            planes = tuple(
                (side.get("plane", ""), side.get("material", ""), bool(side.blocks("dispinfo")))
                for side in sd.blocks("side")
            )
            sig.append(planes)
    return hash(tuple(sig)), len(sig)


def read_live_map_entities(path):
    """Read map version and existing hammerlink_* entities from a saved VMF file."""
    text, _crlf = read_vmf(path)
    root = parse_vmf(text)
    versions = root.blocks("versioninfo")
    map_version = None
    if versions:
        try:
            map_version = int(versions[0].get("mapversion", "0"))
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
                "props": dict(ent.props),
            })
    return by_targetname, map_version
