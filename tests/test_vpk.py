import os
import struct
import tempfile
import unittest

from hammer_link import vpk


def _build_test_vpk_dir(tmp_dir, rel_dir, filename, ext, payload, inline=True):
    tree = (
        ext.encode("ascii")
        + b"\0"
        + rel_dir.encode("ascii")
        + b"\0"
        + filename.encode("ascii")
        + b"\0"
    )
    if inline:
        entry = struct.pack("<IHHIIH", 0, 0, 0x7FFF, 0, len(payload), 0xFFFF)
        tail = payload
    else:
        chunk_path = os.path.join(tmp_dir, "test_000.vpk")
        with open(chunk_path, "wb") as f:
            f.write(b"JUNK" + payload)
        entry = struct.pack("<IHHIIH", 0, 0, 0, 4, len(payload), 0xFFFF)
        tail = b""
    tree_bytes = tree + entry + b"\0\0\0"
    header = struct.pack("<III", vpk._VPK_MAGIC, 1, len(tree_bytes))
    dir_path = os.path.join(tmp_dir, "test_dir.vpk")
    with open(dir_path, "wb") as f:
        f.write(header + tree_bytes + tail)
    return dir_path


class TestVpk(unittest.TestCase):
    def setUp(self):
        vpk.clear_vpk_caches()

    def test_vpk_inline_and_chunk_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            dir_path = _build_test_vpk_dir(
                tmp, "materials/brick", "wall01", "vmt", b'"LightmappedGeneric" { "$basetexture" "brick/wall01" }', inline=True
            )
            idx = vpk.vpk_index(dir_path)
            self.assertIn("materials/brick/wall01.vmt", idx)
            data = vpk.vpk_read(dir_path, idx["materials/brick/wall01.vmt"])
            self.assertIn(b"brick/wall01", data)

            vpk.clear_vpk_caches()
            dir_path2 = _build_test_vpk_dir(tmp, "materials/metal", "beam", "vtf", b"VTF\0FAKE", inline=False)
            idx2 = vpk.vpk_index(dir_path2)
            self.assertEqual(vpk.vpk_read(dir_path2, idx2["materials/metal/beam.vtf"]), b"VTF\0FAKE")

    def test_vmt_basetexture_ignores_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            vmt = os.path.join(tmp, "mat.vmt")
            with open(vmt, "w", encoding="utf-8") as f:
                f.write('// "$basetexture" "wrong/one"\n/* "$basetexture" "wrong/two" */\n"VertexLitGeneric"\n{\n\t"$basetexture" "models/custom/crate"\n}\n')
            self.assertEqual(vpk.vmt_basetexture(vmt), "models/custom/crate")

    def test_case_insensitive_loose_lookup(self):
        with tempfile.TemporaryDirectory() as tmp:
            tf_dir = os.path.join(tmp, "tf")
            mat_dir = os.path.join(tf_dir, "materials", "custom")
            os.makedirs(mat_dir)
            with open(os.path.join(tf_dir, "gameinfo.txt"), "w", encoding="utf-8") as f:
                f.write('"GameInfo" {}')
            target = os.path.join(mat_dir, "Crate.vmt")
            with open(target, "w", encoding="utf-8") as f:
                f.write('"VertexLitGeneric" { "$basetexture" "custom/crate" }')
            found = vpk.find_material_file(tf_dir, "MATERIALS/CUSTOM/crate.vmt", cache_root=os.path.join(tmp, "cache"))
            self.assertEqual(os.path.normpath(found), os.path.normpath(target))

    def test_model_exists_in_game(self):
        with tempfile.TemporaryDirectory() as tmp:
            tf_dir = os.path.join(tmp, "tf")
            mdl_dir = os.path.join(tf_dir, "models", "custom")
            os.makedirs(mdl_dir)
            with open(os.path.join(mdl_dir, "crate.mdl"), "wb") as f:
                f.write(b"IDST")
            _build_test_vpk_dir(tmp, "models/props", "barrel", "mdl", b"IDST", inline=True)
            # move test_dir.vpk into tf_dir so material_search_roots discovers it
            os.replace(os.path.join(tmp, "test_dir.vpk"), os.path.join(tf_dir, "test_dir.vpk"))
            self.assertTrue(vpk.model_exists_in_game("models/custom/crate.mdl", tf_dir))
            self.assertTrue(vpk.model_exists_in_game("models/props/barrel.mdl", tf_dir))
            self.assertFalse(vpk.model_exists_in_game("models/custom/missing.mdl", tf_dir))


if __name__ == "__main__":
    unittest.main()
