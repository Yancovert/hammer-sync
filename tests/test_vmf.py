import math
import os
import tempfile
import unittest

from hammer_link import vmf


BOX_VMF = """
// top-level comment before versioninfo
versioninfo
{
\t"mapversion" "42"
}
world
{
\t"id" "1"
\t"classname" "worldspawn"
\tsolid
\t{
\t\t"id" "2"
\t\tside
\t\t{
\t\t\t"id" "3"
\t\t\t"plane" "(0 0 64) (0 64 64) (64 64 64)"
\t\t\t"material" "BRICK/BRICKWALL001A"
\t\t\t"uaxis" "[1 0 0 0] 0.25"
\t\t\t"vaxis" "[0 -1 0 0] 0.25"
\t\t}
\t\tside
\t\t{
\t\t\t"id" "4"
\t\t\t"plane" "(0 64 0) (0 0 0) (64 0 0)"
\t\t\t"material" "BRICK/BRICKWALL001A"
\t\t\t"uaxis" "[1 0 0 0] 0.25"
\t\t\t"vaxis" "[0 -1 0 0] 0.25"
\t\t}
\t\tside
\t\t{
\t\t\t"id" "5"
\t\t\t"plane" "(0 0 0) (0 64 0) (0 64 64)"
\t\t\t"material" "BRICK/BRICKWALL001A"
\t\t\t"uaxis" "[0 1 0 0] 0.25"
\t\t\t"vaxis" "[0 0 -1 0] 0.25"
\t\t}
\t\tside
\t\t{
\t\t\t"id" "6"
\t\t\t"plane" "(64 64 0) (64 0 0) (64 0 64)"
\t\t\t"material" "BRICK/BRICKWALL001A"
\t\t\t"uaxis" "[0 1 0 0] 0.25"
\t\t\t"vaxis" "[0 0 -1 0] 0.25"
\t\t}
\t\tside
\t\t{
\t\t\t"id" "7"
\t\t\t"plane" "(0 64 0) (64 64 0) (64 64 64)"
\t\t\t"material" "BRICK/BRICKWALL001A"
\t\t\t"uaxis" "[1 0 0 0] 0.25"
\t\t\t"vaxis" "[0 0 -1 0] 0.25"
\t\t}
\t\tside
\t\t{
\t\t\t"id" "8"
\t\t\t"plane" "(64 0 0) (0 0 0) (0 0 64)"
\t\t\t"material" "BRICK/BRICKWALL001A"
\t\t\t"uaxis" "[1 0 0 0] 0.25"
\t\t\t"vaxis" "[0 0 -1 0] 0.25"
\t\t}
\t}
}
entity
{
\t"id" "9"
\t"classname" "trigger_multiple"
\tconnections
\t{
\t\t"OnStartTouch" "door1,Open,,0,-1"
\t\t"OnStartTouch" "relay1,Trigger,,0,-1"
\t}
}
"""


class TestVmf(unittest.TestCase):
    def test_parse_and_duplicate_connections(self):
        root = vmf.parse_vmf(BOX_VMF)
        self.assertEqual(root.blocks("versioninfo")[0].get("mapversion"), "42")
        ent = root.blocks("entity")[0]
        conns = ent.blocks("connections")[0]
        self.assertEqual(len(conns.get_all("OnStartTouch")), 2)

    def test_solid_polygons_box(self):
        root = vmf.parse_vmf(BOX_VMF)
        solid = root.blocks("world")[0].blocks("solid")[0]
        polys = vmf.solid_polygons(solid)
        self.assertEqual(len(polys), 6)
        for pts, mat, _side in polys:
            self.assertEqual(len(pts), 4)
            self.assertEqual(mat, "BRICK/BRICKWALL001A")
        self.assertEqual(vmf.solid_kind(solid), "world")

    def test_solid_kind_tools(self):
        s = vmf.parse_vmf(
            'solid { side { "material" "TOOLS/TOOLSNODRAW" } side { "material" "TOOLS/TOOLSPLAYERCLIP" } }'
        ).blocks("solid")[0]
        self.assertEqual(vmf.solid_kind(s), "playerclip")

    def test_angle_roundtrip(self):
        cases = [
            (0.0, 0.0, 0.0),
            (0.0, 90.0, 0.0),
            (12.5, -45.0, 7.0),
            (35.0, 110.0, -40.0),
            (-25.0, 175.0, 60.0),
            (89.5, 45.0, -20.0),
        ]
        for src in cases:
            rad = vmf.source_angles_to_blender_rad(src, apply_model_offset=True)
            back = vmf.blender_rad_to_source_angles(rad, apply_model_offset=True)
            m_src = vmf._euler_xyz_to_mat(*(math.radians(a) for a in (src[2], src[0], src[1])))
            m_back = vmf._euler_xyz_to_mat(*(math.radians(a) for a in (back[2], back[0], back[1])))
            m_bl = vmf._euler_xyz_to_mat(*rad)
            # source +X forward must match blender +Y forward in world space for any tilt
            for row in range(3):
                self.assertAlmostEqual(m_src[row][0], m_bl[row][1], places=5)
                self.assertAlmostEqual(m_src[row][1], -m_bl[row][0], places=5)
                self.assertAlmostEqual(m_src[row][2], m_bl[row][2], places=5)
                for col in range(3):
                    self.assertAlmostEqual(m_src[row][col], m_back[row][col], places=5)

        # gimbal crossing over 90deg in blender must never flip orientation in source
        m_before = vmf._euler_xyz_to_mat(*[math.radians(a) for a in (0.0, 89.0, 0.0)])
        src_before = vmf.blender_rad_to_source_angles([math.radians(a) for a in (0.0, 89.0, 0.0)], True)
        src_after = vmf.blender_rad_to_source_angles([math.radians(a) for a in (0.0, 91.0, 0.0)], True)
        ms_b = vmf._euler_xyz_to_mat(*(math.radians(a) for a in (src_before[2], src_before[0], src_before[1])))
        ms_a = vmf._euler_xyz_to_mat(*(math.radians(a) for a in (src_after[2], src_after[0], src_after[1])))
        # source +X vectors for 89deg vs 91deg pitch must differ by ~2deg, never 180deg flip
        dot_fwd = sum(ms_b[i][0] * ms_a[i][0] for i in range(3))
        self.assertGreater(dot_fwd, 0.99)
        self.assertAlmostEqual(m_before[0][2], ms_b[0][2], places=5)

    def test_instance_vmf_safety_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            foreign = os.path.join(tmp, "real_map.vmf")
            with open(foreign, "w", encoding="utf-8") as f:
                f.write(BOX_VMF)
            err = vmf.write_instance_file(foreign, [("models/a.mdl", (0, 0, 0), (0, 0, 0), "id1")])
            self.assertIsNotNone(err)
            self.assertIn("NOT overwritten", err)

            inst = os.path.join(tmp, "props.vmf")
            err = vmf.write_instance_file(inst, [("models/a.mdl", (1, 2, 3), (0, 90, 0), "id1")])
            self.assertIsNone(err)
            err2 = vmf.write_instance_file(inst, [("models/b.mdl", (4, 5, 6), (0, 0, 0), "id2")])
            self.assertIsNone(err2)
            by_target, map_ver = vmf.read_live_map_entities(inst)
            self.assertEqual(map_ver, 1)
            self.assertIn("hammerlink_id2", by_target)

    def test_brush_instance_roundtrip_and_signature(self):
        # 0..64 cube faces ordered CCW from outside
        faces = [
            ((0, 0, 64), (64, 0, 64), (64, 64, 64), (0, 0, 1), "DEV/TEST"),
            ((0, 64, 0), (64, 64, 0), (64, 0, 0), (0, 0, -1), "DEV/TEST"),
            ((0, 0, 0), (0, 64, 0), (0, 64, 64), (-1, 0, 0), "DEV/TEST"),
            ((64, 64, 0), (64, 0, 0), (64, 0, 64), (1, 0, 0), "DEV/TEST"),
            ((0, 64, 0), (64, 64, 0), (64, 64, 64), (0, 1, 0), "DEV/TEST"),
            ((64, 0, 0), (0, 0, 0), (0, 0, 64), (0, -1, 0), "DEV/TEST"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            brush_path = os.path.join(tmp, "brushes.vmf")
            err = vmf.write_brush_instance_file(brush_path, [faces])
            self.assertIsNone(err)
            text, _crlf = vmf.read_vmf(brush_path)
            root = vmf.parse_vmf(text)
            solid = root.blocks("world")[0].blocks("solid")[0]
            polys = vmf.solid_polygons(solid)
            self.assertEqual(len(polys), 6)
            pts = [p for poly, _m, _s in polys for p in poly]
            self.assertAlmostEqual(min(p[0] for p in pts), 0.0, places=3)
            self.assertAlmostEqual(max(p[0] for p in pts), 64.0, places=3)
            self.assertAlmostEqual(max(p[2] for p in pts), 64.0, places=3)

            sig1, count1 = vmf.world_solid_signature(brush_path)
            self.assertEqual(count1, 1)
            unmarked = os.path.join(tmp, "user_map.vmf")
            with open(unmarked, "w", encoding="utf-8") as f:
                f.write(BOX_VMF)
            self.assertIsNotNone(vmf.write_brush_instance_file(unmarked, [faces]))
            sig2, _ = vmf.world_solid_signature(unmarked)
            self.assertNotEqual(sig1, sig2)


if __name__ == "__main__":
    unittest.main()
