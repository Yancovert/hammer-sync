"""Source VPK reader and material lookup across loose folders and VPK archives."""

import colorsys
import os
import re
import struct
import tempfile
import zlib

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

_VPK_MAGIC = 0x55AA1234
_VPK_INDEX = {}
_VPK_DIRS_BY_ROOT = {}
_VPK_FILE_CACHE = {}
_VPK_LAST_ERROR = ""


def clear_vpk_caches():
    _VPK_INDEX.clear()
    _VPK_DIRS_BY_ROOT.clear()
    _VPK_FILE_CACHE.clear()


def last_vpk_error():
    return _VPK_LAST_ERROR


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


def _read_cstring(data, pos):
    end = data.find(b"\0", pos)
    if end < 0:
        return "", len(data)
    return data[pos:end].decode("utf-8", "replace"), end + 1


def vpk_index(vpk_path):
    """Read a Source VPK v1/v2 directory tree and cache its lowercase path index."""
    vpk_path = os.path.normpath(vpk_path)
    cached = _VPK_INDEX.get(vpk_path)
    if cached is not None:
        return cached
    result = {}
    try:
        with open(vpk_path, "rb") as f:
            data = f.read()
        if len(data) < 12:
            _VPK_INDEX[vpk_path] = result
            return result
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
                    _crc, preload, archive, offset, length, terminator = struct.unpack_from("<IHHIIH", data, pos)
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


def vpk_read(vpk_path, entry):
    """Read an entry from its numbered chunk or inline directory archive."""
    archive, offset, length, preload, data_start = entry
    if archive == 0x7FFF:
        with open(vpk_path, "rb") as f:
            f.seek(data_start + offset)
            payload = f.read(length)
    else:
        base = vpk_path[:-8]
        chunk = base + "_%03d.vpk" % archive
        if not os.path.isfile(chunk):
            raise FileNotFoundError("VPK entry is indexed, but its chunk is missing: " + chunk)
        with open(chunk, "rb") as f:
            f.seek(offset)
            payload = f.read(length)
    if len(payload) != length:
        raise IOError("VPK chunk ended before the indexed file was complete")
    return preload + payload


def material_search_roots(game):
    """Return TF2 mounted content roots, including tf/custom addons and hl2."""
    game = os.path.normpath(game)
    roots = [game]
    parent = os.path.dirname(game)
    leaf = os.path.basename(game).lower()
    tf_dir = game if leaf == "tf" else (os.path.join(game, "tf") if os.path.isdir(os.path.join(game, "tf")) else "")
    if tf_dir:
        custom = os.path.join(tf_dir, "custom")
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

    result, seen = [], set()
    for root in roots:
        key = os.path.normcase(os.path.abspath(root))
        if key not in seen and os.path.isdir(root):
            seen.add(key)
            result.append(root)
    return result


def vpk_dirs_for_root(root):
    key = os.path.normcase(os.path.abspath(root))
    if key not in _VPK_DIRS_BY_ROOT:
        found = []
        for walk_root, _dirs, files in os.walk(root):
            for fn in files:
                if fn.lower().endswith("_dir.vpk"):
                    found.append(os.path.join(walk_root, fn))
        _VPK_DIRS_BY_ROOT[key] = sorted(found, key=lambda x: ("textures" not in x.lower(), x.lower()))
    return _VPK_DIRS_BY_ROOT[key]


def _resolve_case_insensitive_file(root, parts):
    cur = root
    for i, part in enumerate(parts):
        if not os.path.isdir(cur):
            return None
        direct = os.path.join(cur, part)
        if os.path.exists(direct):
            cur = direct
            continue
        low = part.lower()
        try:
            match = next((e for e in os.listdir(cur) if e.lower() == low), None)
        except OSError:
            return None
        if match is None:
            return None
        cur = os.path.join(cur, match)
        if i < len(parts) - 1 and not os.path.isdir(cur):
            return None
    return cur if os.path.isfile(cur) else None


def find_material_file(game, relpath, cache_root=None):
    """Locate a loose or VPK-packed material asset under TF2/HL2 roots."""
    global _VPK_LAST_ERROR
    rel = relpath.replace("\\", "/").strip("/")
    if not rel.lower().startswith("materials/"):
        rel = "materials/" + rel
    parts = rel.split("/")
    cache_key = (os.path.normcase(os.path.abspath(game)), rel.lower())
    cached = _VPK_FILE_CACHE.get(cache_key)
    if cached and os.path.isfile(cached):
        return cached
    _VPK_LAST_ERROR = ""
    cache_base = cache_root or os.path.join(tempfile.gettempdir(), "hammer_link_vpk_cache")

    for root in material_search_roots(game):
        direct = os.path.join(root, *parts)
        if os.path.isfile(direct):
            _VPK_FILE_CACHE[cache_key] = direct
            return direct
        # linux filesystems are case-sensitive while vmf paths vary in casing
        if os.name != "nt":
            ci_match = _resolve_case_insensitive_file(root, parts)
            if ci_match:
                _VPK_FILE_CACHE[cache_key] = ci_match
                return ci_match
        for vp in vpk_dirs_for_root(root):
            ent = vpk_index(vp).get(rel.lower())
            if ent:
                try:
                    payload = vpk_read(vp, ent)
                    out = os.path.join(cache_base, os.path.basename(root), *parts)
                    os.makedirs(os.path.dirname(out), exist_ok=True)
                    with open(out, "wb") as f:
                        f.write(payload)
                    _VPK_FILE_CACHE[cache_key] = out
                    return out
                except (OSError, IOError) as exc:
                    _VPK_LAST_ERROR = str(exc)
                    continue
    return None


def model_exists_in_game(model_rel, game_dir):
    """Return True when a compiled .mdl exists loosely or in mounted VPKs under game_dir."""
    if not model_rel or not game_dir or not os.path.isdir(game_dir):
        return False
    rel = model_rel.replace("\\", "/").strip().lstrip("/")
    if not rel.lower().endswith(".mdl"):
        rel += ".mdl"
    parts = rel.split("/")
    low_rel = rel.lower()

    for root in material_search_roots(game_dir):
        direct = os.path.join(root, *parts)
        if os.path.isfile(direct):
            return True
        if os.name != "nt" and _resolve_case_insensitive_file(root, parts):
            return True
        for vp in vpk_dirs_for_root(root):
            if low_rel in vpk_index(vp):
                return True
    return False


def vmt_basetexture(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            data = f.read()
    except OSError:
        return ""
    data = re.sub(r"//[^\r\n]*|/\*.*?\*/", "", data, flags=re.S)
    m = re.search(r'"\$basetexture"\s+"([^"]+)"', data, re.I)
    if not m:
        m = re.search(r"\$basetexture\s+([^\s{}]+)", data, re.I)
    return m.group(1).strip().strip('"') if m else ""
