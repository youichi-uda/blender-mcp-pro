"""Handler for Blender scene query operations."""

import bpy

from . import checks
from .objects import dimensions_of, from_parent, rotation_of, world_matrix, world_size_of


def get_scene_info():
    """Return comprehensive information about the current Blender scene.

    Returns a dict containing:
        - name: scene name
        - frame_range: start, end, current frame and fps
        - render_engine: active render engine identifier
        - render_resolution: x, y and percentage scale
        - units: unit system, metres per Blender unit and the unit shown
        - objects: list of all objects with core properties
        - collections: list of all collections and their direct objects
        - materials: list of all material names
    """
    scene = bpy.context.scene

    # --- Frame / timing info ---
    frame_info = {
        "start": scene.frame_start,
        "end": scene.frame_end,
        "current": scene.frame_current,
        "fps": scene.render.fps,
    }
    if abs(scene.render.fps_base - 1) > 1e-6:       # 29.97 fps is 30 / 1.001
        frame_info["fps_base"] = scene.render.fps_base
        frame_info["effective_fps"] = scene.render.fps / scene.render.fps_base

    # --- Render info ---
    render_resolution = {
        "x": scene.render.resolution_x,
        "y": scene.render.resolution_y,
        "percentage": scene.render.resolution_percentage,
    }

    # --- Objects ---
    objects = []
    for obj in scene.objects:
        objects.append({
            "name": obj.name,
            "type": obj.type,
            "location": list(obj.location),
            "rotation": rotation_of(obj),
            "scale": list(obj.scale),
            "visible": obj.visible_get(),
            "parent": obj.parent.name if obj.parent else None,
        })

    # --- Collections ---
    collections = []
    for coll in bpy.data.collections:
        collections.append({
            "name": coll.name,
            "objects": [obj.name for obj in coll.objects],
        })

    # --- Materials ---
    materials = [mat.name for mat in bpy.data.materials]

    return {
        "name": scene.name,
        "frame_range": frame_info,
        "render_engine": scene.render.engine,
        "render_resolution": render_resolution,
        "units": {
            "system": scene.unit_settings.system,
            "scale_length": round(scene.unit_settings.scale_length, 6),
            "length_unit": scene.unit_settings.length_unit,
        },
        "objects": objects,
        "collections": collections,
        "materials": materials,
    }


def get_object_info(name):
    """Return detailed information about a specific object.

    Args:
        name: The name of the Blender object to inspect.

    Returns a dict with detailed properties, or a dict with an ``error`` key
    when the object cannot be found.
    """
    if not name:
        return {"error": "No object name provided."}

    obj = bpy.data.objects.get(name)
    if obj is None:
        return {
            "error": f"Object '{name}' not found. "
                     f"Available objects: {[o.name for o in bpy.data.objects]}"
        }

    info = {
        "name": obj.name,
        "type": obj.type,
        "location": list(obj.location),
        "rotation": rotation_of(obj),
        "scale": list(obj.scale),
        "dimensions": dimensions_of(obj),
        "parent": obj.parent.name if obj.parent else None,
        "children": [child.name for child in obj.children],
        "visible": obj.visible_get(),
        "hide_render": obj.hide_render,
        "world_location": list(world_matrix(obj).translation),
        "world_size": world_size_of(obj),
    }
    if obj.parent:
        info["location_from_parent"] = list(from_parent(obj).translation)

    # --- Modifiers ---
    info["modifiers"] = [
        {"name": mod.name, "type": mod.type}
        for mod in obj.modifiers
    ]

    # --- Materials ---
    info["materials"] = [
        slot.material.name if slot.material else None
        for slot in obj.material_slots
    ]

    # --- Constraints ---
    info["constraints"] = [
        {"name": con.name, "type": con.type}
        for con in obj.constraints
    ]

    # --- Mesh-specific data (vertex / edge / face counts) ---
    if obj.type == "MESH" and obj.data:
        obj.update_from_editmode()
        mesh = obj.data
        info["mesh"] = {
            "vertices": len(mesh.vertices),
            "edges": len(mesh.edges),
            "faces": len(mesh.polygons),
        }

    return info


def get_context_hints():
    """Analyze the current scene and return warnings, suggestions, and tips.

    Call this before starting work to understand the scene state and avoid
    common mistakes. Returns render engine limitations, object issues,
    and actionable suggestions.
    """
    scene = bpy.context.scene
    engine = scene.render.engine
    warnings = []
    suggestions = []
    info = {}

    # --- Render engine info ---
    legacy_eevee = engine == "BLENDER_EEVEE" and bpy.app.version < (4, 2)
    eevee = {
        "name": "EEVEE",
        "supports": ["screen-space ray tracing", "displacement", "volume rendering", "ambient occlusion"],
        "limitations": [
            "No true caustics — use Cycles for glass with caustic patterns",
            "SSS is approximated — may look different from Cycles",
            "Transparency depends on the render method of the material (surface_render_method: DITHERED or BLENDED)",
            "Shadow quality limited compared to Cycles",
        ],
        "notes": "Real-time engine. Fast preview, good for stylized work.",
    }
    engine_notes = {
        "CYCLES": {
            "name": "Cycles",
            "supports": ["ray-traced reflections", "caustics", "true SSS", "displacement", "volume rendering"],
            "notes": "Full path tracer. Slower but physically accurate.",
        },
        "BLENDER_EEVEE_NEXT": eevee,
        "BLENDER_EEVEE": eevee if not legacy_eevee else {
            "name": "EEVEE (Legacy)",
            "supports": ["screen-space reflections", "bloom", "ambient occlusion"],
            "limitations": [
                "No true caustics",
                "SSS is approximated",
                "Transparency requires blend mode: ALPHA_HASHED or ALPHA_BLEND",
            ],
            "notes": "Legacy EEVEE. Consider upgrading to EEVEE Next (Blender 4.2+).",
        },
        "BLENDER_WORKBENCH": {
            "name": "Workbench",
            "limitations": ["No PBR materials", "No volumetrics", "For modeling preview only"],
            "notes": "Not suitable for final renders.",
        },
    }
    info["render_engine"] = engine_notes.get(engine, {"name": engine})

    # --- Object issues ---
    object_warnings = []
    for obj in scene.objects:
        issues = []

        # Unapplied transforms
        s = obj.scale
        if abs(s.x - 1) > 0.001 or abs(s.y - 1) > 0.001 or abs(s.z - 1) > 0.001:
            issues.append(f"unapplied scale ({s.x:.2f}, {s.y:.2f}, {s.z:.2f})")

        # Negative scale
        if s.x < 0 or s.y < 0 or s.z < 0:
            issues.append("negative scale (normals may be flipped)")

        # Mesh without materials
        if obj.type == 'MESH' and len(obj.material_slots) == 0:
            issues.append("no material assigned")

        # Mesh without UV
        if obj.type == 'MESH' and obj.data and len(obj.data.uv_layers) == 0:
            mesh_verts = len(obj.data.vertices)
            if mesh_verts > 3:  # Skip trivial meshes
                issues.append("no UV map")

        if issues:
            object_warnings.append({
                "object": obj.name,
                "type": obj.type,
                "issues": issues,
            })

    if object_warnings:
        warnings.extend(object_warnings)

    # --- Scene-level suggestions ---
    units = scene.unit_settings
    if units.system != 'NONE' and abs(units.scale_length - 1) > 1e-6:
        suggestions.append(
            f"Unit Scale is {units.scale_length:g}: one Blender unit is {units.scale_length:g} m. All tools take Blender units, "
            f"so 2 m is {2 / units.scale_length:g}.")
    mesh_objects = [o for o in scene.objects if o.type == 'MESH']
    light_objects = [o for o in scene.objects if o.type == 'LIGHT']
    camera_objects = [o for o in scene.objects if o.type == 'CAMERA']

    if not light_objects:
        suggestions.append("No lights in scene. Use create_three_point_lighting() or create_light() for illumination.")

    if not camera_objects:
        suggestions.append("No camera in scene. Add one with create_camera() before rendering.")
    elif scene.camera is None:
        suggestions.append("No active camera set. Use set_active_camera() to assign one.")

    # Materials using Cycles-only features in EEVEE
    if legacy_eevee:
        for mat in bpy.data.materials:
            if not mat.use_nodes or not mat.node_tree:
                continue
            for node in mat.node_tree.nodes:
                if node.type == 'DISPLACEMENT' or node.type == 'VECTOR_DISPLACEMENT':
                    suggestions.append(
                        f"Material '{mat.name}' uses displacement nodes — "
                        "these only work in Cycles. Switch render engine or use bump instead."
                    )
                    break

    # High sample count warning
    if engine == 'CYCLES' and hasattr(scene, 'cycles'):
        if scene.cycles.samples > 512:
            suggestions.append(
                f"Cycles samples set to {scene.cycles.samples}. "
                "For preview, 64-128 samples with denoising is usually sufficient."
            )

    # Unused data blocks
    unused_materials = sum(1 for m in bpy.data.materials if m.users == 0)
    unused_images = sum(1 for i in bpy.data.images if i.users == 0)
    if unused_materials + unused_images > 5:
        suggestions.append(
            f"{unused_materials} unused materials and {unused_images} unused images. "
            "Use cleanup_scene() to purge orphan data."
        )

    return {
        "status": "success",
        "render_engine": info["render_engine"],
        "scene_stats": {
            "mesh_objects": len(mesh_objects),
            "lights": len(light_objects),
            "cameras": len(camera_objects),
            "materials": len(bpy.data.materials),
        },
        "object_warnings": warnings,
        "suggestions": suggestions,
        "warning_count": len(warnings),
        "suggestion_count": len(suggestions),
    }


def _absolute(path):
    import os

    checks.text("path", path)
    path = os.path.expanduser(path)
    if path.startswith("//") and not bpy.data.filepath:
        raise ValueError(f"{path} is relative to the open .blend file, which is not saved yet. Give a full path.")
    return os.path.abspath(bpy.path.abspath(path))


def _unsaved_images():
    """Names of images that were painted or baked and are neither saved nor packed since. A .blend file does not keep that."""
    return [i.name for i in bpy.data.images if i.is_dirty and i.users and i.type not in {'RENDER_RESULT', 'COMPOSITING'}]


def _unused_note():
    """None, or the sentence that names materials and actions that a .blend file leaves out because nothing uses them."""
    def untouched(mat):     # the start scene: the brush material of Grease Pencil, and the grey one once the cube is gone
        if mat.is_grease_pencil:
            return mat.name == "Dots Stroke"
        shader = mat.node_tree and mat.node_tree.nodes.get("Principled BSDF")
        return mat.name == "Material" and shader and len(mat.node_tree.nodes) == 2 and not shader.inputs["Base Color"].is_linked \
            and checks.same(list(shader.inputs["Base Color"].default_value)[:3], [0.8] * 3)

    names = [i.name for i in [*bpy.data.materials, *bpy.data.actions]
             if not i.users and not i.library and not (isinstance(i, bpy.types.Material) and untouched(i))]
    if not names:
        return None
    more = f" and {len(names) - 10} more" if len(names) > 10 else ""
    return (f"Not in the file, because nothing uses them: {', '.join(map(repr, names[:10]))}{more} (materials and actions). To keep one, "
            "assign it, or set its use_fake_user = True with execute_python, and save again.")


def save_blend_copy(path, overwrite=False):
    """Save a copy of the open file to `path`; the open file and its path stay as they are."""
    import os

    path = _absolute(path)
    if not path.lower().endswith(".blend"):
        raise ValueError(f"path must end with .blend: {path}")
    if os.path.isdir(path):     # Blender 4.2 would put the file in the place of an empty folder
        raise ValueError(f"path is a folder: {path}")
    if os.path.exists(path) and not overwrite:
        raise ValueError(f"File already exists (pass overwrite=True to replace it): {path}")
    own = os.path.exists(path) and os.path.exists(bpy.data.filepath) and os.path.samefile(path, bpy.data.filepath)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=path, copy=True, check_existing=False)
    if not os.path.isfile(path):
        raise RuntimeError(f"Blender reported success but no file was written: {path}")
    images = _unsaved_images()
    return checks.with_warnings({
        "saved": path,
        "size_bytes": os.path.getsize(path),
        "current_file": bpy.data.filepath,
        "current_file_dirty": bpy.data.is_dirty,
    }, [own and "This is the path of the open file itself: the file on disk was replaced by the current state.",
        images and f"The file does not have the changes of these images, which are only in memory: {', '.join(images)}. "
                   "Save or pack them (image.save(), image.pack()) and save the copy again.",
        _unused_note()])


def open_blend(path, discard_unsaved=False):
    """Open a .blend file, replacing the current one. Refuses if unsaved changes would be lost."""
    import os

    path = _absolute(path)
    if not os.path.isfile(path):
        raise ValueError(f"File not found: {path}")
    if not path.lower().endswith(".blend"):
        raise ValueError(f"Not a .blend file: {path}")
    images = _unsaved_images()
    if (bpy.data.is_dirty or images) and not discard_unsaved:
        raise RuntimeError(
            ("The current file has unsaved changes. Save it (or save_blend_copy), " if bpy.data.is_dirty else "")
            + (f"These images have unsaved changes, which a .blend file does not keep: {', '.join(images)}. Save or pack them "
               "first (image.save(), or image.pack() and save the .blend), " if images else "")
            + "or pass discard_unsaved=True to drop them.")
    bpy.ops.wm.open_mainfile(filepath=path, load_ui=False)
    scene = bpy.context.scene
    count = len(bpy.data.objects)
    saved_by, this = tuple(bpy.data.version)[:2], bpy.app.version[:2]
    return checks.with_warnings({
        "opened": bpy.data.filepath,
        "scene": scene.name if scene else None,
        "object_count": count,
        "objects": [o.name for o in list(bpy.data.objects)[:50]],
    }, [count > 50 and f"objects lists the first 50 of {count}.",
        saved_by > this and f"The file was saved by a newer Blender ({saved_by[0]}.{saved_by[1]}) than this one ({this[0]}.{this[1]}): what this one "
                            "does not know is lost, and saving over the file loses it for good. Save under another name."])


HANDLERS = {
    "get_scene_info": get_scene_info,
    "get_object_info": get_object_info,
    "get_context_hints": get_context_hints,
    "save_blend_copy": save_blend_copy,
    "open_blend": open_blend,
}
