"""Cross-platform Hammer++ WM_COPYDATA client and live-sync command planner."""

import os
import shutil
import subprocess

from . import platform_paths
from .vmf import HL_PREFIX, fmt_num

SHELL_WND_NAME = "Worldcraft_ShellMessageWnd"


def xyz_text(values):
    return " ".join(fmt_num(v) for v in values)


def format_kv_command(classname, lookup_origin, key, value):
    escaped = str(value).replace('"', "\\\\\\\"")
    return 'entity_set_keyvalue %s %s "%s" "%s"' % (
        classname,
        xyz_text(lookup_origin),
        key,
        escaped,
    )


def _rounded_vec(values, digits=4):
    return tuple(round(float(v), digits) for v in values)


def _quantize_vec(values):
    """Snap coordinates to the exact 4-decimal text precision sent to Hammer++."""
    return tuple(float(fmt_num(float(v))) for v in values)


def _origin_lookup_candidates(origin):
    """Yield exact origin plus +/-0.25 neighbor offsets on near-.5 axes.

    hammer_dll.dll rounds entity coordinates half-away-from-zero to integers on
    every lookup, while entity moves use float32 deltas that can drift across .5.
    """
    base = tuple(float(v) for v in origin)
    ambiguous = []
    for idx, val in enumerate(base):
        frac = abs(val) - int(abs(val))
        if abs(frac - 0.5) < 0.08:
            ambiguous.append(idx)

    yield base
    if not ambiguous:
        return

    # limit combinatorial expansion to at most the 3 axes
    shifts = [(-0.25, 0.25) if i in ambiguous else (0.0,) for i in range(3)]
    for dx in shifts[0]:
        for dy in shifts[1]:
            for dz in shifts[2]:
                if dx == 0.0 and dy == 0.0 and dz == 0.0:
                    continue
                yield (base[0] + dx, base[1] + dy, base[2] + dz)


def _send_kv_with_fallback(sess, classname, lookup, key, value):
    last_msg = "rejected"
    for cand in _origin_lookup_candidates(lookup):
        ok, msg = sess.send(format_kv_command(classname, cand, key, value))
        if ok:
            return True, msg, cand
        last_msg = msg
    return False, last_msg, lookup


def _delete_with_fallback(sess, classname, origin):
    last_msg = "rejected"
    for cand in _origin_lookup_candidates(origin):
        ok, msg = sess.send("entity_delete %s %s" % (classname, xyz_text(cand)))
        if ok:
            return True, msg
        last_msg = msg
    return False, last_msg


def _bridge_exe_path():
    pkg_dir = os.path.dirname(os.path.abspath(__file__))
    exe = os.path.join(pkg_dir, "bin", "hammer_bridge.exe")
    if os.path.isfile(exe):
        return exe
    repo_root = os.path.dirname(pkg_dir)
    src = os.path.join(repo_root, "bridge", "hammer_bridge.c")
    gcc = shutil.which("x86_64-w64-mingw32-gcc")
    if os.path.isfile(src) and gcc:
        os.makedirs(os.path.dirname(exe), exist_ok=True)
        proc = subprocess.run(
            [gcc, "-O2", "-Wall", "-Wextra", "-Werror", "-s", "-o", exe, src, "-luser32"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode == 0 and os.path.isfile(exe):
            return exe
    return ""


class _Win32Session:
    """Direct ctypes WM_COPYDATA session for native Windows."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._wintypes = wintypes
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)

        class COPYDATASTRUCT(ctypes.Structure):
            _fields_ = [
                ("dwData", ctypes.c_size_t),
                ("cbData", wintypes.DWORD),
                ("lpData", ctypes.c_void_p),
            ]

        self._cds_cls = COPYDATASTRUCT
        self._hwnd = None

    def ping(self):
        find = self._user32.FindWindowA
        find.argtypes = [self._ctypes.c_char_p, self._ctypes.c_char_p]
        find.restype = self._wintypes.HWND
        self._hwnd = find(SHELL_WND_NAME.encode("ascii"), SHELL_WND_NAME.encode("ascii"))
        if not self._hwnd:
            return False, "Could not find Hammer++. Open the target VMF in Hammer++ first."
        return True, "Connected (hwnd=%s)" % hex(int(self._hwnd))

    def send(self, command):
        if not self._hwnd:
            ok, msg = self.ping()
            if not ok:
                return False, msg
        WM_COPYDATA = 0x004A
        SMTO_ABORTIFHUNG = 0x0002
        TIMEOUT_MS = 7000
        payload = command.encode("mbcs", errors="replace") + b"\0"
        buf = self._ctypes.create_string_buffer(payload)
        cds = self._cds_cls(0, len(payload), self._ctypes.cast(buf, self._ctypes.c_void_p).value)
        result = self._ctypes.c_size_t(0)
        send = self._user32.SendMessageTimeoutA
        send.argtypes = [
            self._wintypes.HWND,
            self._wintypes.UINT,
            self._wintypes.WPARAM,
            self._wintypes.LPARAM,
            self._wintypes.UINT,
            self._wintypes.UINT,
            self._ctypes.POINTER(self._ctypes.c_size_t),
        ]
        send.restype = self._wintypes.LPARAM
        ok = send(
            self._hwnd,
            WM_COPYDATA,
            0,
            self._ctypes.cast(self._ctypes.byref(cds), self._ctypes.c_void_p).value,
            SMTO_ABORTIFHUNG,
            TIMEOUT_MS,
            self._ctypes.byref(result),
        )
        if not ok:
            return False, "send_failed:%s" % self._ctypes.get_last_error()
        if not result.value:
            return False, "rejected"
        return True, "OK"

    def close(self):
        self._hwnd = None


class _WineBridgeSession:
    """Single-process Wine relay session driving hammer_bridge.exe over stdio."""

    def __init__(self, wine_ctx=None):
        self._wine_ctx = wine_ctx or platform_paths.detect_wine_context()
        self._proc = None

    def _ensure_proc(self):
        if self._proc is not None:
            return
        exe = _bridge_exe_path()
        if not exe:
            raise RuntimeError(
                "hammer_bridge.exe is missing and x86_64-w64-mingw32-gcc was not found. "
                "Run python3 scripts/build.py to compile the bridge."
            )
        win_exe = platform_paths.to_windows_path(exe, self._wine_ctx)
        self._proc = subprocess.Popen(
            [self._wine_ctx["wine"], win_exe],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=platform_paths.build_wine_env(self._wine_ctx),
            text=True,
            bufsize=1,
        )

    def _exchange(self, line):
        self._ensure_proc()
        try:
            self._proc.stdin.write(line + "\n")
            self._proc.stdin.flush()
            resp = self._proc.stdout.readline().strip()
        except OSError as exc:
            return False, str(exc)
        if not resp:
            err_tail = ""
            try:
                if self._proc.poll() is not None and self._proc.stderr:
                    err_tail = (self._proc.stderr.read() or "").strip().splitlines()[-1]
            except Exception:
                pass
            return False, "bridge exited unexpectedly" + ((": " + err_tail) if err_tail else "")
        if resp.startswith("OK"):
            return True, resp
        return False, resp

    def ping(self):
        ok, resp = self._exchange("PING")
        if ok:
            return True, "Connected via Wine (%s)" % resp
        if "no_window" in resp:
            return False, "Could not find Hammer++ in Wine prefix %s." % (self._wine_ctx.get("prefix") or "default")
        return False, resp

    def send(self, command):
        return self._exchange("CMD " + command)

    def close(self):
        if self._proc is None:
            return
        try:
            if self._proc.stdin:
                self._proc.stdin.close()
            self._proc.communicate(timeout=5)
        except Exception:
            self._proc.kill()
        finally:
            self._proc = None


def open_session(wine_ctx=None):
    if os.name == "nt":
        return _Win32Session()
    return _WineBridgeSession(wine_ctx=wine_ctx)


def ping_hammer(wine_ctx=None):
    sess = open_session(wine_ctx=wine_ctx)
    try:
        return sess.ping()
    finally:
        sess.close()


def apply_live_sync_batch(
    map_name,
    map_version,
    entities,
    saved_entities,
    registry,
    deletions=(),
    wine_ctx=None,
):
    """Push entity creations, updates, and deletions to Hammer++ inside one session.

    Returns (updated_count, deleted_count, new_registry, errors).
    """
    if not map_name:
        raise RuntimeError("Import the target VMF first so Hammer Link knows which map to sync.")
    if any(ch.isspace() for ch in map_name):
        raise RuntimeError("The Hammer command protocol does not support spaces in map names.")
    if map_version is None:
        raise RuntimeError("Could not read versioninfo/mapversion from the imported VMF.")

    occupied = set()
    for ent in entities:
        key = (ent["classname"], _rounded_vec(ent["origin"]))
        if key in occupied:
            raise RuntimeError(
                "Two synced entities share the same classname and origin; move one slightly before syncing."
            )
        occupied.add(key)

    new_registry = {k: dict(v) for k, v in registry.items()}
    errors = []
    updated = 0
    deleted = 0

    def _needs_sync(ent):
        prop_id = ent["prop_id"]
        targetname = HL_PREFIX + prop_id
        saved_matches = saved_entities.get(targetname, [])
        if len(saved_matches) > 1:
            return True
        saved_state = saved_matches[0] if saved_matches else None
        rec = new_registry.get(prop_id)
        if saved_state is None and rec is None:
            return True
        if saved_state is not None and saved_state["classname"] != ent["classname"]:
            return True
        if rec is not None and rec.get("classname") != ent["classname"]:
            return True
        ref_org = tuple(saved_state["origin"]) if saved_state is not None else tuple(rec["origin"])
        if _rounded_vec(ref_org) != _rounded_vec(ent["origin"]):
            return True
        ref_ang = (
            saved_state["angles"]
            if saved_state is not None
            else (tuple(rec["angles"]) if "angles" in rec else None)
        )
        if ref_ang is None or _rounded_vec(ref_ang) != _rounded_vec(ent["angles"]):
            return True
        ref_model = saved_state["model"] if saved_state is not None else rec.get("model", "")
        if ent.get("model", "") and ref_model != ent.get("model", ""):
            return True
        ref_kv = saved_state.get("props", {}) if saved_state is not None else rec.get("extra_kv", {})
        for k, v in (ent.get("extra_kv") or {}).items():
            if str(ref_kv.get(k, "")) != str(v):
                return True
        return False

    pending_deletions = [pid for pid in deletions if pid in new_registry]
    pending_entities = [ent for ent in entities if _needs_sync(ent)]
    if not pending_deletions and not pending_entities:
        return 0, 0, new_registry, []

    sess = open_session(wine_ctx=wine_ctx)
    session_open = False
    try:
        ok, msg = sess.ping()
        if not ok:
            raise RuntimeError(msg)

        ok, msg = sess.send("session_begin %s %d" % (map_name, int(map_version)))
        if not ok:
            raise RuntimeError("Hammer++ rejected session_begin (%s). Check map name and mapversion." % msg)
        session_open = True

        # process deletions first so recreated/moved entities never collide at old coords
        for prop_id in pending_deletions:
            rec = new_registry.get(prop_id)
            if not rec:
                continue
            targetname = HL_PREFIX + prop_id
            saved_matches = saved_entities.get(targetname, [])
            del_cls = rec["classname"]
            attempts = []
            if len(saved_matches) == 1:
                del_cls = saved_matches[0]["classname"] or del_cls
                attempts.append((del_cls, tuple(saved_matches[0]["origin"])))
            rec_org = tuple(rec["origin"])
            if (rec["classname"], rec_org) not in attempts:
                attempts.append((rec["classname"], rec_org))
            ok, msg = False, "not found"
            for cls_cand, org_cand in attempts:
                ok, msg = _delete_with_fallback(sess, cls_cand, org_cand)
                if ok:
                    break
            if ok:
                new_registry.pop(prop_id, None)
                deleted += 1
            elif not saved_matches or "reject" in str(msg).lower():
                # entity is already gone from hammer++ memory (even if disk vmf isn't saved yet); drop dead id
                new_registry.pop(prop_id, None)
            else:
                errors.append("Delete failed for %s (%s)" % (prop_id[:8], msg))

        for ent in pending_entities:
            prop_id = ent["prop_id"]
            classname = ent["classname"]
            org_now = _quantize_vec(ent["origin"])
            ang_now = _quantize_vec(ent["angles"])
            model = ent.get("model", "")
            extra_kv = dict(ent.get("extra_kv") or {})
            targetname = HL_PREFIX + prop_id

            saved_matches = saved_entities.get(targetname, [])
            if len(saved_matches) > 1:
                errors.append("ID lookup ambiguous for %s: duplicate targetname in saved VMF" % ent.get("label", prop_id))
                continue

            rec = new_registry.get(prop_id)
            saved_state = saved_matches[0] if saved_matches else None

            if saved_state and saved_state["classname"] and saved_state["classname"] != classname:
                errors.append(
                    "Class changed for %s (Hammer: %s, Blender: %s); save or delete in Hammer first"
                    % (ent.get("label", prop_id), saved_state["classname"], classname)
                )
                continue

            if rec and rec.get("classname") and rec["classname"] != classname and not saved_state:
                old_cls = rec["classname"]
                old_org = tuple(rec["origin"])
                _delete_with_fallback(sess, old_cls, old_org)
                rec = None

            def _create_entity_at_now():
                ok_c, msg_c = sess.send("entity_create %s %s" % (classname, xyz_text(org_now)))
                if not ok_c:
                    return False, "Create rejected for %s (%s)" % (ent.get("label", prop_id), msg_c)
                ok_t, msg_t = sess.send(format_kv_command(classname, org_now, "targetname", targetname))
                if not ok_t:
                    return False, "Could not assign targetname for %s (%s)" % (ent.get("label", prop_id), msg_t)
                if model:
                    ok_m, msg_m = sess.send(format_kv_command(classname, org_now, "model", model))
                    if not ok_m:
                        return False, "Model update rejected for %s (%s)" % (ent.get("label", prop_id), msg_m)
                ok_a, msg_a = sess.send(format_kv_command(classname, org_now, "angles", xyz_text(ang_now)))
                if not ok_a:
                    return False, "Angle update rejected for %s (%s)" % (ent.get("label", prop_id), msg_a)
                for k, v in extra_kv.items():
                    ok_k, msg_k = sess.send(format_kv_command(classname, org_now, k, v))
                    if not ok_k:
                        return False, "Keyvalue %s rejected for %s (%s)" % (k, ent.get("label", prop_id), msg_k)
                return True, ""

            if saved_state is not None:
                locator = tuple(saved_state["origin"])
                is_existing = True
            elif rec is not None:
                locator = tuple(rec["origin"])
                is_existing = True
            else:
                locator = org_now
                is_existing = False

            if not is_existing:
                ok_c, err_c = _create_entity_at_now()
                if not ok_c:
                    errors.append(err_c)
                    continue
                new_registry[prop_id] = {
                    "classname": classname,
                    "origin": list(org_now),
                    "angles": list(ang_now),
                    "model": model,
                    "extra_kv": extra_kv,
                    "targetname_set": True,
                }
                updated += 1
                continue

            recreate_needed = False

            if saved_state is None and (not rec or not rec.get("targetname_set")):
                ok, _msg, locator = _send_kv_with_fallback(sess, classname, locator, "targetname", targetname)
                if not ok:
                    recreate_needed = True

            prev_model = saved_state["model"] if saved_state is not None else (rec.get("model", "") if rec else None)
            if not recreate_needed and model and prev_model != model:
                ok, _msg, locator = _send_kv_with_fallback(sess, classname, locator, "model", model)
                if not ok:
                    recreate_needed = True

            moved = _rounded_vec(locator) != _rounded_vec(org_now)
            if not recreate_needed and moved:
                ok, _msg, _matched = _send_kv_with_fallback(sess, classname, locator, "origin", xyz_text(org_now))
                if ok:
                    locator = org_now
                else:
                    recreate_needed = True

            if recreate_needed:
                # entity was undone, deleted, or drifted out of range in hammer++; recreate cleanly
                ok_r, err_r = _create_entity_at_now()
                if not ok_r:
                    errors.append(err_r)
                    continue
                new_registry[prop_id] = {
                    "classname": classname,
                    "origin": list(org_now),
                    "angles": list(ang_now),
                    "model": model,
                    "extra_kv": extra_kv,
                    "targetname_set": True,
                }
                updated += 1
                continue

            prev_angles = (
                saved_state["angles"]
                if saved_state is not None
                else (tuple(rec["angles"]) if rec and "angles" in rec else None)
            )
            if prev_angles is None or _rounded_vec(prev_angles) != _rounded_vec(ang_now):
                ok, msg, locator = _send_kv_with_fallback(sess, classname, locator, "angles", xyz_text(ang_now))
                if not ok:
                    ok_r, err_r = _create_entity_at_now()
                    if not ok_r:
                        errors.append("Angle update rejected for %s (%s)" % (ent.get("label", prop_id), err_r or msg))
                        continue
                    recreate_needed = True

            if not recreate_needed:
                prev_kv = saved_state.get("props", {}) if saved_state is not None else (rec.get("extra_kv", {}) if rec else {})
                kv_failed = False
                for k, v in extra_kv.items():
                    if str(prev_kv.get(k, "")) != str(v):
                        ok, msg, locator = _send_kv_with_fallback(sess, classname, locator, k, v)
                        if not ok:
                            ok_r, err_r = _create_entity_at_now()
                            if not ok_r:
                                errors.append("Keyvalue %s rejected for %s (%s)" % (k, ent.get("label", prop_id), err_r or msg))
                                kv_failed = True
                            break
                if kv_failed:
                    continue

            new_registry[prop_id] = {
                "classname": classname,
                "origin": list(org_now),
                "angles": list(ang_now),
                "model": model,
                "extra_kv": extra_kv,
                "targetname_set": True,
            }
            updated += 1
    finally:
        if session_open:
            ok, msg = sess.send("session_end")
            if not ok:
                errors.append("Hammer++ rejected session_end (%s)" % msg)
        sess.close()

    return updated, deleted, new_registry, errors
