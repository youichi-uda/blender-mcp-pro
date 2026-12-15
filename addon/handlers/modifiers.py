"""Blender addon handler for modifier operations."""

import bpy

from . import checks
from .objects import linked_note

_POINTERS = {"Object": "objects", "Collection": "collections", "Texture": "textures"}


def _set_param(modifier, param, value, warnings):
    """Set a modifier parameter and return what it became. Objects, collections and textures go by name."""
    prop = modifier.bl_rna.properties.get(param)
    if prop is None or param == "rna_type":
        known = [p.identifier for p in modifier.bl_rna.properties if not p.is_readonly]
        raise ValueError(f"a {modifier.type} modifier has no parameter '{param}'. It has: {', '.join(known)}")
    if prop.type == 'POINTER' and value is not None:
        kind = prop.fixed_type.identifier
        if kind not in _POINTERS:
            raise ValueError(f"'{param}' cannot be set by name")
        value = checks.find(getattr(bpy.data, _POINTERS[kind]), kind, value)
    elif prop.type == 'ENUM' and prop.is_enum_flag and isinstance(value, list):
        value = set(value)

    if modifier.type == 'SUBSURF' and param in ("levels", "render_levels"):
        # Blender would limit 99 to 11, and 11 levels of a cube are 25 million faces
        checks.number(param, value, high=11)
        if value > 6:
            corners = len(getattr(modifier.id_data.data, "loops", ()))      # each one is a face at level 1
            size = f"{corners * 4 ** (int(value) - 1)} faces" if corners else "a very large mesh"
            warnings.append(f"{param} {value} makes {size}: Blender can become slow or run out of memory.")

    before = getattr(modifier, param)
    setattr(modifier, param, value)
    actual = getattr(modifier, param)
    if prop.type == 'POINTER' and actual != value:
        setattr(modifier, param, before)
        raise ValueError(f"a {modifier.type} modifier cannot use '{value.name}' as '{param}'"
                         + (f" (it is a {value.type})" if prop.fixed_type.identifier == "Object" else ""))
    if prop.type == 'STRING' and param != "name" and actual != value:
        setattr(modifier, param, before)
        raise ValueError(f"'{value}' does not exist on '{modifier.id_data.name}'")
    warnings.append(checks.differs(param, value, actual))
    return checks.plain(actual)


def add_modifier(object_name, type, name=None, **params):
    """Add a modifier to an object.

    Supported types: SUBSURF, SOLIDIFY, BEVEL, BOOLEAN, MIRROR, ARRAY, CURVE,
    DECIMATE, REMESH, WELD, SMOOTH, SHRINKWRAP, WIREFRAME, SKIN, TRIANGULATE,
    EDGE_SPLIT, SIMPLE_DEFORM, LATTICE, CAST, WAVE, DISPLACE, SCREW.
    """
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    supported_types = {
        "SUBSURF", "SOLIDIFY", "BEVEL", "BOOLEAN", "MIRROR", "ARRAY", "CURVE",
        "DECIMATE", "REMESH", "WELD", "SMOOTH", "SHRINKWRAP", "WIREFRAME",
        "SKIN", "TRIANGULATE", "EDGE_SPLIT", "SIMPLE_DEFORM", "LATTICE",
        "CAST", "WAVE", "DISPLACE", "SCREW",
    }

    if type not in supported_types:
        return {"status": "error", "message": f"Unsupported modifier type '{type}'. "
                                              f"Use one of: {', '.join(sorted(supported_types))}"}

    if name is None:
        name = type.capitalize()
    checks.text("modifier_name", name)

    try:
        modifier = obj.modifiers.new(name=name, type=type)
    except Exception as e:
        return {"status": "error", "message": f"Failed to add modifier: {str(e)}"}
    if modifier is None:
        return {"status": "error", "message": f"'{object_name}' is a {obj.type} and cannot have a {type} modifier"}

    warnings = [checks.differs("modifier_name", name, modifier.name)]
    for param_name, param_value in params.items():
        try:
            _set_param(modifier, param_name, param_value, warnings)
        except Exception as e:
            obj.modifiers.remove(modifier)
            return {
                "status": "error",
                "message": f"Failed to set param '{param_name}': {str(e)}. The modifier was not added.",
            }

    # Pre-flight warnings
    scale = obj.scale
    if abs(scale.x - 1) > 0.001 or abs(scale.y - 1) > 0.001 or abs(scale.z - 1) > 0.001:
        warnings.append(
            f"Object has unapplied scale ({scale.x:.2f}, {scale.y:.2f}, {scale.z:.2f}). "
            "Modifiers like Bevel/Solidify will produce uneven results. "
            "Consider calling apply_all_transforms() first."
        )

    if type == "BOOLEAN" and not (modifier.collection if modifier.operand_type == 'COLLECTION' else modifier.object):
        warnings.append("BOOLEAN modifier requires an 'object' parameter for the cutter mesh.")

    if type == "MIRROR":
        existing_mirrors = [m for m in obj.modifiers if m.type == 'MIRROR' and m.name != modifier.name]
        if existing_mirrors:
            warnings.append("Object already has a Mirror modifier. Multiple mirrors may cause unexpected results.")

    return checks.with_warnings({
        "status": "ok",
        "modifier_name": modifier.name,
        "type": modifier.type,
    }, warnings + [linked_note(obj)])


def set_modifier_param(object_name, modifier_name, param, value):
    """Set an attribute on a modifier."""
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    modifier = obj.modifiers.get(modifier_name)
    if modifier is None:
        return {
            "status": "error",
            "message": f"Modifier '{modifier_name}' not found on '{object_name}'",
        }

    warnings = []
    try:
        actual = _set_param(modifier, param, value, warnings)
    except Exception as e:
        return {"status": "error", "message": f"Failed to set '{param}': {str(e)}"}

    return checks.with_warnings({
        "status": "ok",
        "message": f"Set '{param}' on modifier '{modifier_name}' of '{object_name}'",
        "value": actual,
    }, warnings + [linked_note(obj)])


def apply_modifier(object_name, modifier_name):
    """Apply a modifier to an object."""
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    modifier = obj.modifiers.get(modifier_name)
    if modifier is None:
        return {
            "status": "error",
            "message": f"Modifier '{modifier_name}' not found on '{object_name}'",
        }

    warnings = []
    earlier = [m.name for m in obj.modifiers[:obj.modifiers.find(modifier_name)] if m.show_viewport]
    if earlier:
        warnings.append(f"'{modifier_name}' was not the first modifier. It was applied to the mesh without "
                        f"{', '.join(earlier)}, which now come after it: the shape can be different from before.")
    if obj.type in ('CURVE', 'SURFACE'):
        warnings.append("On a curve this moves the control points only, not the bevel or extrusion.")

    try:
        # Blender 4.x context override using temp_override
        if hasattr(bpy.context, "temp_override"):
            with bpy.context.temp_override(object=obj):
                bpy.ops.object.modifier_apply(modifier=modifier_name)
        else:
            # Blender 3.x context override
            override = {"object": obj, "active_object": obj}
            bpy.ops.object.modifier_apply(override, modifier=modifier_name)
    except Exception as e:
        return {"status": "error", "message": f"Failed to apply modifier: {str(e)}"}

    if obj.modifiers.get(modifier_name) is not None:
        return {"status": "error", "message": f"Blender did not apply modifier '{modifier_name}'"}

    return checks.with_warnings({
        "status": "ok",
        "message": f"Applied modifier '{modifier_name}' on '{object_name}'",
    }, warnings)


def remove_modifier(object_name, modifier_name):
    """Remove a modifier from an object."""
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    modifier = obj.modifiers.get(modifier_name)
    if modifier is None:
        return {
            "status": "error",
            "message": f"Modifier '{modifier_name}' not found on '{object_name}'",
        }

    try:
        obj.modifiers.remove(modifier)
    except Exception as e:
        return {"status": "error", "message": f"Failed to remove modifier: {str(e)}"}

    return checks.with_warnings({
        "status": "ok",
        "message": f"Removed modifier '{modifier_name}' from '{object_name}'",
    }, [linked_note(obj)])


def list_modifiers(object_name):
    """List all modifiers on an object."""
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    modifiers = []
    for mod in obj.modifiers:
        modifiers.append({
            "name": mod.name,
            "type": mod.type,
            "show_viewport": mod.show_viewport,
            "show_render": mod.show_render,
        })

    return {"status": "ok", "modifiers": modifiers}


def reorder_modifier(object_name, modifier_name, direction):
    """Reorder a modifier up or down in the stack.

    direction: 'UP' or 'DOWN'.
    """
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    modifier = obj.modifiers.get(modifier_name)
    if modifier is None:
        return {
            "status": "error",
            "message": f"Modifier '{modifier_name}' not found on '{object_name}'",
        }

    if direction not in ("UP", "DOWN"):
        return {
            "status": "error",
            "message": f"Invalid direction '{direction}', must be 'UP' or 'DOWN'",
        }

    before = obj.modifiers.find(modifier_name)
    if before == (0 if direction == "UP" else len(obj.modifiers) - 1):
        return {
            "status": "error",
            "message": f"Modifier '{modifier_name}' is already the {'first' if direction == 'UP' else 'last'} one",
        }

    try:
        if hasattr(bpy.context, "temp_override"):
            # Blender 4.x
            with bpy.context.temp_override(object=obj):
                if direction == "UP":
                    bpy.ops.object.modifier_move_up(modifier=modifier_name)
                else:
                    bpy.ops.object.modifier_move_down(modifier=modifier_name)
        else:
            # Blender 3.x
            override = {"object": obj, "active_object": obj}
            if direction == "UP":
                bpy.ops.object.modifier_move_up(override, modifier=modifier_name)
            else:
                bpy.ops.object.modifier_move_down(override, modifier=modifier_name)
    except Exception as e:
        return {"status": "error", "message": f"Failed to reorder modifier: {str(e)}"}
    if obj.modifiers.find(modifier_name) == before:
        return {
            "status": "error",
            "message": f"Blender keeps '{modifier_name}' where it is: the modifier next to it is pinned to the end "
                       "or needs the original mesh",
        }

    return checks.with_warnings({
        "status": "ok",
        "message": f"Moved modifier '{modifier_name}' {direction} on '{object_name}'",
    }, [linked_note(obj)])


HANDLERS = {
    "add_modifier": add_modifier,
    "set_modifier_param": set_modifier_param,
    "apply_modifier": apply_modifier,
    "remove_modifier": remove_modifier,
    "list_modifiers": list_modifiers,
    "reorder_modifier": reorder_modifier,
}
