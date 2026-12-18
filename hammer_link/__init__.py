"""Blender add-on entrypoint for Hammer Link."""

bl_info = {
    "name": "Hammer Link (Prop Bases)",
    "author": "ruthHS, Yancovert",
    "version": (0, 8, 0),
    "blender": (3, 6, 0),
    "location": "File > Import > Source VMF (reference), View3D sidebar > Hammer Link",
    "description": "Imports VMF reference geometry and live-syncs Blender props/entities to Hammer++",
    "category": "Import-Export",
}

try:
    import bpy
    from bpy.props import CollectionProperty, PointerProperty, StringProperty
except ModuleNotFoundError:  # allow importing pure-python modules in unit tests outside blender
    bpy = None

if bpy is not None:
    from . import context as hl_ctx
    from . import live_sync
    from . import materials
    from . import ui


def _import_menu(self, _context):
    self.layout.operator("hammerlink.import_vmf", text="Source VMF (reference)")


def _on_skin_updated(obj, context):
    if obj is None:
        return
    obj["skin"] = str(max(0, int(getattr(obj, "hl_skin", 0))))
    scene = getattr(context, "scene", None) if context else getattr(bpy.context, "scene", None)
    s = getattr(scene, "hammerlink", None) if scene else None
    if s and s.auto_live_sync and s.send_mode == "LIVE" and obj.get("hl_model"):
        live_sync.schedule_auto_sync(s.live_debounce)


def register():
    if bpy is None:
        raise RuntimeError("Blender bpy module is required to register Hammer Link")
    # blender 4.2+ extensions strip bl_info at load time; context.py holds fallback version
    meta = globals().get("bl_info")
    if isinstance(meta, dict) and "version" in meta:
        hl_ctx.ADDON_VERSION = tuple(meta["version"])
    for cls in ui.CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.hammerlink = PointerProperty(type=ui.HammerLinkSettings)
    bpy.types.Scene.hammerlink_fgd_classes = CollectionProperty(type=ui.HammerLinkFgdItem)
    bpy.types.Material.hl_texture = StringProperty(
        name="Texture",
        description="Game texture path under materials/, no extension; loads it into this material",
        update=materials.on_material_texture_changed,
    )
    bpy.types.Material.hl_skins = CollectionProperty(type=ui.HammerLinkMaterialSkin)
    bpy.types.Object.hl_skin = bpy.props.IntProperty(
        name="Skin",
        min=0,
        default=0,
        description="Source prop skin index (0 = base skin, 1+ = $texturegroup variants)",
        update=_on_skin_updated,
    )
    bpy.types.TOPBAR_MT_file_import.append(_import_menu)
    if live_sync.on_depsgraph_update not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(live_sync.on_depsgraph_update)
    if live_sync.on_save_post not in bpy.app.handlers.save_post:
        bpy.app.handlers.save_post.append(live_sync.on_save_post)
    if live_sync.on_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(live_sync.on_load_post)


def unregister():
    if bpy is None:
        return
    if live_sync.on_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(live_sync.on_load_post)
    if live_sync.on_save_post in bpy.app.handlers.save_post:
        bpy.app.handlers.save_post.remove(live_sync.on_save_post)
    if live_sync.on_depsgraph_update in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(live_sync.on_depsgraph_update)
    bpy.types.TOPBAR_MT_file_import.remove(_import_menu)
    del bpy.types.Object.hl_skin
    del bpy.types.Material.hl_skins
    del bpy.types.Material.hl_texture
    del bpy.types.Scene.hammerlink_fgd_classes
    del bpy.types.Scene.hammerlink
    for cls in reversed(ui.CLASSES):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
