"""Handler for UV unwrapping and texture bake operations."""

import contextlib
import os
import re
from math import radians

import bpy

from . import checks


@contextlib.contextmanager
def _alone(obj):
    """Object Mode with obj as the only selected, active, visible object; afterwards everything as before."""
    view_layer = bpy.context.view_layer
    view_layer.update()
    if obj.name not in view_layer.objects:
        raise ValueError(f"Object '{obj.name}' is not in the current view layer (excluded collection or another scene).")
    active = view_layer.objects.active
    selected = [o for o in view_layer.objects if o.select_get()]
    old_mode = active.mode if active else 'OBJECT'
    if old_mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    hidden = obj.hide_get()
    for o in selected:
        o.select_set(False)
    if hidden:
        obj.hide_set(False)
    obj.select_set(True)
    view_layer.objects.active = obj
    try:
        if not obj.visible_get():
            raise ValueError(f"Object '{obj.name}' is hidden in the viewport; operators cannot work on it.")
        yield
    finally:
        if obj.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        obj.select_set(False)
        if hidden:
            obj.hide_set(True)
        for o in selected:
            o.select_set(True)
        view_layer.objects.active = active
        if old_mode != 'OBJECT':
            bpy.ops.object.mode_set(mode=old_mode)


def _limited(label, value, low, high, warnings):
    """Keep a number inside the range that the operator takes."""
    kept = min(max(checks.number(label, value), low), high)
    warnings.append(checks.differs(label, value, kept))
    return kept


def _get(items, prop, size=1, kind=float):
    values = [kind()] * (len(items) * size)
    items.foreach_get(prop, values)
    return values


def unwrap_uv(object_name, method="SMART_PROJECT", angle_limit=66.0, island_margin=0.02, correct_aspect=True):
    """Unwrap UVs for a mesh object using the specified method.

    Args:
        object_name: Name of the object to unwrap.
        method: Unwrap method - SMART_PROJECT, ANGLE_BASED, CONFORMAL,
                LIGHTMAP_PACK, CUBE_PROJECT, CYLINDER_PROJECT, SPHERE_PROJECT.
        angle_limit: Angle limit in degrees for SMART_PROJECT.
        island_margin: Margin between UV islands (not for CUBE/CYLINDER/SPHERE_PROJECT).
                ANGLE_BASED and CONFORMAL use Blender's own 0.001 when it is left at 0.02.
        correct_aspect: Whether to correct aspect ratio (SMART_PROJECT).

    Returns:
        dict with status and details.
    """
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    if obj.type != "MESH":
        return {"status": "error", "message": f"Object '{object_name}' is not a mesh"}

    valid_methods = [
        "SMART_PROJECT", "ANGLE_BASED", "CONFORMAL", "LIGHTMAP_PACK",
        "CUBE_PROJECT", "CYLINDER_PROJECT", "SPHERE_PROJECT"
    ]
    if method not in valid_methods:
        return {"status": "error", "message": f"Invalid method '{method}'. Must be one of {valid_methods}"}

    warnings = []
    margin = _limited("island_margin", island_margin, 0.001 if method == "LIGHTMAP_PACK" else 0.0, 1.0, warnings)
    angle = _limited("angle_limit", angle_limit, 0.0, 90.0, warnings)
    if method != "SMART_PROJECT" and not checks.same(angle_limit, 66.0):
        warnings.append(f"angle_limit has no effect with {method}.")
    if method in ("CUBE_PROJECT", "CYLINDER_PROJECT", "SPHERE_PROJECT") and not checks.same(island_margin, 0.02):
        warnings.append(f"island_margin has no effect with {method}.")

    by_seams = method in ("ANGLE_BASED", "CONFORMAL")
    unsolved = []
    with _alone(obj):
        mesh = obj.data
        if not mesh.polygons:
            return {"status": "error", "message": f"Object '{object_name}' has no faces to unwrap"}
        new_layer = None if mesh.uv_layers else mesh.uv_layers.new(name="UVMap")
        if not mesh.uv_layers.active:
            return {"status": "error", "message": f"Object '{object_name}' cannot have a UV map"}
        before = _get(mesh.uv_layers.active.data, "uv", 2)
        selection = [(items, _get(items, "select", 1, bool)) for items in (mesh.vertices, mesh.edges, mesh.polygons)]
        if by_seams:
            # A face that cannot be solved then ends as a point and can be told from the others.
            # Hidden faces and pinned corners keep their UVs, so they stay as they are.
            layer = mesh.uv_layers.active.data
            keep = _get(layer, "pin_uv", 1, bool)
            for poly in mesh.polygons:
                if poly.hide:
                    for k in poly.loop_indices:
                        keep[k] = True
            layer.foreach_set("uv", [c if keep[i // 2] else 0.0 for i, c in enumerate(before)])

        failed = None
        try:
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.select_all(action='SELECT')
            if method == "SMART_PROJECT":
                done = bpy.ops.uv.smart_project(
                    angle_limit=radians(angle),
                    island_margin=margin,
                    correct_aspect=correct_aspect
                )
            elif by_seams:
                # Always pass a margin: without one Blender takes that of the last unwrap of any kind.
                done = bpy.ops.uv.unwrap(method=method, margin=0.001 if checks.same(island_margin, 0.02) else margin)
            elif method == "LIGHTMAP_PACK":
                done = bpy.ops.uv.lightmap_pack(PREF_MARGIN_DIV=margin)
            elif method == "CUBE_PROJECT":
                done = bpy.ops.uv.cube_project()
            elif method == "CYLINDER_PROJECT":
                done = bpy.ops.uv.cylinder_project()
            elif method == "SPHERE_PROJECT":
                done = bpy.ops.uv.sphere_project()
            if 'FINISHED' not in done:
                failed = "Blender cancelled the operation"
        except Exception as e:
            failed = str(e)
        if obj.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')

        mesh = obj.data
        hidden_faces = sum(p.hide for p in mesh.polygons)
        if hidden_faces:
            warnings.append(f"{hidden_faces} faces are hidden in the mesh and were left out.")
        if not failed:
            uvs = _get(mesh.uv_layers.active.data, "uv", 2)
            for poly in mesh.polygons:
                points = [(uvs[2 * k], uvs[2 * k + 1]) for k in poly.loop_indices]
                sides = list(zip(points, points[1:] + points[:1]))
                size = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in sides))
                around = sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in sides)
                if size <= 1e-6 * around * around and poly.area > 0 and not poly.hide:
                    unsolved.append(poly.index)
            if by_seams and len(unsolved) == len(mesh.polygons) - hidden_faces:
                failed = "no face could be unwrapped; mark seams first, or use SMART_PROJECT"
        if unsolved and by_seams and new_layer is None:
            layer = mesh.uv_layers.active.data
            for index in unsolved:
                for k in mesh.polygons[index].loop_indices:
                    layer[k].uv = before[2 * k:2 * k + 2]
        for items, values in zip((mesh.vertices, mesh.edges, mesh.polygons), [v for _items, v in selection]):
            items.foreach_set("select", values)
        if failed:
            if new_layer is not None:
                mesh.uv_layers.remove(mesh.uv_layers[0])
            else:
                mesh.uv_layers.active.data.foreach_set("uv", before)
            return {"status": "error", "message": f"Unwrap failed: {failed}"}

    if unsolved:
        what = "could not be unwrapped and keep their old UVs" if by_seams and new_layer is None else "have no area in the UV map"
        warnings.append(f"{len(unsolved)} of {len(mesh.polygons)} faces {what}. "
                        f"{'Mark more seams, or use' if by_seams else 'Use'} SMART_PROJECT to give every face a place.")
    warnings.append(checks.shared_note(obj))
    scale = obj.scale
    if abs(scale.x - 1) > 0.001 or abs(scale.y - 1) > 0.001 or abs(scale.z - 1) > 0.001:
        warnings.append(
            "Object has unapplied scale — UV islands may be distorted. "
            "Consider calling apply_all_transforms() first."
        )
    ngon_count = sum(1 for p in obj.data.polygons if len(p.vertices) > 4)
    if ngon_count > 0 and method != "SMART_PROJECT":
        warnings.append(
            f"Mesh has {ngon_count} ngons — SMART_PROJECT handles these better than {method}."
        )

    return checks.with_warnings({
        "status": "success",
        "object": object_name,
        "method": method,
        "message": f"UV unwrap completed using {method}",
        "uv_map": obj.data.uv_layers.active.name,
    }, warnings)


_IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".tga": "TARGA", ".bmp": "BMP",
                  ".tif": "TIFF", ".tiff": "TIFF", ".exr": "OPEN_EXR", ".hdr": "HDR"}


def _write_error(path):
    """Try whether a file can be written at *path*; what it makes for that is removed again. None or a text."""
    made, folder = [], os.path.dirname(path)
    while not os.path.exists(folder) and os.path.dirname(folder) != folder:
        made.append(folder)
        folder = os.path.dirname(folder)
    existed = os.path.exists(path)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "ab"):
            pass
        if not existed:
            os.remove(path)
    except OSError as e:
        return f"'{path}' cannot be written: {e.strerror or e}"
    finally:
        for folder in made:
            if os.path.isdir(folder):
                os.rmdir(folder)
    return None


_BAKED = "bake_texture"  # custom property of the images that bake_texture makes
_BAKE_NODE = re.compile(r"BakeTarget(\.\d{3})?")


def _earlier_bake(obj, image_name, path):
    """The image that an earlier call made for this object and file, or None.

    It has the mark, or (made by older versions) is in a BakeTarget node of the object's materials. An image that
    something else uses too, for example an object that had this name before, is left alone.
    """
    materials = {slot.material for slot in obj.material_slots if slot.material}
    held = [n.image for m in materials if m.node_tree for n in m.node_tree.nodes
            if _BAKE_NODE.fullmatch(n.name) and n.bl_idname == 'ShaderNodeTexImage']
    for image in bpy.data.images:
        if (image.library is None and re.fullmatch(re.escape(image_name) + r"(\.\d{3})?", image.name)
                and (image.get(_BAKED) or image in held) and _same_file(image.filepath_raw, path)):
            users = {u for u in bpy.data.user_map(subset={image}).get(image, ())
                     if not isinstance(u, (bpy.types.Screen, bpy.types.WindowManager))}
            if users <= materials:
                return image
    return None


def _same_file(a, b):
    return bool(a) and os.path.normcase(os.path.abspath(bpy.path.abspath(a))) == os.path.normcase(os.path.abspath(b))


def _bake_node(nodes):
    """(node, is it new): the BakeTarget of an earlier call, unless its output is in use."""
    for node in nodes:
        if _BAKE_NODE.fullmatch(node.name) and node.bl_idname == 'ShaderNodeTexImage' and not any(o.is_linked for o in node.outputs):
            return node, False
    node = nodes.new(type='ShaderNodeTexImage')
    node.name = node.label = "BakeTarget"
    return node, True


def _is_black(image):
    import numpy
    pixels = numpy.empty(len(image.pixels), dtype=numpy.float32)
    image.pixels.foreach_get(pixels)
    return not pixels.reshape(-1, image.channels)[:, :3].any()


def _uv_notes(obj):
    """What a bake into the active UV map of obj loses: faces outside of the picture, and all but one of the faces at one place.

    Returns (warnings, note): the note is for faces that only modifiers put on one place, which is how mirrored parts are made.
    """
    import numpy
    name = obj.data.uv_layers.active.name
    mesh = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data      # a Mirror or Array lays its copies on one place
    if not isinstance(mesh, bpy.types.Mesh) or not mesh.polygons or name not in mesh.uv_layers:
        mesh = obj.data
    uv = _uv_of(mesh, name)
    warnings, note, count = [], None, len(mesh.polygons)
    corners = numpy.empty(count, dtype=numpy.int32)
    mesh.polygons.foreach_get("loop_total", corners)
    face = numpy.repeat(numpy.arange(count), corners)
    outside = len(numpy.unique(face[((uv < -1e-3) | (uv > 1.001)).any(axis=1)]))
    if outside:
        warnings.append(f"{outside} of {count} faces are outside of 0 to 1 in the UV map '{name}', at least in part, and are not baked there.")
    percent = _overlap(mesh, uv)
    own = _overlap(obj.data, _uv_of(obj.data, name)) if percent and mesh != obj.data else percent
    if own:
        warnings.append(f"Faces overlap in the UV map '{name}' (about {own}% of the area in use). There the picture has only "
                        "the face that was baked last. If every face needs its own place, call unwrap_uv with SMART_PROJECT first.")
    elif percent:
        note = f"The modifiers put several faces on one place in the UV map '{name}' (as a Mirror or Array does), so those share one picture."
    return warnings, note


def _uv_of(mesh, name):
    import numpy
    uv = numpy.empty(len(mesh.loops) * 2, dtype=numpy.float32)
    mesh.uv_layers[name].data.foreach_get("uv", uv)
    return numpy.nan_to_num(uv.reshape(-1, 2), posinf=9.0, neginf=-9.0)


def _overlap(mesh, uv):
    """How much of the used part of the picture belongs to more than one face, in percent; 0 when it is next to nothing."""
    import numpy
    # Which faces cover the points of a grid. The points are off the edges that faces like to share.
    grid, count = 256, len(mesh.polygons)
    mesh.calc_loop_triangles()
    triangles, owner = (numpy.empty(len(mesh.loop_triangles) * n, dtype=numpy.int32) for n in (3, 1))
    mesh.loop_triangles.foreach_get("loops", triangles)
    mesh.loop_triangles.foreach_get("polygon_index", owner)
    points = uv[triangles].reshape(-1, 3, 2) * grid - 0.4637
    low = numpy.clip(numpy.ceil(points.min(axis=1)), 0, grid).astype(numpy.int64)
    size = numpy.clip(numpy.floor(points.max(axis=1)), -1, grid - 1).astype(numpy.int64) - low + 1
    cells = numpy.where((size > 0).all(axis=1), size[:, 0] * size[:, 1], 0)
    some = numpy.flatnonzero(cells)
    some = some[::int(cells.sum() // 5_000_000) + 1]        # many large faces: a sample shows it too
    cells = cells[some]
    index = numpy.repeat(some, cells)
    step = numpy.arange(len(index)) - numpy.repeat(numpy.cumsum(cells) - cells, cells)
    at = low[index] + numpy.stack((step % size[index, 0], step // size[index, 0]), axis=1)
    a, b, c = (points[index, i] - at for i in range(3))
    parts = numpy.stack([p[:, 0] * q[:, 1] - p[:, 1] * q[:, 0] for p, q in ((a, b), (b, c), (c, a))])
    inside = (parts > 1e-3).all(axis=0) | (parts < -1e-3).all(axis=0)
    pairs = numpy.unique((at[inside, 0] * grid + at[inside, 1]) * count + owner[index[inside]])
    covered = numpy.bincount(pairs // count)
    used, twice = (covered > 0).sum(), (covered > 1).sum()
    return max(1, round(100 * twice / used)) if twice > 2 and twice > used * 0.005 else 0


def bake_texture(object_name, bake_type, resolution=1024, output_path=None, samples=16, margin=16):
    """Bake a texture map for the specified object using Cycles.

    Args:
        object_name: Name of the object to bake from.
        bake_type: Type of bake - DIFFUSE, ROUGHNESS, NORMAL, AO, SHADOW,
                   EMIT, COMBINED, GLOSSY, TRANSMISSION.
        resolution: Image resolution in pixels (square).
        output_path: File path to save the baked image; the extension sets the format. If None:
                     <object>_<type>_bake.png beside the .blend file, or in the home folder.
        samples: Number of render samples for baking.
        margin: Margin in pixels around UV islands.

    Returns:
        dict with status, filepath, resolution, and bake_type.
    """
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    if obj.type != "MESH":
        return {"status": "error", "message": f"Object '{object_name}' is not a mesh"}

    valid_bake_types = [
        "DIFFUSE", "ROUGHNESS", "NORMAL", "AO", "SHADOW",
        "EMIT", "COMBINED", "GLOSSY", "TRANSMISSION"
    ]
    if bake_type not in valid_bake_types:
        return {"status": "error", "message": f"Invalid bake_type '{bake_type}'. Must be one of {valid_bake_types}"}

    resolution = checks.number("resolution", resolution, low=1, integer=True)
    samples = checks.number("samples", samples, low=1, integer=True)
    margin = checks.number("margin", margin, low=0, integer=True)
    image_name = f"{object_name}_{bake_type}_bake"
    if output_path is None:
        output_dir = bpy.path.abspath("//") or os.path.expanduser("~")
        output_path = os.path.join(output_dir, "".join("_" if c in '\\/:*?"<>|' else c for c in image_name) + ".png")
        replaces = os.path.isfile(output_path)
    else:
        replaces = False        # the caller chose the file
    if bpy.app.version < (5, 0):
        image_name = image_name.encode()[:63].decode(errors="ignore")      # Blender cuts longer names
    checks.text("output_path", output_path)
    if output_path.startswith("//") or not os.path.isabs(output_path):
        output_path = os.path.abspath(bpy.path.abspath(output_path))
    if os.path.isdir(output_path):
        return {"status": "error", "message": f"output_path '{output_path}' is a folder; give a file name"}
    extension = os.path.splitext(output_path)[1].lower()
    file_format = _IMAGE_FORMATS.get(extension, "PNG")

    warnings = []
    if extension not in _IMAGE_FORMATS:
        if os.path.exists(output_path):
            return {"status": "error", "message": f"'{output_path}' exists and '{extension}' is not an image extension; "
                                                  f"use another name or one of {', '.join(_IMAGE_FORMATS)}"}
        warnings.append(f"'{extension}' is not an image extension that this tool knows; the file holds PNG data.")
    if obj.hide_render:
        return {"status": "error", "message": f"Object '{object_name}' is hidden in renders (hide_render); a bake needs it visible"}
    if not obj.data.polygons or not obj.data.uv_layers:
        return {"status": "error", "message": f"Object '{object_name}' has no {'UV map' if obj.data.polygons else 'faces'}; "
                                              "a bake needs both. Call unwrap_uv first"}
    linked = sorted({slot.material.name for slot in obj.material_slots if slot.material and (slot.material.library or slot.material.override_library)})
    if linked:
        return {"status": "error", "message": f"Material {', '.join(linked)} is linked from another file, so Blender cannot bake it. "
                                              "Make it local first"}
    error = _write_error(output_path)
    if error:
        return {"status": "error", "message": error}

    scene = bpy.context.scene
    bake = scene.render.bake
    original_engine = scene.render.engine
    # Always bake into a new image. It takes the place of the one from an earlier bake only after it has worked.
    old_image = _earlier_bake(obj, image_name, output_path)
    bright = file_format in ("OPEN_EXR", "HDR")
    bake_image = bpy.data.images.new(
        name=image_name,
        width=resolution,
        height=resolution,
        alpha=True,
        float_buffer=bright
    )
    bake_image[_BAKED] = True
    same_file = [i.name for i in bpy.data.images if i not in (old_image, bake_image) and _same_file(i.filepath_raw, output_path)]
    if same_file:
        warnings.append(f"The image {', '.join(same_file)} in the .blend file uses the same file and shows the new bake when it is loaded again.")
    if old_image is None and bake_image.name != image_name:
        warnings.append(f"The file already has another image '{image_name}', which stays; the bake is in '{bake_image.name}'.")
    # Data maps must not be colour-managed: sRGB would bend normals and AO.
    # .exr and .hdr hold linear values, but Blender writes a linear image with the sRGB curve: "Non-Color" until it is saved.
    data_map = bake_type in ("NORMAL", "AO", "ROUGHNESS", "SHADOW")
    color_space = "Non-Color" if data_map else bake_image.colorspace_settings.name if bright else "sRGB"
    bake_image.colorspace_settings.name = "Non-Color" if bright else color_space

    # Ensure the object has a material
    new_material = None
    if len(obj.material_slots) == 0:
        new_material = bpy.data.materials.new(name=f"{object_name}_bake_material")
        new_material.use_nodes = True
        obj.data.materials.append(new_material)
        warnings.append(f"'{object_name}' had no material; '{new_material.name}' was added.")
    elif any(slot.material is None for slot in obj.material_slots):
        warnings.append(f"'{object_name}' has empty material slots; their faces are not baked.")

    # For each material, add an image texture node and set it active
    nodes_before = []  # (nodes, bake node, is it new, its former image, active node, nodes that showed as texture, selected nodes)
    enabled = []
    for mat in dict.fromkeys(slot.material for slot in obj.material_slots if slot.material):
        if not mat.use_nodes:
            mat.use_nodes = True
            enabled.append(mat)

        nodes = mat.node_tree.nodes
        active = nodes.active
        shown = [n for n in nodes if n.show_texture]
        selected = [n for n in nodes if n.select]
        tex_node, new = _bake_node(nodes)
        nodes_before.append((nodes, tex_node, new, tex_node.image, active, shown, selected))
        tex_node.image = bake_image
        # Blender bakes into the node that is active and selected
        nodes.active = tex_node
        tex_node.select = True

    # Some versions leave the UV Smooth of Multiresolution at None after a normal bake
    smooth = [(m, m.uv_smooth) for m in obj.modifiers if m.type == 'MULTIRES' and hasattr(m, "uv_smooth")]
    settings = []
    error = None
    try:
        # Switch to Cycles (required for baking)
        scene.render.engine = 'CYCLES'
        for owner, name, value in ((scene.cycles, "samples", samples), (bake, "margin", margin), (bake, "target", "IMAGE_TEXTURES"),
                                   (bake, "save_mode", "INTERNAL"), (bake, "use_selected_to_active", False)):
            if hasattr(owner, name):
                settings.append((owner, name, getattr(owner, name)))
                setattr(owner, name, value)
        with _alone(obj):
            uv_warnings, uv_note = _uv_notes(obj)
            warnings += uv_warnings
            done = bpy.ops.object.bake(type=bake_type)
        if 'FINISHED' not in done:
            raise RuntimeError("Blender cancelled the bake")

        # image.save() writes the pixels as baked; save_render() would run them
        # through the scene's view transform (AgX/Filmic), which shifts
        # normal-map and AO values.
        bake_image.filepath_raw = output_path
        bake_image.file_format = file_format
        bake_image.save()
        if not os.path.isfile(output_path):
            raise RuntimeError(f"'{output_path}' was not written")
    except Exception as e:
        error = str(e)
    finally:
        for owner, name, value in settings:
            setattr(owner, name, value)
        scene.render.engine = original_engine
        for modifier, value in smooth:
            modifier.uv_smooth = value
        for nodes, tex_node, _new, _image, active, shown, selected in nodes_before:
            # The last active texture is the one to paint on, so that comes first
            for n in shown:
                nodes.active = n
            nodes.active = active
            tex_node.show_texture = tex_node in shown
            for n in nodes:
                n.select = n in selected

    if error:
        for nodes, tex_node, new, image, *_rest in nodes_before:
            if new:
                nodes.remove(tex_node)
            else:
                tex_node.image = image
        for mat in enabled:
            mat.use_nodes = False
        if new_material is not None:
            obj.data.materials.clear()
            bpy.data.materials.remove(new_material)
        bpy.data.images.remove(bake_image)
        return {"status": "error", "message": f"Bake failed: {error}"}

    if old_image is not None:
        # Nodes that showed the old image show the new one.
        old_name = old_image.name
        bake_image.use_fake_user = old_image.use_fake_user
        for key in old_image.keys():
            bake_image[key] = old_image[key]
            try:
                bake_image.id_properties_ui(key).update_from(old_image.id_properties_ui(key))
            except TypeError:
                pass  # this kind of value has no limits or description
        if old_image.packed_file:
            bake_image.pack()
        old_image.user_remap(bake_image)
        bpy.data.images.remove(old_image)
        bake_image.name = old_name

    if replaces and old_image is None and not same_file:
        warnings.append(f"{output_path} existed and was replaced; it can be the bake of another .blend file. Give output_path to keep both.")
    with_light = [n for n in ("direct", "indirect") if getattr(bake, f"use_pass_{n}", False)]
    if bake_type in ("DIFFUSE", "GLOSSY", "TRANSMISSION") and with_light:
        warnings.append(f"{bake_type} holds the light of the scene too ({' and '.join(with_light)}), not only the colour.")
    if bake_type not in ("NORMAL", "AO", "SHADOW") and _is_black(bake_image):
        warnings.append("The baked image is black. Check the lights, the material and the UV map.")

    return checks.with_warnings({
        "status": "success",
        "object": object_name,
        "filepath": output_path,
        "resolution": resolution,
        "bake_type": bake_type,
        "image": bake_image.name,
        "uv_map": obj.data.uv_layers.active.name,
        "message": f"Texture baked and saved to {output_path}",
        **({"note": uv_note} if uv_note else {}),
    }, warnings)


def create_uv_map(object_name, name="UVMap"):
    """Create a new UV map on the specified mesh object.

    Args:
        object_name: Name of the object.
        name: Name for the new UV map.

    Returns:
        dict with status and UV map name.
    """
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    if obj.type != "MESH":
        return {"status": "error", "message": f"Object '{object_name}' is not a mesh"}

    checks.text("name", name)
    checks.editable(obj.data)
    count = len(obj.data.uv_layers)
    obj.data.uv_layers.new(name=name)
    if len(obj.data.uv_layers) == count:
        return {"status": "error", "message": f"'{object_name}' already has {count} UV maps, the most that Blender allows"}
    uv_map = obj.data.uv_layers[-1]

    return checks.with_warnings({
        "status": "success",
        "object": object_name,
        "uv_map_name": uv_map.name,
        "is_active": uv_map.active,
        "message": f"UV map '{uv_map.name}' created on '{object_name}'"
    }, [checks.differs("name", name, uv_map.name), checks.shared_note(obj)])


def set_active_uv_map(object_name, uv_map_name):
    """Set the active UV map on the specified object.

    Args:
        object_name: Name of the object.
        uv_map_name: Name of the UV map to make active.

    Returns:
        dict with status and confirmation.
    """
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    if obj.type != "MESH":
        return {"status": "error", "message": f"Object '{object_name}' is not a mesh"}

    uv_layer = obj.data.uv_layers.get(uv_map_name)
    if uv_layer is None:
        available = [uv.name for uv in obj.data.uv_layers]
        return {
            "status": "error",
            "message": f"UV map '{uv_map_name}' not found on '{object_name}'. Available: {available}"
        }

    checks.editable(obj.data)
    uv_layer.active = True
    warnings = [checks.shared_note(obj)]
    if not uv_layer.active_render:
        rendered = next((uv.name for uv in obj.data.uv_layers if uv.active_render), None)
        warnings.append(f"This is the map for editing and baking. Image textures without a UV Map node still render with '{rendered}'.")

    return checks.with_warnings({
        "status": "success",
        "object": object_name,
        "uv_map_name": uv_map_name,
        "message": f"UV map '{uv_map_name}' set as active on '{object_name}'"
    }, warnings)


def list_uv_maps(object_name):
    """List all UV maps on the specified object.

    Args:
        object_name: Name of the object.

    Returns:
        dict with status and list of UV maps.
    """
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    if obj.type != "MESH":
        return {"status": "error", "message": f"Object '{object_name}' is not a mesh"}

    uv_maps = []
    for uv_layer in obj.data.uv_layers:
        uv_maps.append({
            "name": uv_layer.name,
            "is_active": uv_layer.active,
            "is_active_render": uv_layer.active_render,
        })

    return {
        "status": "success",
        "object": object_name,
        "uv_maps": uv_maps,
        "count": len(uv_maps)
    }


def project_from_view(object_name, camera_name=None):
    """Project UVs from a camera or the scene's active camera.

    Computes UV projection using the camera's view matrix without
    requiring a 3D viewport context. A camera_name or scene camera
    is required.

    Args:
        object_name: Name of the object to project UVs for.
        camera_name: Camera to project from. Falls back to scene camera.

    Returns:
        dict with status and confirmation.
    """
    from bpy_extras.object_utils import world_to_camera_view

    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}
    if obj.type != "MESH":
        return {"status": "error", "message": f"Object '{object_name}' is not a mesh"}

    # Resolve camera
    if camera_name is not None:
        cam_obj = bpy.data.objects.get(camera_name)
        if cam_obj is None:
            return {"status": "error", "message": f"Camera '{camera_name}' not found"}
        if cam_obj.type != "CAMERA":
            return {"status": "error", "message": f"Object '{camera_name}' is not a camera"}
    else:
        cam_obj = bpy.context.scene.camera
        if cam_obj is None:
            return {"status": "error", "message": "No camera specified and no active scene camera"}

    if not obj.data.polygons:
        return {"status": "error", "message": f"Object '{object_name}' has no faces"}
    checks.editable(obj.data)

    warnings = [checks.shared_note(obj)]
    with _alone(obj):
        scene = bpy.context.scene
        bpy.context.view_layer.update()
        mesh = obj.data
        # 0..1 is the picture of the camera at the render resolution; z is the distance in front of it.
        # Where shape keys, an armature or other deforming modifiers put the vertices; not when they add some.
        shown = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
        if len(shown.vertices) != len(mesh.vertices) or len(shown.loops) != len(mesh.loops):
            shown = mesh
        points = [world_to_camera_view(scene, cam_obj, obj.matrix_world @ v.co) for v in shown.vertices]
        if all(p.z <= 0 for p in points) and cam_obj.data.type != 'ORTHO':
            return {"status": "error", "message": f"Object '{object_name}' is behind camera '{cam_obj.name}'"}
        if not mesh.uv_layers:
            mesh.uv_layers.new(name="UVMap")
        uv_data = mesh.uv_layers.active.data
        for loop in mesh.loops:
            uv_data[loop.index].uv = points[loop.vertex_index][:2]
        mesh.update()

    behind = sum(p.z <= 0 for p in points)
    if behind:
        warnings.append(f"{behind} of {len(points)} vertices are behind the camera; their UVs are not usable.")
    outside = sum(not (-1e-4 <= p.x <= 1.0001 and -1e-4 <= p.y <= 1.0001) for p in points if p.z > 0)
    if outside:
        warnings.append(f"{outside} of {len(points)} vertices are outside the camera picture, so their UVs are outside 0 to 1.")
    if cam_obj.data.type == 'PANO':
        warnings.append("The camera is panoramic; the projection used is that of a perspective camera.")

    source = camera_name if camera_name else cam_obj.name
    return checks.with_warnings({
        "status": "success",
        "object": object_name,
        "projected_from": source,
        "message": f"UVs projected from camera '{source}' onto '{object_name}'"
    }, warnings)


HANDLERS = {
    "unwrap_uv": unwrap_uv,
    "bake_texture": bake_texture,
    "create_uv_map": create_uv_map,
    "set_active_uv_map": set_active_uv_map,
    "list_uv_maps": list_uv_maps,
    "project_from_view": project_from_view,
}
