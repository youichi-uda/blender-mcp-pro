"""
Blender addon handler for import/export operations.
"""

import contextlib
import functools
import os
import shutil
import struct
import tempfile
import time

import bpy
import numpy as np

from . import checks, export_files, export_utils, shader_nodes


# Operators that read or write each format, the preferred one first. Blender 3.x has
# add-ons for OBJ, STL and PLY; newer versions have built-in operators and no Collada.
# Exporters: (operator, option for "only the selected objects").
_IMPORTERS = {
    "FBX": ("import_scene.fbx",),
    "OBJ": ("wm.obj_import", "import_scene.obj"),
    "GLTF": ("import_scene.gltf",),
    "GLB": ("import_scene.gltf",),
    "USD": ("wm.usd_import",),
    "STL": ("wm.stl_import", "import_mesh.stl"),
    "DAE": ("wm.collada_import",),
    "PLY": ("wm.ply_import", "import_mesh.ply"),
    "SVG": ("import_curve.svg",),
    "ABC": ("wm.alembic_import",),
}
_EXPORTERS = {
    "FBX": (("export_scene.fbx", "use_selection"),),
    "OBJ": (("wm.obj_export", "export_selected_objects"), ("export_scene.obj", "use_selection")),
    "USD": (("wm.usd_export", "selected_objects_only"),),
    "STL": (("wm.stl_export", "export_selected_objects"), ("export_mesh.stl", "use_selection")),
    "DAE": (("wm.collada_export", "selected"),),
    "PLY": (("wm.ply_export", "export_selected_objects"), ("export_mesh.ply", "use_selection")),
    "ABC": (("wm.alembic_export", "selected"),),
}
_OLD_EXPORTERS = {"export_scene.obj", "export_mesh.stl", "export_mesh.ply"}

_EXTENSIONS = {
    ".fbx": "FBX", ".obj": "OBJ", ".gltf": "GLTF", ".glb": "GLB", ".usd": "USD", ".usda": "USD", ".usdc": "USD",
    ".usdz": "USD", ".stl": "STL", ".dae": "DAE", ".ply": "PLY", ".svg": "SVG", ".abc": "ABC",
}


def _operator(name):
    """The operator, or None when this Blender does not have it."""
    module, _, func = name.partition(".")
    op = getattr(getattr(bpy.ops, module), func)
    try:
        op.get_rna_type()
    except (KeyError, RuntimeError):
        return None
    return op


def _pick(names):
    """First operator of the list that exists. Blender 3.x prefers its add-ons."""
    if bpy.app.version < (4, 0, 0):
        names = list(reversed(names))
    return next((name for name in names if _operator(name)), None)


def _no_operator(format, what):
    version = ".".join(map(str, bpy.app.version[:2]))
    if format == "DAE":
        return f"Blender {version} cannot {what} Collada (DAE): Blender 5.0 removed it. Use FBX or GLB instead."
    return f"Blender {version} has no operator to {what} {format}. Its add-on may be disabled in the preferences."


def _detect_format(filepath):
    """Auto-detect format from file extension."""
    return _EXTENSIONS.get(os.path.splitext(filepath)[1].lower())


def full_path(path):
    """Absolute path; "//" is the folder of the .blend file and "~" the home folder."""
    return os.path.abspath(bpy.path.abspath(os.path.expanduser(path)))


def _resolve(filepath, format):
    """(absolute path, format), or ValueError."""
    checks.text("filepath", filepath)
    path = full_path(filepath)
    if format is None:
        format = _detect_format(filepath)
        if format is None:
            raise ValueError(f"Could not detect format for: {filepath}. Use one of the extensions "
                             f"{', '.join(_EXTENSIONS)}, or pass format.")
    return path, checks.text("format", format).strip().lstrip(".").upper()


def _error(message):
    return {"status": "error", "message": message}


def import_file(filepath, format=None):
    """
    Import a file into Blender.

    Auto-detects format from extension if not provided.
    Tracks objects before/after to identify imported objects.

    Args:
        filepath: Path to the file to import.
        format: Optional format override (FBX, OBJ, GLTF, GLB, USD, STL, DAE, PLY, SVG, ABC).

    Returns:
        dict with status, imported object names, and format.
    """
    try:
        path, format = _resolve(filepath, format)
    except ValueError as e:
        return _error(str(e))
    if not os.path.isfile(path):
        return _error(f"File not found: {filepath}")
    if format not in _IMPORTERS:
        return _error(f"Unsupported format: {format}. Use one of {', '.join(_IMPORTERS)}.")
    operator = _pick(_IMPORTERS[format])
    if operator is None:
        return _error(_no_operator(format, "import"))
    if bpy.context.mode != 'OBJECT':
        return _error(f"Blender is in {bpy.context.mode} mode. Switch to Object Mode before importing.")

    existing = {coll: set(getattr(bpy.data, coll)) for coll in _IMPORTED_DATA}
    render, objects = bpy.context.scene.render, bpy.context.view_layer.objects
    scene, world = bpy.context.scene, _world_light()
    rate, frames, active = (render.fps, render.fps_base), (scene.frame_start, scene.frame_end), objects.active
    selected = [o for o in objects if o.select_get()]

    def take_back():
        _remove_new(existing)
        render.fps, render.fps_base = rate
        scene.frame_start, scene.frame_end = frames
        for obj in selected:
            obj.select_set(True)
        objects.active = active

    try:
        result = _operator(operator)(filepath=path)
    except Exception as e:
        take_back()
        return _error(f"Import failed: {str(e).strip()}")

    new_objects = [obj.name for obj in bpy.data.objects if obj not in existing["objects"]]
    reply = {"status": "success", "format": format, "imported_objects": new_objects, "count": len(new_objects)}
    if _world_light() != world:
        reply["warnings"] = [f"The file has an environment light, and Blender changed the world of the scene for it ('{scene.world.name}')."]
    if not new_objects:
        for obj in selected:
            obj.select_set(True)
        objects.active = active
        other = ["light for the world"] if "warnings" in reply else []
        other += [f"{len(new)} {coll.replace('_', ' ')}" for coll in _IMPORTED_DATA
                 if (new := set(getattr(bpy.data, coll)) - existing[coll])]
        if 'FINISHED' not in result or not other:
            take_back()
            return _error(f"Import failed: Blender found no objects in {filepath}. The file may be empty, damaged or not {format}.")
        reply["warnings"] = reply.get("warnings", []) + [f"The file has no objects. Blender imported only {', '.join(other)}."]
    if (render.fps, render.fps_base) != rate:
        reply.setdefault("warnings", []).append(f"The scene now has the frame rate of the file: {render.fps / render.fps_base:g} fps "
                                                f"instead of {rate[0] / rate[1]:g}. Other animation plays at another speed.")
    if (scene.frame_start, scene.frame_end) != frames:
        reply.setdefault("warnings", []).append(f"The scene now has the frame range of the file: {scene.frame_start} to {scene.frame_end} "
                                                f"instead of {frames[0]} to {frames[1]}.")
    notes = _missing_files(path, format, existing) + _old_pictures(existing)
    unit = scene.unit_settings
    if abs(unit.scale_length - 1) > 1e-6 and unit.system != 'NONE' and format in ("OBJ", "STL", "PLY", "USD", "ABC"):
        notes.append(f"The Unit Scale of the scene is {unit.scale_length:g}, and {format} import does not use it: a length of 1 in the file "
                     f"became 1 unit, which is {unit.scale_length:g} m here.")
    if notes:
        reply["warnings"] = reply.get("warnings", []) + notes
    return reply


_PICTURE_FILES = (".png", ".jpg", ".jpeg", ".tga", ".tif", ".tiff", ".exr", ".hdr", ".bmp", ".webp", ".dds")


def _missing_files(path, format, existing):
    """A sentence about files that the imported file needs and that are not there."""
    missing = [os.path.basename(i.filepath.replace("\\", "/")) or i.name for i in bpy.data.images
               if i not in existing["images"] and i.source == 'FILE' and not i.packed_file
               and not os.path.isfile(bpy.path.abspath(i.filepath))]
    if format == "OBJ":
        with open(path, "rb") as f:
            for line in f.read(1_000_000).splitlines():
                if line.startswith(b"mtllib "):
                    name = line[7:].strip().decode("utf-8", "replace")
                    if not os.path.isfile(os.path.join(os.path.dirname(path), name)):
                        missing.append(name)
    elif format == "USD":       # its importer makes no image for these
        try:
            from pxr import UsdUtils
            unresolved = UsdUtils.ComputeAllDependencies(path)[2]
        except Exception:
            unresolved = []
        missing += [os.path.basename(str(n)) for n in unresolved if str(n).lower().endswith(_PICTURE_FILES)]
    if not missing:
        return []
    return [f"Files that this one needs were not found: {export_utils._names(dict.fromkeys(missing))}. The materials lack their pictures or "
            "colors. Put the files where they belong, delete the imported objects and import again."]


def _old_pictures(existing):
    """A sentence about images that were in Blender already and are not as their files are now."""
    nodes = export_files._picture_nodes([o for o in bpy.data.objects if o not in existing["objects"]])
    old = [i.name for i in nodes if i in existing["images"] and _is_older(i)]
    if not old:
        return []
    return [f"{export_utils._names(old)} was in Blender already, so the new objects show it as it is there, and its file has another picture "
            "now. To take the one of the file: bpy.data.images[name].reload()."]


def _is_older(image):
    path = bpy.path.abspath(image.filepath, library=image.library)
    if image.source != 'FILE' or not os.path.isfile(path) or not image.has_data and not image.packed_file:
        return False        # without pixels yet, Blender takes them from the file as it is now
    if image.is_dirty:
        return True
    if image.packed_file:
        with open(path, "rb") as f:
            return f.read() != image.packed_file.data
    new = bpy.data.images.load(path)
    try:
        new.colorspace_settings.name, new.alpha_mode = image.colorspace_settings.name, image.alpha_mode
        return not shader_nodes._same_pixels(new, image)
    finally:
        bpy.data.images.remove(new)


def _world_light():
    """What USD import can change in the world that is there."""
    world = bpy.context.scene.world
    tree = world.node_tree if world else None
    nodes = [(n.name, [(i.is_linked, tuple(i.default_value) if i.type in ("RGBA", "VECTOR") else getattr(i, "default_value", None))
                       for i in n.inputs]) for n in tree.nodes] if tree else []
    return world, nodes


_IMPORTED_DATA = ("objects", "meshes", "curves", "armatures", "cameras", "lights", "materials", "images", "actions", "collections")


def _remove_new(existing):
    """Take back what a failed import left in the file."""
    left = [item for coll in _IMPORTED_DATA for item in getattr(bpy.data, coll) if item not in existing[coll]]
    if left:
        bpy.data.batch_remove(left)


_VIEWPORT_ONLY = {"LIGHT", "CAMERA", "SPEAKER", "LIGHT_PROBE"}
_NO_SURFACE = _VIEWPORT_ONLY | {"ARMATURE", "LATTICE", "EMPTY", "GPENCIL", "GREASEPENCIL"}
_NOT_WRITTEN = {
    "OBJ": _NO_SURFACE, "STL": _NO_SURFACE, "PLY": _NO_SURFACE, "GLTF": _VIEWPORT_ONLY | {"META"}, "GLB": _VIEWPORT_ONLY | {"META"},
    "FBX": {"LATTICE", "SPEAKER", "LIGHT_PROBE", "VOLUME", "POINTCLOUD", "CURVES", "GPENCIL", "GREASEPENCIL"}, "USD": {"LATTICE", "SPEAKER", "LIGHT_PROBE"},
    "ABC": {"FONT", "LIGHT", "SPEAKER", "LIGHT_PROBE"},
}
_NOT_WRITTEN["USD"] |= {kind for kind, since in (("POINTCLOUD", (4, 3)), ("FONT", (4, 5)), ("SURFACE", (5, 2))) if bpy.app.version < since}


_STL_BY_VIEW = bpy.app.version < (5, 2, 0)        # STL and PLY: what the viewport shows; later what a render shows


class _Shown:
    """What the viewport shows now. The scene is gone through once for an export, and only when needed."""
    def __init__(self):
        self.graph = bpy.context.evaluated_depsgraph_get()

    @functools.cached_property
    def makes(self):
        """{object: types of what its instances and nodes make}."""
        made = {}
        for inst in self.graph.object_instances:
            if inst.is_instance and inst.parent:
                made.setdefault(inst.parent.original.as_pointer(), set()).add(inst.object.type)
        return made

    @functools.cached_property
    def any_differ(self):
        return any(n.bl_idname == "GeometryNodeIsViewport" for g in bpy.data.node_groups for n in g.nodes)


def _differs_in_renders(obj):
    """The nodes of this object can make something else in a render, themselves or through another object."""
    todo, seen = [m.node_group for m in obj.modifiers if m.type == 'NODES' and m.node_group], set()
    while todo:
        group = todo.pop()
        if group in seen:
            continue
        seen.add(group)
        for n in group.nodes:
            if n.bl_idname in {"GeometryNodeIsViewport", "GeometryNodeObjectInfo", "GeometryNodeCollectionInfo"}:
                return True
            if getattr(n, "node_tree", None):
                todo.append(n.node_tree)
    return False


_HAIR_AND_POINTS = {"CURVES", "POINTCLOUD", "VOLUME"}


def _no_faces(format, obj, shown, modifiers=None):
    """True if the exporter writes nothing of this object because it has no faces, e.g. a curve without thickness."""
    other = obj.type in _HAIR_AND_POINTS and format in ("STL", "PLY", "OBJ")      # only what nodes make of it is written
    if not other and (obj.type not in {"MESH", "CURVE", "FONT", "SURFACE", "META"} or format not in ("STL", "PLY", "GLTF", "GLB")):
        return False
    if obj.type == "MESH" and format == "PLY":
        return False        # edges and points of a mesh are written
    nodes = any(m.type == 'NODES' for m in obj.modifiers)
    if nodes and shown.makes.get(obj.as_pointer(), set()) - (set() if format in ("GLTF", "GLB") else _HAIR_AND_POINTS):
        return False
    if obj.type == "MESH":
        if modifiers is False:
            return not len(obj.data.polygons)
        if format != "STL" and modifiers is None and export_utils.has_shape_keys(obj):
            return not len(obj.data.polygons)       # its modifiers are left out
    if format in ("STL", "PLY") and not _STL_BY_VIEW and (
            any(m.show_viewport != m.show_render for m in obj.modifiers) or shown.any_differ and _differs_in_renders(obj)):
        return False        # not known before the export
    if other:
        return True
    evaluated = obj.evaluated_get(shown.graph)
    if obj.type == "MESH":
        return not len(evaluated.data.polygons)
    mesh = evaluated.to_mesh()
    try:
        return mesh is None or not len(mesh.polygons)
    finally:
        evaluated.to_mesh_clear()


def _rendered_objects(layer_collection):
    """Objects in collections that are neither excluded nor disabled in renders."""
    if layer_collection.exclude or layer_collection.collection.hide_render:
        return set()
    found = set(layer_collection.collection.objects)
    for child in layer_collection.children:
        found |= _rendered_objects(child)
    return found


def _left_out(format, objects, by_name, old=False, modifiers=None):
    """{object name: why the exporter does not write it}.

    by_name: only selected objects are exported. old: with an add-on of Blender 3.x, which goes by the viewport.
    modifiers: apply_modifiers of the export.
    """
    gltf = format in ("GLTF", "GLB")
    layer = bpy.context.view_layer
    by_view = {"OBJ", "STL", "PLY"} if _STL_BY_VIEW else {"OBJ"}
    by_render = {"USD", "ABC", "STL", "PLY"} - by_view
    rendered = _rendered_objects(layer.layer_collection) if format in by_render and not old else None
    shown = _Shown()
    in_view = set(layer.objects)        # not by name: a linked object can have the name of a local one
    found = {}
    for obj in objects:
        in_layer = obj in in_view
        if obj.type in _NOT_WRITTEN.get(format, ()) and obj.instance_type == 'NONE':
            found[obj.name] = "glTF export writes only an empty node for metaballs (convert it to a mesh first)" if gltf and obj.type == "META" else \
                "this export does not write lights, cameras and probes" if gltf else (
                f"{format} files hold only geometry" if format in ("OBJ", "STL", "PLY") else f"{format} export does not write this type")
        elif not in_layer:
            if not gltf or by_name:
                found[obj.name] = "it is in an excluded collection or another scene"
        elif rendered is not None and (obj.hide_render or obj not in rendered) and not (
                format == "ABC" and _STL_BY_VIEW and any(export_utils._reads(o, {obj}) for o in objects)):   # written with its user
            found[obj.name] = f"it is disabled in renders, and {format} export skips that"
        elif by_name and not obj.select_get() or format == "FBX" and by_name and not obj.visible_get():
            found[obj.name] = "it is hidden in the viewport"
        elif _no_faces(format, obj, shown, modifiers):
            found[obj.name] = _FACELESS
        elif (format in by_view or old) and (obj.hide_get() or not obj.evaluated_get(shown.graph).is_evaluated):
            found[obj.name] = "it is hidden in the viewport"
    return found


_FACELESS = "it has no faces (a curve needs a bevel, an extrusion or a fill)"


def _crashes_without_modifiers(objects):
    """Names of objects for which STL and PLY export with apply_modifiers=False crashes Blender before 5.2."""
    found = []
    for inst in bpy.context.evaluated_depsgraph_get().object_instances:     # the list that the exporter goes through
        o = inst.object.original
        owner = inst.parent.original if inst.is_instance and inst.parent else o
        if owner in objects and owner.name not in found and (
                o.type in {"FONT", "SURFACE", "META"} or o.type != "MESH" and inst.object.type == "MESH" or o.type == "CURVE" and (
                    o.modifiers or o.data.bevel_depth or o.data.extrude or o.data.bevel_object or o.data.dimensions == '2D')):
            found.append(owner.name)
    return found


def _is_empty(format, path):
    with open(path, "rb") as f:
        head = f.read(2000)
    return os.path.getsize(path) <= 84 if format == "STL" else b"element vertex 0" in head.split(b"end_header")[0]


def _left_out_warnings(left_out):
    groups = {}
    for name, why in left_out.items():
        groups.setdefault(why, []).append(name)
    return [f"Not in the file: {export_utils._names(names)}, because {why}." for why, names in groups.items()]


def _modifier_option(format, objects, apply_modifiers):
    """Map apply_modifiers to the exporter's own option (glTF: see export_utils.export_gltf).

    Returns (operator kwargs, kwargs of the Blender 3.x operator, reply fields).
    None keeps Blender's default, which applies modifiers in all of these formats.
    """
    key = {"FBX": "use_mesh_modifiers", "OBJ": "apply_modifiers", "STL": "apply_modifiers",
           "PLY": "apply_modifiers", "DAE": "apply_modifiers"}.get(format)
    warnings = []
    applied = apply_modifiers is not False
    if key is None and not applied:
        applied = True
        warnings.append(f"{format} export always applies modifiers; apply_modifiers=False has no effect.")
    if format == "FBX" and applied:
        dropped = [o.name for o in objects if export_utils.fbx_drops_shape_keys(o)]
        if dropped:
            warnings.append(f"Shape keys of {export_utils._names(dropped)} were not exported: FBX export drops them "
                            "from meshes with modifiers. Use apply_modifiers=False to keep them.")
    if format == "ABC":
        surfaces = [o.name for o in objects if o.type == "SURFACE"]
        if surfaces:
            warnings.append(f"{export_utils._names(surfaces)}: Alembic holds NURBS surfaces as patches, which Blender itself does not read "
                            "back. Convert them to meshes first if that matters.")
    reply = {"modifiers_applied": applied, "warnings": warnings}
    if key is None or apply_modifiers is None:
        return {}, {}, reply
    return {key: apply_modifiers}, {"use_mesh_modifiers": apply_modifiers}, reply


@contextlib.contextmanager
def _camera_kept():
    """Exporters go through the frames, and there a timeline marker can switch the active camera."""
    scene = bpy.context.scene
    camera = scene.camera
    try:
        yield
    finally:
        scene.camera = camera


def _export(filepath, format, apply_modifiers, object_names=None, together=()):
    """Write the named objects, or the whole scene, and check that the file is there. together: see export_files.losses()."""
    path, format = _resolve(filepath, format)
    gltf = format in ("GLTF", "GLB")
    if gltf:        # the exporter goes by the extension, and adds one when there is none
        ext = os.path.splitext(path)[1].lower()
        if ext in (".glb", ".gltf"):
            format = ext[1:].upper()
        else:
            path += f".{format.lower()}"
    elif format not in _EXPORTERS:
        raise ValueError(f"Unsupported export format: {format}. Use one of GLB, GLTF, {', '.join(_EXPORTERS)}.")
    operator = "export_scene.gltf" if gltf else _pick([name for name, _ in _EXPORTERS[format]])
    if operator is None or not _operator(operator):
        raise ValueError(_no_operator(format, "export"))
    if os.path.isdir(path):
        raise ValueError(f"{path} is a folder. Add a file name.")
    if os.path.islink(path) and not os.path.exists(path):
        raise ValueError(f"{path} is a link to a file that does not exist.")
    real = os.path.realpath(path) if os.path.islink(path) else path
    if os.path.isfile(real) and not all(_writable_kind(os.path.splitext(p)[1].lower()) for p in (path, real)):
        raise ValueError(f"{path} exists and is no file of an export format. Choose another name.")

    bpy.context.view_layer.update()     # objects linked a moment ago are missing without this
    by_name = object_names is not None
    if by_name:
        object_names = checks.unique("object_names", object_names)
        missing = [name for name in object_names if bpy.data.objects.get(name) is None]
        if missing:
            raise ValueError(f"Objects not found: {missing}")
        objects = [bpy.data.objects[name] for name in object_names]
        outside = [o.name for o in objects if o.name not in bpy.context.view_layer.objects]
        if outside:
            raise ValueError(f"{export_utils._names(outside)} cannot be exported: not in the current view layer "
                             "(excluded collection or another scene).")
    else:
        objects = list(bpy.context.scene.objects)

    # Exporters go through the frames, and there Blender drops what was moved by hand and has no keyframe yet
    animated = [] if format in ("OBJ", "STL", "PLY") else [
        o for o in bpy.data.objects if o.animation_data or export_utils.has_shape_keys(o) and o.data.shape_keys.animation_data]
    with export_utils.object_mode_and_selection(objects if by_name else None), _camera_kept(), export_utils._poses_kept(animated):
        def look(at_0):
            with export_utils._at_frame_0() if at_0 else contextlib.nullcontext():
                return _left_out(format, objects, by_name, operator in _OLD_EXPORTERS, apply_modifiers)
        at_0 = gltf and export_utils.starts_at_frame_0(objects, by_name)
        left_out = look(at_0)
        nothing = "Nothing to export. " + " ".join(_left_out_warnings(left_out)) if by_name and len(left_out) == len(objects) else None
        # Whether STL and PLY have anything in them is only certain in the file. Until then an older file stays.
        by_file = by_name and format in ("STL", "PLY")
        if nothing and not (by_file and _FACELESS in left_out.values()):
            raise ValueError(nothing)
        if format in ("STL", "PLY") and apply_modifiers is False and _STL_BY_VIEW and operator not in _OLD_EXPORTERS:
            # Blender itself crashes on these (fixed in 5.2)
            curves = _crashes_without_modifiers([o for o in objects if not by_name or o.select_get()])
            if curves:
                raise ValueError(f"This version of Blender can crash when it writes {export_utils._names(curves)} with apply_modifiers=False. "
                                 "Leave apply_modifiers out, or convert them to meshes first.")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        before = _stamp(path)
        options, old_options, reply = _modifier_option(format, [o for o in objects if o.name not in left_out], apply_modifiers)
        written = [o for o in objects if o.name not in left_out]
        if gltf:
            # A .gltf has its images next to it, where others may have the same name
            with tempfile.TemporaryDirectory(dir=os.path.dirname(real)) if format == "GLTF" else contextlib.nullcontext() as folder:
                target = os.path.join(folder, os.path.basename(real)) if folder else path
                reply = export_utils.export_gltf(objects, apply_modifiers, filepath=target, use_selection=by_name,
                                                 export_format="GLB" if format == "GLB" else "GLTF_SEPARATE")
                if folder:
                    export_files.place_gltf(target, real, reply["warnings"])
            if reply.pop("current_frame") == at_0:
                left_out = look(not at_0)
                written = [o for o in objects if o.name not in left_out]
        else:
            if format == "FBX" and reply["modifiers_applied"]:
                graph = bpy.context.evaluated_depsgraph_get()
                plain = [o.name for o in objects if o.name not in left_out and export_utils.live_modifiers(o)
                         and not o.evaluated_get(graph).is_evaluated]
                if plain:
                    reply["warnings"].append(f"Modifiers not applied on {export_utils._names(plain)}: they are disabled in the "
                                             "viewport. Show them, then export again.")
            selected_only = dict(_EXPORTERS[format])[operator]
            options = old_options if operator in _OLD_EXPORTERS else options
            has = _operator(operator).get_rna_type().properties
            unicode = format != "USD" or "allow_unicode" in has
            if format == "USD" and unicode:
                options["allow_unicode"] = True
            with contextlib.ExitStack() as stack:
                moves = stack.enter_context(export_files.moving(written)) if format == "USD" else \
                    stack.enter_context(export_files.own_actions(written, reply["warnings"])) if format == "FBX" else {}
                alone, usd = export_files.hides_curves(), {}
                there = stack.enter_context(export_files.real_instances(format, written, apply_modifiers, reply["warnings"], usd))
                if format == "ABC" and there != written and alone and "visible_objects_only" in has:
                    options["visible_objects_only"] = True
                if format in ("USD", "ABC"):
                    stack.enter_context(export_files.unique_names(format, there, unicode, reply["warnings"]))
                if format == "PLY":
                    stack.enter_context(export_files.flipped_mirrors(written, apply_modifiers, reply["warnings"]))
                options |= {**moves, **{k: v for k, v in usd.get("options", {}).items() if k in has}, **stack.enter_context(export_files.pictures(format, there, path, reply["warnings"]))}
                folder = stack.enter_context(tempfile.TemporaryDirectory(dir=os.path.dirname(real))) if by_file else None
                target = os.path.join(folder, f"file.{format.lower()}") if by_file else path
                result = _operator(operator)(filepath=target, **({selected_only: True} if by_name else {}), **options)
                if 'FINISHED' not in result:
                    raise RuntimeError("Blender cancelled the export.")
                if usd and os.path.exists(target):
                    export_files.tell_copies(target, usd["copies"], reply["warnings"])
                if by_file:
                    if _is_empty(format, target):
                        raise ValueError(nothing or " ".join([
                            f"Nothing to export: {export_utils._names([o.name for o in objects])} would give a {format} file "
                            f"without {'triangles' if format == 'STL' else 'vertices'}.", *_left_out_warnings(left_out)]))
                    if os.path.exists(real):
                        if not os.path.isfile(real):
                            raise ValueError(f"{path} is not a file.")
                        with open(real, "r+b"):     # refuses what may not be written; moving a file over it would not
                            pass
                        shutil.copymode(real, target)
                    os.replace(target, real)
            if nothing:
                left_out = {name: why for name, why in left_out.items() if why != _FACELESS}
    after = _stamp(path)
    if after is None or after == before and time.time() - after[0] / 1e9 > 3:    # some drives count time in steps of 2 s
        raise RuntimeError(f"Blender wrote no file at {path}")

    reply["warnings"] += _left_out_warnings(left_out)
    reply["warnings"] += export_files.losses(format, written, by_name, together)
    if format == "STL" and _is_empty(format, path):
        reply["warnings"].append("The file has no triangles: with their modifiers, these objects have no faces.")
    others = [scene.name for scene in bpy.data.scenes if scene != bpy.context.scene and len(scene.objects)]
    if gltf and not by_name and others:
        reply["warnings"].append(f"The file also has the objects of the other scenes: {export_utils._names(others)}.")
    if _EXTENSIONS.get(os.path.splitext(path)[1].lower(), format) != format:
        reply["warnings"].append(f"The file holds {format} data, but its name ends in {os.path.splitext(path)[1]}. "
                                 "Other programs may refuse it.")
    result = {"status": "success", "filepath": filepath, "saved_to": path, "format": format}
    note = export_files.together_note(written, format)
    if note:
        result["note"] = note
    if before:
        result["replaced_existing"] = True
    if by_name:
        result["exported_objects"] = [name for name in object_names if name not in left_out]
    return {**result, **reply}


def _writable_kind(ext):
    return not ext or _EXTENSIONS.get(ext) in ("GLTF", "GLB", *_EXPORTERS)


def _stamp(path):
    try:
        info = os.stat(path)
    except OSError:
        return None
    return info.st_mtime_ns, info.st_size


def export_object(object_names, filepath, format=None, apply_modifiers=None, *, _together=()):
    """
    Export specific objects to a file.

    Selects only the named objects and exports with use_selection=True; mode and
    selection are put back afterwards.

    Args:
        object_names: List of object names to export.
        filepath: Destination file path. Missing folders are created.
        format: Optional format override. For glTF the extension decides (.glb or .gltf).
        apply_modifiers: Write the mesh as the modifiers shape it (viewport
            settings in glTF, FBX and OBJ; render settings in STL, PLY, USD
            and ABC, as Blender's exporters do).
            None = yes, but glTF/GLB keeps the shape keys of a mesh that has
            them and leaves its modifiers out, with a warning.
            True = always. glTF and FBX then drop the shape keys of meshes
            with modifiers.
            False = write the base mesh.
            glTF and FBX export Armature modifiers as the skin.

    Returns:
        dict with status, filepath, saved_to (absolute path), exported_objects,
        modifiers_applied and warnings. Objects that the exporter leaves out
        (hidden ones, lights in glTF, ...) are named in warnings.
    """
    if object_names is None:
        return _error("object_names must not be empty.")
    try:
        return _export(filepath, format, apply_modifiers, object_names, _together)
    except ValueError as e:
        return _error(str(e))
    except Exception as e:
        return _error(f"Export failed: {str(e).strip()}")


def export_scene(filepath, format=None, apply_modifiers=None):
    """
    Export the entire scene to a file.

    Args:
        filepath: Destination file path. Missing folders are created.
        format: Optional format override.
        apply_modifiers: See export_object().

    Returns:
        dict with status, filepath, saved_to (absolute path), modifiers_applied
        and warnings, which name the objects that are not in the file.
    """
    try:
        return _export(filepath, format, apply_modifiers)
    except ValueError as e:
        return _error(str(e))
    except Exception as e:
        return _error(f"Export failed: {str(e).strip()}")


def _is_transparent(image):
    if image.channels != 4:
        return False
    pixels = np.empty(len(image.pixels), np.float32)
    image.pixels.foreach_get(pixels)
    return bool(pixels[3::4].min() < 1)


def _exif_turn(path):
    """Quarter turns to the right that a photo needs to stand upright, which Blender does not read."""
    with open(path, "rb") as f:
        data = f.read(200_000)
    start = data.find(b"Exif\0\0", 0, 100_000) + 6
    if not data.startswith(b"\xff\xd8") or start < 6:
        return 0
    order = "<" if data[start:start + 2] == b"II" else ">"
    try:
        entries = start + struct.unpack_from(order + "I", data, start + 4)[0]
        for i in range(struct.unpack_from(order + "H", data, entries)[0]):
            tag, _kind, _count, value = struct.unpack_from(order + "HHIH", data, entries + 2 + 12 * i)
            if tag == 0x0112:
                return {6: 1, 3: 2, 8: 3}.get(value, 0)
    except struct.error:
        pass
    return 0


def import_image_as_plane(filepath, location=(0, 0, 0)):
    """
    Import an image file as a textured plane in the scene.

    Creates a plane with the image's aspect ratio and applies the image
    as a material texture. Works on all Blender versions without addons.

    Args:
        filepath: Path to the image file.
        location: Tuple (x, y, z) for placement. Defaults to origin.

    Returns:
        dict with status and the created object name.
    """
    try:
        path = full_path(checks.text("filepath", filepath))
        location = checks.vector("location", location)
    except ValueError as e:
        return _error(str(e))
    if not os.path.isfile(path):
        return _error(f"File not found: {filepath}")

    try:
        img = bpy.data.images.load(path)
    except Exception as e:
        return _error(f"Failed to load image: {str(e)}")

    # Calculate aspect ratio for the plane
    width, height = img.size
    if width == 0 or height == 0:
        bpy.data.images.remove(img)
        return _error(f"Blender cannot read {filepath} as an image.")
    turn = _exif_turn(path)
    aspect = height / width if turn % 2 else width / height

    # Create plane mesh
    import bmesh
    mesh = bpy.data.meshes.new(img.name)
    bm = bmesh.new()
    half_w = aspect / 2.0
    half_h = 0.5
    verts = [
        bm.verts.new((-half_w, -half_h, 0)),
        bm.verts.new((half_w, -half_h, 0)),
        bm.verts.new((half_w, half_h, 0)),
        bm.verts.new((-half_w, half_h, 0)),
    ]
    face = bm.faces.new(verts)

    # Add UV layer
    uv_layer = bm.loops.layers.uv.new("UVMap")
    uvs = [(0, 0), (1, 0), (1, 1), (0, 1)]
    uvs = uvs[turn:] + uvs[:turn]
    for loop, uv in zip(face.loops, uvs):
        loop[uv_layer].uv = uv

    bm.to_mesh(mesh)
    bm.free()

    # Create object
    obj = bpy.data.objects.new(img.name, mesh)
    obj.location = location
    bpy.context.collection.objects.link(obj)

    # Create material with the image texture
    mat = bpy.data.materials.new(name=img.name + "_Mat")
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    nodes.clear()

    output_node = nodes.new("ShaderNodeOutputMaterial")
    output_node.location = (300, 0)
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (0, 0)
    tex_node = nodes.new("ShaderNodeTexImage")
    tex_node.location = (-300, 0)
    tex_node.image = img

    links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
    links.new(bsdf.outputs["BSDF"], output_node.inputs["Surface"])

    # Connect alpha if something in the image is transparent
    if _is_transparent(img):
        mat.blend_method = 'BLEND' if hasattr(mat, 'blend_method') else mat.blend_method
        links.new(tex_node.outputs["Alpha"], bsdf.inputs["Alpha"])

    obj.data.materials.append(mat)

    return {
        "status": "success",
        "object_name": obj.name,
        "filepath": filepath,
        "location": list(location),
        "image_size": [width, height],
    }


HANDLERS = {
    "import_file": import_file,
    "export_object": export_object,
    "export_scene": export_scene,
    "import_image_as_plane": import_image_as_plane,
}
