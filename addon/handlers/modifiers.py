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


# {modifier: {parameter: (setting that decides if it is used, its values)}}
_USED_WITH = {
    "ARRAY": {"constant_offset_displace": ("use_constant_offset", (True,)), "relative_offset_displace": ("use_relative_offset", (True,)),
              "offset_object": ("use_object_offset", (True,)), "merge_threshold": ("use_merge_vertices", (True,)),
              "count": ("fit_type", ("FIXED_COUNT",)), "fit_length": ("fit_type", ("FIT_LENGTH",)), "curve": ("fit_type", ("FIT_CURVE",))},
    "BEVEL": {"angle_limit": ("limit_method", ("ANGLE",)), "vertex_group": ("limit_method", ("VGROUP",))},
    "BOOLEAN": {"object": ("operand_type", ("OBJECT",)), "collection": ("operand_type", ("COLLECTION",))},
    "DECIMATE": {"ratio": ("decimate_type", ("COLLAPSE",)), "iterations": ("decimate_type", ("UNSUBDIV",)),
                 "angle_limit": ("decimate_type", ("DISSOLVE",)), "delimit": ("decimate_type", ("DISSOLVE",))},
    "DISPLACE": {"texture_coords_object": ("texture_coords", ("OBJECT",)), "uv_layer": ("texture_coords", ("UV",))},
    "EDGE_SPLIT": {"split_angle": ("use_edge_angle", (True,))},
    "MIRROR": {"merge_threshold": ("use_mirror_merge", (True,))},
    "REMESH": {"voxel_size": ("mode", ("VOXEL",)), "octree_depth": ("mode", ("BLOCKS", "SMOOTH", "SHARP")),
               "scale": ("mode", ("BLOCKS", "SMOOTH", "SHARP")), "sharpness": ("mode", ("SHARP",))},
    "SCREW": {"merge_threshold": ("use_merge_vertices", (True,))},
}
_NEEDS_OBJECT = {"CURVE": "object", "LATTICE": "object", "SHRINKWRAP": "target"}


def _unused_params(modifier, params):
    """Sentences about parameters that have no effect with the other settings of the modifier."""
    notes = []
    for param in params:
        switch, values = _USED_WITH.get(modifier.type, {}).get(param, (None, ()))
        if getattr(modifier, param, None) in (None, "") or switch is None or getattr(modifier, switch, values[0]) in values:
            continue
        wanted = " or ".join(str(v).lower() if isinstance(v, bool) else v for v in values)
        notes.append(f"{param} has no effect while {switch} is {checks.plain(getattr(modifier, switch))}: set {switch} to {wanted}.")
    if modifier.type == 'BEVEL' and "width_pct" in params and modifier.offset_type != 'PERCENT':
        notes.append(f"width_pct is the same value as width: with offset_type {modifier.offset_type} it is a length, not a percentage. "
                     "Set offset_type to PERCENT for a percentage.")
    if (modifier.type == 'ARRAY' and {"use_constant_offset", "constant_offset_displace"} & set(params) and "use_relative_offset" not in params
            and modifier.use_constant_offset and modifier.use_relative_offset and any(modifier.relative_offset_displace)):
        notes.append("The relative offset is on too and is added to the constant one. Set use_relative_offset to false for the constant offset alone.")
    return notes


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
    if type in _NEEDS_OBJECT and getattr(modifier, _NEEDS_OBJECT[type]) is None:
        warnings.append(f"A {type} modifier does nothing without '{_NEEDS_OBJECT[type]}': give it the name of an object.")
    warnings += _unused_params(modifier, params)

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
    }, warnings + _unused_params(modifier, [param]) + [linked_note(obj)])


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

    if obj.override_library and modifier.is_override_data:
        return {
            "status": "error",
            "message": f"Modifier '{modifier_name}' of '{object_name}' comes from the linked .blend file, so it would be back when this file "
                       "is opened again. Set its show_viewport and show_render to False with set_modifier_param instead, or remove it in "
                       "the linked file.",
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
