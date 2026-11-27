"""Blender addon handler for high-level workflow tools.

These tools encapsulate multi-step operations into single commands,
reducing the chance of AI agent errors.
"""

import math

import bpy
import mathutils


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
        base_color: Override base color [r, g, b, a] (0.0-1.0).
        object_name: If provided, assign the material to this object.
    """
    if preset not in _PBR_PRESETS:
        return {
            "status": "error",
            "message": f"Unknown preset '{preset}'",
            "available_presets": sorted(_PBR_PRESETS.keys()),
        }

    params = dict(_PBR_PRESETS[preset])
    if base_color is not None:
        params["base_color"] = tuple(base_color)

    mat_name = name or f"{preset.replace('_', ' ').title()}"
    mat = bpy.data.materials.new(name=mat_name)
    mat.use_nodes = True

    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf is None:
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
        "Coat Weight": "Coat",
        "Coat Roughness": "Coat Roughness",
        "Sheen Weight": "Sheen",
        "Sheen Roughness": "Sheen Roughness",
    }

    for key, value in params.items():
        input_name = input_map.get(key)
        if input_name is None:
            continue

        socket = bsdf.inputs.get(input_name)
        if socket is None:
            # Try fallback name
            fb = fallback_map.get(input_name)
            if fb:
                socket = bsdf.inputs.get(fb)
        if socket is None:
            continue

        try:
            if isinstance(value, (list, tuple)):
                socket.default_value = value
            else:
                socket.default_value = value
        except (TypeError, AttributeError):
            pass

    # Handle glass/water — need to set blend mode for EEVEE
    if params.get("transmission_weight", 0) > 0:
        if hasattr(mat, "surface_render_method"):
            pass  # Blender 4.x handles this automatically
        elif hasattr(mat, "blend_method"):
            mat.blend_method = 'HASHED'

    result = {
        "status": "success",
        "material_name": mat.name,
        "preset": preset,
        "params_applied": list(params.keys()),
    }

    # Optionally assign to object
    if object_name:
        obj = bpy.data.objects.get(object_name)
        if obj and hasattr(obj.data, "materials"):
            if obj.data.materials:
                obj.data.materials[0] = mat
            else:
                obj.data.materials.append(mat)
            result["assigned_to"] = object_name

    return result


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

    Creates three-point lighting, positions camera, configures Cycles render.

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

    # Determine subject position and size
    if subject_name:
        subject = bpy.data.objects.get(subject_name)
        if subject is None:
            return {"status": "error", "message": f"Object '{subject_name}' not found"}
        center = subject.matrix_world.translation.copy()
        dims = subject.dimensions
        max_dim = max(dims)
    else:
        center = mathutils.Vector((0, 0, 0))
        max_dim = 2.0

    dist = max_dim * 3.0
    height = max_dim * 0.7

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
    bpy.context.collection.objects.link(key_obj)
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
    bpy.context.collection.objects.link(fill_obj)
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
    bpy.context.collection.objects.link(rim_obj)
    rim_obj.location = rim_loc
    direction = center - mathutils.Vector(rim_loc)
    rim_obj.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()
    created_objects.append(rim_obj.name)

    # --- Create camera ---
    cam_data = bpy.data.cameras.new("Studio_Camera")
    cam_data.lens = s["camera_fov"]
    cam_data.clip_end = 1000
    cam_obj = bpy.data.objects.new("Studio_Camera", cam_data)
    bpy.context.collection.objects.link(cam_obj)

    cam_angle = math.radians(30)
    cam_loc = (
        center.x + dist * math.cos(cam_angle),
        center.y - dist * math.sin(cam_angle),
        center.z + max_dim * s["camera_height_mult"],
    )
    cam_obj.location = cam_loc
    direction = center - mathutils.Vector(cam_loc)
    cam_obj.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()

    # Add Track To constraint for stable framing
    if subject_name:
        track = cam_obj.constraints.new(type='TRACK_TO')
        track.target = subject
        track.track_axis = 'TRACK_NEGATIVE_Z'
        track.up_axis = 'UP_Y'

    scene.camera = cam_obj
    created_objects.append(cam_obj.name)

    # --- Ground plane (PRODUCT style only) ---
    if style == "PRODUCT":
        bpy.ops.mesh.primitive_plane_add(
            size=max_dim * 10,
            location=(center.x, center.y, center.z - dims.z / 2 if subject_name else 0),
        )
        ground = bpy.context.active_object
        ground.name = "Studio_Ground"
        # White matte material
        ground_mat = bpy.data.materials.new("Studio_Ground_Mat")
        ground_mat.use_nodes = True
        bsdf = ground_mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.9, 0.9, 0.9, 1.0)
            bsdf.inputs["Roughness"].default_value = 0.8
        ground.data.materials.append(ground_mat)
        created_objects.append(ground.name)

    # --- Render settings ---
    scene.render.engine = 'CYCLES'
    scene.cycles.samples = samples
    scene.cycles.use_denoising = True
    scene.render.resolution_x = resolution_x
    scene.render.resolution_y = resolution_y
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = transparent_background

    # Use GPU if available
    prefs = bpy.context.preferences.addons.get('cycles')
    if prefs:
        try:
            prefs.preferences.compute_device_type = 'CUDA'
        except TypeError:
            try:
                prefs.preferences.compute_device_type = 'OPTIX'
            except TypeError:
                pass
        scene.cycles.device = 'GPU'

    return {
        "status": "success",
        "style": style,
        "subject": subject_name,
        "created_objects": created_objects,
        "render_engine": "CYCLES",
        "resolution": f"{resolution_x}x{resolution_y}",
        "samples": samples,
        "transparent_background": transparent_background,
    }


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
    1. Apply transforms (location/rotation/scale)
    2. Triangulate mesh (for game engines)
    3. Check for common issues (unapplied modifiers, missing UVs, etc.)

    Args:
        object_names: List of object names. None = all mesh objects.
        format: Target format — FBX, GLTF, OBJ, USD. Adjusts checks accordingly.
        apply_transforms: Apply location/rotation/scale.
        triangulate: Add triangulate modifier. None = auto (True for FBX/GLTF, False for USD/OBJ).
        check_issues: Run pre-export validation.
    """
    if object_names:
        targets = []
        errors = []
        for name in object_names:
            obj = bpy.data.objects.get(name)
            if obj is None:
                errors.append(f"Object '{name}' not found")
            else:
                targets.append(obj)
    else:
        targets = [obj for obj in bpy.data.objects if obj.type == 'MESH']
        errors = []

    if not targets:
        return {"status": "error", "message": "No mesh objects found", "errors": errors}

    format = format.upper()
    if triangulate is None:
        triangulate = format in ("FBX", "GLTF", "GLB")

    actions_taken = []
    warnings = []

    for obj in targets:
        bpy.ops.object.select_all(action='DESELECT')
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj

        # 1. Apply transforms
        if apply_transforms:
            has_transform = (
                list(obj.location) != [0, 0, 0]
                or list(obj.rotation_euler) != [0, 0, 0]
                or list(obj.scale) != [1, 1, 1]
            )
            if has_transform:
                bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
                actions_taken.append(f"Applied transforms on '{obj.name}'")

        # 2. Triangulate
        if triangulate and obj.type == 'MESH':
            has_ngons = any(len(p.vertices) > 4 for p in obj.data.polygons)
            has_quads = any(len(p.vertices) == 4 for p in obj.data.polygons)
            if has_ngons or has_quads:
                mod = obj.modifiers.new("Export_Triangulate", 'TRIANGULATE')
                mod.quad_method = 'BEAUTY'
                mod.ngon_method = 'BEAUTY'
                actions_taken.append(f"Added triangulate modifier to '{obj.name}'")

        # 3. Check issues
        if check_issues and obj.type == 'MESH':
            mesh = obj.data

            # Missing UV maps
            if len(mesh.uv_layers) == 0:
                warnings.append(f"'{obj.name}' has no UV map — textures will not display correctly")

            # Unapplied modifiers
            unapplied = [m.name for m in obj.modifiers if m.type != 'ARMATURE' and m.name != "Export_Triangulate"]
            if unapplied:
                warnings.append(f"'{obj.name}' has unapplied modifiers: {', '.join(unapplied)}")

            # Negative scale (flipped normals)
            if any(s < 0 for s in obj.scale):
                warnings.append(f"'{obj.name}' has negative scale — normals may be flipped")

            # Very high poly count
            vert_count = len(mesh.vertices)
            if vert_count > 100000:
                warnings.append(f"'{obj.name}' has {vert_count:,} vertices — consider decimation for real-time use")

            # GLTF specific
            if format in ("GLTF", "GLB"):
                for mat_slot in obj.material_slots:
                    if mat_slot.material and mat_slot.material.use_nodes:
                        for node in mat_slot.material.node_tree.nodes:
                            if node.type == 'GROUP':
                                warnings.append(f"'{obj.name}' material uses node groups — may not export to GLTF correctly")
                                break

    return {
        "status": "success",
        "format": format,
        "objects_processed": [obj.name for obj in targets],
        "actions_taken": actions_taken,
        "warnings": warnings,
        "errors": errors,
        "hint": "Run export_object() or export_scene() to complete the export" if not warnings else "Review warnings before exporting",
    }


HANDLERS = {
    "create_pbr_material": create_pbr_material,
    "setup_studio_render": setup_studio_render,
    "prepare_for_export": prepare_for_export,
}
