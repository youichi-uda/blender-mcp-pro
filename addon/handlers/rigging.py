"""Blender addon handler for rigging and bone/armature operations."""

import json
import math

import bpy
import mathutils


def create_armature(name="Armature", location=(0, 0, 0)):
    """Create an armature data block and object, link to the active scene."""
    armature_data = bpy.data.armatures.new(name)
    armature_obj = bpy.data.objects.new(name, armature_data)
    armature_obj.location = mathutils.Vector(location)

    collection = bpy.context.collection
    collection.objects.link(armature_obj)

    bpy.context.view_layer.objects.active = armature_obj

    return {
        "status": "success",
        "name": armature_obj.name,
        "location": list(armature_obj.location),
    }


def add_bone(armature_name, bone_name, head=(0, 0, 0), tail=(0, 0, 1), parent_bone=None):
    """Add a bone to an armature with specified head/tail positions and optional parent."""
    armature_obj = bpy.data.objects.get(armature_name)
    if armature_obj is None or armature_obj.type != 'ARMATURE':
        return {"status": "error", "message": f"Armature '{armature_name}' not found"}

    bpy.context.view_layer.objects.active = armature_obj
    bpy.ops.object.mode_set(mode='EDIT')

    try:
        edit_bones = armature_obj.data.edit_bones
        bone = edit_bones.new(bone_name)
        bone.head = mathutils.Vector(head)
        bone.tail = mathutils.Vector(tail)

        if parent_bone is not None:
            parent = edit_bones.get(parent_bone)
            if parent is None:
                bpy.ops.object.mode_set(mode='OBJECT')
                return {"status": "error", "message": f"Parent bone '{parent_bone}' not found"}
            bone.parent = parent

        actual_name = bone.name
    finally:
        bpy.ops.object.mode_set(mode='OBJECT')

    return {
        "status": "success",
        "armature": armature_name,
        "bone_name": actual_name,
        "head": list(head),
        "tail": list(tail),
        "parent_bone": parent_bone,
    }


def set_bone_property(armature_name, bone_name, property, value):
    """Set a property on a bone in edit mode.

    Supported properties: head, tail, roll, use_connect, use_deform,
    envelope_distance, head_radius, tail_radius.
    """
    armature_obj = bpy.data.objects.get(armature_name)
    if armature_obj is None or armature_obj.type != 'ARMATURE':
        return {"status": "error", "message": f"Armature '{armature_name}' not found"}

    valid_properties = {
        "head", "tail", "roll", "use_connect", "use_deform",
        "envelope_distance", "head_radius", "tail_radius",
    }
    if property not in valid_properties:
        return {"status": "error", "message": f"Invalid property '{property}'. Valid: {sorted(valid_properties)}"}

    bpy.context.view_layer.objects.active = armature_obj
    bpy.ops.object.mode_set(mode='EDIT')

    try:
        bone = armature_obj.data.edit_bones.get(bone_name)
        if bone is None:
            bpy.ops.object.mode_set(mode='OBJECT')
            return {"status": "error", "message": f"Bone '{bone_name}' not found"}

        if property in ("head", "tail"):
            setattr(bone, property, mathutils.Vector(value))
        else:
            setattr(bone, property, value)
    finally:
        bpy.ops.object.mode_set(mode='OBJECT')

    return {
        "status": "success",
        "armature": armature_name,
        "bone_name": bone_name,
        "property": property,
        "value": value,
    }


def delete_bone(armature_name, bone_name):
    """Delete a bone from an armature."""
    armature_obj = bpy.data.objects.get(armature_name)
    if armature_obj is None or armature_obj.type != 'ARMATURE':
        return {"status": "error", "message": f"Armature '{armature_name}' not found"}

    bpy.context.view_layer.objects.active = armature_obj
    bpy.ops.object.mode_set(mode='EDIT')

    try:
        bone = armature_obj.data.edit_bones.get(bone_name)
        if bone is None:
            bpy.ops.object.mode_set(mode='OBJECT')
            return {"status": "error", "message": f"Bone '{bone_name}' not found"}

        armature_obj.data.edit_bones.remove(bone)
    finally:
        bpy.ops.object.mode_set(mode='OBJECT')

    return {
        "status": "success",
        "armature": armature_name,
        "deleted_bone": bone_name,
    }


def list_bones(armature_name):
    """Return a list of all bones in an armature with their properties."""
    armature_obj = bpy.data.objects.get(armature_name)
    if armature_obj is None or armature_obj.type != 'ARMATURE':
        return {"status": "error", "message": f"Armature '{armature_name}' not found"}

    bones_info = []
    for bone in armature_obj.data.bones:
        bone_data = {
            "name": bone.name,
            "head": list(bone.head_local),
            "tail": list(bone.tail_local),
            "parent": bone.parent.name if bone.parent else None,
            "children": [child.name for child in bone.children],
            "use_connect": bone.use_connect,
            "use_deform": bone.use_deform,
        }
        bones_info.append(bone_data)

    return {
        "status": "success",
        "armature": armature_name,
        "bone_count": len(bones_info),
        "bones": bones_info,
    }


def parent_mesh_to_armature(mesh_name, armature_name, method="AUTOMATIC"):
    """Parent a mesh object to an armature with the specified skinning method.

    Methods: AUTOMATIC (auto weights), EMPTY (empty groups), ENVELOPE.
    """
    mesh_obj = bpy.data.objects.get(mesh_name)
    if mesh_obj is None or mesh_obj.type != 'MESH':
        return {"status": "error", "message": f"Mesh '{mesh_name}' not found"}

    armature_obj = bpy.data.objects.get(armature_name)
    if armature_obj is None or armature_obj.type != 'ARMATURE':
        return {"status": "error", "message": f"Armature '{armature_name}' not found"}

    method_map = {
        "AUTOMATIC": 'ARMATURE_AUTO',
        "EMPTY": 'ARMATURE_NAME',
        "ENVELOPE": 'ARMATURE_ENVELOPE',
    }
    parent_type = method_map.get(method)
    if parent_type is None:
        return {"status": "error", "message": f"Invalid method '{method}'. Valid: AUTOMATIC, EMPTY, ENVELOPE"}

    bpy.ops.object.select_all(action='DESELECT')
    mesh_obj.select_set(True)
    armature_obj.select_set(True)
    bpy.context.view_layer.objects.active = armature_obj

    bpy.ops.object.parent_set(type=parent_type)

    return {
        "status": "success",
        "mesh": mesh_name,
        "armature": armature_name,
        "method": method,
    }


# ------------------------------------------------------------
# Bone constraints
# ------------------------------------------------------------

# Names models commonly use for constraint properties.
_CONSTRAINT_ALIASES = {
    "chain_length": "chain_count",
    "target_object": "target",
    "target_name": "target",
    "target_bone": "subtarget",
    "bone": "subtarget",
    "pole": "pole_target",
    "pole_object": "pole_target",
    "pole_bone": "pole_subtarget",
}

_TRUE = {"true", "1", "yes", "on"}
_FALSE = {"false", "0", "no", "off", "none", ""}


def _parse_props(properties):
    if properties is None:
        return {}
    if isinstance(properties, str):
        try:
            properties = json.loads(properties)
        except ValueError:
            raise ValueError(f"properties must be an object like {{\"chain_count\": 2}}, got {properties!r}")
    if not isinstance(properties, dict):
        raise ValueError(f"properties must be an object like {{\"chain_count\": 2}}, got {type(properties).__name__}")
    return dict(properties)


def _constraint_type_props(c):
    """Names of the type-specific (non-base) editable properties of a constraint."""
    base = {p.identifier for p in bpy.types.Constraint.bl_rna.properties}
    return [p.identifier for p in c.bl_rna.properties
            if p.identifier not in base and not p.is_readonly and p.type != "COLLECTION"]


def _settable(c):
    common = ["name", "influence", "mute", "owner_space"] + (["target_space"] if hasattr(c, "target_space") else [])
    return sorted(set(_constraint_type_props(c)) | set(common))


def _coerce_constraint_value(c, name, value, degrees):
    """Validate and convert one property value for constraint c. Raises ValueError."""
    prop = c.bl_rna.properties.get(name)
    if prop is None or name == "rna_type":
        raise ValueError(f"'{name}' is not a property of {c.type} constraints. Settable: {_settable(c)}")
    if prop.is_readonly:
        raise ValueError(f"'{name}' is read-only")
    t = prop.type
    if t == "POINTER":
        if value in (None, ""):
            return None
        if prop.fixed_type.identifier == "Object":
            obj = bpy.data.objects.get(str(value))
            if obj is None:
                raise ValueError(f"{name}: object '{value}' not found")
            return obj
        raise ValueError(f"{name}: setting {prop.fixed_type.identifier} pointers is not supported")
    if t == "BOOLEAN":
        if getattr(prop, "is_array", False) and prop.array_length > 0:
            return [bool(v) for v in value]
        if isinstance(value, str):
            v = value.strip().lower()
            if v in _TRUE:
                return True
            if v in _FALSE:
                return False
            raise ValueError(f"{name}: expected true/false, got {value!r}")
        return bool(value)
    if t == "INT":
        if getattr(prop, "is_array", False) and prop.array_length > 0:
            return [int(float(v)) for v in value]
        return int(float(value))
    if t == "FLOAT":
        conv = (lambda x: math.radians(float(x))) if (degrees and prop.unit == "ROTATION") else float
        if getattr(prop, "is_array", False) and prop.array_length > 0:
            if not isinstance(value, (list, tuple)) or len(value) != prop.array_length:
                raise ValueError(f"{name}: expected {prop.array_length} numbers")
            return [conv(v) for v in value]
        return conv(value)
    if t == "ENUM":
        items = [i.identifier for i in prop.enum_items]
        if getattr(prop, "is_enum_flag", False):
            vals = {str(v).upper() for v in (value if isinstance(value, (list, tuple, set)) else [value])}
            bad = vals - set(items)
            if bad:
                raise ValueError(f"{name}: {sorted(bad)} not in {items}")
            return vals
        v = str(value)
        if v not in items and v.upper() in items:
            v = v.upper()
        if v not in items:
            raise ValueError(f"{name}: '{value}' not in {items}")
        return v
    if t == "STRING":
        return "" if value is None else str(value)
    raise ValueError(f"{name}: properties of type {t} are not supported")


def _apply_constraint_props(c, props, degrees=False):
    """Validate every property first, then set them all. Returns the error list (empty on success)."""
    prepared, errors = [], []
    for raw_name, value in props.items():
        name = raw_name if c.bl_rna.properties.get(raw_name) else _CONSTRAINT_ALIASES.get(raw_name, raw_name)
        try:
            prepared.append((name, _coerce_constraint_value(c, name, value, degrees)))
        except (ValueError, TypeError) as e:
            errors.append(str(e))
    if errors:
        return errors
    # Targets first: subtarget/pole_subtarget need the target to be set.
    order = {"target": 0, "pole_target": 0}
    for name, value in sorted(prepared, key=lambda nv: order.get(nv[0], 1)):
        try:
            setattr(c, name, value)
        except (TypeError, ValueError, AttributeError) as e:
            errors.append(f"{name}: {e}")
    return errors


def _rna_value(v):
    if isinstance(v, bpy.types.ID):
        return v.name
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, set):
        return sorted(v)
    try:
        return [_rna_value(x) for x in v]
    except TypeError:
        return str(v)


def _constraint_info(c):
    info = {
        "name": c.name,
        "type": c.type,
        "mute": c.mute,
        "influence": round(c.influence, 6),
        "owner_space": c.owner_space,
    }
    if hasattr(c, "target_space"):
        info["target_space"] = c.target_space
    props = {}
    for name in _constraint_type_props(c):
        try:
            props[name] = _rna_value(getattr(c, name))
        except Exception:  # noqa: BLE001
            continue
    info["properties"] = props
    if hasattr(c, "is_valid"):
        info["is_valid"] = c.is_valid
    return info


def _get_pose_bone(armature_name, bone_name):
    armature_obj = bpy.data.objects.get(armature_name)
    if armature_obj is None or armature_obj.type != 'ARMATURE':
        return None, None, {"status": "error", "message": f"Armature '{armature_name}' not found"}
    if armature_obj.mode == 'EDIT':
        # Pose bones are rebuilt from edit bones when leaving Edit Mode.
        bpy.context.view_layer.objects.active = armature_obj
        bpy.ops.object.mode_set(mode='OBJECT')
    pose_bone = armature_obj.pose.bones.get(bone_name) if armature_obj.pose else None
    if pose_bone is None:
        return armature_obj, None, {
            "status": "error",
            "message": f"Bone '{bone_name}' not found in armature '{armature_name}'. "
                       f"Bones: {[b.name for b in armature_obj.data.bones]}",
        }
    return armature_obj, pose_bone, None


def add_bone_constraint(armature_name, bone_name, constraint_type, name=None, properties=None,
                        if_exists="update", degrees=False, **params):
    """Add a constraint to a pose bone, or update the one that is already there.

    constraint_type: any Blender constraint type (IK, LIMIT_ROTATION,
    COPY_ROTATION, DAMPED_TRACK, CHILD_OF, ...).
    properties: constraint properties to set, e.g. {"target": "FootTarget",
    "chain_count": 2} or {"use_limit_x": true, "min_x": -1.5708, "owner_space": "LOCAL"}.
    Object pointers (target, pole_target) take object names. Angles are radians
    unless degrees=True.
    if_exists: what to do when the bone already has a constraint with this name
    (or, without a name, of this type): "update" (default, edits it in place, so
    repeating a call does not stack duplicates), "replace", "add" (always a new
    one) or "error".
    Extra keyword arguments are treated as properties (older clients).
    """
    if if_exists not in ("update", "replace", "add", "error"):
        return {"status": "error", "message": f"if_exists must be update, replace, add or error (got '{if_exists}')"}
    try:
        props = _parse_props(properties)
        legacy = dict(params)
        nested = legacy.pop("params", None)
        if nested is not None:
            props = {**_parse_props(nested), **props}
        props = {**legacy, **props}
    except ValueError as e:
        return {"status": "error", "message": str(e)}

    armature_obj, pose_bone, err = _get_pose_bone(armature_name, bone_name)
    if err:
        return err

    ctype = str(constraint_type).upper()
    existing = None
    if name:
        existing = pose_bone.constraints.get(name)
        if existing is not None and existing.type != ctype:
            return {"status": "error", "message": f"Constraint '{name}' on '{bone_name}' is {existing.type}, not {ctype}"}
    else:
        existing = next((c for c in pose_bone.constraints if c.type == ctype), None)

    if existing is not None and if_exists == "error":
        return {"status": "error", "message": f"Bone '{bone_name}' already has {ctype} constraint '{existing.name}'"}

    action = "updated"
    if existing is None or if_exists == "add":
        target = None
        action = "created"
    elif if_exists == "replace":
        pose_bone.constraints.remove(existing)
        target = None
        action = "replaced"
    else:
        target = existing

    created = False
    if target is None:
        try:
            target = pose_bone.constraints.new(type=ctype)
        except TypeError:
            valid = [i.identifier for i in bpy.types.Constraint.bl_rna.properties["type"].enum_items]
            return {"status": "error", "message": f"Invalid constraint type '{constraint_type}'. Valid: {valid}"}
        created = True
        if name:
            target.name = name

    errors = _apply_constraint_props(target, props, degrees=bool(degrees))
    if errors:
        settable = _settable(target)
        if created:
            pose_bone.constraints.remove(target)
        return {
            "status": "error",
            "message": ("No constraint added: " if created else "Constraint not changed: ") + "; ".join(errors),
            "settable_properties": settable,
        }

    same_type = [c.name for c in pose_bone.constraints if c.type == ctype]
    result = {
        "status": "success",
        "action": action,
        "armature": armature_name,
        "bone_name": bone_name,
        "constraint_type": ctype,
        "constraint_name": target.name,
        "constraint": _constraint_info(target),
    }
    if len(same_type) > 1:
        result["warning"] = (f"'{bone_name}' now has {len(same_type)} {ctype} constraints {same_type}; "
                             "remove extras with remove_bone_constraint")
    return result


def set_bone_constraint_properties(armature_name, bone_name, constraint_name, properties, degrees=False):
    """Set properties on an existing bone constraint (all are validated before any is set)."""
    try:
        props = _parse_props(properties)
    except ValueError as e:
        return {"status": "error", "message": str(e)}
    armature_obj, pose_bone, err = _get_pose_bone(armature_name, bone_name)
    if err:
        return err
    c = pose_bone.constraints.get(constraint_name)
    if c is None:
        return {"status": "error", "message": f"Constraint '{constraint_name}' not found on '{bone_name}'. "
                                              f"Constraints: {[x.name for x in pose_bone.constraints]}"}
    errors = _apply_constraint_props(c, props, degrees=bool(degrees))
    if errors:
        return {"status": "error", "message": "; ".join(errors), "settable_properties": _settable(c)}
    return {"status": "success", "armature": armature_name, "bone_name": bone_name, "constraint": _constraint_info(c)}


def remove_bone_constraint(armature_name, bone_name, constraint_name=None, constraint_type=None):
    """Remove a bone constraint by name, or every constraint of a type."""
    if not constraint_name and not constraint_type:
        return {"status": "error", "message": "Give constraint_name or constraint_type"}
    armature_obj, pose_bone, err = _get_pose_bone(armature_name, bone_name)
    if err:
        return err
    if constraint_name:
        doomed = [c for c in pose_bone.constraints if c.name == constraint_name]
    else:
        doomed = [c for c in pose_bone.constraints if c.type == str(constraint_type).upper()]
    if not doomed:
        return {"status": "error", "message": f"No matching constraint on '{bone_name}'. "
                                              f"Constraints: {[x.name for x in pose_bone.constraints]}"}
    names = [c.name for c in doomed]
    for c in doomed:
        pose_bone.constraints.remove(c)
    return {"status": "success", "armature": armature_name, "bone_name": bone_name, "removed": names,
            "remaining": [c.name for c in pose_bone.constraints]}


def list_bone_constraints(armature_name, bone_name=None):
    """List the constraints of one bone, or of every bone that has any."""
    armature_obj = bpy.data.objects.get(armature_name)
    if armature_obj is None or armature_obj.type != 'ARMATURE':
        return {"status": "error", "message": f"Armature '{armature_name}' not found"}
    if bone_name:
        armature_obj, pose_bone, err = _get_pose_bone(armature_name, bone_name)
        if err:
            return err
        bones = [pose_bone]
    else:
        bones = [pb for pb in armature_obj.pose.bones if len(pb.constraints)]
    return {
        "status": "success",
        "armature": armature_name,
        "bones": {pb.name: [_constraint_info(c) for c in pb.constraints] for pb in bones},
    }


def create_vertex_group(object_name, group_name, vertex_indices=None, weight=1.0):
    """Add a vertex group to a mesh object, optionally assigning vertices with a weight."""
    obj = bpy.data.objects.get(object_name)
    if obj is None or obj.type != 'MESH':
        return {"status": "error", "message": f"Mesh object '{object_name}' not found"}

    vgroup = obj.vertex_groups.new(name=group_name)

    if vertex_indices is not None and len(vertex_indices) > 0:
        vgroup.add(vertex_indices, weight, 'REPLACE')

    return {
        "status": "success",
        "object": object_name,
        "group_name": vgroup.name,
        "vertex_count": len(vertex_indices) if vertex_indices else 0,
        "weight": weight,
    }


HANDLERS = {
    "create_armature": create_armature,
    "add_bone": add_bone,
    "set_bone_property": set_bone_property,
    "delete_bone": delete_bone,
    "list_bones": list_bones,
    "parent_mesh_to_armature": parent_mesh_to_armature,
    "add_bone_constraint": add_bone_constraint,
    "set_bone_constraint_properties": set_bone_constraint_properties,
    "remove_bone_constraint": remove_bone_constraint,
    "list_bone_constraints": list_bone_constraints,
    "create_vertex_group": create_vertex_group,
}
