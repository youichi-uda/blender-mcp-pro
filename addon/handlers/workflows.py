"""Blender addon handler for high-level workflow tools.

These tools encapsulate multi-step operations into single commands,
reducing the chance of AI agent errors.
"""

import math

import bpy
import mathutils

from . import batch, checks, export_files, export_utils, framing, io_handlers, render


# ============================================================
# PBR Material Presets
# ============================================================

_PBR_PRESETS = {
    "glass": {
        "base_color": (1.0, 1.0, 1.0, 1.0),
        "metallic": 0.0,
        "roughness": 0.0,
        "transmission_weight": 1.0,
        "ior": 1.45,
    },
    "colored_glass": {
        "base_color": (0.2, 0.5, 0.8, 1.0),
        "metallic": 0.0,
        "roughness": 0.0,
        "transmission_weight": 1.0,
        "ior": 1.45,
    },
    "metal": {
        "base_color": (0.8, 0.8, 0.8, 1.0),
        "metallic": 1.0,
        "roughness": 0.3,
    },
    "brushed_metal": {
        "base_color": (0.7, 0.7, 0.7, 1.0),
        "metallic": 1.0,
        "roughness": 0.45,
        "anisotropic": 0.5,
    },
    "gold": {
        "base_color": (1.0, 0.766, 0.336, 1.0),
        "metallic": 1.0,
        "roughness": 0.2,
    },
    "copper": {
        "base_color": (0.955, 0.637, 0.538, 1.0),
        "metallic": 1.0,
        "roughness": 0.25,
    },
    "wood": {
        "base_color": (0.4, 0.24, 0.1, 1.0),
        "metallic": 0.0,
        "roughness": 0.7,
    },
    "plastic": {
        "base_color": (0.8, 0.1, 0.1, 1.0),
        "metallic": 0.0,
        "roughness": 0.35,
        "specular_ior_level": 0.5,
    },
    "rubber": {
        "base_color": (0.05, 0.05, 0.05, 1.0),
        "metallic": 0.0,
        "roughness": 0.9,
    },
    "ceramic": {
        "base_color": (0.95, 0.93, 0.88, 1.0),
        "metallic": 0.0,
        "roughness": 0.15,
        "coat_weight": 1.0,
        "coat_roughness": 0.05,
    },
    "fabric": {
        "base_color": (0.3, 0.15, 0.45, 1.0),
        "metallic": 0.0,
        "roughness": 0.85,
        "sheen_weight": 0.8,
        "sheen_roughness": 0.5,
    },
    "skin": {
        "base_color": (0.8, 0.56, 0.45, 1.0),
        "metallic": 0.0,
        "roughness": 0.5,
        "subsurface_weight": 0.3,
        "subsurface_radius": (1.0, 0.2, 0.1),
    },
    "water": {
        "base_color": (0.8, 0.9, 1.0, 1.0),
        "metallic": 0.0,
        "roughness": 0.0,
        "transmission_weight": 1.0,
        "ior": 1.333,
    },
    "neon": {
        "base_color": (0.0, 1.0, 0.5, 1.0),
        "metallic": 0.0,
        "roughness": 0.5,
        "emission_color": (0.0, 1.0, 0.5, 1.0),
        "emission_strength": 10.0,
    },
    "concrete": {
        "base_color": (0.5, 0.48, 0.45, 1.0),
        "metallic": 0.0,
        "roughness": 0.9,
    },
    "mirror": {
        "base_color": (1.0, 1.0, 1.0, 1.0),
        "metallic": 1.0,
        "roughness": 0.0,
    },
}


def create_pbr_material(preset, name=None, base_color=None, object_name=None):
    """Create a PBR material from a named preset and optionally assign it.

    Presets: glass, colored_glass, metal, brushed_metal, gold, copper,
    wood, plastic, rubber, ceramic, fabric, skin, water, neon, concrete, mirror.

    Args:
        preset: Preset name.
        name: Material name (defaults to preset name).
        base_color: Override base color [r, g, b] or [r, g, b, a] (0.0-1.0). Neon also glows in it.
        object_name: If provided, put the material in the first slot of this object.
    """
    if preset not in _PBR_PRESETS:
        return {
            "status": "error",
            "message": f"Unknown preset '{preset}'",
            "available_presets": sorted(_PBR_PRESETS.keys()),
        }

    params = dict(_PBR_PRESETS[preset])
    if name is not None:
        checks.text("name", name)
    if base_color is not None:
        params["base_color"] = tuple(checks.color("base_color", base_color))
        if "emission_color" in params:
            params["emission_color"] = params["base_color"]
    obj = None
    if object_name is not None:
        obj = checks.find_object(object_name)
        if not hasattr(obj.data, "materials"):
            raise ValueError(f"Object '{object_name}' is a {obj.type} and cannot have materials.")

    mat_name = name or f"{preset.replace('_', ' ').title()}"
    mat = bpy.data.materials.new(name=mat_name)
    mat.use_nodes = True

    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf is None:
        bpy.data.materials.remove(mat)
        return {"status": "error", "message": "Could not find Principled BSDF node"}

    # Map param names to Blender 4.x input names
    input_map = {
        "base_color": "Base Color",
        "metallic": "Metallic",
        "roughness": "Roughness",
        "specular_ior_level": "Specular IOR Level",
        "transmission_weight": "Transmission Weight",
        "ior": "IOR",
        "subsurface_weight": "Subsurface Weight",
        "subsurface_radius": "Subsurface Radius",
        "coat_weight": "Coat Weight",
        "coat_roughness": "Coat Roughness",
        "sheen_weight": "Sheen Weight",
        "sheen_roughness": "Sheen Roughness",
        "anisotropic": "Anisotropic",
        "emission_color": "Emission Color",
        "emission_strength": "Emission Strength",
        "alpha": "Alpha",
        "normal_strength": "Normal",
    }

    # Blender 3.x fallback names
    fallback_map = {
        "Transmission Weight": "Transmission",
        "Specular IOR Level": "Specular",
        "Subsurface Weight": "Subsurface",
        "Coat Weight": "Clearcoat",
        "Coat Roughness": "Clearcoat Roughness",
        "Sheen Weight": "Sheen",
        "Emission Color": "Emission",
    }

    applied, warnings = [], []
    for key, value in params.items():
        socket = bsdf.inputs.get(input_map[key]) or bsdf.inputs.get(fallback_map.get(input_map[key], ""))
        if socket is None:
            warnings.append(f"{key} was left out: the Principled BSDF of this version of Blender does not have it.")
            continue
        checks.assign(socket, "default_value", value, key, warnings)
        applied.append(key)

    # Glass and water: EEVEE needs settings to show what is behind them
    if params.get("transmission_weight", 0) > 0:
        if not hasattr(mat, "surface_render_method") and hasattr(mat, "blend_method"):
            mat.blend_method = 'HASHED'
        warnings.append(render.show_behind(mat))

    result = {
        "status": "success",
        "material_name": mat.name,
        "preset": preset,
        "params_applied": applied,
    }

    # Optionally assign to object
    if obj is not None:
        warnings += batch.set_first_material(obj, mat) + [batch.shares_first_material([obj])]
        result["assigned_to"] = object_name

    return checks.with_warnings(result, warnings)


# ============================================================
# Studio Render Setup
# ============================================================

def setup_studio_render(
    subject_name=None,
    style="PRODUCT",
    resolution_x=1920,
    resolution_y=1080,
    samples=128,
    transparent_background=False,
):
    """Set up a complete studio render environment in one command.

    Creates three-point lighting, positions the camera so that all of the subject
    is in the picture, configures Cycles render.

    style:
    - PRODUCT: Clean product shot (soft key, fill, rim + ground plane)
    - PORTRAIT: Character/portrait (warmer key, larger fill)
    - DRAMATIC: High contrast (strong key, minimal fill, colored rim)

    Args:
        subject_name: Object to focus on. If None, uses scene center.
        style: Lighting/camera style preset.
        resolution_x/y: Render resolution.
        samples: Render samples.
        transparent_background: If True, render with transparent background.
    """
    scene = bpy.context.scene
    frame = render.Frame(resolution_x, resolution_y, samples)
    style = checks.text("style", style).strip().upper()

    # Determine subject position and size
    if subject_name is not None:
        subject = bpy.data.objects.get(subject_name)
        if subject is None:
            return {"status": "error", "message": f"Object '{subject_name}' not found"}
        corners = framing.world_corners(subject)
        center, dims = framing.center_and_size(corners)
    else:
        center = mathutils.Vector((0, 0, 0))
        dims = mathutils.Vector((2, 2, 0))
        corners = []
        subject = None
    max_dim = max(dims)
    dist = max_dim * 3.0
    earlier = [obj.name for obj in scene.objects if obj.type == 'LIGHT' and obj.name.startswith("Studio_")]
    left = [obj for obj in scene.objects if obj.type in ('CAMERA', 'MESH') and obj.name.startswith(("Studio_Camera", "Studio_Ground"))]

    # Style parameters
    styles = {
        "PRODUCT": {
            "key_energy": 800, "fill_energy": 300, "rim_energy": 500,
            "key_color": (1.0, 0.97, 0.95), "rim_color": (0.95, 0.97, 1.0),
            "camera_fov": 50, "camera_height_mult": 0.5,
        },
        "PORTRAIT": {
            "key_energy": 600, "fill_energy": 400, "rim_energy": 300,
            "key_color": (1.0, 0.95, 0.9), "rim_color": (0.9, 0.95, 1.0),
            "camera_fov": 85, "camera_height_mult": 0.8,
        },
        "DRAMATIC": {
            "key_energy": 1200, "fill_energy": 100, "rim_energy": 800,
            "key_color": (1.0, 0.9, 0.8), "rim_color": (0.4, 0.6, 1.0),
            "camera_fov": 35, "camera_height_mult": 0.3,
        },
    }

    if style not in styles:
        return {"status": "error", "message": f"Unknown style '{style}'. Valid: {list(styles.keys())}"}

    s = styles[style]
    warnings = []
    if earlier:
        warnings.append(f"Lights of an earlier call are still in the scene and add to the new ones: {export_utils._names(earlier)}. "
                        "Delete them if you want only the new setup.")
    floor = None
    if style == "PRODUCT":
        floor = framing.floor_under(subject, corners or [center - dims / 2, center + dims / 2])
        if floor:
            warnings.append(f"The subject already stands on '{floor.name}', so no ground was added.")
            if transparent_background and not floor.is_shadow_catcher and (subject or floor in left):     # else it can be the subject
                warnings.append(f"'{floor.name}' is in the picture. For a cut-out hide it in renders, or make it a shadow catcher (is_shadow_catcher).")
            elif floor.is_shadow_catcher and not transparent_background:
                warnings.append(f"'{floor.name}' is a shadow catcher: only shadows show on it.")
    others = [obj.name for obj in left if obj != floor]
    if others:
        warnings.append(f"Also left from an earlier call: {export_utils._names(others)}. Delete what you do not need; the new camera is the active one.")
    if subject_name is not None and not 1 <= max_dim <= 4:
        warnings.append(f"The lights have the energy for a subject of about 2 m, and this one is {max_dim:.3g} m. For the same brightness "
                        f"multiply the energy of the three lights by {(max_dim / 2) ** 2:.3g}.")
    if subject_name is not None:
        warnings.append(framing.hidden_note(subject))
    markers = [str(marker.frame) for marker, _camera in render.camera_markers(scene)]
    if markers:
        warnings.append(f"Timeline markers (frame {', '.join(markers[:10])}) switch to other cameras. Remove their cameras to render "
                        "with the studio camera.")
    created_objects = []

    # --- Create lights ---
    # Key light (45 degrees front-right, elevated)
    key_angle = math.radians(45)
    key_loc = (
        center.x + dist * 0.8 * math.cos(key_angle),
        center.y - dist * 0.8 * math.sin(key_angle),
        center.z + max_dim * 1.5,
    )
    key_data = bpy.data.lights.new("Studio_Key", 'AREA')
    key_data.energy = s["key_energy"]
    key_data.color = s["key_color"]
    key_data.size = max_dim * 1.0
    key_obj = bpy.data.objects.new("Studio_Key", key_data)
    scene.collection.objects.link(key_obj)
    key_obj.location = key_loc
    direction = center - mathutils.Vector(key_loc)
    key_obj.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()
    created_objects.append(key_obj.name)

    # Fill light (opposite side, lower energy)
    fill_angle = math.radians(-60)
    fill_loc = (
        center.x + dist * 0.6 * math.cos(fill_angle),
        center.y - dist * 0.6 * math.sin(fill_angle),
        center.z + max_dim * 0.5,
    )
    fill_data = bpy.data.lights.new("Studio_Fill", 'AREA')
    fill_data.energy = s["fill_energy"]
    fill_data.size = max_dim * 1.5
    fill_obj = bpy.data.objects.new("Studio_Fill", fill_data)
    scene.collection.objects.link(fill_obj)
    fill_obj.location = fill_loc
    direction = center - mathutils.Vector(fill_loc)
    fill_obj.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()
    created_objects.append(fill_obj.name)

    # Rim light (behind, elevated)
    rim_loc = (
        center.x - dist * 0.5,
        center.y + dist * 0.3,
        center.z + max_dim * 2.0,
    )
    rim_data = bpy.data.lights.new("Studio_Rim", 'AREA')
    rim_data.energy = s["rim_energy"]
    rim_data.color = s["rim_color"]
    rim_data.size = max_dim * 0.8
    rim_obj = bpy.data.objects.new("Studio_Rim", rim_data)
    scene.collection.objects.link(rim_obj)
    rim_obj.location = rim_loc
    direction = center - mathutils.Vector(rim_loc)
    rim_obj.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()
    created_objects.append(rim_obj.name)

    # --- Create camera ---
    cam_data = bpy.data.cameras.new("Studio_Camera")
    cam_data.lens = s["camera_fov"]
    cam_data.clip_end = 1000
    framing.set_clipping(cam_data, max_dim, dist)
    cam_obj = bpy.data.objects.new("Studio_Camera", cam_data)
    scene.collection.objects.link(cam_obj)

    # --- Render settings --- (the resolution decides what the camera sees)
    frame.engine = "CYCLES"
    frame.apply(scene)
    scene.cycles.use_denoising = True
    scene.render.film_transparent = bool(transparent_background)
    device, note = _use_gpu(scene)

    cam_angle = math.radians(30)
    cam_offset = mathutils.Vector((dist * math.cos(cam_angle), -dist * math.sin(cam_angle), max_dim * s["camera_height_mult"]))
    framing.look_at(cam_obj, center + cam_offset, center)
    while corners and not framing.sees_all(scene, cam_obj, corners) and cam_offset.length < max_dim * 1000:
        cam_offset *= 1.05
        framing.look_at(cam_obj, center + cam_offset, center)
    framing.set_clipping(cam_data, max_dim, cam_offset.length)

    # Add Track To constraint for stable framing (it aims at the origin of the subject)
    if subject_name is not None and (subject.matrix_world.translation - center).length < 0.01 * max_dim:
        track = cam_obj.constraints.new(type='TRACK_TO')
        track.target = subject
        track.track_axis = 'TRACK_NEGATIVE_Z'
        track.up_axis = 'UP_Y'

    scene.camera = cam_obj
    created_objects.append(cam_obj.name)
    if subject_name is not None:
        warnings.append(framing.view_note(cam_obj, subject, corners))

    # --- Ground plane (PRODUCT style only) ---
    if style == "PRODUCT" and floor is None:
        half = max_dim * 5
        # A hair lower than the subject: two faces at the same height render black in Cycles
        height = center.z - dims.z / 2 - max_dim * 1e-4 * (1 + len(left))
        hidden = [] if transparent_background else framing.under_ground(
            center, half, height, max_dim, {*left, *([subject, *subject.children_recursive] if subject else [])})
        mesh = bpy.data.meshes.new("Studio_Ground")
        mesh.from_pydata([(-half, -half, 0), (half, -half, 0), (half, half, 0), (-half, half, 0)], [], [(0, 1, 2, 3)])
        for loop, uv in zip(mesh.uv_layers.new(name="UVMap").data, ((0, 0), (1, 0), (1, 1), (0, 1))):
            loop.uv = uv
        ground = bpy.data.objects.new("Studio_Ground", mesh)
        scene.collection.objects.link(ground)
        ground.location = (center.x, center.y, height)
        if hidden:
            warnings.append(f"The new ground '{ground.name}' lies over {export_utils._names(hidden)}, which the picture shows in part or not at all. If the scene has a ground "
                            f"of its own, delete '{ground.name}' or hide it in renders.")
        ground.is_shadow_catcher = bool(transparent_background)
        # White matte material
        ground_mat = bpy.data.materials.new("Studio_Ground_Mat")
        ground_mat.use_nodes = True
        bsdf = ground_mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.9, 0.9, 0.9, 1.0)
            bsdf.inputs["Roughness"].default_value = 0.8
        ground.data.materials.append(ground_mat)
        created_objects.append(ground.name)

    return checks.with_warnings({
        "status": "success",
        "style": style,
        "subject": subject_name,
        "created_objects": created_objects,
        "render_engine": "CYCLES",
        "resolution": f"{scene.render.resolution_x}x{scene.render.resolution_y}",
        "samples": frame.samples,
        "transparent_background": transparent_background,
        "device": device,
    }, warnings + frame.warnings + [note])


def _use_gpu(scene):
    """Render on the GPU when there is one. Returns (device, what changed in the preferences or None).

    The choice in Edit > Preferences > System stays. Only when there is none, or
    this computer has no device for it, the first type that works is set.
    """
    addon = bpy.context.preferences.addons.get('cycles')
    if addon is None:
        return scene.cycles.device, None
    cycles = addon.preferences

    def gpus(kind):
        try:
            return [d for d in cycles.get_devices_for_type(kind) if d.type == kind]
        except (AttributeError, TypeError, ValueError):     # not in this version or on this system
            return []

    chosen = cycles.compute_device_type
    if chosen != 'NONE' and gpus(chosen):
        scene.cycles.device = 'GPU' if any(d.use for d in gpus(chosen)) else 'CPU'
        return scene.cycles.device, None
    for kind in ('CUDA', 'OPTIX', 'HIP', 'METAL', 'ONEAPI'):
        if gpus(kind):
            cycles.compute_device_type = kind
            scene.cycles.device = 'GPU'
            return 'GPU', f"Set the Cycles render device in the preferences from {chosen} to {kind}, because this computer has one."
    scene.cycles.device = 'CPU'
    return 'CPU', None


# ============================================================
# Export Preparation
# ============================================================

def prepare_for_export(
    object_names=None,
    format="FBX",
    apply_transforms=True,
    triangulate=None,
    check_issues=True,
):
    """Prepare objects for game engine export.

    Performs common pre-export operations in one step:
    1. Apply transforms (location/rotation/scale). Objects that share a mesh
       get their own copy of it first.
    2. Triangulate mesh (for game engines)
    3. Check for common issues (modifiers, missing UVs, flipped normals,
       procedural textures, actions the export leaves out, ...)

    The changes are all or nothing: on an error the scene is put back and the
    reply has status "error".

    Args:
        object_names: List of object names. None = all mesh objects of the current view layer.
        format: Target format — FBX, GLTF, OBJ, USD. Adjusts checks accordingly.
        apply_transforms: Apply location/rotation/scale.
        triangulate: Add triangulate modifier. None = auto (True for FBX/GLTF, False for USD/OBJ).
            Meshes with shape keys never get one: the exporters drop shape keys
            from a mesh that has a modifier.
        check_issues: Run pre-export validation.
    """
    bpy.context.view_layer.update()     # objects linked a moment ago are missing without this
    layer_objects = bpy.context.view_layer.objects
    format = checks.text("format", format).strip().lstrip(".").upper()
    if format not in {"GLTF", "GLB", *io_handlers._EXPORTERS}:
        return {"status": "error", "message": f"Unsupported export format: {format}. Use one of GLB, GLTF, "
                                              f"{', '.join(io_handlers._EXPORTERS)}."}
    errors = []
    if object_names is not None:        # an empty list must not mean all objects
        targets = []
        for name in checks.unique("object_names", object_names):
            obj = bpy.data.objects.get(name)
            if obj is None:
                errors.append(f"Object '{name}' not found")
            elif name not in layer_objects:
                errors.append(f"Object '{name}' is not in the current view layer (other scene or excluded collection)")
            else:
                targets.append(obj)
    else:
        targets = [obj for obj in layer_objects if obj.type == 'MESH']

    if not targets:
        return {"status": "error", "message": " ".join(errors) or "No mesh objects found", "errors": errors}

    if triangulate is None:
        triangulate = format in ("FBX", "GLTF", "GLB")

    actions_taken = []
    warnings = []

    # 1. Apply transforms
    transforms = None
    if apply_transforms:
        try:
            transforms = export_utils.apply_transforms(targets)
        except export_utils.TransformError as e:
            return {"status": "error", "message": f"{e} Nothing was changed.", "format": format, "errors": errors}
        for name in transforms.applied:
            actions_taken.append(f"Applied transforms on '{name}'")
        warnings += transforms.warnings()
        if transforms.skipped:
            actions_taken.append(f"Left the transforms of {export_utils._names(transforms.skipped)} as they are "
                                 "(lights, cameras, volumes and collection instances have no geometry to apply them to)")
        if transforms.unshared:
            actions_taken.append(
                f"Gave {export_utils._names(transforms.unshared)} an own copy of the mesh "
                "(it was shared with other objects). Use apply_transforms=False to keep shared meshes")

    # 2. Triangulate
    added, reused = [], []
    try:
        for obj in targets:
            if not triangulate or obj.type != 'MESH':
                continue
            triangles = all(len(p.vertices) == 3 for p in obj.data.polygons) and not export_utils.live_modifiers(obj)
            old = next((m for m in obj.modifiers if export_utils.is_export_triangulate(m)), None)
            if export_utils.has_shape_keys(obj):
                if old and (old.show_viewport or old.show_render):      # added before the mesh got its keys
                    reused.append((obj, old, obj.modifiers.find(old.name), old.show_viewport, old.show_render))
                    old.show_viewport = old.show_render = False
                    actions_taken.append(f"Switched off triangulate modifier '{old.name}' on '{obj.name}' to keep its shape keys")
                if format == "FBX" and not triangles:
                    warnings.append(f"'{obj.name}' has shape keys, so no triangulate modifier was added "
                                    "(FBX export would drop the shape keys). It keeps its quads/ngons")
                continue
            if triangles:
                continue
            if old:     # from an earlier call: it must be on, and the last modifier
                index = obj.modifiers.find(old.name)
                reused.append((obj, old, index, old.show_viewport, old.show_render))
                old.show_viewport = old.show_render = True
                obj.modifiers.move(index, len(obj.modifiers) - 1)
                continue
            mod = obj.modifiers.new("Export_Triangulate", 'TRIANGULATE')
            added.append((obj, mod))
            mod.quad_method = 'BEAUTY'
            mod.ngon_method = 'BEAUTY'
            actions_taken.append(f"Added triangulate modifier to '{obj.name}'")
    except Exception as e:
        message = f"Could not triangulate '{obj.name}': {e}. Nothing was changed."
        for other, mod in added:
            other.modifiers.remove(mod)
        for other, mod, index, viewport, render in reused:
            mod.show_viewport, mod.show_render = viewport, render
            other.modifiers.move(other.modifiers.find(mod.name), index)
        if transforms:
            transforms.rollback()
        return {"status": "error", "message": message, "format": format, "errors": errors}
    if transforms:
        transforms.commit()

    # 3. Check issues (read-only)
    if check_issues:
        try:
            warnings += _export_warnings(targets, format, whole_scene=object_names is None)
        except Exception as e:      # the objects are ready; a failed check must not hide that
            warnings.append(f"The export checks stopped early: {type(e).__name__}: {e}")

    return {
        "status": "success",
        "format": format,
        "objects_processed": [obj.name for obj in targets],
        "actions_taken": actions_taken,
        "warnings": warnings,
        "errors": errors,
        "hint": "Run export_object() or export_scene() to complete the export" if not warnings else "Review warnings before exporting",
    }


def _export_warnings(targets, format, whole_scene=False):
    """Read-only pre-export checks. Returns a list of messages. whole_scene: the rigs and parents of the targets go into the file too."""
    warnings = []
    gltf = format in ("GLTF", "GLB")
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()

    for obj in targets:
        if obj.type != 'MESH':
            continue
        mesh = obj.data

        # Missing UV maps
        if len(mesh.uv_layers) == 0:
            warnings.append(f"'{obj.name}' has no UV map — textures will not display correctly")

        # Unapplied modifiers
        unapplied = [m.name for m in obj.modifiers if m.type != 'ARMATURE' and not export_utils.is_export_triangulate(m)]
        if unapplied:
            message = f"'{obj.name}' has unapplied modifiers: {', '.join(unapplied)}. "
            if gltf and export_utils.has_shape_keys(obj):
                message += "It also has shape keys, so glTF export leaves these modifiers out to keep the shape keys"
            elif format == "FBX" and export_utils.has_shape_keys(obj):
                message += "It also has shape keys, which an FBX export drops when it applies modifiers"
            else:
                message += "export_object() and export_scene() apply them in the file"
            warnings.append(message)
            for mod in obj.modifiers if format in ("GLTF", "GLB", "FBX", "OBJ") else ():     # USD uses render levels
                if mod.type == 'SUBSURF' and mod.show_viewport and mod.levels != mod.render_levels:
                    warnings.append(f"'{obj.name}' {mod.name}: the export uses the viewport level ({mod.levels}), "
                                    f"not the render level ({mod.render_levels})")

        # Negative scale (flipped normals)
        if any(s < 0 for s in obj.scale):
            warnings.append(f"'{obj.name}' has negative scale — normals may be flipped")

        # Flipped normals, measured on the mesh as it will be exported
        base_only = gltf and export_utils.has_shape_keys(obj)   # glTF leaves its modifiers out
        evaluated = obj.evaluated_get(depsgraph)
        try:
            inward, faces, mixed = export_utils.flipped_normals(mesh if base_only else evaluated.to_mesh())
        except Exception as e:
            warnings.append(f"'{obj.name}': the normals could not be checked ({e})")
            inward = mixed = 0
        finally:
            evaluated.to_mesh_clear()
        fix = "Recalculate Outside fixes it (Edit Mode, select all, bpy.ops.mesh.normals_make_consistent(inside=False))"
        if inward:
            warnings.append(f"'{obj.name}' has flipped normals: {inward} of {faces} faces point inward and will look "
                            f"inside out or disappear in an engine. {fix}. Ignore this for a room or sky dome")
        if mixed:
            warnings.append(f"'{obj.name}' has mixed normals: neighbouring faces point in opposite directions "
                            f"along {mixed} edge(s). {fix}")

        # Very high poly count
        vert_count = len(mesh.vertices)
        if vert_count > 100000:
            warnings.append(f"'{obj.name}' has {vert_count:,} vertices — consider decimation for real-time use")

        for mat in dict.fromkeys(slot.material for slot in obj.material_slots if slot.material):
            # GLTF specific
            if gltf and mat.node_tree and any(node.type == 'GROUP' for node in mat.node_tree.nodes):
                warnings.append(f"'{obj.name}' material uses node groups — may not export to GLTF correctly")

        # glTF keeps the four strongest bones of a vertex
        bones = {b.name for m in obj.modifiers if m.type == 'ARMATURE' and m.object and m.object.type == 'ARMATURE' for b in m.object.data.bones}
        groups = {g.index for g in obj.vertex_groups if g.name in bones} if gltf else set()
        if len(groups) > 4 and any(sum(g.weight > 0 and g.group in groups for g in v.groups) > 4 for v in mesh.vertices):
            warnings.append(f"'{obj.name}' has vertices with more than 4 bones. glTF export keeps the 4 strongest and drops the others, which "
                            "can change the deformation. normalize_weights() limits them, so that you can check it in Blender")

    scaled = {}         # parents that are not prepared themselves
    for obj in targets:
        parent = obj.parent
        while parent:
            if parent not in targets and any(abs(s - 1) > 1e-4 for s in parent.scale):
                scaled.setdefault(parent, []).append(obj.name)
            parent = parent.parent
    for parent, names in scaled.items():
        warnings.append(f"'{parent.name}', a parent of {export_utils._names(names)}, has scale ({', '.join(f'{s:g}' for s in parent.scale)}), "
                        "which stays in the file. Apply it with apply_all_transforms() if the engine should see scale 1")

    warnings += export_files.material_losses([o for o in targets if o.type == 'MESH'], format)
    written = targets
    if whole_scene:     # the same objects as in export_scene()
        written = list(bpy.context.scene.objects)
        left_out = io_handlers._left_out(format, written, False)
        written = [o for o in written if o.name not in left_out]
    still = export_files.still_objects(written, format)
    if still:
        warnings.append(still)

    for name, reason in export_utils.lost_actions(targets, format):
        message = f"Action '{name}' will not be exported: {reason}"
        if gltf and "no action slot" not in reason:
            message += ". Give it its own NLA track with push_action_to_nla()"
        warnings.append(message)
    return warnings


HANDLERS = {
    "create_pbr_material": create_pbr_material,
    "setup_studio_render": setup_studio_render,
    "prepare_for_export": prepare_for_export,
}
