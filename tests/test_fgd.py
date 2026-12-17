import os
import tempfile
import unittest

from hammer_link import fgd, platform_paths


SAMPLE_BASE = """
@BaseClass color(180 10 180) = Light
[
\t_light(color255) : "Brightness" : "255 255 255 200"
\tstyle(Choices) : "Appearance" : 0 =
\t[
\t\t0 : "Normal"
\t\t10 : "Fluorescent flicker"
\t]
]
@PointClass base(Light) = light : "Omnidirectional " +
\t"light source"
[
\tspawnflags(Flags) = [ 1 : "Initially dark" : 0 ]
\tinput TurnOn(void) : "Turn light on."
]
"""

SAMPLE_MAIN = """
@include "base_sample.fgd"
@PointClass base(Light) studio("models/editor/spot.mdl") = custom_lamp : "Custom lamp"
[
\tintensity(float) : "Intensity" : "1.5"
]
@ExtendClass = custom_lamp : ""
[
\textended_key(string) : "Extended" : "abc"
]
"""


class TestFgd(unittest.TestCase):
    def test_include_inheritance_same_name_base_and_extend(self):
        with tempfile.TemporaryDirectory() as tmp:
            base_path = os.path.join(tmp, "base_sample.fgd")
            main_path = os.path.join(tmp, "main_sample.fgd")
            with open(base_path, "w", encoding="utf-8") as f:
                f.write(SAMPLE_BASE)
            with open(main_path, "w", encoding="utf-8") as f:
                f.write(SAMPLE_MAIN)

            classes = fgd.load_fgd_files([main_path])
            self.assertIn("light", classes)
            self.assertNotIn("Light", classes)
            light = classes["light"]
            self.assertEqual(light.description, "Omnidirectional light source")
            self.assertIn("_light", light.properties)
            self.assertEqual(light.properties["_light"].kind, "color255")
            self.assertEqual(len(light.properties["style"].choices), 2)
            self.assertEqual(light.properties["spawnflags"].choices[0].label, "Initially dark")

            lamp = classes["custom_lamp"]
            self.assertEqual(lamp.default_model, "models/editor/spot.mdl")
            self.assertIn("_light", lamp.properties)
            self.assertIn("intensity", lamp.properties)
            self.assertIn("extended_key", lamp.properties)

    def test_real_tf2_fgd_if_installed(self):
        tf_dir = platform_paths.detect_tf2_dir()
        if not tf_dir:
            return
        paths = fgd.find_fgd_files(tf_dir)
        if not paths:
            return
        classes = fgd.load_fgd_files(paths)
        self.assertIn("prop_static", classes)
        self.assertIn("light", classes)
        self.assertIn("_light", classes["light"].properties)
        self.assertIn("info_player_teamspawn", classes)
        self.assertIn("TeamNum", classes["info_player_teamspawn"].properties)


if __name__ == "__main__":
    unittest.main()
