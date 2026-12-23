import bpy

from . import checks


def create_material(name):
    """Create a new material with nodes enabled."""
    mat = bpy.data.materials.new(name=checks.text("name", name))
    mat.use_nodes = True
    return checks.with_warnings({"material_name": mat.name}, [checks.differs("name", name, mat.name)])


def _object_for_material(object_name):
    """Return (object, error_dict); the object can hold materials."""
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return None, {"error": f"Object '{object_name}' not found"}
    if not hasattr(obj.data, "materials"):
        return None, {"error": f"Object '{object_name}' ({obj.type}) cannot have materials"}
    return obj, None


def _shared_note(obj, index):
    """A material on the data of several objects changes all of them, except where the slot has its own."""
    others = [o.name for o in bpy.data.objects if o.data == obj.data and o != obj
              and index < len(o.material_slots) and o.material_slots[index].link == "DATA"]
    if obj.material_slots[index].link == "DATA" and others:
        return f"'{obj.name}' shares its data with {', '.join(others)}, so the material changed there too."
    return None


def _grease_pencil_note(obj, mat):
    """Grease Pencil leaves a slot empty when the material has no Grease Pencil settings: add them."""
    if obj.type not in ("GREASEPENCIL", "GPENCIL") or mat.grease_pencil is not None:
        return None
    bpy.data.materials.create_gpencil_data(mat)
    return f"'{mat.name}' had no Grease Pencil settings, which '{obj.name}' needs to show it; the default ones were added."


def assign_material(object_name, material_name):
    """Assign a material to an object."""
    obj, err = _object_for_material(object_name)
    if err:
        return err

    mat = bpy.data.materials.get(material_name)
    if mat is None:
        return {"error": f"Material '{material_name}' not found"}

    warnings = [_grease_pencil_note(obj, mat)]
    if len(obj.material_slots) == 0:
        obj.data.materials.append(mat)
    else:
        obj.material_slots[0].material = mat

    warnings.append(_shared_note(obj, 0))
    if len(obj.material_slots) > 1:
        warnings.append(f"'{object_name}' has {len(obj.material_slots)} material slots; only slot 0 was changed. "
                        "Use set_material_slot for the others.")
    return checks.with_warnings(
        {"message": f"Material '{material_name}' assigned to object '{object_name}'"}, warnings)


# Parameter -> input name in Blender 4.0+, then the name in 3.x.
_PRINCIPLED_INPUTS = {
    "base_color": ("Base Color",),
    "metallic": ("Metallic",),
    "roughness": ("Roughness",),
    "specular": ("Specular IOR Level", "Specular"),
    "emission_color": ("Emission Color", "Emission"),
    "emission_strength": ("Emission Strength",),
    "alpha": ("Alpha",),
    "transmission_weight": ("Transmission Weight", "Transmission"),
    "ior": ("IOR",),
    "subsurface_weight": ("Subsurface Weight", "Subsurface"),
    "coat_weight": ("Coat Weight", "Clearcoat"),
    "sheen_weight": ("Sheen Weight", "Sheen"),
    "anisotropic": ("Anisotropic",),
}


def _engine_target():
    engine = bpy.context.scene.render.engine
    return "CYCLES" if engine == "CYCLES" else "EEVEE" if "EEVEE" in engine else "ALL"


def _output_node(tree):
    """The Material Output that the render engine of the scene uses, or None."""
    return tree.get_output_node(_engine_target())


def _upstream(node):
    """Names of all nodes that lead into *node*."""
    seen, todo = set(), [node] if node else []
    while todo:
        for inp in todo.pop().inputs:
            for link in inp.links:
                if link.from_node.name not in seen:
                    seen.add(link.from_node.name)
                    todo.append(link.from_node)
    return seen


def set_principled_bsdf(
    material_name,
    base_color=None,
    metallic=None,
    roughness=None,
    specular=None,
    emission_color=None,
    emission_strength=None,
    alpha=None,
    transmission_weight=None,
    transmission=None,  # legacy alias
    ior=None,
    subsurface_weight=None,
    coat_weight=None,
    sheen_weight=None,
    anisotropic=None,
    normal_strength=None,
):
    """Set Principled BSDF node properties on a material.

    Fix for Issue #190: Always checks for an existing Principled BSDF node
    before creating one, preventing duplicate nodes.

    normal_strength sets the Strength of the Normal Map or Bump node that is
    connected to the Normal input.
    """
    mat = bpy.data.materials.get(material_name)
    if mat is None:
        return {"error": f"Material '{material_name}' not found"}

    params = {
        "base_color": base_color,
        "metallic": metallic,
        "roughness": roughness,
        "specular": specular,
        "emission_color": emission_color,
        "emission_strength": emission_strength,
        "alpha": alpha,
        "transmission_weight": transmission_weight if transmission_weight is not None else transmission,
        "ior": ior,
        "subsurface_weight": subsurface_weight,
        "coat_weight": coat_weight,
        "sheen_weight": sheen_weight,
        "anisotropic": anisotropic,
        "normal_strength": normal_strength,
    }
    params = {k: v for k, v in params.items() if v is not None}
    warnings = []
    if not params:
        warnings.append(f"No value given, so none was set. Give at least one of: {', '.join([*_PRINCIPLED_INPUTS, 'normal_strength'])}.")
    for name, value in params.items():
        if name in ("base_color", "emission_color"):
            checks.color(name, value)
        else:
            checks.number(name, value)

    if normal_strength is not None and mat.node_tree is None:
        return {"error": f"normal_strength needs a Normal Map or Bump node; '{material_name}' does not use nodes"}
    checks.editable(mat)
    if base_color is not None and len(base_color) == 4 and base_color[3] != 1 and alpha is None:
        warnings.append("The fourth value of base_color is not used. Set alpha to make the material transparent.")
    first_nodes = mat.node_tree is None     # only before Blender 5.0
    had_nodes = mat.use_nodes
    if not had_nodes:
        mat.use_nodes = True
    node_tree = mat.node_tree
    if first_nodes:
        shader = next((n for n in node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if shader:
            shader.inputs["Base Color"].default_value = (*mat.diffuse_color[:3], 1)
            shader.inputs["Metallic"].default_value, shader.inputs["Roughness"].default_value = mat.metallic, mat.roughness
            warnings.append(f"'{material_name}' had no nodes; they were added with the color, metallic and roughness that it had.")

    # Fix for Issue #190 - Find existing Principled BSDF node instead of
    # always creating a new one, which caused duplicate nodes.
    # One that leads to the output comes before a loose one.
    visible = _upstream(_output_node(node_tree))
    found = [n for n in node_tree.nodes if n.type == "BSDF_PRINCIPLED"]
    found.sort(key=lambda n: n.name not in visible)
    principled_node = found[0] if found else None

    bump = None
    if normal_strength is not None:
        links = principled_node.inputs["Normal"].links if principled_node else ()
        bump = links[0].from_node if links else None
        if bump is None or bump.type not in ("NORMAL_MAP", "BUMP"):
            if not had_nodes:
                mat.use_nodes = False
            return {"error": "normal_strength needs a Normal Map or Bump node connected to the Normal input "
                             f"of the Principled BSDF; '{material_name}' has none"}

    if principled_node is None:
        principled_node = node_tree.nodes.new(type="ShaderNodeBsdfPrincipled")
        principled_node.location = (0, 0)

        # Connect to Material Output if one exists
        output_node = _output_node(node_tree)
        if output_node is None:
            output_node = node_tree.nodes.new(type="ShaderNodeOutputMaterial")
            output_node.location = (300, 0)
            if any(n.type == "OUTPUT_MATERIAL" and n != output_node for n in node_tree.nodes):
                output_node.target = _engine_target()
                warnings.append(f"'{material_name}' had no material output for the render engine of the scene; '{output_node.name}' was added.")

        surface = output_node.inputs["Surface"]
        if surface.is_linked:
            warnings.append(f"'{material_name}' had no Principled BSDF. One was added and now takes the place of "
                            f"'{surface.links[0].from_node.name}' at the material output.")
        node_tree.links.new(principled_node.outputs["BSDF"], surface)
    else:
        if len(found) > 1:
            warnings.append(f"'{material_name}' has {len(found)} Principled BSDF nodes; '{principled_node.name}' was changed.")
        if principled_node.name not in visible:
            warnings.append(f"'{principled_node.name}' is not connected to the material output, so the change is not visible.")

    set_values = {}
    for param_name, value in params.items():
        if param_name == "normal_strength":
            inp = bump.inputs["Strength"]
        else:
            inp = next((principled_node.inputs[n] for n in _PRINCIPLED_INPUTS[param_name] if n in principled_node.inputs), None)
        if inp is None:
            warnings.append(f"{param_name}: the Principled BSDF of this Blender version has no such input.")
            continue
        actual = checks.set_socket(inp, value, param_name, warnings)
        set_values[param_name] = value if checks.same(value, actual) else actual

    strength = principled_node.inputs.get("Emission Strength")
    if emission_color is not None and strength is not None and not strength.is_linked and strength.default_value == 0:
        warnings.append("The emission strength is 0, so the emission color is not visible. Set emission_strength too.")
    warnings.append(checks.used_note(mat))

    return checks.with_warnings({"material_name": material_name, "set_values": set_values}, warnings)


def get_material_info(material_name):
    """Return detailed information about a material's node tree."""
    mat = bpy.data.materials.get(material_name)
    if mat is None:
        return {"error": f"Material '{material_name}' not found"}

    result = {"name": mat.name, "nodes": [], "links": []}

    if not mat.use_nodes or mat.node_tree is None:
        return result

    for node in mat.node_tree.nodes:
        node_info = {
            "type": node.type,
            "name": node.name,
            "inputs": {},
        }
        # Several inputs can have one name: the first one in use keeps it, the others go by identifier.
        for inp in sorted(node.inputs, key=lambda s: not s.enabled):
            entry = {"type": inp.type}
            if hasattr(inp, "default_value"):
                entry["default_value"] = checks.plain(inp.default_value)
            node_info["inputs"][inp.identifier if inp.name in node_info["inputs"] else inp.name] = entry
        result["nodes"].append(node_info)

    for link in mat.node_tree.links:
        result["links"].append(
            {
                "from_node": link.from_node.name,
                "from_socket": link.from_socket.name,
                "to_node": link.to_node.name,
                "to_socket": link.to_socket.name,
            }
        )

    return result


def list_materials():
    """Return a list of all material names in the blend file."""
    return {"materials": [mat.name for mat in bpy.data.materials]}


def delete_material(name):
    """Remove a material from bpy.data.materials."""
    mat = bpy.data.materials.get(name)
    if mat is None:
        return {"error": f"Material '{name}' not found"}

    users = [o.name for o in bpy.data.objects if any(s.material == mat for s in o.material_slots)]
    others = [user.name for user in bpy.data.user_map(subset={mat}).get(mat, ()) if isinstance(user, bpy.types.NodeTree)]
    bpy.data.materials.remove(mat)
    warnings = []
    if others:
        warnings.append(f"The material was in use; its place is empty now in the node groups: {', '.join(others)}.")
    if users:
        warnings.append(f"The material was in use; its slots are empty now on: {', '.join(users)}.")
    return checks.with_warnings({"message": f"Material '{name}' deleted"}, warnings)


def set_material_slot(object_name, slot_index, material_name):
    """Set a specific material slot on an object to a given material."""
    obj, err = _object_for_material(object_name)
    if err:
        return err

    mat = bpy.data.materials.get(material_name)
    if mat is None:
        return {"error": f"Material '{material_name}' not found"}

    slot_index = checks.number("slot_index", slot_index, integer=True)
    if slot_index < 0 or slot_index >= len(obj.material_slots):
        return {
            "error": f"Slot index {slot_index} out of range "
            f"(object has {len(obj.material_slots)} slots)"
        }

    note = _grease_pencil_note(obj, mat)
    obj.material_slots[slot_index].material = mat
    return checks.with_warnings({
        "message": f"Material slot {slot_index} on '{object_name}' set to '{material_name}'"
    }, [note, _shared_note(obj, slot_index)])


HANDLERS = {
    "create_material": create_material,
    "assign_material": assign_material,
    "set_principled_bsdf": set_principled_bsdf,
    "get_material_info": get_material_info,
    "list_materials": list_materials,
    "delete_material": delete_material,
    "set_material_slot": set_material_slot,
}
