"""Headless Blender integration smoke tests for Hammer Link."""

import os
import shutil
import sys
import tempfile
from types import SimpleNamespace
from unittest import mock

import bmesh
import bpy

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import hammer_link
from hammer_link import brush_sync, exporter, live_sync, ui, vmf


TEST_VMF = """versioninfo
{
\t"mapversion" "7"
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
\t\t\t"material" "TOOLS/TOOLSNODRAW"
\t\t\t"uaxis" "[1 0 0 0] 0.25"
\t\t\t"vaxis" "[0 -1 0 0] 0.25"
\t\t}
\t\tside
\t\t{
\t\t\t"id" "4"
\t\t\t"plane" "(0 64 0) (0 0 0) (64 0 0)"
\t\t\t"material" "TOOLS/TOOLSNODRAW"
\t\t\t"uaxis" "[1 0 0 0] 0.25"
\t\t\t"vaxis" "[0 -1 0 0] 0.25"
\t\t}
\t\tside
\t\t{
\t\t\t"id" "5"
\t\t\t"plane" "(0 0 0) (0 64 0) (0 64 64)"
\t\t\t"material" "TOOLS/TOOLSNODRAW"
\t\t\t"uaxis" "[0 1 0 0] 0.25"
\t\t\t"vaxis" "[0 0 -1 0] 0.25"
\t\t}
\t\tside
\t\t{
\t\t\t"id" "6"
\t\t\t"plane" "(64 64 0) (64 0 0) (64 0 64)"
\t\t\t"material" "TOOLS/TOOLSNODRAW"
\t\t\t"uaxis" "[0 1 0 0] 0.25"
\t\t\t"vaxis" "[0 0 -1 0] 0.25"
\t\t}
\t\tside
\t\t{
\t\t\t"id" "7"
\t\t\t"plane" "(0 64 0) (64 64 0) (64 64 64)"
\t\t\t"material" "TOOLS/TOOLSNODRAW"
\t\t\t"uaxis" "[1 0 0 0] 0.25"
\t\t\t"vaxis" "[0 0 -1 0] 0.25"
\t\t}
\t\tside
\t\t{
\t\t\t"id" "8"
\t\t\t"plane" "(64 0 0) (0 0 0) (0 0 64)"
\t\t\t"material" "TOOLS/TOOLSNODRAW"
\t\t\t"uaxis" "[1 0 0 0] 0.25"
\t\t\t"vaxis" "[0 0 -1 0] 0.25"
\t\t}
\t}
}
entity
{
\t"id" "20"
\t"classname" "prop_static"
\t"model" "models/props_gameplay/cap_point_base.mdl"
\t"origin" "32 32 64"
\t"angles" "0 90 0"
}
"""


def _make_l_mesh(name):
    bm = bmesh.new()
    pts2d = [(0, 0), (2, 0), (2, 1), (1, 1), (1, 2), (0, 2)]
    bot = [bm.verts.new((x, y, 0)) for x, y in pts2d]
    top = [bm.verts.new((x, y, 1)) for x, y in pts2d]
    bm.faces.new(list(reversed(bot)))
    bm.faces.new(top)
    n = len(pts2d)
    for i in range(n):
        j = (i + 1) % n
        bm.faces.new((bot[i], bot[j], top[j], top[i]))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    obj = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def main():
    hammer_link.register()
    try:
        assert hasattr(bpy.types.Scene, "hammerlink")
        assert hasattr(bpy.types.Scene, "hammerlink_fgd_classes")
        with tempfile.TemporaryDirectory() as tmp:
            vmf_path = os.path.join(tmp, "smoke_map.vmf")
            with open(vmf_path, "w", encoding="utf-8") as f:
                f.write(TEST_VMF)

            res = bpy.ops.hammerlink.import_vmf(filepath=vmf_path, scale=0.02, import_entities=True)
            assert res == {"FINISHED"}
            assert bpy.context.scene.hammerlink.bridge_map_name == "smoke_map"
            assert bpy.context.scene.hammerlink.bridge_map_version == 7
            assert "VMF_smoke_map" in bpy.data.collections

            # unsaved .blend temp work_dir fallback + convex/concave detection
            bpy.ops.mesh.primitive_cube_add(size=2.0, location=(1.0, 1.0, 1.0))
            cube = bpy.context.active_object
            cube.name = "SmokeCube"
            assert exporter.mesh_is_convex(bpy.context, cube) is True

            bpy.ops.object.select_all(action="DESELECT")
            cube.select_set(True)
            bpy.context.view_layer.objects.active = cube
            assert bpy.ops.hammerlink.make_collision(shape="HULL") == {"FINISHED"}
            s = bpy.context.scene.hammerlink
            s.model_path = "custom/smoke_cube"
            s.collision = True
            assert bpy.ops.hammerlink.export_model(compile=False) == {"FINISHED"}
            assert os.path.isfile(os.path.join(hammer_link.context.resolve_work_dir(s.work_dir), "smoke_cube", "smoke_cube.qc"))

            l_obj = _make_l_mesh("SmokeConcave")
            assert exporter.mesh_is_convex(bpy.context, l_obj) is False
            bpy.ops.object.select_all(action="DESELECT")
            l_obj.select_set(True)
            bpy.context.view_layer.objects.active = l_obj
            assert bpy.ops.hammerlink.make_collision(shape="CONCAVE") == {"FINISHED"}
            l_phys = bpy.data.objects["SmokeConcave_phys"]
            assert exporter._mesh_island_count(bpy.context, l_phys) >= 2
            assert exporter.mesh_is_convex(bpy.context, l_phys) is False
            work_dir = os.path.join(tmp, "export")
            s.work_dir = work_dir
            s.model_path = "custom/smoke_concave"
            assert bpy.ops.hammerlink.export_model(compile=False) == {"FINISHED"}
            qc_concave = open(os.path.join(work_dir, "smoke_concave", "smoke_concave.qc"), "r", encoding="utf-8").read()
            assert "$concave" in qc_concave
            assert "$maxconvexpieces 32" in qc_concave

            # brush blockout live func_instance export (convex cube + concave warning)
            bpy.ops.object.select_all(action="DESELECT")
            cube.select_set(True)
            l_obj.select_set(True)
            assert bpy.ops.hammerlink.tag_entity(mode="BRUSH") == {"FINISHED"}
            solids_cnt, brush_out, brush_warn, brush_err = brush_sync.export_brush_instance(bpy.context)
            assert brush_err is None and solids_cnt == 2 and os.path.isfile(brush_out)
            assert any("non-convex" in w for w in brush_warn)
            parsed_brushes = vmf.parse_vmf(open(brush_out, "r", encoding="utf-8").read())
            assert len(parsed_brushes.blocks("world")[0].blocks("solid")) == 2

            # tagging + instance export + uncompiled filtering
            bpy.ops.object.light_add(type="POINT", location=(2.0, 3.0, 4.0))
            lamp = bpy.context.active_object
            lamp.data.color = (1.0, 0.5, 0.25)
            lamp.data.energy = 120.0

            bpy.ops.object.select_all(action="DESELECT")
            cube.select_set(True)
            lamp.select_set(True)
            assert bpy.ops.hammerlink.tag_entity(mode="AUTO") == {"FINISHED"}

            fake_tf = os.path.join(tmp, "tf")
            os.makedirs(os.path.join(fake_tf, "models", "custom"))
            open(os.path.join(fake_tf, "gameinfo.txt"), "w").write('"GameInfo" {}')
            open(os.path.join(fake_tf, "models", "custom", "smokecube.mdl"), "wb").write(b"IDST")
            open(os.path.join(fake_tf, "models", "custom", "smoke_concave.mdl"), "wb").write(b"IDST")
            fake_prefs = SimpleNamespace(
                game_dir=fake_tf,
                hammerpp="",
                studiomdl="",
                vtfcmd="",
                model_lib="",
                model_filter="",
                wine_prefix="",
            )
            with mock.patch.object(hammer_link.context, "addon_prefs", return_value=fake_prefs):
                s.sync_uncompiled_props = False
                cube["hl_model"] = "models/custom/not_compiled_yet.mdl"
                ents, skipped = live_sync.collect_sync_entities(bpy.context)
                assert "SmokeCube" in skipped
                cube["hl_model"] = "models/custom/smokecube.mdl"
                ents, skipped = live_sync.collect_sync_entities(bpy.context)
                assert not skipped and any(e["label"] == "SmokeCube" for e in ents)

                inst_path = os.path.join(tmp, "props_out.vmf")
                s.send_mode = "INSTANCE"
                s.instance_file = inst_path
                assert bpy.ops.hammerlink.send_to_hammer(sync_all=True) == {"FINISHED"}
                inst_txt = open(inst_path, "r", encoding="utf-8").read()
                assert vmf.INSTANCE_MARKER in inst_txt
                assert "models/custom/smokecube.mdl" in inst_txt
                assert '"classname" "light"' in inst_txt

                # two-way watcher reconciliation from modified VMF on disk
                pid = str(cube["hammerlink_prop_id"])
                live_sync._save_registry(
                    bpy.context.scene,
                    {pid: {"classname": "prop_static", "origin": [50, 50, 50], "angles": [0, 0, 0], "model": "models/custom/smokecube.mdl", "extra_kv": {}}},
                )
                updated_vmf = TEST_VMF.replace('"mapversion" "7"', '"mapversion" "8"')
                extra_ent = 'entity\n{\n\t"id" "99"\n\t"classname" "prop_static"\n\t"targetname" "hammerlink_%s"\n\t"model" "models/custom/smokecube.mdl"\n\t"origin" "200 100 50"\n\t"angles" "0 90 0"\n}\n' % pid
                with open(vmf_path, "w", encoding="utf-8") as f:
                    f.write(updated_vmf + extra_ent)
                os.utime(vmf_path, (os.stat(vmf_path).st_atime, os.stat(vmf_path).st_mtime + 2))
                live_sync._reconcile_from_disk(bpy.context)
                assert bpy.context.scene.hammerlink.bridge_map_version == 8
                assert abs(cube.location.x - 4.0) < 1e-4

                # FGD add/choice/color operators
                fgd_file = os.path.join(fake_tf, "tf.fgd")
                with open(fgd_file, "w", encoding="utf-8") as f:
                    f.write('@PointClass = info_smoke : "Smoke" [ style(Choices) : "Style" : 0 = [ 0 : "Normal" 2 : "Pulse" ] _light(color255) : "Light" : "255 255 255 200" ]')
                ui.populate_fgd_scene_list(bpy.context, force=True)
                assert len(bpy.context.scene.hammerlink_fgd_classes) == 1
                s.tag_classname = "info_smoke"
                bpy.ops.object.select_all(action="DESELECT")
                lamp.select_set(True)
                bpy.context.view_layer.objects.active = lamp
                assert bpy.ops.hammerlink.apply_fgd_class(fill_defaults=True) == {"FINISHED"}
                assert lamp["hl_kv_style"] == "0"
                assert lamp["hl_kv__light"] == "255 255 255 200"

                # multi-skin qc + vmt export and entity skin index sync
                mat_base = bpy.data.materials.new("crate_red")
                mat_blu = bpy.data.materials.new("crate_blu")
                cube.data.materials.append(mat_base)
                skin_slot = mat_base.hl_skins.add()
                skin_slot.material = mat_blu
                s.work_dir = work_dir
                s.model_path = "custom/skin_crate"
                bpy.ops.object.select_all(action="DESELECT")
                cube.select_set(True)
                bpy.context.view_layer.objects.active = cube
                assert bpy.ops.hammerlink.export_model(compile=False) == {"FINISHED"}
                qc_skin = open(os.path.join(work_dir, "skin_crate", "skin_crate.qc"), "r", encoding="utf-8").read()
                assert '$texturegroup "skinfamilies"' in qc_skin
                assert '"crate_red"' in qc_skin and '"crate_blu"' in qc_skin
                vmt_dir = os.path.join(fake_tf, "custom", "hammer_link", "materials", "models", "custom", "skin_crate")
                assert os.path.isfile(os.path.join(vmt_dir, "crate_red.vmt"))
                assert os.path.isfile(os.path.join(vmt_dir, "crate_blu.vmt"))
                open(os.path.join(fake_tf, "models", "custom", "skin_crate.mdl"), "wb").write(b"IDST")
                cube.hl_skin = 1
                ents_skin, _ = live_sync.collect_sync_entities(bpy.context)
                skin_ent = next(e for e in ents_skin if e["obj"] is cube)
                assert skin_ent["extra_kv"].get("skin") == "1"

                # duplicated object should receive a unique prop_id cleanly
                dup = cube.copy()
                bpy.context.scene.collection.objects.link(dup)
                ents_dedupe, _ = live_sync.collect_sync_entities(bpy.context)
                assert str(dup["hammerlink_prop_id"]) != str(cube["hammerlink_prop_id"])
                assert hasattr(s, "show_fgd_kv") and hasattr(s, "show_advanced_export")
                assert s.scan_non_assets is True
                assert "cappointbase" in hammer_link.library._candidate_norms("cap_point_base_LOD0.mdl")
                assert bpy.ops.hammerlink.reset_sync_cache() == {"FINISHED"}

            shutil.rmtree(os.path.join(hammer_link.context.resolve_work_dir("//hammer_link_export/"), "smoke_cube"), ignore_errors=True)

        print("BLENDER_SMOKE PASSED")
    finally:
        hammer_link.unregister()


if __name__ == "__main__":
    main()
