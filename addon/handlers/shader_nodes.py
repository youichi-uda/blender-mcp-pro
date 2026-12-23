import contextlib
import json
import os
import re
import time

import bpy

from . import checks, render


def _block(material_name=None, node_group=None):
    """The data-block that _get_tree() takes the nodes from."""
    return bpy.data.node_groups.get(node_group) if node_group else bpy.data.materials.get(material_name)


@contextlib.contextmanager
def _paint_kept(image, warnings):
    """Blender reads an image again when its color space is set; paint and bakes that are in no file yet would be gone."""
    tiled = image.source == 'TILED'
    if tiled and image.packed_files and image.is_dirty:
        raise ValueError(f"The tiles of the image '{image.name}' were painted after they were packed, and changing the color space would clear "
                         "that. Pack the image again first.")
    if tiled and not image.packed_files and (image.is_dirty or not all(
            os.path.isfile(bpy.path.abspath(image.filepath_raw.replace("<UDIM>", str(tile.number)))) for tile in image.tiles)):
        raise ValueError(f"The image '{image.name}' has tiles that are not saved, and changing the color space would clear them. "
                         "Save the image first.")
    if tiled or not image.is_dirty:
        yield
        return
    pixels = _pixels(image)
    yield
    image.pixels.foreach_set(pixels)
    image.update()
    warnings.append(f"The image '{image.name}' is not saved in a file or packed yet. Its pixels are kept, but save it before you close Blender.")


def _pixels(image):
    import numpy
    pixels = numpy.empty(len(image.pixels), dtype=numpy.float32)
    image.pixels.foreach_get(pixels)
    return pixels


def _same_pixels(image, other):
    """Compares through bytes where the pixels are bytes: the floats of an 8K image take 1 GB."""
    import numpy
    if tuple(image.size) != tuple(other.size) or image.is_float != other.is_float:
        return False
    first = _pixels(image)
    if not image.is_float:
        first *= 255
        first = numpy.rint(first, out=first).astype(numpy.uint8)
    second = _pixels(other)
    if not image.is_float:
        second *= 255
        second = numpy.rint(second, out=second).astype(numpy.uint8)
    return numpy.array_equal(first, second)


_read_files = {}        # session_uid of an image -> _stamp() of the file when the image was the same


def _stamp(path):
    """(path, time, size) of the file; None when it was written just now and could change again without a new time."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (path, info.st_mtime_ns, info.st_size) if abs(time.time() - info.st_mtime) > 2 else None


def _read_again(image, path, warnings):
    """An image that was loaded before keeps its old picture when the file changes."""
    if image.source != 'FILE':
        return
    if image.is_dirty:
        warnings.append(f"The image '{image.name}' was loaded before and has unsaved changes. They stay; the file was not read again.")
        return
    if not image.has_data and not image.packed_file:
        image.reload()
        return
    if image.packed_file:
        with open(path, "rb") as file:
            if file.read() == image.packed_file.data:
                return
    stamp, uid = _stamp(path), getattr(image, "session_uid", None)     # no such number before Blender 4.2
    if stamp and uid and not image.packed_file and _read_files.get(uid) == stamp:
        return
    new = bpy.data.images.load(path, check_existing=False)
    try:
        if new.size[0] == 0:
            raise ValueError(f"'{path}' is not an image that Blender can read.")
        new.colorspace_settings.name, new.alpha_mode = image.colorspace_settings.name, image.alpha_mode
        if _same_pixels(new, image):
            _read_files[uid] = stamp
            return
    finally:
        bpy.data.images.remove(new)
    if image.packed_file:
        warnings.append(f"The image '{image.name}' was loaded before and is packed. The packed picture stays; the file has another one.")
        return
    image.reload()
    warnings.append(f"The file has changed since '{image.name}' was loaded, so it was read again, also for everything else that uses the image.")


def create_shader_node(material_name, node_type, location=(0, 0)):
    """Create a shader node in the specified material's node tree."""
    mat = bpy.data.materials.get(material_name)
    if not mat:
        return {"error": f"Material '{material_name}' not found"}
    location = checks.vector("location", location, 2)
    checks.editable(mat)
    if mat.node_tree is None:
        # Try the type elsewhere first: a node tree cannot be taken away from a material again.
        trial = bpy.data.materials.new(name="trial")
        try:
            trial.use_nodes = True
            trial.node_tree.nodes.new(type=node_type)
        finally:
            bpy.data.materials.remove(trial)
    had_nodes = mat.use_nodes
    if not had_nodes:
        mat.use_nodes = True
    tree = mat.node_tree
    try:
        node = tree.nodes.new(type=node_type)
    except Exception:
        if not had_nodes:
            mat.use_nodes = False
        raise
    node.location = location
    return {
        "name": node.name,
        "type": node.bl_idname,
        "location": [node.location.x, node.location.y],
    }


def _is_color(output, depth=0):
    """True if the output gives a color, also through reroutes and mixes; False for a vector and for what is not known."""
    node = output.node
    if node.type != 'REROUTE' and (output.type != 'RGBA' or node.type in ('GROUP', 'GROUP_INPUT', 'ATTRIBUTE', 'COMBINE_COLOR', 'COMBRGB')):
        return False
    sources = [link.from_socket for inp in node.inputs if inp.type == 'RGBA' or node.type == 'REROUTE' for link in inp.links]
    if not sources:
        return node.type != 'REROUTE'
    return depth < 20 and all(_is_color(source, depth + 1) for source in sources)


def connect_shader_nodes(material_name, from_node, from_socket, to_node, to_socket):
    """Connect two shader nodes via their sockets."""
    tree, err = _get_tree(material_name)
    if err:
        return err
    node_from = tree.nodes.get(from_node)
    if not node_from:
        return {"error": f"Node '{from_node}' not found"}
    node_to = tree.nodes.get(to_node)
    if not node_to:
        return {"error": f"Node '{to_node}' not found"}

    warnings = []
    output = checks.socket(node_from.outputs, from_socket, from_node, warnings)
    inp = checks.socket(node_to.inputs, to_socket, to_node, warnings)
    checks.link_sockets(tree, output, inp, warnings)
    if (node_from.type == 'TEX_IMAGE' and output.name == "Color" and node_from.image and node_from.image.colorspace_settings.name == "sRGB"
            and (inp.type in ('VALUE', 'VECTOR') or node_to.type == 'NORMAL_MAP')):
        warnings.append(f"The image '{node_from.image.name}' is sRGB, so its values are changed as colors. If it holds data (normals, roughness, "
                        "a mask), set the node property image.colorspace_settings.name to 'Non-Color'.")
    if inp.type == 'VECTOR' and inp.name.endswith("Normal") and node_to.type != 'GROUP' and _is_color(output):
        warnings.append(f"{to_node}[{inp.name}] needs a normal, not a color, so the shading will be wrong. Put a Normal Map node between them "
                        "(ShaderNodeNormalMap; for a height picture ShaderNodeBump, input Height).")
    warnings.append(checks.used_note(_block(material_name)))
    return checks.with_warnings(
        {"status": "ok", "message": f"Connected {from_node}[{from_socket}] -> {to_node}[{to_socket}]"}, warnings)


def disconnect_shader_nodes(material_name, node_name, input_name):
    """Remove links connected to a specific input on a node."""
    tree, err = _get_tree(material_name)
    if err:
        return err
    node = tree.nodes.get(node_name)
    if not node:
        return {"error": f"Node '{node_name}' not found"}

    warnings = []
    inp = checks.socket(node.inputs, input_name, node_name, warnings)

    links_to_remove = [link for link in tree.links if link.to_socket == inp]
    for link in links_to_remove:
        tree.links.remove(link)
    if not links_to_remove:
        warnings.append(f"{node_name}[{input_name}] had no link; nothing was changed.")
    else:
        warnings.append(checks.used_note(_block(material_name)))
    return checks.with_warnings(
        {"status": "ok", "message": f"Disconnected {len(links_to_remove)} link(s) from {node_name}[{input_name}]"}, warnings)


def set_shader_node_value(material_name, node_name, input_name, value):
    """Set the default_value of a node input. Handles float, vector, and color."""
    tree, err = _get_tree(material_name)
    if err:
        return err
    node = tree.nodes.get(node_name)
    if not node:
        return {"error": f"Node '{node_name}' not found"}

    warnings = []
    inp = checks.socket(node.inputs, input_name, node_name, warnings)
    actual = checks.set_socket(inp, value, f"{node_name}[{input_name}]", warnings)
    if inp.hide_value and not inp.is_linked:
        warnings.append(f"{node_name}[{input_name}] is only used when a node is connected to it; its own value has no effect.")
    warnings.append(checks.used_note(_block(material_name)))

    return checks.with_warnings(
        {"status": "ok", "message": f"Set {node_name}[{input_name}] = {value}", "value": actual}, warnings)


def get_shader_node_tree(material_name):
    """Return the full node tree: nodes with inputs and links."""
    mat = bpy.data.materials.get(material_name)
    if not mat:
        return {"error": f"Material '{material_name}' not found"}
    if not mat.use_nodes:
        return {"error": f"Material '{material_name}' does not use nodes"}
    tree = mat.node_tree

    nodes_info = []
    for node in tree.nodes:
        inputs_info = []
        for inp in node.inputs:
            inp_data = {"name": inp.name, "type": inp.type, "identifier": inp.identifier, "enabled": inp.enabled}
            if hasattr(inp, "default_value"):
                inp_data["default_value"] = checks.plain(inp.default_value)
            inputs_info.append(inp_data)
        info = {
            "name": node.name,
            "type": node.bl_idname,
            "location": [node.location.x, node.location.y],
            "inputs": inputs_info,
        }
        if node.select:
            info["selected"] = True
        if getattr(node, "color_ramp", None) is not None:
            info["color_ramp"] = _ramp_info(node.color_ramp)
        if node.bl_idname == "ShaderNodeTexImage":
            img = node.image
            info["image"] = None if img is None else {
                "name": img.name, "size": list(img.size), "color_space": img.colorspace_settings.name,
            }
        nodes_info.append(info)

    links_info = []
    for link in tree.links:
        links_info.append({
            "from_node": link.from_node.name,
            "from_socket": link.from_socket.name,
            "from_socket_index": list(link.from_node.outputs).index(link.from_socket),
            "to_node": link.to_node.name,
            "to_socket": link.to_socket.name,
            "to_socket_index": list(link.to_node.inputs).index(link.to_socket),
        })

    active = tree.nodes.active
    return {"active_node": active.name if active else None, "nodes": nodes_info, "links": links_info}


def delete_shader_node(material_name, node_name):
    """Remove a node from the material's node tree."""
    tree, err = _get_tree(material_name)
    if err:
        return err
    node = tree.nodes.get(node_name)
    if not node:
        return {"error": f"Node '{node_name}' not found"}
    tree.nodes.remove(node)
    return checks.with_warnings({"status": "ok", "message": f"Deleted node '{node_name}' from '{material_name}'"},
                                [checks.used_note(_block(material_name))])


def add_image_texture_node(material_name, image_path=None, image_name=None, width=1024, height=1024,
                           color_space=None, node_name=None, make_active=False, location=None):
    """Create a ShaderNodeTexImage with an image.

    image_path: load an image file. Otherwise image_name: use that image if it
    exists, or create a new blank width x height image with that name.
    color_space: e.g. 'sRGB' or 'Non-Color' (data maps, bake targets).
    make_active: make the node the active (selected) node, e.g. the bake target.
    """
    mat = bpy.data.materials.get(material_name)
    if not mat:
        return {"error": f"Material '{material_name}' not found"}
    if not image_path and not image_name:
        return {"error": "Give image_path (load a file) or image_name (existing image, or a new blank one)"}
    checks.editable(mat)
    if location is not None:
        location = checks.vector("location", location, 2)
    if node_name is not None:
        checks.text("node_name", node_name)
    spaces = [i.identifier for i in bpy.types.Image.bl_rna.properties["colorspace_settings"]
              .fixed_type.properties["name"].enum_items]
    if color_space and spaces and color_space not in spaces:
        raise ValueError(f"Unknown color_space '{color_space}' (e.g. 'sRGB', 'Non-Color')")

    warnings = []
    created = False
    if image_path:
        abs_path = os.path.abspath(bpy.path.abspath(image_path))
        known, stamp = set(bpy.data.images), _stamp(abs_path)
        image = bpy.data.images.load(abs_path, check_existing=True)
        if image in known:
            _read_again(image, abs_path, warnings)
        else:
            _read_files[getattr(image, "session_uid", None)] = stamp
        if image.size[0] == 0:
            if image not in known:
                bpy.data.images.remove(image)
            raise ValueError(f"'{abs_path}' is not an image that Blender can read.")
        if image_name and image_name != image.name:
            old_name, shared = image.name, image.users > image.use_fake_user
            image.name = image_name
            warnings.append(checks.differs("image_name", image_name, image.name))
            if shared:
                warnings.append(f"The image was loaded before as '{old_name}' and is used elsewhere; it is renamed there too.")
    else:
        image = bpy.data.images.get(image_name)
        if image is None:
            width = checks.number("width", width, low=1, integer=True)
            height = checks.number("height", height, low=1, integer=True)
            image = bpy.data.images.new(image_name, width=width, height=height)
            created = True

    if color_space and color_space != image.colorspace_settings.name:
        checks.editable(image)
        shared = image.users > image.use_fake_user
        with _paint_kept(image, warnings):
            image.colorspace_settings.name = color_space
        if shared:
            warnings.append(f"The image '{image.name}' is also used elsewhere; its color space changed there too.")

    if not mat.use_nodes:
        mat.use_nodes = True
    tree = mat.node_tree
    node = tree.nodes.new(type="ShaderNodeTexImage")
    node.image = image
    if node_name:
        node.name = node_name
        node.label = node_name
        warnings.append(checks.differs("node_name", node_name, node.name))
    if location is not None:
        node.location = location
    if make_active:
        _make_active(tree, node)

    return checks.with_warnings({
        "name": node.name,
        "image": image.name,
        "image_created": created,
        "size": list(image.size),
        "color_space": image.colorspace_settings.name,
        "active": tree.nodes.active == node,
    }, warnings)


def _single_shader_material(name, node_type, output, values):
    """A new material with one shader on the output. values: input name -> value."""
    checks.text("name", name)
    for key, value in values.items():
        if key == "Color":
            checks.color("color", value)
        else:
            checks.number(key.lower(), value)
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    tree = mat.node_tree
    tree.nodes.clear()

    output_node = tree.nodes.new(type="ShaderNodeOutputMaterial")
    output_node.location = (300, 0)

    node = tree.nodes.new(type=node_type)
    node.location = (0, 0)
    warnings = [checks.differs("name", name, mat.name)]
    for key, value in values.items():
        checks.set_socket(node.inputs[key], value, key.lower(), warnings)

    tree.links.new(node.outputs[output], output_node.inputs["Surface"])
    if node_type == "ShaderNodeBsdfGlass":
        warnings.append(render.show_behind(mat))
    return checks.with_warnings({"material": mat.name}, warnings)


def create_emission_material(name, color=(1, 1, 1, 1), strength=1.0):
    """Create a material with an Emission shader connected to the output."""
    return _single_shader_material(name, "ShaderNodeEmission", "Emission", {"Color": color, "Strength": strength})


def create_glass_material(name, color=(1, 1, 1, 1), ior=1.45, roughness=0.0):
    """Create a material with a Glass BSDF shader connected to the output."""
    return _single_shader_material(name, "ShaderNodeBsdfGlass", "BSDF", {"Color": color, "IOR": ior, "Roughness": roughness})


def _get_tree(material_name=None, node_group=None):
    """Return (node_tree, error_dict). node_group selects bpy.data.node_groups
    (shader groups or Geometry Nodes groups) instead of a material."""
    if node_group:
        ng = bpy.data.node_groups.get(node_group)
        if ng is None:
            return None, {"error": f"Node group '{node_group}' not found"}
        checks.editable(ng)
        return ng, None
    mat = bpy.data.materials.get(material_name) if material_name else None
    if not mat:
        return None, {"error": f"Material '{material_name}' not found"}
    if mat.node_tree is None:
        return None, {"error": f"Material '{material_name}' does not use nodes"}
    checks.editable(mat)
    return mat.node_tree, None


def _make_active(tree, node, select=True, deselect_others=True):
    if deselect_others:
        for n in tree.nodes:
            n.select = False
    node.select = select
    tree.nodes.active = node


def set_active_shader_node(material_name=None, node_name=None, select=True, deselect_others=True, node_group=None):
    """Make a node the active node of a material's node tree (e.g. the Image
    Texture node that Cycles bakes into) and set the node selection."""
    tree, err = _get_tree(material_name, node_group)
    if err:
        return err
    node = tree.nodes.get(node_name) if node_name else None
    if not node:
        return {"error": f"Node '{node_name}' not found. Nodes: {[n.name for n in tree.nodes]}"}
    _make_active(tree, node, select=bool(select), deselect_others=bool(deselect_others))
    return {
        "status": "ok",
        "active_node": tree.nodes.active.name if tree.nodes.active else None,
        "selected": [n.name for n in tree.nodes if n.select],
    }


_RAMP_INTERPOLATION = ("EASE", "CARDINAL", "LINEAR", "B_SPLINE", "CONSTANT")
_RAMP_MODE = ("RGB", "HSV", "HSL")
_RAMP_HUE = ("NEAR", "FAR", "CW", "CCW")


def _parse_stops(stops):
    if isinstance(stops, str):
        stops = json.loads(stops)
    if not isinstance(stops, (list, tuple)) or not stops:
        raise ValueError("stops must be a non-empty list of {position, color} or [position, color]")
    out = []
    for i, st in enumerate(stops):
        if isinstance(st, dict):
            pos = st.get("position", st.get("pos"))
            col = st.get("color", st.get("colour"))
            alpha = st.get("alpha")
        elif isinstance(st, (list, tuple)) and len(st) == 2:
            pos, col = st
            alpha = None
        else:
            raise ValueError(f"stop {i}: expected {{'position': p, 'color': [r,g,b(,a)]}} or [p, [r,g,b(,a)]], got {st!r}")
        if pos is None or col is None:
            raise ValueError(f"stop {i}: needs both position and color")
        pos = float(checks.number(f"stop {i}: position", pos))
        if not 0.0 <= pos <= 1.0:
            raise ValueError(f"stop {i}: position {pos} is outside 0..1")
        col = [float(checks.number(f"stop {i}: color", c)) for c in col]
        if len(col) == 3:
            col.append(1.0 if alpha is None else float(alpha))
        elif len(col) == 4:
            if alpha is not None:
                col[3] = float(alpha)
        else:
            raise ValueError(f"stop {i}: color needs 3 or 4 values, got {len(col)}")
        out.append((pos, col))
    if len(out) > 32:
        raise ValueError(f"A color ramp holds at most 32 stops, got {len(out)}.")
    out.sort(key=lambda s: s[0])
    return out


def _ramp_info(ramp):
    return {
        "interpolation": ramp.interpolation,
        "color_mode": ramp.color_mode,
        "hue_interpolation": ramp.hue_interpolation,
        "stops": [{"position": round(e.position, 6), "color": [round(c, 6) for c in e.color]} for e in ramp.elements],
    }


def set_color_ramp(material_name=None, node_name=None, stops=None, interpolation=None, color_mode=None,
                   hue_interpolation=None, node_group=None):
    """Set the stops of a Color Ramp (or any node with a color_ramp).

    stops replaces ALL stops: [{"position": 0.3, "color": [r, g, b, a]}, ...]
    (or [[0.3, [r, g, b]], ...]; alpha defaults to 1). Pass the full list to
    add or remove stops. interpolation: EASE, CARDINAL, LINEAR, B_SPLINE,
    CONSTANT. color_mode: RGB, HSV, HSL. hue_interpolation: NEAR, FAR, CW, CCW.
    """
    tree, err = _get_tree(material_name, node_group)
    if err:
        return err
    node = tree.nodes.get(node_name) if node_name else None
    if not node:
        return {"error": f"Node '{node_name}' not found. Nodes: {[n.name for n in tree.nodes]}"}
    ramp = getattr(node, "color_ramp", None)
    if ramp is None:
        return {"error": f"Node '{node_name}' ({node.bl_idname}) has no color_ramp"}

    warnings = []
    parsed = _parse_stops(stops) if stops is not None else None
    if interpolation is not None and str(interpolation).upper() not in _RAMP_INTERPOLATION:
        return {"error": f"Unknown interpolation '{interpolation}'. Valid: {list(_RAMP_INTERPOLATION)}"}

    if color_mode is not None:
        color_mode = checks.choice("color_mode", color_mode, _RAMP_MODE)
    if hue_interpolation is not None:
        hue_interpolation = checks.choice("hue_interpolation", hue_interpolation, _RAMP_HUE)

    if color_mode is not None:
        ramp.color_mode = color_mode
    if hue_interpolation is not None:
        ramp.hue_interpolation = hue_interpolation
    if interpolation is not None:
        ramp.interpolation = str(interpolation).upper()

    if parsed is not None:
        els = ramp.elements
        while len(els) > 1:
            els.remove(els[len(els) - 1])
        for pos, _col in parsed[1:]:
            els.new(pos)
        # After all are there, so that two stops at one position keep the given order.
        for e, (pos, col) in zip(els, parsed):
            e.position = pos
            e.color = col
            warnings.append(checks.differs(f"color of the stop at {pos:g}", col, e.color))

    if ramp.color_mode == "RGB":
        if hue_interpolation is not None:
            warnings.append("hue_interpolation has no effect in color_mode RGB; it needs HSV or HSL.")
    elif interpolation is not None:
        warnings.append(f"interpolation has no effect in color_mode {ramp.color_mode}; it needs RGB.")
    warnings.append(checks.used_note(_block(material_name, node_group)))
    return checks.with_warnings({"status": "ok", "node": node.name, "color_ramp": _ramp_info(ramp)}, warnings)


_PATH_TOKEN = re.compile(r"""^([A-Za-z_]\w*)(?:\[(-?\d+|"[^"]*"|'[^']*')\])?$""")

_ID_COLLECTIONS = {
    "Image": "images", "Object": "objects", "Material": "materials", "Texture": "textures",
    "Collection": "collections", "NodeTree": "node_groups", "ShaderNodeTree": "node_groups",
    "GeometryNodeTree": "node_groups", "Text": "texts", "Mesh": "meshes",
}


def _resolve_path(root, path):
    """Walk 'a.b[0].c' from root. Returns (owner, attr, index_or_None)."""
    parts = path.split(".")
    obj = root
    for k, part in enumerate(parts):
        m = _PATH_TOKEN.match(part)
        if not m:
            raise ValueError(f"Bad property path segment '{part}' in '{path}'")
        attr, idx = m.group(1), m.group(2)
        if idx is not None and idx[0] in "\"'":
            idx = idx[1:-1]
        elif idx is not None:
            idx = int(idx)
        last = k == len(parts) - 1
        if not hasattr(obj, attr):
            raise ValueError(f"'{'.'.join(parts[:k]) or type(root).__name__}' has no property '{attr}'")
        if last:
            return obj, attr, idx
        obj = getattr(obj, attr)
        if idx is not None:
            obj = obj[idx]
    raise ValueError(f"Empty property path '{path}'")


def _coerce_pointer(owner, attr, value):
    """Turn an ID name into the datablock for pointer properties (node.image = 'Rock_Normal')."""
    if not isinstance(value, str):
        return value
    prop = owner.bl_rna.properties.get(attr)
    if prop is None or prop.type != "POINTER":
        return value
    fixed = prop.fixed_type.identifier
    coll_name = _ID_COLLECTIONS.get(fixed)
    if coll_name is None:
        return value
    datablock = getattr(bpy.data, coll_name).get(value)
    if datablock is None:
        raise ValueError(f"{fixed} '{value}' not found in bpy.data.{coll_name}")
    return datablock


def set_shader_node_property(material_name, node_name, property_name, value, node_group=None):
    """Set a property directly on a node (e.g., blend_type, operation, interpolation).

    property_name may be a dotted path ('image.colorspace_settings.name',
    'color_ramp.elements[0].position'). Pointer properties take a datablock
    name (image='Rock_Normal'). property_name 'color_ramp' with a list of
    stops is the same as set_color_ramp.
    """
    tree, err = _get_tree(material_name, node_group)
    if err:
        return err
    node = tree.nodes.get(node_name)
    if not node:
        return {"error": f"Node '{node_name}' not found"}
    if property_name in ("color_ramp", "color_ramp.elements", "elements") and hasattr(node, "color_ramp") \
            and isinstance(value, (list, tuple, dict, str)):
        if isinstance(value, dict):
            return set_color_ramp(material_name, node_name, stops=value.get("stops", value.get("elements")),
                                  interpolation=value.get("interpolation"), color_mode=value.get("color_mode"),
                                  hue_interpolation=value.get("hue_interpolation"), node_group=node_group)
        return set_color_ramp(material_name, node_name, stops=value, node_group=node_group)
    if property_name in ("active", "is_active"):
        return set_active_shader_node(material_name, node_name, select=True, deselect_others=True, node_group=node_group)

    try:
        owner, attr, idx = _resolve_path(node, property_name)
    except ValueError as e:
        return {"error": f"Node '{node_name}': {e}"}
    notes = []
    checks.editable(owner.id_data)
    if idx is not None:
        getattr(owner, attr)[idx] = value
    else:
        value = _coerce_pointer(owner, attr, value)
        space = isinstance(owner.id_data, bpy.types.Image) and isinstance(owner, bpy.types.ColorManagedInputColorspaceSettings)
        with _paint_kept(owner.id_data, notes) if space else contextlib.nullcontext():
            setattr(owner, attr, value)
    cur = getattr(owner, attr)
    if idx is not None:
        cur = cur[idx]
    cur = cur.name if hasattr(cur, "name") and not isinstance(cur, str) else checks.plain(cur)
    warnings = [*notes, checks.unused_links(node)]
    if property_name.split("[")[0] not in ("name", "label", "location", "width", "select", "hide", "color", "use_custom_color"):
        warnings.append(checks.used_note(_block(material_name, node_group)))
    if not isinstance(value, bpy.types.ID):
        warnings.append(checks.differs(property_name, value, cur))
    return checks.with_warnings(
        {"status": "ok", "message": f"Set {node_name}.{property_name} = {checks.plain(value)}", "value": cur}, warnings)


HANDLERS = {
    "create_shader_node": create_shader_node,
    "connect_shader_nodes": connect_shader_nodes,
    "disconnect_shader_nodes": disconnect_shader_nodes,
    "set_shader_node_value": set_shader_node_value,
    "get_shader_node_tree": get_shader_node_tree,
    "delete_shader_node": delete_shader_node,
    "add_image_texture_node": add_image_texture_node,
    "create_emission_material": create_emission_material,
    "create_glass_material": create_glass_material,
    "set_shader_node_property": set_shader_node_property,
    "set_active_shader_node": set_active_shader_node,
    "set_color_ramp": set_color_ramp,
}
