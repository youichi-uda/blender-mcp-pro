"""
Blender addon handler for Geometry Nodes operations.
Provides functions to create, inspect, and manipulate Geometry Nodes modifiers and node trees.
"""

import bpy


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
            input_data = {"name": inp.name, "type": inp.type}
            if hasattr(inp, "default_value"):
                try:
                    val = inp.default_value
                    if hasattr(val, "__len__"):
                        input_data["default_value"] = list(val)
                    else:
                        input_data["default_value"] = val
                except Exception:
                    pass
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
            "to_node": link.to_node.name,
            "to_socket": link.to_socket.name,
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

    modifier = obj.modifiers.new(name="GeometryNodes", type='NODES')

    if node_group_name and node_group_name in bpy.data.node_groups:
        modifier.node_group = bpy.data.node_groups[node_group_name]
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
    }


def add_geometry_node(node_group_name, node_type, location=(0, 0), name=None):
    """Add a node of the given type to a geometry node group."""
    node_group = bpy.data.node_groups.get(node_group_name)
    if not node_group:
        return {"status": "error", "message": f"Node group '{node_group_name}' not found"}

    try:
        node = node_group.nodes.new(type=node_type)
    except RuntimeError as e:
        return {"status": "error", "message": f"Failed to create node of type '{node_type}': {str(e)}"}

    node.location = (location[0], location[1])
    if name:
        node.name = name
        node.label = name

    return {
        "status": "ok",
        "node_name": node.name,
        "node_type": node.bl_idname,
    }


def connect_gn_nodes(node_group_name, from_node, from_socket, to_node, to_socket):
    """Create a link between two nodes in a geometry node group."""
    node_group = bpy.data.node_groups.get(node_group_name)
    if not node_group:
        return {"status": "error", "message": f"Node group '{node_group_name}' not found"}

    src_node = node_group.nodes.get(from_node)
    if not src_node:
        return {"status": "error", "message": f"Source node '{from_node}' not found"}

    dst_node = node_group.nodes.get(to_node)
    if not dst_node:
        return {"status": "error", "message": f"Destination node '{to_node}' not found"}

    # Resolve from_socket
    if isinstance(from_socket, int):
        if from_socket < len(src_node.outputs):
            out_socket = src_node.outputs[from_socket]
        else:
            return {"status": "error", "message": f"Output socket index {from_socket} out of range on '{from_node}'"}
    else:
        out_socket = src_node.outputs.get(from_socket)
        if not out_socket:
            return {"status": "error", "message": f"Output socket '{from_socket}' not found on '{from_node}'"}

    # Resolve to_socket
    if isinstance(to_socket, int):
        if to_socket < len(dst_node.inputs):
            in_socket = dst_node.inputs[to_socket]
        else:
            return {"status": "error", "message": f"Input socket index {to_socket} out of range on '{to_node}'"}
    else:
        in_socket = dst_node.inputs.get(to_socket)
        if not in_socket:
            return {"status": "error", "message": f"Input socket '{to_socket}' not found on '{to_node}'"}

    node_group.links.new(out_socket, in_socket)

    return {
        "status": "ok",
        "message": f"Connected '{from_node}'.'{out_socket.name}' -> '{to_node}'.'{in_socket.name}'",
    }


def set_gn_node_input(node_group_name, node_name, input_name, value):
    """Set the default value of a node input in a geometry node group."""
    node_group = bpy.data.node_groups.get(node_group_name)
    if not node_group:
        return {"status": "error", "message": f"Node group '{node_group_name}' not found"}

    node = node_group.nodes.get(node_name)
    if not node:
        return {"status": "error", "message": f"Node '{node_name}' not found"}

    # Resolve input socket
    if isinstance(input_name, int):
        if input_name < len(node.inputs):
            socket = node.inputs[input_name]
        else:
            return {"status": "error", "message": f"Input index {input_name} out of range on '{node_name}'"}
    else:
        socket = node.inputs.get(input_name)
        if not socket:
            return {"status": "error", "message": f"Input '{input_name}' not found on '{node_name}'"}

    if not hasattr(socket, "default_value"):
        return {"status": "error", "message": f"Input '{socket.name}' on '{node_name}' has no default_value"}

    try:
        if isinstance(value, (list, tuple)):
            socket.default_value = type(socket.default_value)(value)
        else:
            _set_default(socket, value)
    except Exception as e:
        return {"status": "error", "message": f"Failed to set value: {str(e)}"}

    return {
        "status": "ok",
        "message": f"Set '{node_name}'.'{socket.name}' to {value}",
    }


def add_gn_group_input(node_group_name, input_name, input_type, default_value=None):
    """Add a group-level input socket to a geometry node group."""
    node_group = bpy.data.node_groups.get(node_group_name)
    if not node_group:
        return {"status": "error", "message": f"Node group '{node_group_name}' not found"}

    type_map = {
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

    socket_type = type_map.get(input_type)
    if not socket_type:
        return {"status": "error", "message": f"Unknown input type '{input_type}'. Valid types: {list(type_map.keys())}"}

    try:
        # Blender 4.x
        new_input = node_group.interface.new_socket(
            name=input_name, in_out='INPUT', socket_type=socket_type
        )
    except AttributeError:
        # Blender 3.x fallback
        new_input = node_group.inputs.new(socket_type, input_name)

    if default_value is not None and hasattr(new_input, "default_value"):
        try:
            if isinstance(default_value, (list, tuple)):
                new_input.default_value = type(new_input.default_value)(default_value)
            else:
                _set_default(new_input, default_value)
        except Exception:
            pass

    # Modifiers that already use this group keep the value the socket had when
    # it was created (0 / empty), not the default set just now. Push the
    # default into them so the new input takes effect.
    updated = []
    identifier = getattr(new_input, "identifier", None)
    if default_value is not None and identifier and hasattr(new_input, "default_value"):
        for o in bpy.data.objects:
            for m in o.modifiers:
                if m.type == 'NODES' and m.node_group == node_group:
                    try:
                        _set_modifier_input(m, identifier, new_input.default_value)
                        updated.append(f"{o.name}/{m.name}")
                    except Exception:
                        pass

    result = {
        "status": "ok",
        "input_name": input_name,
        "socket_type": socket_type,
    }
    if updated:
        result["modifiers_updated"] = updated
    return result


def add_gn_group_output(node_group_name, output_name, output_type):
    """Add a group-level output socket to a geometry node group."""
    node_group = bpy.data.node_groups.get(node_group_name)
    if not node_group:
        return {"status": "error", "message": f"Node group '{node_group_name}' not found"}

    type_map = {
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

    socket_type = type_map.get(output_type)
    if not socket_type:
        return {"status": "error", "message": f"Unknown output type '{output_type}'. Valid types: {list(type_map.keys())}"}

    try:
        # Blender 4.x
        node_group.interface.new_socket(
            name=output_name, in_out='OUTPUT', socket_type=socket_type
        )
    except AttributeError:
        # Blender 3.x fallback
        node_group.outputs.new(socket_type, output_name)

    return {
        "status": "ok",
        "output_name": output_name,
        "socket_type": socket_type,
    }


def list_gn_node_types():
    """Return a categorized dictionary of available geometry node types."""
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
                "GeometryNodeMath": "Math (GN)",
                "ShaderNodeMath": "Math",
                "ShaderNodeVectorMath": "Vector Math",
                "GeometryNodeBooleanMath": "Boolean Math",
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
            input_data = {"name": inp.name, "type": inp.type, "is_linked": inp.is_linked}
            if hasattr(inp, "default_value"):
                try:
                    val = inp.default_value
                    if hasattr(val, "__len__"):
                        input_data["default_value"] = list(val)
                    else:
                        input_data["default_value"] = val
                except Exception:
                    pass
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

    # Set active object and apply with context override
    bpy.context.view_layer.objects.active = obj
    try:
        if hasattr(bpy.context, "temp_override"):
            with bpy.context.temp_override(object=obj):
                bpy.ops.object.modifier_apply(modifier=mod_name)
        else:
            override = {"object": obj, "active_object": obj}
            bpy.ops.object.modifier_apply(override, modifier=mod_name)
    except RuntimeError as e:
        return {"status": "error", "message": f"Failed to apply modifier '{mod_name}': {str(e)}"}

    return {
        "status": "ok",
        "message": f"Applied modifier '{mod_name}' on '{object_name}'",
    }


def remove_geometry_node(node_group_name, node_name):
    """Remove a node from a geometry node group."""
    node_group = bpy.data.node_groups.get(node_group_name)
    if not node_group:
        return {"status": "error", "message": f"Node group '{node_group_name}' not found"}

    node = node_group.nodes.get(node_name)
    if not node:
        return {"status": "error", "message": f"Node '{node_name}' not found in '{node_group_name}'"}

    node_group.nodes.remove(node)

    return {
        "status": "ok",
        "message": f"Removed node '{node_name}' from '{node_group_name}'",
    }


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

    # Create node group
    ng = bpy.data.node_groups.new(name=f"Scatter_{instance_object}", type='GeometryNodeTree')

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
    ng.links.new(_sock(group_in.outputs, 'Geometry'), _sock(distribute.inputs, 'Mesh'))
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
        align = ng.nodes.new('FunctionNodeAlignRotationToVector')
        align.location = (-200, -600)
        align.axis = 'Z'
        ng.links.new(_sock(distribute.outputs, 'Normal'), _sock(align.inputs, 'Vector'))
        ng.links.new(_sock(align.outputs, 'Rotation'), _sock(instance_on.inputs, 'Rotation'))

    ng.links.new(_sock(group_in.outputs, 'Geometry'), _sock(join.inputs, 'Geometry'))  # Original geometry
    ng.links.new(_sock(instance_on.outputs, 'Instances'), _sock(join.inputs, 'Geometry'))

    ng.links.new(_sock(join.outputs, 'Geometry'), _sock(group_out.inputs, 'Geometry'))

    # Add modifier to object
    modifier = obj.modifiers.new(name="Scatter", type='NODES')
    modifier.node_group = ng

    return {
        "status": "ok",
        "object": object_name,
        "instance_object": instance_object,
        "modifier_name": modifier.name,
        "node_group_name": ng.name,
        "density": density,
        "seed": seed,
    }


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

    # Create node group
    ng = bpy.data.node_groups.new(name=f"ArrayAlongCurve_{object_name}", type='GeometryNodeTree')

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
    ng.links.new(_sock(group_in.outputs, 'Geometry'), _sock(curve_to_points.inputs, 'Curve'))
    ng.links.new(_sock(group_in.outputs, 'Count'), _sock(curve_to_points.inputs, 'Count'))

    ng.links.new(_sock(curve_to_points.outputs, 'Points'), _sock(instance_on.inputs, 'Points'))
    ng.links.new(_sock(src_info.outputs, 'Geometry'), _sock(instance_on.inputs, 'Instance'))
    ng.links.new(_sock(group_in.outputs, 'Scale'), _sock(instance_on.inputs, 'Scale'))

    if align_to_curve:
        ng.links.new(_sock(curve_to_points.outputs, 'Rotation'), _sock(instance_on.inputs, 'Rotation'))

    ng.links.new(_sock(instance_on.outputs, 'Instances'), _sock(group_out.inputs, 'Geometry'))

    modifier = curve_obj.modifiers.new(name="ArrayAlongCurve", type='NODES')
    modifier.node_group = ng

    curve_obj.update_tag()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    instances = sum(
        1 for inst in depsgraph.object_instances
        if inst.is_instance and inst.parent and inst.parent.original == curve_obj
    )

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
    if instances == 0:
        result["warnings"] = ["The curve evaluated to zero instances. Check that it is a CURVE object with at least one spline."]
    return result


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
