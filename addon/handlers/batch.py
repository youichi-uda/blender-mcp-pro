"""
Blender addon handler for batch processing and automation operations.
"""

import math
import os
import re

import bpy
from mathutils import Vector

from . import checks, export_utils, framing, io_handlers, render


def _output_folder(path):
    folder = io_handlers.full_path(checks.text("output_dir", path))
    if os.path.isfile(folder):
        raise ValueError(f"output_dir {folder} is a file, not a folder.")
    return folder


def _checked_format(scene, format):
    """The format name, or ValueError when Blender cannot write it. The scene stays as it is."""
    name = render.format_name(format)
    with render.output_settings_kept(scene):
        render.set_file_format(scene, name)
    if name not in render.EXTENSIONS:
        raise ValueError(f"Unknown format '{format}'. Use one of {', '.join(render.EXTENSIONS)}.")
    return name


def batch_render(camera_names, output_dir, format="PNG", resolution_x=1920, resolution_y=1080, samples=128):
    """Render from multiple cameras sequentially.

    Args:
        camera_names: List of camera object names to render from.
        output_dir: Directory to save rendered images.
        format: Image format (e.g. "PNG", "JPEG", "OPEN_EXR").
        resolution_x: Horizontal resolution in pixels.
        resolution_y: Vertical resolution in pixels.
        samples: Number of render samples.

    The active camera, the output path and the output format of the scene stay
    as they are; resolution and samples are set in the scene.

    Returns:
        Dict with list of rendered filepaths.
    """
    scene = bpy.context.scene
    folder = _output_folder(output_dir)
    format = _checked_format(scene, format)
    frame = render.Frame(resolution_x, resolution_y, samples)

    cameras = []
    errors = []
    for name in checks.unique("camera_names", camera_names):
        obj = bpy.data.objects.get(name)
        if obj is None or obj.type != 'CAMERA':
            errors.append(f"Camera '{name}' not found or is not a camera object")
        elif obj.name not in scene.objects:
            errors.append(f"Camera '{name}' is not in the current scene")
        else:
            cameras.append(obj)
    if not cameras:
        return {"status": "error", "message": "Nothing was rendered. " + " ".join(errors), "rendered_filepaths": [], "count": 0, "errors": errors}

    os.makedirs(folder, exist_ok=True)
    rendered = []
    with render.output_settings_kept(scene), render.own_camera(scene):
        frame.apply(scene)
        for camera, name in _file_names(cameras).items():
            scene.camera = camera
            try:
                rendered.append(render.render_still(scene, os.path.join(folder, name + render.EXTENSIONS[format]), format, frame.warnings))
            except RuntimeError as e:
                errors.append(f"{camera.name}: {str(e).strip()}")
        if not rendered:
            frame.take_back(scene)

    reply = {
        "status": "success" if rendered else "error",
        "rendered_filepaths": rendered,
        "count": len(rendered),
        "errors": errors,
    }
    if not rendered:
        reply["message"] = "Nothing was rendered. " + " ".join(errors)
    if frame.note(scene):
        reply["note"] = frame.note(scene)
    return checks.with_warnings(reply, frame.warnings)


def render_turntable(object_name, frames=36, output_dir="//turntable/", format="PNG",
                     resolution_x=1920, resolution_y=1080, distance=None):
    """Render a turntable animation around an object.

    A temporary camera with the lens of the active camera goes around the
    object. The active camera itself, the output path and the output format of
    the scene stay as they are; the resolution is set in the scene.

    Args:
        object_name: Name of the target object to orbit around. An empty or
            armature stands for its children.
        frames: Number of frames (angles) in the turntable.
        output_dir: Output directory for rendered frames.
        format: Image format.
        resolution_x: Horizontal resolution in pixels.
        resolution_y: Vertical resolution in pixels.
        distance: Horizontal camera distance from the object center. If None,
            2.5 times the size of the object, or more when it would not fit.

    Returns:
        Dict with output directory and frame count.
    """
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    scene = bpy.context.scene
    frames = checks.number("frames", frames, low=1, integer=True)
    if distance is not None:
        distance = checks.number("distance", distance, above=0)
    folder = _output_folder(output_dir)
    format = _checked_format(scene, format)
    frame = render.Frame(resolution_x, resolution_y)
    corners = framing.world_corners(obj)
    center, size = framing.center_and_size(corners)
    size = max(size)
    frame.warnings.append(framing.hidden_note(obj))

    os.makedirs(folder, exist_ok=True)
    active = scene.camera
    if active is not None and active.type == 'CAMERA':
        data = active.data.copy()
        data.dof.use_dof = False        # it would focus on another place
    else:
        data = bpy.data.cameras.new("TurntableCam")
    camera = bpy.data.objects.new("TurntableCam", data)
    angles = [2 * math.pi * i / frames for i in range(frames)]
    rendered = []

    def place(angle, far):
        framing.look_at(camera, center + Vector((far * math.cos(angle), far * math.sin(angle), size * 0.5)), center)

    def fits(far):
        for angle in angles:
            place(angle, far)
            if not framing.sees_all(scene, camera, corners):
                return False
        return True

    with render.output_settings_kept(scene), render.own_camera(scene):
        try:
            scene.collection.objects.link(camera)
            scene.camera = camera
            frame.apply(scene)
            far = distance if distance is not None else size * 2.5
            framing.set_clipping(data, size, far)
            while distance is None and not fits(far) and far < size * 1000:
                if data.type == 'ORTHO':        # the distance changes nothing there
                    data.ortho_scale *= 1.1
                    if data.ortho_scale > size * 1000:
                        break
                else:
                    far *= 1.1
                framing.set_clipping(data, size, far)
            if not fits(far):
                frame.warnings.append(f"The object is not completely in the picture at distance {far:g}. Leave distance out to fit it.")
            for i, angle in enumerate(angles):
                place(angle, far)
                path = os.path.join(folder, f"frame_{i:04d}{render.EXTENSIONS[format]}")
                rendered.append(render.render_still(scene, path, format, frame.warnings))
        except Exception:
            frame.take_back(scene)
            raise
        finally:
            bpy.data.objects.remove(camera, do_unlink=True)
            bpy.data.cameras.remove(data)

    older = [n for n in os.listdir(folder) if (m := re.fullmatch(rf"frame_(\d{{4,}}){re.escape(render.EXTENSIONS[format])}", n)) and int(m[1]) >= frames]
    if older:
        frame.warnings.append(f"The folder also has {len(older)} pictures of an earlier turntable ({min(older)} to {max(older)}), "
                              "which do not belong to this one.")
    reply = {
        "status": "success",
        "output_dir": folder,
        "frame_count": len(rendered),
        "rendered_filepaths": rendered,
        "distance": round(far, 4),
    }
    if frame.note(scene):
        reply["note"] = frame.note(scene)
    return checks.with_warnings(reply, frame.warnings)


def _format_name(format):
    """"obj", ".OBJ" -> "OBJ"."""
    return checks.text("format", format).strip().lstrip(".").upper()


def batch_import(directory, format=None, recursive=False):
    """Import all files of a given format from a directory.

    Args:
        directory: Path to the directory containing files to import.
        format: File extension filter (e.g. "fbx", "obj"). None imports all recognized formats.
        recursive: If True, walk subdirectories as well.

    Returns:
        Dict with list of imported files and object names.
    """
    folder = io_handlers.full_path(checks.text("directory", directory))
    if not os.path.isdir(folder):
        return {"status": "error", "message": f"Directory '{directory}' does not exist"}
    extensions = dict(io_handlers._EXTENSIONS)
    if format is not None:
        name = _format_name(format)
        if f".{name.lower()}" in extensions:
            kinds = {"GLTF", "GLB"} if name == "GLTF" else {name}       # "usd" has several extensions too
            extensions = {e: kind for e, kind in extensions.items() if kind in kinds} if name in ("GLTF", "USD") else {f".{name.lower()}": name}
        else:
            return {"status": "error", "message": f"Unsupported format '{format}'. Use one of "
                                                  f"{', '.join(e[1:] for e in extensions)}."}

    if recursive:
        files = [os.path.join(root, name) for root, _dirs, names in os.walk(folder) for name in names]
    else:
        files = [os.path.join(folder, name) for name in os.listdir(folder)]
    files = [f for f in files if os.path.splitext(f)[1].lower() in extensions and os.path.isfile(f)]
    if not files:
        return {"status": "error", "message": f"No {', '.join(extensions)} files in '{directory}'"
                                              + ("" if recursive else " (recursive=true also looks in its subfolders)"),
                "imported_files": [], "imported_objects": [], "count": 0, "errors": []}

    imported_files = []
    imported_objects = []
    errors = []
    warnings = []
    for path in files:
        result = io_handlers.import_file(path)
        if result["status"] == "success":
            imported_files.append(path)
            imported_objects.extend(result["imported_objects"])
            warnings += [f"{os.path.basename(path)}: {w}" for w in result.get("warnings", [])]
        else:
            errors.append(f"{path}: {result['message']}")

    reply = {
        "status": "success" if imported_files else "error",
        "imported_files": imported_files,
        "imported_objects": imported_objects,
        "count": len(imported_files),
        "errors": errors,
    }
    if not imported_files:
        reply["message"] = f"None of the {len(files)} files could be imported. " + " ".join(errors[:5])
    return checks.with_warnings(reply, warnings)


def _file_names(objects):
    """{object: a file name without extension that Windows, macOS and Linux accept, all different}"""
    names, used = {}, set()
    for obj in objects:
        name = base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", obj.name).rstrip(". ") or "object"
        number = 1
        while name.lower() in used:
            name = f"{base}_{number}"
            number += 1
        used.add(name.lower())
        names[obj] = name
    return names


def batch_export(object_names, directory, format="FBX", individual=True):
    """Export objects to files.

    Args:
        object_names: List of object names to export.
        directory: Output directory. It is created when it does not exist.
        format: Export format (e.g. "FBX", "OBJ", "GLTF", "GLB", "STL").
        individual: If True, export each object as a separate file.
                    If False, export all objects as a single file.

    Returns:
        Dict with list of exported filepaths. Files that exist are overwritten.
    """
    ext = f".{_format_name(format).lower()}"
    if io_handlers._EXTENSIONS.get(ext) not in {*io_handlers._EXPORTERS, "GLTF", "GLB"}:
        return {"status": "error", "message": f"Unsupported export format: '{format}'"}
    folder = io_handlers.full_path(checks.text("directory", directory))

    # Validate all object names
    objects = []
    errors = []
    for name in checks.unique("object_names", object_names):
        obj = bpy.data.objects.get(name)
        if obj is None:
            errors.append(f"Object '{name}' not found")
        else:
            objects.append(obj)

    if not objects:
        return {"status": "error", "message": "No valid objects found", "errors": errors}

    if individual:
        files = [(os.path.join(folder, name + ext), [obj.name]) for obj, name in _file_names(objects).items()]
    else:
        files = [(os.path.join(folder, "batch_export" + ext), [obj.name for obj in objects])]
    exported = []
    warnings = []
    replaced = False
    for path, names in files:
        result = io_handlers.export_object(names, path, _together=[obj.name for obj in objects])
        if result["status"] == "success":
            exported.append(result["saved_to"])
            warnings += result["warnings"]
            replaced = replaced or "replaced_existing" in result
            if not individual and "replaced_existing" in result:
                warnings.append(f"{path} was there already and is replaced: with individual=false the file always has this name. Use another "
                                "directory, or export_object() with a file name.")
        else:
            errors.append(f"{', '.join(names)}: {result['message']}" if individual else result["message"])

    if not exported:
        return {"status": "error", "message": "No file was written. " + " ".join(errors[:5]), "errors": errors}
    return {
        "status": "success",
        "exported_filepaths": exported,
        "count": len(exported),
        "warnings": warnings,
        "errors": errors,
        **({"replaced_existing": True} if replaced else {}),
    }


def set_first_material(obj, material):
    """Put the material in the first slot of the object. Returns sentences about what this does not cover or also changes."""
    notes = []
    if not obj.material_slots:
        obj.data.materials.append(material)
    elif obj.material_slots[0].link == 'OBJECT':
        obj.material_slots[0].material = material
        return notes
    else:
        obj.data.materials[0] = material
    if len(obj.material_slots) > 1:
        notes.append(f"'{obj.name}' has {len(obj.material_slots)} material slots. Only the first one changed; faces of the other "
                     "slots keep their material.")
    return notes


def shares_first_material(objects):
    """Sentence about objects that get the same material because they use the same mesh, or None."""
    data = {o.data for o in objects if o.material_slots and o.material_slots[0].link == 'DATA'}
    others = [o.name for o in bpy.data.objects if o.data in data and o not in objects and o.data is not None
              and (not o.material_slots or o.material_slots[0].link == 'DATA')]
    if others:
        return f"{export_utils._names(others)} changed too: they share the mesh of these objects."
    return None


def apply_material_to_all(material_name, object_names=None):
    """Apply a material to objects: it goes into the first material slot of each.

    Args:
        material_name: Name of the material to apply.
        object_names: List of object names. If None, applies to all mesh objects.

    Returns:
        Dict with count of objects affected.
    """
    material = bpy.data.materials.get(material_name)
    if material is None:
        return {"status": "error", "message": f"Material '{material_name}' not found"}

    errors = []
    if object_names is not None:
        targets = []
        for name in checks.unique("object_names", object_names):
            obj = bpy.data.objects.get(name)
            if obj is None:
                errors.append(f"Object '{name}' not found")
            elif obj.type != 'MESH':
                errors.append(f"Object '{name}' is not a mesh (type: {obj.type})")
            else:
                targets.append(obj)
    else:
        targets = [obj for obj in bpy.data.objects if obj.type == 'MESH']
    linked = [obj.name for obj in targets if obj.library or obj.data.library]
    if linked:
        errors.append(f"{export_utils._names(linked)}: linked from another .blend file, cannot be changed")
        targets = [obj for obj in targets if not (obj.library or obj.data.library)]
    if not targets:
        return {"status": "error", "message": "No object was changed. " + " ".join(errors or ["There are no mesh objects."]), "errors": errors}

    warnings = [note for obj in targets for note in set_first_material(obj, material)]
    if len(warnings) > 10:
        warnings = warnings[:10] + [f"{len(warnings) - 10} more objects have several material slots; only the first changed."]
    return checks.with_warnings({
        "status": "success",
        "material": material_name,
        "objects_affected": len(targets),
        "errors": errors,
    }, warnings + [shares_first_material(targets)])


HANDLERS = {
    "batch_render": batch_render,
    "render_turntable": render_turntable,
    "batch_import": batch_import,
    "batch_export": batch_export,
    "apply_material_to_all": apply_material_to_all,
}
