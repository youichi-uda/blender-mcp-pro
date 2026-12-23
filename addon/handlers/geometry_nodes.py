"""
Blender addon handler for Geometry Nodes operations.
Provides functions to create, inspect, and manipulate Geometry Nodes modifiers and node trees.
"""

import bpy

from . import checks


def _fail(exc):
    return {"status": "error", "message": str(exc.args[0] if exc.args else exc)}


def _sock(sockets, name):
    """Return the enabled socket called `name` (some nodes have one socket per data type)."""
    found = [s for s in sockets if s.name == name]
    enabled = [s for s in found if getattr(s, "enabled", True)]
    if not (enabled or found):
        raise KeyError(f"socket '{name}' not found; available: {[s.name for s in sockets]}")
    return (enabled or found)[0]


def _scalar_kind(socket):
    """Return 'INT', 'FLOAT', 'BOOL' or None for a node / interface socket.

    Decided from the socket's own type, not from its index: node sockets carry
    `type` ('INT', 'VALUE', 'BOOLEAN'); 4.x+ interface sockets carry
    `socket_type` ('NodeSocketInt', ...); 3.x interface sockets carry
    `bl_socket_idname`. Falls back to the Python type of the current default.
    """
    stype = getattr(socket, "type", None)
    if stype in ("INT", "VALUE", "BOOLEAN"):
        return {"INT": "INT", "VALUE": "FLOAT", "BOOLEAN": "BOOL"}[stype]
    idname = getattr(socket, "socket_type", None) or getattr(socket, "bl_socket_idname", None) or ""
    for prefix, kind in (("NodeSocketInt", "INT"), ("NodeSocketFloat", "FLOAT"), ("NodeSocketBool", "BOOL")):
        if idname.startswith(prefix):
            return kind
    current = getattr(socket, "default_value", None)
    if isinstance(current, bool):
        return "BOOL"
    if isinstance(current, int):
        return "INT"
    if isinstance(current, float):
        return "FLOAT"
    return None


def _set_default(socket, value):
    """Set socket.default_value, coercing scalars to the socket's type.

    MCP/JSON clients often send whole numbers as floats (seed=3.0). Blender
    5.2 rejects a float on an int socket ("expected an int type, not float"),
    so ints get int(round(value)), floats get float(value), bools bool(value).
    """
    kind = _scalar_kind(socket)
    if kind and isinstance(value, (int, float)):
        if kind == "INT":
            value = int(round(value))
        elif kind == "FLOAT":
            value = float(value)
        elif kind == "BOOL":
            value = bool(value)
    socket.default_value = value


def _set_modifier_input(modifier, identifier, value):
    """Set a Geometry Nodes modifier input value (Blender 4.x and 5.2+).

    Blender 5.2 removed ID-property access on the modifier (mod["Socket_2"]
    raises "id properties not supported for this type"); the value lives at
    mod.properties.inputs.<identifier>.value instead.
    """
    props = getattr(modifier, "properties", None)
    if props is not None and hasattr(props, "inputs"):
        getattr(props.inputs, identifier).value = value
    else:
        modifier[identifier] = value
    modifier.id_data.update_tag()


def _instance_count(obj):
    """Instances that the object shows in this view layer."""
    obj.update_tag()
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    return sum(1 for inst in depsgraph.object_instances
               if inst.is_instance and inst.parent and inst.parent.original == obj)


def _own_transform_note(obj):
    """The copies use the mesh of the object without its scale and rotation."""
    _loc, rot, scale = obj.matrix_world.decompose()
    if any(abs(v - 1) > 1e-4 for v in scale) or any(abs(a) > 1e-4 for a in rot.to_euler()):
        return (f"'{obj.name}' has its own scale or rotation. The copies use its geometry without them; "
                "apply the transforms first if they should count.")
    return None


def get_geometry_nodes_status(object_name):
    """Check if an object has Geometry Nodes modifiers and return their info."""
    obj = bpy.data.objects.get(object_name)
    if not obj:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    gn_modifiers = []
    for mod in obj.modifiers:
        if mod.type == 'NODES':
            node_group_name = mod.node_group.name if mod.node_group else None
            gn_modifiers.append({
                "modifier_name": mod.name,
                "node_group_name": node_group_name,
            })

    return {
        "status": "ok",
        "object_name": object_name,
        "has_geometry_nodes": len(gn_modifiers) > 0,
        "modifiers": gn_modifiers,
    }


def get_node_group_info(node_group_name):
    """Get detailed information about a node group including nodes, links, and group I/O."""
    node_group = bpy.data.node_groups.get(node_group_name)
    if not node_group:
        return {"status": "error", "message": f"Node group '{node_group_name}' not found"}

    nodes_info = []
    for node in node_group.nodes:
        inputs = []
        for inp in node.inputs:
            input_data = {"name": inp.name, "type": inp.type,
                          "identifier": inp.identifier, "enabled": inp.enabled}
            if hasattr(inp, "default_value"):
                input_data["default_value"] = checks.plain(inp.default_value)
            inputs.append(input_data)

        outputs = []
        for out in node.outputs:
            outputs.append({"name": out.name, "type": out.type})

        nodes_info.append({
            "name": node.name,
            "type": node.type,
            "bl_idname": node.bl_idname,
            "location": list(node.location),
            "inputs": inputs,
            "outputs": outputs,
        })

    links_info = []
    for link in node_group.links:
        links_info.append({
            "from_node": link.from_node.name,
            "from_socket": link.from_socket.name,
            "from_socket_index": list(link.from_node.outputs).index(link.from_socket),
            "to_node": link.to_node.name,
            "to_socket": link.to_socket.name,
            "to_socket_index": list(link.to_node.inputs).index(link.to_socket),
        })

    # Group inputs and outputs
    group_inputs = []
    group_outputs = []
    try:
        # Blender 4.x
        for item in node_group.interface.items_tree:
            entry = {"name": item.name, "socket_type": item.socket_type if hasattr(item, "socket_type") else None}
            if hasattr(item, "in_out"):
                if item.in_out == 'INPUT':
                    group_inputs.append(entry)
                elif item.in_out == 'OUTPUT':
                    group_outputs.append(entry)
    except AttributeError:
        # Blender 3.x fallback
        for inp in node_group.inputs:
            group_inputs.append({"name": inp.name, "type": inp.type})
        for out in node_group.outputs:
            group_outputs.append({"name": out.name, "type": out.type})

    return {
        "status": "ok",
        "node_group_name": node_group_name,
        "nodes": nodes_info,
        "links": links_info,
        "group_inputs": group_inputs,
        "group_outputs": group_outputs,
    }


def create_geometry_nodes_modifier(object_name, node_group_name=None):
    """Add a Geometry Nodes modifier to an object, optionally using an existing node group."""
    obj = bpy.data.objects.get(object_name)
    if not obj:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    existing = bpy.data.node_groups.get(node_group_name) if node_group_name else None
    if existing is not None and existing.bl_idname != "GeometryNodeTree":
        return {"status": "error", "message": f"Node group '{node_group_name}' is a {existing.bl_idname}, not a Geometry Nodes group"}

    modifier = obj.modifiers.new(name="GeometryNodes", type='NODES')
    if modifier is None:
        return {"status": "error", "message": f"Object '{object_name}' ({obj.type}) cannot have a Geometry Nodes modifier"}

    if existing is not None:
        modifier.node_group = existing
    else:
        # Create a new node group
        ng = bpy.data.node_groups.new(name=node_group_name or "Geometry Nodes", type='GeometryNodeTree')

        group_input = ng.nodes.new('NodeGroupInput')
        group_input.location = (-200, 0)

        group_output = ng.nodes.new('NodeGroupOutput')
        group_output.location = (200, 0)

        # Add default geometry input and output sockets
        try:
            # Blender 4.x
            ng.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
            ng.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
        except AttributeError:
            # Blender 3.x fallback
            ng.inputs.new('NodeSocketGeometry', 'Geometry')
            ng.outputs.new('NodeSocketGeometry', 'Geometry')

        # Connect Group Input Geometry to Group Output Geometry
        ng.links.new(group_input.outputs[0], group_output.inputs[0])

        modifier.node_group = ng

    return {
        "status": "ok",
        "modifier_name": modifier.name,
        "node_group_name": modifier.node_group.name,
        "node_group_created": existing is None,
    }


def add_geometry_node(node_group_name, node_type, location=(0, 0), name=None):
    """Add a node of the given type to a geometry node group."""
    node_group = bpy.data.node_groups.get(node_group_name)
    if not node_group:
        return {"status": "error", "message": f"Node group '{node_group_name}' not found"}
    checks.editable(node_group)

    location = checks.vector("location", location, 2)
    try:
        node = node_group.nodes.new(type=node_type)
    except RuntimeError as e:
        return {"status": "error", "message": f"Failed to create node of type '{node_type}': {str(e)}"}

    node.location = location
    warnings = []
    if name:
        node.name = name
        node.label = name
        warnings.append(checks.differs("name", name, node.name))

    return checks.with_warnings({
        "status": "ok",
        "node_name": node.name,
        "node_type": node.bl_idname,
    }, warnings)


def connect_gn_nodes(node_group_name, from_node, from_socket, to_node, to_socket):
    """Create a link between two nodes in a geometry node group."""
    node_group = bpy.data.node_groups.get(node_group_name)
    if not node_group:
        return {"status": "error", "message": f"Node group '{node_group_name}' not found"}
    checks.editable(node_group)

    src_node = node_group.nodes.get(from_node)
    if not src_node:
        return {"status": "error", "message": f"Source node '{from_node}' not found"}

    dst_node = node_group.nodes.get(to_node)
    if not dst_node:
        return {"status": "error", "message": f"Destination node '{to_node}' not found"}

    warnings = []
    try:
        out_socket = checks.socket(src_node.outputs, from_socket, from_node, warnings)
        in_socket = checks.socket(dst_node.inputs, to_socket, to_node, warnings)
        checks.link_sockets(node_group, out_socket, in_socket, warnings)
        warnings.append(checks.used_note(node_group))
    except (KeyError, ValueError) as e:
        return _fail(e)

    return checks.with_warnings({
        "status": "ok",
        "message": f"Connected '{from_node}'.'{out_socket.name}' -> '{to_node}'.'{in_socket.name}'",
    }, warnings)


def set_gn_node_input(node_group_name, node_name, input_name, value):
    """Set the default value of a node input in a geometry node group."""
    node_group = bpy.data.node_groups.get(node_group_name)
    if not node_group:
        return {"status": "error", "message": f"Node group '{node_group_name}' not found"}
    checks.editable(node_group)

    node = node_group.nodes.get(node_name)
    if not node:
        return {"status": "error", "message": f"Node '{node_name}' not found"}

    warnings = []
    try:
        socket = checks.socket(node.inputs, input_name, node_name, warnings)
        actual = checks.set_socket(socket, value, f"Input '{socket.name}' on '{node_name}'", warnings)
        warnings.append(checks.used_note(node_group))
    except (KeyError, ValueError, TypeError) as e:
        return _fail(e)

    return checks.with_warnings({
        "status": "ok",
        "message": f"Set '{node_name}'.'{socket.name}' to {value}",
        "value": actual,
    }, warnings)


_SOCKET_TYPES = {
    "FLOAT": "NodeSocketFloat",
    "INT": "NodeSocketInt",
    "VECTOR": "NodeSocketVector",
    "BOOLEAN": "NodeSocketBool",
    "RGBA": "NodeSocketColor",
    "STRING": "NodeSocketString",
    "OBJECT": "NodeSocketObject",
    "COLLECTION": "NodeSocketCollection",
    "MATERIAL": "NodeSocketMaterial",
    "GEOMETRY": "NodeSocketGeometry",
}


def _group_sockets(node_group, in_out):
    if hasattr(node_group, "interface"):
        return [i for i in node_group.interface.items_tree if getattr(i, "in_out", None) == in_out]
    return list(node_group.inputs if in_out == 'INPUT' else node_group.outputs)


def _same_name_note(node_group, in_out, name):
    if any(s.name == name for s in _group_sockets(node_group, in_out)):
        return f"The group already had an {in_out.lower()} named '{name}'; now there are two with this name."
    return None


def add_gn_group_input(node_group_name, input_name, input_type, default_value=None):
    """Add a group-level input socket to a geometry node group."""
    node_group = bpy.data.node_groups.get(node_group_name)
    if not node_group:
        return {"status": "error", "message": f"Node group '{node_group_name}' not found"}
    checks.editable(node_group)


    socket_type = _SOCKET_TYPES.get(input_type)
    if not socket_type:
        return {"status": "error", "message": f"Unknown input type '{input_type}'. Valid types: {list(_SOCKET_TYPES)}"}
    warnings = [_same_name_note(node_group, 'INPUT', checks.text("input_name", input_name))]
    if default_value is not None:
        default_value = checks.socket_value(
            {"FLOAT": "VALUE"}.get(input_type, input_type), f"default_value of '{input_name}'", default_value, warnings)

    try:
        # Blender 4.x
        new_input = node_group.interface.new_socket(
            name=input_name, in_out='INPUT', socket_type=socket_type
        )
    except AttributeError:
        # Blender 3.x fallback
        new_input = node_group.inputs.new(socket_type, input_name)

    if default_value is not None:
        new_input.default_value = default_value

    # Modifiers that already use this group keep the value the socket had when
    # it was created (0 / empty), not the default set just now. Push the
    # default into them so the new input takes effect.
    updated = []
    identifier = getattr(new_input, "identifier", None)
    if default_value is not None and identifier:
        for o in bpy.data.objects:
            for m in o.modifiers:
                if m.type == 'NODES' and m.node_group == node_group:
                    try:
                        _set_modifier_input(m, identifier, new_input.default_value)
                        updated.append(f"{o.name}/{m.name}")
                    except Exception as e:  # noqa: BLE001
                        warnings.append(f"The modifier {o.name}/{m.name} did not take the default value: {e}")

    result = {
        "status": "ok",
        "input_name": input_name,
        "socket_type": socket_type,
    }
    if updated:
        result["modifiers_updated"] = updated
    return checks.with_warnings(result, warnings)


def add_gn_group_output(node_group_name, output_name, output_type):
    """Add a group-level output socket to a geometry node group."""
    node_group = bpy.data.node_groups.get(node_group_name)
    if not node_group:
        return {"status": "error", "message": f"Node group '{node_group_name}' not found"}
    checks.editable(node_group)


    socket_type = _SOCKET_TYPES.get(output_type)
    if not socket_type:
        return {"status": "error", "message": f"Unknown output type '{output_type}'. Valid types: {list(_SOCKET_TYPES)}"}
    warnings = [_same_name_note(node_group, 'OUTPUT', checks.text("output_name", output_name))]

    try:
        # Blender 4.x
        node_group.interface.new_socket(
            name=output_name, in_out='OUTPUT', socket_type=socket_type
        )
    except AttributeError:
        # Blender 3.x fallback
        node_group.outputs.new(socket_type, output_name)

    return checks.with_warnings({
        "status": "ok",
        "output_name": output_name,
        "socket_type": socket_type,
    }, warnings)


def list_gn_node_types():
    """Return a categorized dictionary of common geometry node types."""
    return {
        "status": "ok",
        "node_types": {
            "Mesh Primitives": {
                "GeometryNodeMeshGrid": "Grid",
                "GeometryNodeMeshCube": "Cube",
                "GeometryNodeMeshUVSphere": "UV Sphere",
                "GeometryNodeMeshCylinder": "Cylinder",
                "GeometryNodeMeshCone": "Cone",
            },
            "Curve Primitives": {
                "GeometryNodeCurvePrimitiveLine": "Curve Line",
                "GeometryNodeCurvePrimitiveCircle": "Curve Circle",
            },
            "Curve Operations": {
                "GeometryNodeCurveToMesh": "Curve to Mesh",
                "GeometryNodeFillCurve": "Fill Curve",
            },
            "Mesh Operations": {
                "GeometryNodeMeshBoolean": "Mesh Boolean",
                "GeometryNodeExtrudeMesh": "Extrude Mesh",
                "GeometryNodeSubdivideMesh": "Subdivide Mesh",
                "GeometryNodeScaleElements": "Scale Elements",
                "GeometryNodeMergeByDistance": "Merge by Distance",
            },
            "Point Operations": {
                "GeometryNodeDistributePointsOnFaces": "Distribute Points on Faces",
                "GeometryNodeInstanceOnPoints": "Instance on Points",
            },
            "Geometry": {
                "GeometryNodeJoinGeometry": "Join Geometry",
                "GeometryNodeRealizeInstances": "Realize Instances",
                "GeometryNodeTransform": "Transform",
                "GeometryNodeSetPosition": "Set Position",
                "GeometryNodeSetMaterial": "Set Material",
            },
            "Input": {
                "GeometryNodeInputPosition": "Position",
            },
            "Attribute": {
                "GeometryNodeAttributeStatistic": "Attribute Statistic",
                "GeometryNodeCaptureAttribute": "Capture Attribute",
            },
            "Math": {
                "ShaderNodeMath": "Math",
                "ShaderNodeVectorMath": "Vector Math",
                "FunctionNodeBooleanMath": "Boolean Math",
                "FunctionNodeCompare": "Compare",
            },
            "Utilities": {
                "GeometryNodeSwitch": "Switch",
                "FunctionNodeRandomValue": "Random Value",
                "GeometryNodeViewer": "Viewer",
            },
        },
    }


def get_gn_node_tree(node_group_name):
    """Return the full node tree structure: nodes with input values and links."""
    node_group = bpy.data.node_groups.get(node_group_name)
    if not node_group:
        return {"status": "error", "message": f"Node group '{node_group_name}' not found"}

    nodes_info = []
    for node in node_group.nodes:
        inputs = []
        for inp in node.inputs:
            input_data = {"name": inp.name, "type": inp.type, "is_linked": inp.is_linked,
                          "identifier": inp.identifier, "enabled": inp.enabled}
            if hasattr(inp, "default_value"):
                input_data["default_value"] = checks.plain(inp.default_value)
            inputs.append(input_data)

        outputs = []
        for out in node.outputs:
            outputs.append({"name": out.name, "type": out.type, "is_linked": out.is_linked})

        nodes_info.append({
            "name": node.name,
            "type": node.bl_idname,
            "location": list(node.location),
            "inputs": inputs,
            "outputs": outputs,
        })

    links_info = []
    for link in node_group.links:
        links_info.append({
            "from_node": link.from_node.name,
            "from_socket": link.from_socket.name,
            "from_socket_index": list(link.from_node.outputs).index(link.from_socket),
            "to_node": link.to_node.name,
            "to_socket": link.to_socket.name,
            "to_socket_index": list(link.to_node.inputs).index(link.to_socket),
        })

    return {
        "status": "ok",
        "node_group_name": node_group_name,
        "nodes": nodes_info,
        "links": links_info,
    }


def _realize_at_output(node_group):
    """Put a Realize Instances node before the output of the group; returns a function that takes it out again.

    Blender applies only the mesh of the result, so instances would be lost without a word.
    """
    outputs = [n for n in node_group.nodes if n.bl_idname == 'NodeGroupOutput' and n.is_active_output]
    inp = next((s for s in outputs[0].inputs if s.type == 'GEOMETRY'), None) if outputs else None
    if inp is None or not inp.is_linked or inp.links[0].is_muted or node_group.library:
        return None
    source = inp.links[0].from_socket
    node = node_group.nodes.new('GeometryNodeRealizeInstances')
    node_group.links.new(source, node.inputs['Geometry'])
    node_group.links.new(node.outputs['Geometry'], inp)

    def undo():
        node_group.links.new(source, inp)
        node_group.nodes.remove(node)
    return undo


def _besides_own(obj, modifier_name, realized=False, uv_names=None):
    """Types of everything but its own mesh (or curves, or points) that this modifier alone makes: one entry per instance, and one per
    curves, points or volume part; realized: what is left after the instances became real geometry.
    Looked up on a copy, so that a hidden object counts too and nothing is changed.
    uv_names: a set that gets the names of the UV maps with which the instances render.
    Refuses what would crash Blender."""
    trial = obj.copy()
    ng = None
    try:
        bpy.context.scene.collection.objects.link(trial)
        trial.hide_viewport = False
        for m in list(trial.modifiers):
            if m.name != modifier_name:
                trial.modifiers.remove(m)
            else:
                m.show_viewport = True  # applying works on a modifier that is off, too
        if realized:
            ng = trial.modifiers[0].node_group.copy()
            trial.modifiers[0].node_group = ng
            _realize_at_output(ng)
        trial.update_tag()
        bpy.context.view_layer.update()
        graph = bpy.context.evaluated_depsgraph_get()
        found = []
        for inst in graph.object_instances:
            if inst.is_instance and inst.parent and inst.parent.original == trial:
                found.append(inst.object.type)
                if uv_names is not None and inst.object.type == 'MESH':
                    uv_names.update(uv.name for uv in inst.object.data.uv_layers if uv.active_render)
        if obj.type == 'POINTCLOUD' and not found and bpy.app.version < (4, 5) and not len(trial.evaluated_get(graph).data.points):
            raise ValueError(f"Modifier '{modifier_name}' leaves no points on '{obj.name}', and this Blender version crashes when such a "
                             "modifier is applied")
        return found
    finally:
        bpy.data.objects.remove(trial)
        if ng:
            bpy.data.node_groups.remove(ng)


_KEEPS = {'MESH': "the mesh", 'CURVES': "the curves", 'POINTCLOUD': "the points", 'GREASEPENCIL': "the strokes"}  # what applying leaves
_PART_NAMES = {'MESH': "a mesh", 'CURVE': "curves", 'CURVES': "curves", 'POINTCLOUD': "points", 'VOLUME': "a volume", 'GREASEPENCIL': "Grease Pencil strokes"}


def apply_geometry_nodes(object_name, modifier_name=None):
    """Apply a Geometry Nodes modifier on an object."""
    obj = bpy.data.objects.get(object_name)
    if not obj:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    if modifier_name:
        mod = obj.modifiers.get(modifier_name)
        if not mod:
            return {"status": "error", "message": f"Modifier '{modifier_name}' not found on '{object_name}'"}
        if mod.type != 'NODES':
            return {"status": "error", "message": f"Modifier '{modifier_name}' is not a Geometry Nodes modifier"}
    else:
        # Find first GN modifier
        mod = None
        for m in obj.modifiers:
            if m.type == 'NODES':
                mod = m
                break
        if not mod:
            return {"status": "error", "message": f"No Geometry Nodes modifier found on '{object_name}'"}

    mod_name = mod.name
    uv_names = {uv.name for uv in obj.data.uv_layers if uv.active_render} if obj.type == 'MESH' else set()
    parts = _besides_own(obj, mod_name, uv_names=uv_names) if obj.type in _KEEPS and mod.node_group else []
    if parts and mod.node_group.library:
        return {"status": "error", "message": f"The node group '{mod.node_group.name}' is linked from another file and makes instances "
                                              "(or curves or points), which Blender drops when it applies the modifier. "
                                              "Make the node group local first"}
    # Only instances on a mesh can be made real here
    lost = _besides_own(obj, mod_name, realized=True) if parts and obj.type == 'MESH' else parts
    if lost:
        names = " and ".join(sorted({_PART_NAMES.get(kind, kind.lower()) for kind in lost}))
        return {"status": "error", "message": f"Modifier '{mod_name}' makes {names} (itself or as instances) besides {_KEEPS[obj.type]}, which "
                                              "Blender drops when it applies the modifier. Change that in the node group first"}
    warnings = []
    above = list(obj.modifiers)[:list(obj.modifiers).index(mod)]
    if above:
        warnings.append(f"'{mod_name}' was not the first modifier; the result may differ, because "
                        f"{', '.join(m.name for m in above)} had not been applied before it.")

    # modifier_apply needs the object to be the active one
    view_layer = bpy.context.view_layer
    active = view_layer.objects.active
    undo = _realize_at_output(mod.node_group) if parts else None
    try:
        view_layer.objects.active = obj
        if hasattr(bpy.context, "temp_override"):
            with bpy.context.temp_override(object=obj):
                bpy.ops.object.modifier_apply(modifier=mod_name)
        else:
            override = {"object": obj, "active_object": obj}
            bpy.ops.object.modifier_apply(override, modifier=mod_name)
    except RuntimeError as e:
        return {"status": "error", "message": f"Failed to apply modifier '{mod_name}': {str(e)}"}
    finally:
        if undo:
            undo()
        if view_layer.objects.active != active:
            view_layer.objects.active = active
    if obj.modifiers.get(mod_name) is not None:
        return {"status": "error", "message": f"Blender did not apply modifier '{mod_name}'"}
    without = [kind for kind in parts if kind in ('LIGHT', 'CAMERA', 'EMPTY', 'SPEAKER', 'ARMATURE', 'LATTICE')]
    if len(parts) > len(without):
        warnings.append(f"The modifier made {len(parts) - len(without)} instances; they are real geometry of '{object_name}' now.")
        if len(uv_names) > 1:
            warnings.append(f"The UV maps of '{object_name}' and of the instances have different names ({', '.join(sorted(uv_names))}), and one mesh "
                            "renders with one of them, so textures can look wrong. Undo, give the maps the same name and apply again.")
    if without:
        warnings.append(f"The modifier also made {len(without)} instances of {', '.join(sorted(set(without)))} objects; "
                        "those have no geometry and are gone.")

    return checks.with_warnings({
        "status": "ok",
        "message": f"Applied modifier '{mod_name}' on '{object_name}'",
    }, warnings)


def remove_geometry_node(node_group_name, node_name):
    """Remove a node from a geometry node group."""
    node_group = bpy.data.node_groups.get(node_group_name)
    if not node_group:
        return {"status": "error", "message": f"Node group '{node_group_name}' not found"}
    checks.editable(node_group)

    node = node_group.nodes.get(node_name)
    if not node:
        return {"status": "error", "message": f"Node '{node_name}' not found in '{node_group_name}'"}

    node_group.nodes.remove(node)

    return checks.with_warnings({
        "status": "ok",
        "message": f"Removed node '{node_name}' from '{node_group_name}'",
    }, [checks.used_note(node_group)])


def _add_setup(obj, modifier_name, group_name, build):
    """A new modifier with a new node group that build(group) fills. Returns the modifier, or None if obj cannot have one."""
    modifier = obj.modifiers.new(name=modifier_name, type='NODES')
    if modifier is None:
        return None
    ng = bpy.data.node_groups.new(name=group_name, type='GeometryNodeTree')
    try:
        build(ng)
        modifier.node_group = ng
    except Exception:
        _remove_setup(obj, modifier, ng)
        raise
    return modifier


def _remove_setup(obj, modifier, ng):
    obj.modifiers.remove(modifier)
    bpy.data.node_groups.remove(ng)


def _align_node(ng):
    """The node that turns a normal into a rotation; before Blender 4.2 it has another name."""
    for idname in _ALIGN_NODES:
        try:
            return ng.nodes.new(idname)
        except RuntimeError:
            if idname == _ALIGN_NODES[-1]:
                raise


_ALIGN_NODES = ("FunctionNodeAlignRotationToVector", "FunctionNodeAlignEulerToVector")
_GEOMETRY_TYPES = ('MESH', 'CURVE', 'SURFACE', 'FONT', 'META', 'CURVES', 'POINTCLOUD', 'VOLUME')


def _can_be_copied(obj):
    """Objects with geometry, and Empties that show a collection."""
    return obj.type in _GEOMETRY_TYPES or (obj.type == 'EMPTY' and obj.instance_type == 'COLLECTION' and obj.instance_collection is not None)


def _only_copies(obj):
    """The names of what the object shows when that is only instances, without a face of its own; else an empty list."""
    graph = bpy.context.evaluated_depsgraph_get()
    shown = obj.evaluated_get(graph)
    try:
        mesh = shown.data if obj.type == 'MESH' else shown.to_mesh()
        if mesh is not None and len(getattr(mesh, "polygons", ())):
            return []
    except RuntimeError:        # no mesh can be made of it
        pass
    finally:
        if obj.type != 'MESH':
            shown.to_mesh_clear()
    return sorted({(inst.object.data or inst.object).name for inst in graph.object_instances
                   if inst.is_instance and inst.parent and inst.parent.original == obj})


def _scatter_nodes(ng, inst_obj, density, seed, scale_min, scale_max, align_to_normal, on_copies=False):
    # Create sockets
    try:
        ng.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
        ng.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
        density_socket = ng.interface.new_socket(name="Density", in_out='INPUT', socket_type='NodeSocketFloat')
        _set_default(density_socket, density)
        seed_socket = ng.interface.new_socket(name="Seed", in_out='INPUT', socket_type='NodeSocketInt')
        _set_default(seed_socket, seed)
    except AttributeError:
        ng.inputs.new('NodeSocketGeometry', 'Geometry')
        ng.outputs.new('NodeSocketGeometry', 'Geometry')
        inp = ng.inputs.new('NodeSocketFloat', 'Density')
        _set_default(inp, density)
        inp = ng.inputs.new('NodeSocketInt', 'Seed')
        _set_default(inp, seed)

    # Create nodes
    group_in = ng.nodes.new('NodeGroupInput')
    group_in.location = (-600, 0)

    group_out = ng.nodes.new('NodeGroupOutput')
    group_out.location = (600, 0)

    distribute = ng.nodes.new('GeometryNodeDistributePointsOnFaces')
    distribute.location = (-200, 0)
    distribute.distribute_method = 'POISSON'

    instance_on = ng.nodes.new('GeometryNodeInstanceOnPoints')
    instance_on.location = (100, 0)

    obj_info = ng.nodes.new('GeometryNodeObjectInfo')
    obj_info.location = (-200, -200)
    _sock(obj_info.inputs, 'Object').default_value = inst_obj
    # ORIGINAL: use the instance mesh as-is. RELATIVE would add the instance
    # object's own offset (relative to the target) to every copy.
    obj_info.transform_space = 'ORIGINAL'

    join = ng.nodes.new('GeometryNodeJoinGeometry')
    join.location = (350, 0)

    # Random scale. Set data_type first: Random Value has one Min/Max socket
    # pair per data type, and only the active one is enabled (indices differ
    # between Blender versions, so sockets are looked up by name).
    random_val = ng.nodes.new('FunctionNodeRandomValue')
    random_val.location = (-200, -400)
    random_val.data_type = 'FLOAT'
    _set_default(_sock(random_val.inputs, 'Min'), scale_min)
    _set_default(_sock(random_val.inputs, 'Max'), scale_max)

    # Connect nodes (by socket name, enabled sockets only)
    surface = _sock(group_in.outputs, 'Geometry')
    if not on_copies:
        # Only the mesh itself gets points, not the copies that an earlier setup put on it.
        only_mesh = ng.nodes.new('GeometryNodeSeparateComponents')
        only_mesh.location = (-400, 0)
        ng.links.new(surface, only_mesh.inputs[0])
        surface = _sock(only_mesh.outputs, 'Mesh')
    ng.links.new(surface, _sock(distribute.inputs, 'Mesh'))
    ng.links.new(_sock(group_in.outputs, 'Density'), _sock(distribute.inputs, 'Density Max'))
    ng.links.new(_sock(group_in.outputs, 'Seed'), _sock(distribute.inputs, 'Seed'))
    ng.links.new(_sock(group_in.outputs, 'Seed'), _sock(random_val.inputs, 'Seed'))

    ng.links.new(_sock(distribute.outputs, 'Points'), _sock(instance_on.inputs, 'Points'))
    ng.links.new(_sock(obj_info.outputs, 'Geometry'), _sock(instance_on.inputs, 'Instance'))
    ng.links.new(_sock(random_val.outputs, 'Value'), _sock(instance_on.inputs, 'Scale'))

    if align_to_normal:
        # Normal is a vector; Instance on Points.Rotation is a rotation.
        # Align Rotation to Vector turns the normal into a rotation whose Z
        # axis follows the surface.
        align = _align_node(ng)
        align.location = (-200, -600)
        align.axis = 'Z'
        ng.links.new(_sock(distribute.outputs, 'Normal'), _sock(align.inputs, 'Vector'))
        ng.links.new(_sock(align.outputs, 'Rotation'), _sock(instance_on.inputs, 'Rotation'))

    ng.links.new(_sock(group_in.outputs, 'Geometry'), _sock(join.inputs, 'Geometry'))  # Original geometry
    ng.links.new(_sock(instance_on.outputs, 'Instances'), _sock(join.inputs, 'Geometry'))

    ng.links.new(_sock(join.outputs, 'Geometry'), _sock(group_out.inputs, 'Geometry'))


def create_scatter_setup(object_name, instance_object, density=10.0, seed=0, scale_min=0.8, scale_max=1.2, align_to_normal=True):
    """Create a complete scatter/distribute setup using Geometry Nodes.

    Distributes instances of instance_object on the surface of object_name.

    Args:
        object_name: Target mesh to scatter on.
        instance_object: Object to use as instances.
        density: Points per unit area (higher = more instances).
        seed: Random seed for distribution.
        scale_min: Minimum random scale factor.
        scale_max: Maximum random scale factor.
        align_to_normal: If True, instances align to surface normal.
    """
    obj = bpy.data.objects.get(object_name)
    if not obj:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    inst_obj = bpy.data.objects.get(instance_object)
    if not inst_obj:
        return {"status": "error", "message": f"Instance object '{instance_object}' not found"}
    if inst_obj == obj:
        return {"status": "error", "message": f"'{object_name}' cannot be scattered on itself; use another instance_object"}
    if not _can_be_copied(inst_obj):
        return {"status": "error", "message": f"Instance object '{instance_object}' is a {inst_obj.type}, which has no geometry to copy"}
    checks.number("density", density, low=0)
    checks.number("seed", seed, integer=True)
    checks.number("scale_min", scale_min)
    checks.number("scale_max", scale_max)
    align_to_normal = checks.flag("align_to_normal", align_to_normal)

    others = _instance_count(obj)
    copies = _only_copies(obj) if others else []
    modifier = _add_setup(obj, "Scatter", f"Scatter_{instance_object}",
                          lambda ng: _scatter_nodes(ng, inst_obj, density, seed, scale_min, scale_max, align_to_normal, bool(copies)))
    if modifier is None:
        return {"status": "error", "message": f"Object '{object_name}' ({obj.type}) cannot have a Geometry Nodes modifier"}

    ng = modifier.node_group
    instances = max(0, _instance_count(obj) - others)  # earlier modifiers can have made some
    warnings = [_own_transform_note(inst_obj)]
    if any(abs(v - 1) > 1e-4 for v in obj.matrix_world.to_scale()):
        warnings.append(f"'{object_name}' is scaled. The density counts for its unscaled surface, and the copies are scaled with it; "
                        "apply the scale first if that is not wanted.")
    if instances == 0:
        warnings.append("The result shows no instances. The target needs faces, must be visible, and the density must not be too low for its area."
                        + (" Instances of earlier modifiers get no copies; a Realize Instances node there makes them real faces."
                           if others and not copies else ""))
    elif len(copies) > 1:
        warnings.append(f"'{object_name}' has no faces of its own, only instances, so the new copies are on all of them: {', '.join(copies[:10])}.")

    return checks.with_warnings({
        "status": "ok",
        "object": object_name,
        "instance_object": instance_object,
        "modifier_name": modifier.name,
        "node_group_name": ng.name,
        "density": density,
        "seed": seed,
        "instances": instances,
    }, warnings)


def _array_nodes(ng, obj, count, scale, align_to_curve):
    try:
        ng.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
        ng.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
        count_socket = ng.interface.new_socket(name="Count", in_out='INPUT', socket_type='NodeSocketInt')
        _set_default(count_socket, count)
        scale_socket = ng.interface.new_socket(name="Scale", in_out='INPUT', socket_type='NodeSocketFloat')
        _set_default(scale_socket, scale)
    except AttributeError:
        ng.inputs.new('NodeSocketGeometry', 'Geometry')
        ng.outputs.new('NodeSocketGeometry', 'Geometry')
        inp = ng.inputs.new('NodeSocketInt', 'Count')
        _set_default(inp, count)
        inp = ng.inputs.new('NodeSocketFloat', 'Scale')
        _set_default(inp, scale)

    # Create nodes
    group_in = ng.nodes.new('NodeGroupInput')
    group_in.location = (-600, 0)

    group_out = ng.nodes.new('NodeGroupOutput')
    group_out.location = (600, 0)

    curve_to_points = ng.nodes.new('GeometryNodeCurveToPoints')
    curve_to_points.location = (-200, 0)
    curve_to_points.mode = 'COUNT'

    instance_on = ng.nodes.new('GeometryNodeInstanceOnPoints')
    instance_on.location = (200, 0)

    src_info = ng.nodes.new('GeometryNodeObjectInfo')
    src_info.location = (-200, -300)
    _sock(src_info.inputs, 'Object').default_value = obj
    # ORIGINAL: each copy is the object's own mesh, placed only by the curve
    # points. RELATIVE would also add the object's offset from the curve.
    src_info.transform_space = 'ORIGINAL'

    # Connect. The modifier lives on the curve, so the curve geometry comes
    # from Group Input. (v1.3.5 read the curve through an Object Info node
    # that pointed at the curve itself: a dependency cycle that evaluated to
    # zero instances.)
    curve = _sock(group_in.outputs, 'Geometry')
    if bpy.app.version < (4, 5):
        # Curve to Points of older versions also hands on the vertices of a mesh, which then get copies.
        # Instances first become real: a curve can come as one.
        real = ng.nodes.new('GeometryNodeRealizeInstances')
        real.location = (-500, 100)
        only_curve = ng.nodes.new('GeometryNodeSeparateComponents')
        only_curve.location = (-350, 100)
        ng.links.new(curve, real.inputs[0])
        ng.links.new(real.outputs[0], only_curve.inputs[0])
        curve = only_curve.outputs['Curve']
    ng.links.new(curve, _sock(curve_to_points.inputs, 'Curve'))
    ng.links.new(_sock(group_in.outputs, 'Count'), _sock(curve_to_points.inputs, 'Count'))

    ng.links.new(_sock(curve_to_points.outputs, 'Points'), _sock(instance_on.inputs, 'Points'))
    ng.links.new(_sock(src_info.outputs, 'Geometry'), _sock(instance_on.inputs, 'Instance'))
    ng.links.new(_sock(group_in.outputs, 'Scale'), _sock(instance_on.inputs, 'Scale'))

    if align_to_curve:
        ng.links.new(_sock(curve_to_points.outputs, 'Rotation'), _sock(instance_on.inputs, 'Rotation'))

    ng.links.new(_sock(instance_on.outputs, 'Instances'), _sock(group_out.inputs, 'Geometry'))


def create_array_along_curve(object_name, curve_name, count=10, scale=1.0, align_to_curve=True):
    """Create an array of instances along a curve using Geometry Nodes.

    Args:
        object_name: Object to instance along the curve.
        curve_name: Curve object to distribute along.
        count: Number of instances.
        scale: Scale factor for each instance.
        align_to_curve: If True, instances rotate to follow the curve tangent.
    """
    obj = bpy.data.objects.get(object_name)
    if not obj:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    curve_obj = bpy.data.objects.get(curve_name)
    if not curve_obj:
        return {"status": "error", "message": f"Curve object '{curve_name}' not found"}
    if curve_obj == obj:
        return {"status": "error", "message": f"'{object_name}' cannot be arrayed along itself; curve_name must be another object"}
    if not _can_be_copied(obj):
        return {"status": "error", "message": f"Object '{object_name}' is a {obj.type}, which has no geometry to copy"}
    checks.number("count", count, low=1, integer=True)
    checks.number("scale", scale)
    align_to_curve = checks.flag("align_to_curve", align_to_curve)

    modifier = _add_setup(curve_obj, "ArrayAlongCurve", f"ArrayAlongCurve_{object_name}",
                          lambda ng: _array_nodes(ng, obj, count, scale, align_to_curve))
    if modifier is None:
        return {"status": "error", "message": f"Object '{curve_name}' ({curve_obj.type}) cannot have a Geometry Nodes modifier"}

    ng = modifier.node_group
    instances = _instance_count(curve_obj)
    if instances == 0 and curve_obj.type not in ('CURVE', 'CURVES'):
        _remove_setup(curve_obj, modifier, ng)
        return {"status": "error", "message": f"'{curve_name}' is a {curve_obj.type} and gives no curve; curve_name must be a curve object"}

    result = {
        "status": "ok",
        "object": object_name,
        "curve": curve_name,
        "modifier_name": modifier.name,
        "node_group_name": ng.name,
        "count": count,
        "instances": instances,
        "hint": f"The modifier is on '{curve_name}'. '{object_name}' itself stays where it is; hide it if only the copies should show.",
    }
    warnings = [_own_transform_note(obj)]
    if any(abs(v - 1) > 1e-4 for v in curve_obj.matrix_world.to_scale()):
        warnings.append(f"'{curve_name}' is scaled, and the copies are scaled with it; apply the scale first if that is not wanted.")
    if instances == 0:
        warnings.append("The curve evaluated to zero instances. Check that it is a visible CURVE object with at least one spline.")
    elif instances != count and obj.type == 'EMPTY':
        warnings.append(f"'{object_name}' shows a collection; with all its objects that is {instances} instances.")
    elif instances != count:
        warnings.append(f"'{curve_name}' has several splines; each one got {count}, {instances} in all.")
    return checks.with_warnings(result, warnings)


HANDLERS = {
    "get_geometry_nodes_status": get_geometry_nodes_status,
    "get_node_group_info": get_node_group_info,
    "create_geometry_nodes_modifier": create_geometry_nodes_modifier,
    "add_geometry_node": add_geometry_node,
    "connect_gn_nodes": connect_gn_nodes,
    "set_gn_node_input": set_gn_node_input,
    "add_gn_group_input": add_gn_group_input,
    "add_gn_group_output": add_gn_group_output,
    "list_gn_node_types": list_gn_node_types,
    "get_gn_node_tree": get_gn_node_tree,
    "apply_geometry_nodes": apply_geometry_nodes,
    "remove_geometry_node": remove_geometry_node,
    "create_scatter_setup": create_scatter_setup,
    "create_array_along_curve": create_array_along_curve,
}
