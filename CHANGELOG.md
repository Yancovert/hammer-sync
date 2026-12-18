# Changelog

## 0.8.0 (2026-12-18)

- Fix 3D prop rotation matrix math (+180deg studiomdl alignment), add multi-skin ($texturegroup) export and entity Skin picker, decompose Concave collision meshes into smooth convex hulls, improve Prop Models matching, clarify Hammer++ link buttons, and harden live-sync delete/recreate recovery.
## 0.7.2 (2026-12-18)

- Simplify tagging/export UI, fix Move/Delete rejection recovery across Hammer++ .5 rounding boundaries, and separate duplicate Shift+D prop IDs.
## 0.7.1 (2026-12-18)

- Fix Blender 4.2+ Extension install (bl_info NameError and manifest tagline) and improve Windows Steam/VTFCmd auto-detection.
## 0.7.0 (2026-12-17)

- Split add-on into `hammer_link/` package with `blender_manifest.toml`.
- Added Linux Wine/Proton live relay (`bridge/hammer_bridge.c` + `/proc` prefix detection) and Wine path translation for `VTFCmd.exe`, `studiomdl.exe`, and `vbsp`/`vvis`/`vrad`.
- Added debounced auto-live sync (`depsgraph_update_post`), entity deletion (`entity_delete`), light/entity tagging, uncompiled `.mdl` protection, temp work-folder fallback, and one-click Compile & Sync.
- Added Brush Blockout live `func_instance` export (`hl_brush`), two-way `.vmf` file watcher, and FGD entity/keyvalue UI (`tf.fgd` + `hammerplusplus_fgd.fgd`).
- Added unit tests, headless Blender smoke tests, build/compile scripts, git hooks, and GitHub Actions CI/release workflows.
