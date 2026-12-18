import os
import tempfile
import unittest
from unittest import mock

from hammer_link import bridge_client, platform_paths, smd
from scripts import bump_version


class _FakeSession:
    def __init__(self, reject_cmds=()):
        self.sent = []
        self.closed = False
        self.reject_cmds = set(reject_cmds)

    def ping(self):
        return True, "OK 0x1234"

    def send(self, command):
        self.sent.append(command)
        for bad in self.reject_cmds:
            if bad in command:
                return False, "rejected"
        return True, "OK"

    def close(self):
        self.closed = True


class TestExportAndBridge(unittest.TestCase):
    def test_smd_and_qc_generation(self):
        tris = [
            (
                "crate_mat",
                [
                    ((0, 0, 0), (0, 0, 1), (0, 0)),
                    ((16, 0, 0), (0, 0, 1), (1, 0)),
                    ((16, 16, 0), (0, 0, 1), (1, 1)),
                ],
            )
        ]
        txt = smd.smd_text(tris)
        self.assertIn("crate_mat", txt)
        self.assertIn("16.000000", txt)

        self.assertEqual(smd.effective_cdmaterials("custom/crate", ""), "models/custom/crate/")
        self.assertEqual(smd.effective_cdmaterials("custom/crate", "models/custom/my_prop"), "models/custom/crate/")
        self.assertEqual(smd.effective_cdmaterials("custom/crate", "models/shared/"), "models/shared/")

        qc = smd.qc_text("custom/crate", "crate_ref", "crate_phys", "models/custom/crate/", "wood", True, True, 45.0)
        self.assertIn("$staticprop", qc)
        self.assertIn("$concave", qc)
        self.assertIn("$mass 45", qc)
        self.assertNotIn("$texturegroup", qc)

        qc_skins = smd.qc_text(
            "custom/crate",
            "crate_ref",
            None,
            "models/custom/crate/",
            "wood",
            True,
            False,
            100.0,
            skinfamilies=[["crate_red", "trim"], ["crate_blu", "trim"]],
        )
        self.assertIn('$texturegroup "skinfamilies"', qc_skins)
        self.assertIn('{ "crate_red" "trim" }', qc_skins)
        self.assertIn('{ "crate_blu" "trim" }', qc_skins)

    def test_analyze_smd_triangles_warnings(self):
        tri = (
            "mat",
            [
                ((0, 0, 0), (0, 0, 1), (0, 0)),
                ((1, 0, 0), (0, 0, 1), (1, 0)),
                ((0, 0, 0), (0, 0, 1), (0, 0)),
            ],
        )
        lines, stats = smd.analyze_smd_triangles([tri, tri], "COLLISION SMD")
        self.assertEqual(stats["duplicates"], 1)
        self.assertEqual(stats["degenerate"], 2)
        self.assertTrue(any("WARNING:" in line for line in lines))

    def test_live_sync_create_move_noop_and_delete(self):
        sess1 = _FakeSession()
        entities = [
            {
                "label": "Crate",
                "prop_id": "abc123",
                "classname": "prop_static",
                "origin": (10.0, 20.0, 30.0),
                "angles": (0.0, 90.0, 0.0),
                "model": "models/custom/crate.mdl",
                "extra_kv": {"skin": "1"},
            }
        ]
        with mock.patch.object(bridge_client, "open_session", return_value=sess1):
            updated, deleted, reg, errors = bridge_client.apply_live_sync_batch(
                "cp_test", 5, entities, {}, {}, deletions=()
            )
        self.assertEqual((updated, deleted, errors), (1, 0, []))
        self.assertTrue(sess1.closed)
        self.assertEqual(sess1.sent[0], "session_begin cp_test 5")
        self.assertIn("entity_create prop_static 10 20 30", sess1.sent)
        self.assertIn('entity_set_keyvalue prop_static 10 20 30 "targetname" "hammerlink_abc123"', sess1.sent)
        self.assertIn('entity_set_keyvalue prop_static 10 20 30 "skin" "1"', sess1.sent)
        self.assertEqual(sess1.sent[-1], "session_end")

        # identical second pass should skip opening a session entirely
        with mock.patch.object(bridge_client, "open_session", side_effect=AssertionError("should not open session")):
            updated2, deleted2, reg2, errors2 = bridge_client.apply_live_sync_batch(
                "cp_test", 5, entities, {}, reg, deletions=()
            )
        self.assertEqual((updated2, deleted2, errors2), (0, 0, []))

        # moving + rotating uses old origin for origin change, then new origin for angles
        moved_entities = [dict(entities[0], origin=(50.0, 60.0, 70.0), angles=(0.0, 180.0, 0.0))]
        sess3 = _FakeSession()
        with mock.patch.object(bridge_client, "open_session", return_value=sess3):
            updated3, deleted3, reg3, errors3 = bridge_client.apply_live_sync_batch(
                "cp_test", 5, moved_entities, {}, reg2, deletions=()
            )
        self.assertEqual((updated3, deleted3, errors3), (1, 0, []))
        self.assertIn('entity_set_keyvalue prop_static 10 20 30 "origin" "50 60 70"', sess3.sent)
        self.assertIn('entity_set_keyvalue prop_static 50 60 70 "angles" "0 180 0"', sess3.sent)

        # deletion removes tracked entity from hammer++ and registry
        sess4 = _FakeSession()
        with mock.patch.object(bridge_client, "open_session", return_value=sess4):
            updated4, deleted4, reg4, errors4 = bridge_client.apply_live_sync_batch(
                "cp_test", 5, [], {}, reg3, deletions=("abc123",)
            )
        self.assertEqual((updated4, deleted4, errors4), (0, 1, []))
        self.assertEqual(reg4, {})
        self.assertIn("entity_delete prop_static 50 60 70", sess4.sent)

    def test_live_sync_half_boundary_recreate_and_dead_delete_cleanup(self):
        class _BoundarySession(_FakeSession):
            def send(self, command):
                self.sent.append(command)
                if 'entity_set_keyvalue prop_static 12.5 20 0 "origin"' in command:
                    return False, "rejected"
                return True, "OK"

        half_reg = {
            "id1": {
                "classname": "prop_static",
                "origin": [12.5, 20.0, 0.0],
                "angles": [0.0, 0.0, 0.0],
                "model": "models/custom/crate.mdl",
                "extra_kv": {},
                "targetname_set": True,
            }
        }
        ents = [
            {
                "label": "Crate",
                "prop_id": "id1",
                "classname": "prop_static",
                "origin": (25.0, 20.0, 0.0),
                "angles": (0.0, 0.0, 0.0),
                "model": "models/custom/crate.mdl",
                "extra_kv": {},
            }
        ]
        sess_half = _BoundarySession()
        with mock.patch.object(bridge_client, "open_session", return_value=sess_half):
            upd, _del, reg_out, errs = bridge_client.apply_live_sync_batch("cp_test", 1, ents, {}, half_reg)
        self.assertEqual((upd, errs), (1, []))
        self.assertTrue(any('12.25 20 0 "origin" "25 20 0"' in c for c in sess_half.sent))
        self.assertFalse(any(c.startswith("entity_create") for c in sess_half.sent))

        # if entity is completely gone in hammer++ (even if still in unsaved disk vmf), recreate on move/rotate and drop dead deletes
        stale_reg = {
            "id1": dict(half_reg["id1"], origin=[25.0, 20.0, 0.0]),
            "ghost": dict(half_reg["id1"], origin=[99.0, 99.0, 0.0]),
        }
        stale_saved = {
            "__hl_ghost": [{"classname": "prop_static", "origin": (99.0, 99.0, 0.0)}],
        }
        sess_rec = _FakeSession(reject_cmds=("entity_delete prop_static 99 99 0", 'entity_set_keyvalue prop_static 25 20 0 "origin"'))
        ents_moved = [dict(ents[0], origin=(30.0, 40.0, 0.0))]
        with mock.patch.object(bridge_client, "open_session", return_value=sess_rec):
            upd2, del2, reg2, errs2 = bridge_client.apply_live_sync_batch(
                "cp_test", 1, ents_moved, stale_saved, stale_reg, deletions=("ghost",)
            )
        self.assertEqual((upd2, del2, errs2), (1, 0, []))
        self.assertNotIn("ghost", reg2)
        self.assertIn("entity_create prop_static 30 40 0", sess_rec.sent)
        self.assertEqual(reg2["id1"]["origin"], [30.0, 40.0, 0.0])

        # rotating an unmoved entity that was undone/deleted in hammer++ also recreates instead of failing
        class _MissingThenRecreatedSession(_FakeSession):
            def __init__(self):
                super().__init__()
                self.recreated = False

            def send(self, command):
                self.sent.append(command)
                if command.startswith("entity_create prop_static 30 40 0"):
                    self.recreated = True
                    return True, "OK"
                if not self.recreated and command.startswith('entity_set_keyvalue prop_static 30 40 0 "angles"'):
                    return False, "rejected"
                return True, "OK"

        sess_rot = _MissingThenRecreatedSession()
        ents_rot = [dict(ents_moved[0], angles=(0.0, 90.0, 0.0))]
        with mock.patch.object(bridge_client, "open_session", return_value=sess_rot):
            upd3, del3, reg3, errs3 = bridge_client.apply_live_sync_batch(
                "cp_test", 1, ents_rot, {}, reg2
            )
        self.assertEqual((upd3, del3, errs3), (1, 0, []))
        self.assertIn("entity_create prop_static 30 40 0", sess_rot.sent)
        self.assertEqual(reg3["id1"]["angles"], [0.0, 90.0, 0.0])

    def test_platform_paths_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            tf_dir = os.path.join(tmp, "Team Fortress 2", "tf")
            bin64 = os.path.join(tmp, "Team Fortress 2", "bin", "x64")
            os.makedirs(tf_dir)
            os.makedirs(bin64)
            with open(os.path.join(tf_dir, "gameinfo.txt"), "w", encoding="utf-8") as f:
                f.write('"GameInfo" {}')
            mdl_exe = os.path.join(bin64, "studiomdl.exe")
            with open(mdl_exe, "wb") as f:
                f.write(b"MZ")
            self.assertEqual(platform_paths.detect_tf2_dir(tf_dir), os.path.normpath(tf_dir))
            self.assertEqual(platform_paths.detect_studiomdl(tf_dir), mdl_exe)

            vdf = os.path.join(tmp, "libraryfolders.vdf")
            with open(vdf, "w", encoding="utf-8") as f:
                f.write('"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"D:\\\\Games\\\\Steam"\n\t}\n}\n')
            self.assertEqual(platform_paths.parse_library_folders(vdf), [r"D:\Games\Steam"])

            vtf_dir = os.path.join(tmp, "VTFEdit")
            os.makedirs(vtf_dir)
            vtf_exe = os.path.join(vtf_dir, "VTFCmd.exe")
            with open(vtf_exe, "wb") as f:
                f.write(b"MZ")
            with mock.patch.dict(os.environ, {"ProgramFiles": tmp}, clear=False):
                with mock.patch.object(platform_paths.os.path, "expanduser", return_value=tmp):
                    with mock.patch.object(platform_paths.shutil, "which", return_value=None):
                        self.assertEqual(platform_paths.detect_vtfcmd(), vtf_exe)

    def test_semver_version_helpers(self):
        self.assertEqual(bump_version.compute_next((0, 7, 0), kind="patch"), (0, 7, 1))
        self.assertEqual(bump_version.compute_next((0, 7, 2), kind="minor"), (0, 8, 0))
        self.assertEqual(bump_version.compute_next((0, 8, 5), kind="major"), (1, 0, 0))
        self.assertEqual(bump_version.compute_next((0, 7, 0), explicit="v1.2.3"), (1, 2, 3))
        cur = "%d.%d.%d" % bump_version.read_current_version()
        bump_version.verify_tag("v" + cur)
        bump_version.verify_tag("v" + cur + "-rc.1")
        with self.assertRaises(RuntimeError):
            bump_version.verify_tag("v99.0.0")


if __name__ == "__main__":
    unittest.main()
