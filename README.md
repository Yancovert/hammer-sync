# Hammer Sync

Blender add-on (`hammer_link`) that imports `.vmf` maps, compiles props, and syncs entity and brush edits live into Hammer++.

On Windows it talks to Hammer++ directly through `WM_COPYDATA`. On Linux it detects the running Wine/Proton process and relays commands through `hammer_bridge.exe`.

## Downloads

- [Latest release (`hammer_link.zip`)](https://github.com/Yancovert/hammer-sync/releases/latest/download/hammer_link.zip) - [All releases](https://github.com/Yancovert/hammer-sync/releases)
- [`main` build (`hammer_link-main.zip`)](https://github.com/Yancovert/hammer-sync/releases/download/main-build/hammer_link-main.zip)
- [`indev` build (`hammer_link-indev.zip`)](https://github.com/Yancovert/hammer-sync/releases/download/indev/hammer_link-indev.zip)

Install `hammer_link.zip` from Releases (`Edit > Preferences > Add-ons > Install from Disk`, or drag and drop the `.zip` into Blender 4.2+), then open `View3D > N > Hammer Link` and hit **Detect Tools**.

## Local dev install

```bash
python3 scripts/build.py --symlink --zip
python3 scripts/install_hooks.py
python3 scripts/test.py
```

## Linux with Steam Proton

Install TF2 in Steam with **Force Proton Experimental** on so you get the Windows `bin/x64/` binaries (`studiomdl.exe`, `vbsp.exe`, `vvis.exe`, `vrad.exe`). Then copy Hammer++ into `bin/x64` and launch it:

```bash
python3 scripts/compile_source.py setup-hammerpp
python3 scripts/compile_source.py hammerpp
```

Run `python3 scripts/compile_source.py --help` for standalone VTF, MDL, and BSP compile commands.

Authors: ruthHS, Yancovert
