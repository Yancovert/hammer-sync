"""Cross-platform discovery and Wine/Proton execution for Source SDK tools."""

import os
import re
import shutil
import subprocess

TF2_APP_ID = "440"
_LIB_PATH_RE = re.compile(r'"path"\s+"([^"]+)"')


def parse_library_folders(vdf_path):
    """Extract unique Steam library paths from a libraryfolders.vdf file."""
    if not vdf_path or not os.path.isfile(vdf_path):
        return []
    try:
        with open(vdf_path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return []
    found = []
    for m in _LIB_PATH_RE.finditer(text):
        p = m.group(1).replace("\\\\", "\\")
        if p and p not in found:
            found.append(p)
    return found


def _windows_steam_roots():
    roots = []
    try:
        import winreg
    except ImportError:
        winreg = None
    if winreg is not None:
        reg_keys = (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
        )
        for hive, subkey, val_name in reg_keys:
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, val_name)
                    if val:
                        roots.append(os.path.normpath(val))
            except OSError:
                continue
    for env_name in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env_name, "")
        if base:
            roots.append(os.path.join(base, "Steam"))
    roots.extend([
        r"C:\Program Files (x86)\Steam",
        r"C:\Program Files\Steam",
        r"D:\SteamLibrary",
        r"D:\games\SteamLibrary",
        r"Q:\games\SteamLibrary",
    ])
    expanded = []
    for root in list(dict.fromkeys(roots)):
        expanded.append(root)
        vdf = os.path.join(root, "steamapps", "libraryfolders.vdf")
        expanded.extend(parse_library_folders(vdf))
    return list(dict.fromkeys(expanded))


def steam_library_roots():
    """Return Steam library paths, reading Windows Registry + libraryfolders.vdf or Linux defaults."""
    if os.name == "nt":
        return _windows_steam_roots()

    candidates = []
    home = os.path.expanduser("~")
    vdf_paths = [
        os.path.join(home, ".local", "share", "Steam", "steamapps", "libraryfolders.vdf"),
        os.path.join(home, ".steam", "steam", "steamapps", "libraryfolders.vdf"),
        os.path.join(home, ".steam", "root", "steamapps", "libraryfolders.vdf"),
    ]
    for vdf in vdf_paths:
        candidates.extend(parse_library_folders(vdf))
    candidates.extend([
        os.path.join(home, "mnt", "extra", "SteamLibrary"),
        os.path.join(home, ".local", "share", "Steam"),
    ])
    return list(dict.fromkeys(candidates))


def detect_tf2_dir(configured=""):
    """Find the TF2 game folder containing gameinfo.txt."""
    roots = []
    if configured:
        roots.append(configured)
    for lib in steam_library_roots():
        roots.append(os.path.join(lib, "steamapps", "common", "Team Fortress 2"))
        roots.append(lib)

    for root in roots:
        if not root:
            continue
        for candidate in (root, os.path.join(root, "tf")):
            if os.path.isfile(os.path.join(candidate, "gameinfo.txt")):
                return os.path.normpath(candidate)
    return ""


def detect_studiomdl(tf_dir="", configured=""):
    """Find studiomdl.exe in configured path, bin/x64, or bin/."""
    if configured and os.path.isfile(configured):
        return configured
    if not tf_dir:
        return ""
    parent = os.path.dirname(tf_dir)
    for base in (parent, tf_dir):
        for rel in (("bin", "x64", "studiomdl.exe"), ("bin", "studiomdl.exe")):
            cand = os.path.join(base, *rel)
            if os.path.isfile(cand):
                return cand
    return ""


def detect_hammerpp(tf_dir="", configured=""):
    """Find hammerplusplus.exe in configured path, TF2 bin/x64, or SourceTools."""
    if configured and os.path.isfile(configured):
        return configured
    candidates = []
    if tf_dir:
        parent = os.path.dirname(tf_dir)
        candidates.extend([
            os.path.join(parent, "bin", "x64", "hammerplusplus.exe"),
            os.path.join(parent, "bin", "hammerplusplus.exe"),
            os.path.join(tf_dir, "bin", "x64", "hammerplusplus.exe"),
            os.path.join(tf_dir, "bin", "hammerplusplus.exe"),
        ])
    home = os.path.expanduser("~")
    candidates.extend([
        os.path.join(home, "mnt", "extra", "SourceTools", "hammerplusplus_tf2", "hammerplusplus_tf2_build8873", "bin", "x64", "hammerplusplus.exe"),
        os.path.join(home, "mnt", "extra", "SourceTools", "hammerplusplus_tf2", "bin", "x64", "hammerplusplus.exe"),
    ])
    return next((c for c in candidates if c and os.path.isfile(c)), "")


def detect_vtfcmd(configured="", blender_bin=""):
    """Find VTFCmd.exe across explicit config, PATH, common install dirs, and SourceTools."""
    home = os.path.expanduser("~")
    candidates = [
        configured,
        shutil.which("VTFCmd.exe") or "",
        shutil.which("VTFCmd") or "",
        os.path.join(home, "mnt", "extra", "SourceTools", "vtfedit_reloaded", "VTFCmd.exe"),
        r"D:\VTFEdit++\VTFCmd.exe",
        r"C:\VTFEdit\VTFCmd.exe",
        os.path.join(os.path.dirname(blender_bin), "VTFCmd.exe") if blender_bin else "",
    ]
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "USERPROFILE"):
        base = os.environ.get(env_name, "")
        if not base:
            continue
        for sub in (
            ("VTFEdit", "VTFCmd.exe"),
            ("VTFEdit", "x64", "VTFCmd.exe"),
            ("VTFEdit Reloaded", "VTFCmd.exe"),
            ("Nem's Tools", "VTFEdit", "VTFCmd.exe"),
            ("VTFEdit++", "VTFCmd.exe"),
        ):
            candidates.append(os.path.join(base, *sub))
    return next((c for c in candidates if c and os.path.isfile(c)), "")


def _read_proc_environ(pid_dir):
    try:
        with open(os.path.join(pid_dir, "environ"), "rb") as f:
            raw_env = f.read().split(b"\0")
    except OSError:
        return {}
    env_map = {}
    for item in raw_env:
        if b"=" in item:
            k, v = item.split(b"=", 1)
            env_map[k.decode("utf-8", "replace")] = v.decode("utf-8", "replace")
    return env_map


def _wine_from_dir(bin_dir):
    if not bin_dir or not os.path.isdir(bin_dir):
        return ""
    for name in ("wine", "wine64"):
        cand = os.path.join(bin_dir, name)
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return ""


def _wine_for_running_prefix(prefix):
    """Find the wine binary matching a running wineserver for prefix (avoids Proton/system mismatch)."""
    if os.name == "nt" or not prefix or not os.path.isdir("/proc"):
        return ""
    target = os.path.realpath(prefix)
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid_dir = os.path.join("/proc", entry)
        try:
            with open(os.path.join(pid_dir, "cmdline"), "rb") as f:
                cmd0 = f.read().split(b"\0", 1)[0].decode("utf-8", "replace")
        except OSError:
            continue
        if os.path.basename(cmd0) != "wineserver":
            continue
        env_map = _read_proc_environ(pid_dir)
        srv_pfx = env_map.get("WINEPREFIX") or ""
        if srv_pfx and os.path.realpath(srv_pfx) == target:
            try:
                srv_bin = os.path.dirname(os.path.realpath(os.path.join(pid_dir, "exe")))
            except OSError:
                srv_bin = os.path.dirname(cmd0)
            wine_bin = _wine_from_dir(srv_bin)
            if wine_bin:
                return wine_bin
    return ""


def detect_running_hammer_env():
    """Inspect /proc on Linux for a live Hammer++ process and borrow its Wine/Proton context."""
    if os.name == "nt" or not os.path.isdir("/proc"):
        return None
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid_dir = os.path.join("/proc", entry)
        try:
            with open(os.path.join(pid_dir, "cmdline"), "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace").lower()
        except OSError:
            continue
        if "hammerplusplus.exe" not in cmd and "hammer.exe" not in cmd:
            continue
        env_map = _read_proc_environ(pid_dir)
        prefix = env_map.get("WINEPREFIX", "")
        if not prefix and env_map.get("STEAM_COMPAT_DATA_PATH"):
            cand = os.path.join(env_map["STEAM_COMPAT_DATA_PATH"], "pfx")
            if os.path.isdir(cand):
                prefix = cand
        if prefix:
            wine_bin = (
                _wine_for_running_prefix(prefix)
                or _find_proton_wine(env_map.get("PATH", ""))
                or _proton_wine_for_prefix(prefix)
                or shutil.which("wine")
                or "wine"
            )
            return {
                "wine": wine_bin,
                "prefix": prefix,
                "esync": env_map.get("WINEESYNC", ""),
                "fsync": env_map.get("WINEFSYNC", ""),
                "live_pid": int(entry),
            }
    return None


def _find_proton_wine(path_env):
    for p in path_env.split(":"):
        wine_bin = _wine_from_dir(p)
        if wine_bin:
            return wine_bin
    return ""


def _proton_wine_for_prefix(prefix):
    if not prefix or not prefix.endswith(os.path.join(TF2_APP_ID, "pfx")):
        return ""
    for lib in steam_library_roots():
        for name in ("Proton - Experimental", "Proton 9.0 (Beta)", "Proton 9.0", "Proton 8.0"):
            wine_bin = _wine_from_dir(os.path.join(lib, "steamapps", "common", name, "files", "bin"))
            if wine_bin:
                return wine_bin
    return ""


def detect_wine_context(configured_prefix="", allow_live_proc=True):
    """Resolve the Wine binary and WINEPREFIX used for Windows tools on Linux."""
    if os.name == "nt":
        return None
    if allow_live_proc:
        live = detect_running_hammer_env()
        if live:
            return live

    prefix = configured_prefix
    if not prefix or not os.path.isdir(prefix):
        candidates = []
        for lib in steam_library_roots():
            candidates.append(os.path.join(lib, "steamapps", "compatdata", TF2_APP_ID, "pfx"))
        home = os.path.expanduser("~")
        candidates.extend([
            os.path.join(home, "mnt", "extra", "SourceTools", "wineprefix"),
            os.path.join(home, ".wine"),
        ])
        prefix = next((c for c in candidates if os.path.isdir(c)), candidates[1])

    wine_bin = (
        _wine_for_running_prefix(prefix)
        or _proton_wine_for_prefix(prefix)
        or shutil.which("wine")
        or "/usr/bin/wine"
    )
    return {"wine": wine_bin, "prefix": prefix, "esync": "", "fsync": "", "live_pid": None}


def build_wine_env(wine_ctx=None):
    env = os.environ.copy()
    env.setdefault("WINEDEBUG", "-all")
    if wine_ctx:
        if wine_ctx.get("prefix"):
            env["WINEPREFIX"] = wine_ctx["prefix"]
        if wine_ctx.get("esync"):
            env["WINEESYNC"] = wine_ctx["esync"]
        if wine_ctx.get("fsync"):
            env["WINEFSYNC"] = wine_ctx["fsync"]
    return env


def to_windows_path(path, wine_ctx=None):
    """Translate a Linux path into a Wine Z:\\... path when needed."""
    if os.name == "nt" or not path:
        return path
    abs_path = os.path.abspath(path)
    wine_bin = (wine_ctx or {}).get("wine") or shutil.which("wine")
    if wine_bin:
        wp = os.path.join(os.path.dirname(wine_bin), "winepath")
        if os.path.isfile(wp):
            try:
                proc = subprocess.run(
                    [wp, "-w", abs_path],
                    env=build_wine_env(wine_ctx),
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                out = (proc.stdout or "").strip()
                if proc.returncode == 0 and out:
                    return out
            except (OSError, subprocess.SubprocessError):
                pass
    return "Z:" + abs_path.replace("/", "\\")


def run_windows_tool(exe_path, args, wine_ctx=None, path_arg_indices=(), timeout=120, cwd=None):
    """Execute a Windows CLI executable directly on Windows or via Wine on POSIX."""
    if os.name == "nt":
        cmd = [exe_path] + list(args)
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd)

    ctx = wine_ctx or detect_wine_context()
    translated = list(args)
    for idx in path_arg_indices:
        if 0 <= idx < len(translated) and translated[idx]:
            translated[idx] = to_windows_path(translated[idx], ctx)
    cmd = [ctx["wine"], exe_path] + translated
    return subprocess.run(
        cmd,
        env=build_wine_env(ctx),
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=cwd,
    )
