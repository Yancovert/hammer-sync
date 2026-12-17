# Hammer Porter

Blender add-on (`hammer_link`) that imports `.vmf` maps, compiles props, and syncs entity edits live into Hammer++.

On Windows it talks to Hammer++ directly through `WM_COPYDATA`. On Linux it detects the running Wine/Proton process and relays commands through `hammer_bridge.exe`.

## Install

```bash
python3 scripts/build.py --symlink --zip
python3 scripts/install_hooks.py
python3 scripts/test.py
```

Open Blender (`View3D > N > Hammer Link`) and hit **Detect Tools**.

## Linux with Steam Proton

Install TF2 in Steam with **Force Proton Experimental** on so you get the Windows `bin/x64/` binaries (`studiomdl.exe`, `vbsp.exe`, `vvis.exe`, `vrad.exe`). Then copy Hammer++ into `bin/x64` and launch it:

```bash
python3 scripts/compile_source.py setup-hammerpp
python3 scripts/compile_source.py hammerpp
```

Run `python3 scripts/compile_source.py --help` for standalone VTF, MDL, and BSP compile commands.
