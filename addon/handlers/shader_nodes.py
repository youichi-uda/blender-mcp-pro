import json
import os
import re

import bpy


def _socket(sockets, key):
    """Socket by name, identifier or index ("0" counts as an index when no socket has that name)."""
    if isinstance(key, int):
        return sockets[key]
    sock = sockets.get(key)
    if sock is not None:
        return sock
    for sk in sockets:
        if sk.identifier == key:
            return sk
    if isinstance(key, str) and key.lstrip("-").isdigit():
        return sockets[int(key)]
    raise KeyError(f"Socket '{key}' not found. Available: {[sk.name for sk in sockets]}")


def create_shader_node(material_name, node_type, location=(0, 0)):
    """Create a shader node in the specified material's node tree."""
    mat = bpy.data.materials.get(material_name)
    if not mat:
        return {"error": f"Material '{material_name}' not found"}
    if not mat.use_nodes:
        mat.use_nodes = True
    tree = mat.node_tree
    node = tree.nodes.new(type=node_type)
    node.location = (location[0], location[1])
    return {
        "name": node.name,
        "type": node.bl_idname,
        "location": [node.location.x, node.location.y],
    }


def connect_shader_nodes(material_name, from_node, from_socket, to_node, to_socket):
    """Connect two shader nodes via their sockets."""
    mat = bpy.data.materials.get(material_name)
    if not mat:
        return {"error": f"Material '{material_name}' not found"}
    tree = mat.node_tree
    node_from = tree.nodes.get(from_node)
    if not node_from:
        return {"error": f"Node '{from_node}' not found"}
    node_to = tree.nodes.get(to_node)
    if not node_to:
        return {"error": f"Node '{to_node}' not found"}

    output = _socket(node_from.outputs, from_socket)
    inp = _socket(node_to.inputs, to_socket)

    tree.links.new(output, inp)
    return {"status": "ok", "message": f"Connected {from_node}[{from_socket}] -> {to_node}[{to_socket}]"}


def disconnect_shader_nodes(material_name, node_name, input_name):
    """Remove links connected to a specific input on a node."""
    mat = bpy.data.materials.get(material_name)
    if not mat:
        return {"error": f"Material '{material_name}' not found"}
    tree = mat.node_tree
    node = tree.nodes.get(node_name)
    if not node:
        return {"error": f"Node '{node_name}' not found"}

    inp = _socket(node.inputs, input_name)

    links_to_remove = [link for link in tree.links if link.to_socket == inp]
    for link in links_to_remove:
        tree.links.remove(link)
    return {"status": "ok", "message": f"Disconnected {len(links_to_remove)} link(s) from {node_name}[{input_name}]"}


def set_shader_node_value(material_name, node_name, input_name, value):
    """Set the default_value of a node input. Handles float, vector, and color."""
    mat = bpy.data.materials.get(material_name)
    if not mat:
        return {"error": f"Material '{material_name}' not found"}
    tree = mat.node_tree
    node = tree.nodes.get(node_name)
    if not node:
        return {"error": f"Node '{node_name}' not found"}

    inp = _socket(node.inputs, input_name)
    inp.default_value = value

    return {"status": "ok", "message": f"Set {node_name}[{input_name}] = {value}"}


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
            inp_data = {"name": inp.name, "type": inp.type}
            if hasattr(inp, "default_value"):
                val = inp.default_value
                try:
                    inp_data["default_value"] = list(val)
                except TypeError:
                    inp_data["default_value"] = val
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
            "to_node": link.to_node.name,
            "to_socket": link.to_socket.name,
        })

    active = tree.nodes.active
    return {"active_node": active.name if active else None, "nodes": nodes_info, "links": links_info}


def delete_shader_node(material_name, node_name):
    """Remove a node from the material's node tree."""
    mat = bpy.data.materials.get(material_name)
    if not mat:
        return {"error": f"Material '{material_name}' not found"}
    tree = mat.node_tree
    node = tree.nodes.get(node_name)
    if not node:
        return {"error": f"Node '{node_name}' not found"}
    tree.nodes.remove(node)
    return {"status": "ok", "message": f"Deleted node '{node_name}' from '{material_name}'"}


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
    if not mat.use_nodes:
        mat.use_nodes = True
    tree = mat.node_tree

    created = False
    if image_path:
        abs_path = os.path.abspath(bpy.path.abspath(image_path))
        image = bpy.data.images.load(abs_path, check_existing=True)
        if image_name:
            image.name = image_name
    else:
        image = bpy.data.images.get(image_name)
        if image is None:
            image = bpy.data.images.new(image_name, width=int(width), height=int(height))
            created = True

    if color_space:
        try:
            image.colorspace_settings.name = color_space
        except TypeError as e:
            raise ValueError(f"Unknown color_space '{color_space}' (e.g. 'sRGB', 'Non-Color'): {e}")

    node = tree.nodes.new(type="ShaderNodeTexImage")
    node.image = image
    if node_name:
        node.name = node_name
        node.label = node_name
    if location is not None:
        node.location = (location[0], location[1])
    if make_active:
        _make_active(tree, node)

    return {
        "name": node.name,
        "image": image.name,
        "image_created": created,
        "size": list(image.size),
        "color_space": image.colorspace_settings.name,
        "active": tree.nodes.active == node,
    }


def create_emission_material(name, color=(1, 1, 1, 1), strength=1.0):
    """Create a material with an Emission shader connected to the output."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    tree = mat.node_tree

    # Clear default nodes
    for node in tree.nodes:
        tree.nodes.remove(node)

    output_node = tree.nodes.new(type="ShaderNodeOutputMaterial")
    output_node.location = (300, 0)

    emission_node = tree.nodes.new(type="ShaderNodeEmission")
    emission_node.location = (0, 0)
    emission_node.inputs["Color"].default_value = color
    emission_node.inputs["Strength"].default_value = strength

    tree.links.new(emission_node.outputs["Emission"], output_node.inputs["Surface"])

    return {"material": mat.name}


def create_glass_material(name, color=(1, 1, 1, 1), ior=1.45, roughness=0.0):
    """Create a material with a Glass BSDF shader connected to the output."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    tree = mat.node_tree

    # Clear default nodes
    for node in tree.nodes:
        tree.nodes.remove(node)

    output_node = tree.nodes.new(type="ShaderNodeOutputMaterial")
    output_node.location = (300, 0)

    glass_node = tree.nodes.new(type="ShaderNodeBsdfGlass")
    glass_node.location = (0, 0)
    glass_node.inputs["Color"].default_value = color
    glass_node.inputs["IOR"].default_value = ior
    glass_node.inputs["Roughness"].default_value = roughness

    tree.links.new(glass_node.outputs["BSDF"], output_node.inputs["Surface"])

    return {"material": mat.name}


def _get_tree(material_name=None, node_group=None):
    """Return (node_tree, error_dict). node_group selects bpy.data.node_groups
    (shader groups or Geometry Nodes groups) instead of a material."""
    if node_group:
        ng = bpy.data.node_groups.get(node_group)
        if ng is None:
            return None, {"error": f"Node group '{node_group}' not found"}
        return ng, None
    mat = bpy.data.materials.get(material_name) if material_name else None
    if not mat:
        return None, {"error": f"Material '{material_name}' not found"}
    if mat.node_tree is None:
        return None, {"error": f"Material '{material_name}' does not use nodes"}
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
        pos = float(pos)
        if not 0.0 <= pos <= 1.0:
            raise ValueError(f"stop {i}: position {pos} is outside 0..1")
        col = [float(c) for c in col]
        if len(col) == 3:
            col.append(1.0 if alpha is None else float(alpha))
        elif len(col) == 4:
            if alpha is not None:
                col[3] = float(alpha)
        else:
            raise ValueError(f"stop {i}: color needs 3 or 4 values, got {len(col)}")
        out.append((pos, col))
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

    parsed = _parse_stops(stops) if stops is not None else None
    if interpolation is not None and str(interpolation).upper() not in _RAMP_INTERPOLATION:
        return {"error": f"Unknown interpolation '{interpolation}'. Valid: {list(_RAMP_INTERPOLATION)}"}

    if color_mode is not None:
        ramp.color_mode = str(color_mode).upper()
    if hue_interpolation is not None:
        ramp.hue_interpolation = str(hue_interpolation).upper()
    if interpolation is not None:
        ramp.interpolation = str(interpolation).upper()

    if parsed is not None:
        els = ramp.elements
        while len(els) > 1:
            els.remove(els[len(els) - 1])
        first = els[0]
        first.position = parsed[0][0]
        first.color = parsed[0][1]
        for pos, col in parsed[1:]:
            e = els.new(pos)
            e.color = col

    return {"status": "ok", "node": node.name, "color_ramp": _ramp_info(ramp)}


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
    if idx is not None:
        getattr(owner, attr)[idx] = value
    else:
        setattr(owner, attr, _coerce_pointer(owner, attr, value))
    cur = getattr(owner, attr)
    if idx is not None:
        cur = cur[idx]
    if hasattr(cur, "name") and not isinstance(cur, str):
        cur = cur.name
    else:
        try:
            cur = list(cur) if not isinstance(cur, str) else cur
        except TypeError:
            pass
    return {"status": "ok", "message": f"Set {node_name}.{property_name} = {value}", "value": cur}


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
