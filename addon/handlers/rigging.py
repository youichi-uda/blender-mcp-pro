"""Blender addon handler for rigging and bone/armature operations."""

import json
import math
import re
from contextlib import contextmanager

import bpy
import mathutils

from . import checks
from .animation import _bone_of, _own_curves


# ------------------------------------------------------------
# Working on objects without disturbing the user
# ------------------------------------------------------------

@contextmanager
def _object_mode(*objects):
    """Object Mode with only these objects selected and visible, the last one active.

    Afterwards mode, active object, selection and visibility are as before.
    """
    view_layer = bpy.context.view_layer
    scene_objects = bpy.context.scene.collection.objects
    modes = [(o, o.mode) for o in objects]
    active = view_layer.objects.active
    mode = active.mode if active else 'OBJECT'
    if mode != 'OBJECT':
        checks.edit_mode_can_end()
        bpy.ops.object.mode_set(mode='OBJECT')
    selected = [o for o in view_layer.objects if o.select_get()]
    hidden, linked = [], []
    try:
        for obj in objects:
            if not obj.visible_get():
                hidden.append((obj, obj.hide_get(), obj.hide_viewport))
                obj.hide_set(False)
                obj.hide_viewport = False
                view_layer.update()
            if not obj.visible_get() and obj.name not in scene_objects:
                scene_objects.link(obj)
                linked.append(obj)
                view_layer.update()
        for obj in selected:
            obj.select_set(False)
        for obj in objects:
            obj.select_set(True)
        view_layer.objects.active = objects[-1]
        yield
    finally:
        now = view_layer.objects.active
        if now and now.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        for obj in objects:
            obj.select_set(False)
        for obj, own_mode in modes:
            if obj != active and obj.mode != own_mode:      # a rig in Pose Mode while its mesh is painted
                view_layer.objects.active = obj
                bpy.ops.object.mode_set(mode=own_mode)
        view_layer.objects.active = active
        for obj in linked:
            scene_objects.unlink(obj)
        for obj, hide, hide_viewport in hidden:
            obj.hide_viewport = hide_viewport
            if obj.name in view_layer.objects:
                obj.hide_set(hide)
        for obj in selected:
            obj.select_set(True)
        if mode != 'OBJECT':
            bpy.ops.object.mode_set(mode=mode)


@contextmanager
def _edit_bones(armature_obj, one_side=False):
    """The edit bones of an armature. A rig that the user is editing stays in Edit Mode.

    one_side: X-Axis Mirror, when it is on, does not change the bones of the other side.
    """
    mirror = armature_obj.data.use_mirror_x
    if one_side and mirror:
        armature_obj.data.use_mirror_x = False
    try:
        if armature_obj.data.is_editmode:
            yield armature_obj.data.edit_bones
            _sync(armature_obj)
        else:
            with _object_mode(armature_obj):
                bpy.ops.object.mode_set(mode='EDIT')
                yield armature_obj.data.edit_bones
    finally:
        if one_side and mirror:
            armature_obj.data.use_mirror_x = True


def _flat(armature_obj):
    """Names of the edit bones without length, such as an extrusion that was cancelled."""
    return [b.name for b in armature_obj.data.edit_bones if b.length <= 1e-6]


def _flat_note(armature_obj):
    names = _flat(armature_obj)
    if names:
        return (f"'{armature_obj.name}' is in Edit Mode and has bones without length: {', '.join(names)}. Blender can delete "
                "them when Edit Mode ends; give them a length with set_bone_property.")
    return None


def _sync(armature_obj):
    """Bring bones and pose up to date with a rig that is in Edit Mode.

    Not while a bone has no length: Blender would delete it (or give it a tiny length).
    """
    if armature_obj.mode == 'EDIT' and not _flat(armature_obj):
        armature_obj.update_from_editmode()


def _bones(armature_obj):
    """The bones as they are now: the edit bones when the others cannot be brought up to date."""
    _sync(armature_obj)
    return armature_obj.data.edit_bones if _flat(armature_obj) else armature_obj.data.bones


def _ends(bone):
    """Head and tail in the space of the armature."""
    return (bone.head, bone.tail) if isinstance(bone, bpy.types.EditBone) else (bone.head_local, bone.tail_local)


def _follows(mesh_obj, armature_obj):
    """Does this armature move the mesh? A parent counts when no Armature modifier points to a rig."""
    rigs = [m.object for m in mesh_obj.modifiers if m.type == 'ARMATURE' and m.object]
    return armature_obj in (rigs or [mesh_obj.parent])


def _meshes_of(armature_obj):
    """Local mesh objects that follow the armature.

    Objects that share a mesh also share its vertex groups, so each mesh is returned once.
    """
    found = {}
    for obj in bpy.data.objects:
        if obj.type == 'MESH' and not obj.data.library and _follows(obj, armature_obj):
            found.setdefault(obj.data, obj)
    return list(found.values())


def _shape(edit_bones):
    return {b.name: (b.head.copy(), b.tail.copy()) for b in edit_bones}


def _moved(before, edit_bones, skip):
    """Names of the bones, other than *skip*, that Blender moved along with the changed one."""
    return [name for name, (head, tail) in _shape(edit_bones).items() if name != skip and name in before
            and ((head - before[name][0]).length > 1e-6 or (tail - before[name][1]).length > 1e-6)]


def _drivers():
    """Every driver in this file with its data-block: (data-block, F-curve)."""
    for prop in bpy.data.bl_rna.properties:
        if prop.type == 'COLLECTION':
            for block in getattr(bpy.data, prop.identifier):
                for owner in (block, getattr(block, "node_tree", None)):
                    ad = getattr(owner, "animation_data", None)
                    for fc in ad.drivers if ad else ():
                        yield owner, fc


def _targets(fc):
    """(kind of the variable, target) of a driver."""
    return [(v.type, target) for v in fc.driver.variables for target in v.targets]


def _users_of_bone(armature_obj, bone_name):
    """What else a deleted bone was used for."""
    held = [o.name for o in bpy.data.objects if o.parent == armature_obj and o.parent_type == 'BONE' and o.parent_bone == bone_name]
    if held:
        yield (f"{', '.join(repr(n) for n in held)} was parented to the bone and jumped, because parent_bone is still '{bone_name}'. "
               "Set another parent and the position.")
    if any((_bone_of(fc.data_path) or ("",))[0] == bone_name for fc in _own_curves(armature_obj)):
        yield f"Action '{armature_obj.animation_data.action.name}' still has keyframes for '{bone_name}', which move nothing now."
    readers = {owner.name for owner, fc in _drivers() for kind, target in _targets(fc) if target.id == armature_obj
               and (target.bone_target if kind != 'SINGLE_PROP' else (_bone_of(target.data_path) or ("",))[0]) == bone_name}
    if readers:
        yield f"Drivers of {', '.join(repr(n) for n in sorted(readers))} still read '{bone_name}'."


def _off(modifier):
    """Why an Armature modifier moves nothing, or None."""
    if not modifier.show_viewport:
        return "is switched off in the viewport (show_viewport)"
    if not modifier.show_render:
        return "is switched off in renders (show_render)"
    if not (modifier.use_vertex_groups or modifier.use_bone_envelopes):
        return "uses neither vertex groups nor envelopes (use_vertex_groups)"
    return None


def create_armature(name="Armature", location=(0, 0, 0)):
    """Create an armature data block and object, link to the active scene."""
    checks.text("name", name)
    location = checks.vector("location", location)
    armature_data = bpy.data.armatures.new(name)
    armature_obj = bpy.data.objects.new(name, armature_data)
    armature_obj.location = location

    bpy.context.collection.objects.link(armature_obj)
    seen = checks.seen_note(armature_obj)
    if bpy.context.mode == 'OBJECT' and not seen:
        bpy.context.view_layer.objects.active = armature_obj

    return checks.with_warnings({
        "status": "success",
        "name": armature_obj.name,
        "location": list(armature_obj.location),
    }, [checks.differs("name", name, armature_obj.name), seen])


def add_bone(armature_name, bone_name, head=(0, 0, 0), tail=(0, 0, 1), parent_bone=None):
    """Add a bone to an armature with specified head/tail positions (armature space) and optional parent."""
    armature_obj = bpy.data.objects.get(armature_name)
    if armature_obj is None or armature_obj.type != 'ARMATURE':
        return {"status": "error", "message": f"Armature '{armature_name}' not found"}

    checks.editable(armature_obj.data)
    checks.text("bone_name", bone_name)
    head = checks.vector("head", head)
    tail = checks.vector("tail", tail)
    if (mathutils.Vector(tail) - mathutils.Vector(head)).length <= 1e-6:
        raise ValueError(f"The bone would have no length: head and tail are both at {head}.")
    if parent_bone is not None and parent_bone not in _bones(armature_obj):
        return {"status": "error", "message": f"Parent bone '{parent_bone}' not found"}

    with _edit_bones(armature_obj, one_side=True) as edit_bones:
        bone = edit_bones.new(bone_name)
        bone.head = head
        bone.tail = tail
        if parent_bone is not None:
            bone.parent = edit_bones[parent_bone]
        actual_name = bone.name

    return checks.with_warnings({
        "status": "success",
        "armature": armature_name,
        "bone_name": actual_name,
        "head": head,
        "tail": tail,
        "parent_bone": parent_bone,
    }, [checks.differs("bone_name", bone_name, actual_name), checks.shared_note(armature_obj)])


def set_bone_property(armature_name, bone_name, property, value):
    """Set a property on a bone in edit mode.

    Supported properties: head, tail (armature space), roll (radians), use_connect,
    use_deform, envelope_distance, head_radius, tail_radius.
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

    checks.editable(armature_obj.data)
    bones = _bones(armature_obj)
    data_bone = bones.get(bone_name)
    if data_bone is None:
        return {"status": "error", "message": f"Bone '{bone_name}' not found"}

    if property in ("head", "tail"):
        value = checks.vector(property, value)
    elif property in ("use_connect", "use_deform"):
        value = checks.flag(property, value)
    else:
        checks.number(property, value, low=None if property == "roll" else 0)

    # Connected bones share a joint: what else gets a new end, and does every bone keep a length?
    parent = data_bone.parent
    parent_name = parent.name if parent else None
    old_head, old_tail = _ends(data_bone)
    ends = []       # (bone, its one end, its other end)
    if property == "use_connect" and value:
        if parent is None:
            raise ValueError(f"Bone '{bone_name}' has no parent to connect to.")
        ends.append((bone_name, _ends(parent)[1], old_tail))
    elif property == "tail":
        ends.append((bone_name, value, old_head))
        ends += [(c.name, value, _ends(c)[1]) for c in data_bone.children if c.use_connect]
    elif property == "head":
        ends.append((bone_name, value, old_tail))
        if data_bone.use_connect and parent:
            ends.append((parent.name, value, _ends(parent)[0]))
    # X-Axis Mirror gives the bone of the other side the mirrored ends, whatever was changed
    partner = None
    if armature_obj.data.use_mirror_x and property not in ("use_connect", "use_deform"):
        partner = bones.get(bpy.utils.flip_name(bone_name))
    if partner and partner != data_bone:
        head, tail = (mathutils.Vector((-x, y, z)) for x, y, z in (value if property == "head" else old_head,
                                                                  value if property == "tail" else old_tail))
        if partner.length > 1e-6:
            ends.append((partner.name, head, tail))     # the other bone can have no length in Edit Mode
        ends += [(c.name, tail, _ends(c)[1]) for c in partner.children if c.use_connect]
        if partner.use_connect and partner.parent:
            ends.append((partner.parent.name, head, _ends(partner.parent)[0]))
        partner_name = partner.name
    else:
        partner_name = None
    for name, a, b in ends:
        if (mathutils.Vector(a) - mathutils.Vector(b)).length <= 1e-6:
            raise ValueError(f"Bone '{name}' would have no length: its head and tail would both be at {list(a)}."
                             + (" X-Axis Mirror of the armature is on." if partner_name else ""))

    warnings = []
    with _edit_bones(armature_obj) as edit_bones:
        before = _shape(edit_bones)
        bone = edit_bones[bone_name]
        actual = checks.assign(bone, property, value, warnings=warnings)
        if property == "use_connect" and (bone.head - before[bone_name][0]).length > 1e-6:
            warnings.append(f"The head moved to the tail of '{parent_name}': {[round(c, 5) for c in bone.head]}.")
        moved = [name for name in _moved(before, edit_bones, bone_name) if name != partner_name]
    if partner_name:
        warnings.append(f"X-Axis Mirror of the armature is on: '{partner_name}' was made the mirror image of '{bone_name}'.")
    if moved:
        warnings.append(f"Connected bones moved along: {', '.join(moved)}.")
    if property == "roll" and abs(value) > 2 * math.pi:
        warnings.append(f"roll is in radians: {value:g} is {math.degrees(value) % 360:.4g} degrees.")
    warnings.append(checks.shared_note(armature_obj))

    return checks.with_warnings({
        "status": "success",
        "armature": armature_name,
        "bone_name": bone_name,
        "property": property,
        "value": value if checks.same(value, actual) else actual,
    }, warnings)


def delete_bone(armature_name, bone_name):
    """Delete a bone from an armature."""
    armature_obj = bpy.data.objects.get(armature_name)
    if armature_obj is None or armature_obj.type != 'ARMATURE':
        return {"status": "error", "message": f"Armature '{armature_name}' not found"}

    checks.editable(armature_obj.data)
    bone = _bones(armature_obj).get(bone_name)
    if bone is None:
        return {"status": "error", "message": f"Bone '{bone_name}' not found"}
    children = [c.name for c in bone.children]
    warnings = []
    if children:
        warnings.append(f"Its children {', '.join(children)} now belong to "
                        + (f"'{bone.parent.name}'." if bone.parent else "no parent."))
    for mesh_obj in _meshes_of(armature_obj):
        group = mesh_obj.vertex_groups.get(bone_name)
        if group:
            count = sum(1 for v in mesh_obj.data.vertices for g in v.groups if g.group == group.index and g.weight > 0)
            warnings.append(f"Mesh '{mesh_obj.name}' still has the vertex group '{bone_name}' ({count} vertices with "
                            "weight), which moves nothing now.")
    for obj in bpy.data.objects:
        owners = [(obj.name, obj)] + [(f"{obj.name} / {pb.name}", pb) for pb in (obj.pose.bones if obj.pose else ())
                                      if not (obj == armature_obj and pb.name == bone_name)]
        for label, owner in owners:
            for c in owner.constraints:
                if any(getattr(c, t, None) == armature_obj and getattr(c, s, "") == bone_name
                       for t, s in (("target", "subtarget"), ("pole_target", "pole_subtarget"))):
                    warnings.append(f"Constraint '{c.name}' of '{label}' still points to '{bone_name}'.")
    warnings += _users_of_bone(armature_obj, bone_name)

    with _edit_bones(armature_obj) as edit_bones:
        edit_bones.remove(edit_bones[bone_name])

    return checks.with_warnings({
        "status": "success",
        "armature": armature_name,
        "deleted_bone": bone_name,
    }, [*warnings, checks.shared_note(armature_obj)])


def list_bones(armature_name):
    """Return a list of all bones in an armature with their properties."""
    armature_obj = bpy.data.objects.get(armature_name)
    if armature_obj is None or armature_obj.type != 'ARMATURE':
        return {"status": "error", "message": f"Armature '{armature_name}' not found"}

    bones_info = []
    for bone in _bones(armature_obj):
        head, tail = _ends(bone)
        bone_data = {
            "name": bone.name,
            "head": list(head),
            "tail": list(tail),
            "parent": bone.parent.name if bone.parent else None,
            "children": [child.name for child in bone.children],
            "use_connect": bone.use_connect,
            "use_deform": bone.use_deform,
        }
        bones_info.append(bone_data)

    return checks.with_warnings({
        "status": "success",
        "armature": armature_name,
        "bone_count": len(bones_info),
        "bones": bones_info,
    }, [_flat_note(armature_obj)])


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

    checks.editable(mesh_obj, mesh_obj.data)
    method = checks.choice("method", method, ("AUTOMATIC", "EMPTY", "ENVELOPE"))
    parent_type = {"AUTOMATIC": 'ARMATURE_AUTO', "EMPTY": 'ARMATURE_NAME', "ENVELOPE": 'ARMATURE_ENVELOPE'}[method]
    warnings = []
    bones = _bones(armature_obj)
    if _flat(armature_obj):
        return {"status": "error", "message": f"{_flat_note(armature_obj)} Parenting has to end Edit Mode, so nothing was changed."}
    if not any(b.use_deform for b in bones):
        reason = (f"Armature '{armature_name}' " + ("has no deform bones (use_deform is off on all)" if len(bones) else "has no bones yet")
                  + f", so it cannot move '{mesh_name}'")
        if method != "EMPTY":
            return {"status": "error", "message": reason + "."}
        warnings.append(reason + " and no vertex groups were made. New deform bones need groups with their names.")
    above = armature_obj
    while above:
        if above == mesh_obj:
            return {"status": "error", "message": f"Armature '{armature_name}' is itself a child of '{mesh_name}'."}
        above = above.parent

    bpy.context.view_layer.update()
    place = mesh_obj.matrix_world.copy()
    with _object_mode(mesh_obj, armature_obj):
        bpy.ops.object.parent_set(type=parent_type)
        bpy.context.view_layer.update()
        # A mesh that had another parent would jump
        if any(abs(a - b) > 1e-5 for ra, rb in zip(place, mesh_obj.matrix_world) for a, b in zip(ra, rb)):
            mesh_obj.matrix_world = place
    if mesh_obj.parent != armature_obj:
        return {"status": "error", "message": f"Blender did not parent '{mesh_name}' to '{armature_name}'."}

    if method != "EMPTY":
        bones = {b.name for b in armature_obj.data.bones if b.use_deform}
        groups = {g.index for g in mesh_obj.vertex_groups if g.name in bones}
        vertices = mesh_obj.data.vertices
        bare = sum(1 for v in vertices if not any(g.group in groups and g.weight > 0 for g in v.groups))
        if bare:
            why = ("The envelopes of the bones do not reach them." if method == "ENVELOPE"
                   else "Blender's bone heat found no solution for them.")
            warnings.append(f"{bare} of {len(vertices)} vertices got no weight and do not follow the bones. {why}")
    others = [m.object.name for m in mesh_obj.modifiers if m.type == 'ARMATURE' and m.object and m.object != armature_obj]
    if others:
        warnings.append(f"'{mesh_name}' also has an Armature modifier for {', '.join(repr(o) for o in others)}: both move it.")
    for m in mesh_obj.modifiers:
        why = _off(m) if m.type == 'ARMATURE' and m.object == armature_obj else None
        if why:
            warnings.append(f"The Armature modifier '{m.name}' was there already and {why}, so the mesh does not follow the bones there.")
    posed = armature_obj.data.pose_position == 'POSE' and any(
        abs(a - b) > 1e-4 for pb in armature_obj.pose.bones for ra, rb in zip(pb.matrix, pb.bone.matrix_local) for a, b in zip(ra, rb))
    if posed and method != "EMPTY":
        warnings.append(f"'{armature_name}' is posed. The mesh was bound to its rest position, so the pose moves it at once. If it was "
                        "modelled for the pose, bind it with data.pose_position = 'REST'.")
    warnings.append(checks.shared_note(mesh_obj))

    return checks.with_warnings({
        "status": "success",
        "mesh": mesh_name,
        "armature": armature_name,
        "method": method,
    }, warnings)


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
            if c.type == "SHRINKWRAP" and name == "target" and obj.type != 'MESH':
                raise ValueError(f"{name}: '{value}' is a {obj.type}, a SHRINKWRAP constraint needs a MESH")
            return obj
        raise ValueError(f"{name}: setting {prop.fixed_type.identifier} pointers is not supported")
    if t == "BOOLEAN":
        if getattr(prop, "is_array", False) and prop.array_length > 0:
            if not isinstance(value, (list, tuple)) or len(value) != prop.array_length:
                raise ValueError(f"{name}: expected {prop.array_length} true/false values")
            return [checks.flag(name, v) for v in value]
        if isinstance(value, str):
            v = value.strip().lower()
            if v in _TRUE:
                return True
            if v in _FALSE:
                return False
            raise ValueError(f"{name}: expected true/false, got {value!r}")
        return checks.flag(name, value)
    if t == "INT":
        if getattr(prop, "is_array", False) and prop.array_length > 0:
            return [checks.number(name, float(v), integer=True) for v in value]
        return checks.number(name, float(value), integer=True)
    if t == "FLOAT":
        def conv(x):
            x = checks.number(name, float(x))
            return math.radians(x) if degrees and prop.unit == "ROTATION" else x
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


def _check_subtargets(c, values, warnings):
    """A bone or vertex group that does not exist would be accepted by Blender and do nothing.

    A new target without the bone that the constraint already names is only a warning: the bone may follow in a later call.
    """
    owner = c.id_data
    bone = next((pb.name for pb in (owner.pose.bones if owner.pose else ())
                 if any(x.as_pointer() == c.as_pointer() for x in pb.constraints)), None)
    for pointer, sub in (("target", "subtarget"), ("pole_target", "pole_subtarget")):
        kept = sub not in values and pointer in values
        name = getattr(c, sub, "") if kept else values.get(sub)
        if not name:
            continue
        target = values[pointer] if pointer in values else getattr(c, pointer, None)
        if target is None:
            continue    # the target may follow in a later call
        if target.type == 'ARMATURE':
            names, what = _bones(target), "bone"
            if target == owner and name == bone:
                raise ValueError(f"{sub}: bone '{name}' cannot be its own target (the constraint is on the bone itself)")
        elif target.type in ('MESH', 'LATTICE'):
            names, what = target.vertex_groups, "vertex group"
        elif kept:
            continue    # Blender ignores the name
        else:
            raise ValueError(f"{sub}: '{target.name}' is a {target.type} and has no bones or vertex groups")
        if name not in names and kept:
            warnings.append(f"{sub} is still {what} '{name}', which '{target.name}' does not have, so the constraint "
                            + ("does nothing." if target == owner else f"uses the whole object '{target.name}'.") + f" Set {sub} too.")
        elif name not in names:
            raise ValueError(f"{sub}: {what} '{name}' not found in '{target.name}'")


def _apply_constraint_props(c, props, degrees=False, warnings=None):
    """Validate every property first, then set them all. Returns the error list (empty on success)."""
    prepared, errors = [], []
    for raw_name, value in props.items():
        name = raw_name if c.bl_rna.properties.get(raw_name) else _CONSTRAINT_ALIASES.get(raw_name, raw_name)
        try:
            prepared.append((name, _coerce_constraint_value(c, name, value, degrees)))
        except (ValueError, TypeError) as e:
            errors.append(str(e))
    if not errors:
        try:
            _check_subtargets(c, dict(prepared), [] if warnings is None else warnings)
        except ValueError as e:
            errors.append(str(e))
    if errors:
        return errors
    old = [(name, _rna_value(getattr(c, name)) if not isinstance(getattr(c, name), (bpy.types.ID, set)) else getattr(c, name))
           for name, _value in prepared]
    # Targets first: subtarget/pole_subtarget need the target to be set.
    order = {"target": 0, "pole_target": 0}
    for name, value in sorted(prepared, key=lambda nv: order.get(nv[0], 1)):
        try:
            setattr(c, name, value)
        except (TypeError, ValueError, AttributeError) as e:
            errors.append(f"{name}: {e}")
    if errors:
        for name, value in sorted(old, key=lambda nv: order.get(nv[0], 1)):
            setattr(c, name, value)
    elif warnings is not None:
        warnings += [checks.differs(name, sorted(value) if isinstance(value, set) else value, getattr(c, name)) for name, value in prepared]
    return errors


def _idle_notes(c, props):
    """Why a constraint does nothing, or ignores a value that was just given."""
    notes = []
    if hasattr(c, "targets") and not len(c.targets):
        notes.append(f"'{c.name}' has no targets, so it does nothing. Its list of targets cannot be set with this tool.")
    elif hasattr(c, "target") and c.target is None:
        notes.append(f"'{c.name}' has no target, so it does nothing yet.")
    elif hasattr(c, "is_valid") and not c.is_valid:
        notes.append(f"Blender marks '{c.name}' as invalid, so it does nothing. Check target and subtarget.")
    if c.type.startswith("LIMIT_"):
        off = set()
        for name in props:
            m = re.fullmatch(r"(min|max)_([xyz])", name)
            if m:
                switch = next((n for n in (f"use_{name}", f"use_limit_{m.group(2)}") if hasattr(c, n)), None)
                if switch and not getattr(c, switch):
                    off.add(switch)
        if off:
            notes.append(f"These limits are not switched on and have no effect: set {', '.join(sorted(off))} to true.")
    return notes


def _pole_note(armature_obj, pose_bone, c):
    """The pole_angle with which the chain bends towards its pole target, when it bends elsewhere now."""
    pole = getattr(c, "pole_target", None)
    if (c.type != 'IK' or not pole or not c.target or c.mute or not c.influence or armature_obj.data.pose_position != 'POSE'
            or armature_obj.name not in bpy.context.view_layer.objects):
        return None
    bpy.context.view_layer.update()
    chain = [pose_bone, *pose_bone.parent_recursive][0 if c.use_tail else 1:]
    chain = chain[:c.chain_count] if c.chain_count else chain
    if len(chain) < 2 or not c.is_valid:
        return None
    root, end = chain[-1].head, chain[0].tail
    place = pole.matrix_world.translation
    if pole.type == 'ARMATURE' and c.pole_subtarget in pole.pose.bones:
        place = pole.matrix_world @ pole.pose.bones[c.pole_subtarget].head
    axis = end - root
    if axis.length < 1e-6:
        return None
    axis.normalize()

    def across(point):
        return (point - root) - (point - root).dot(axis) * axis
    joint = max((across(pb.head) for pb in chain[:-1]), key=lambda v: v.length)
    wanted = across(armature_obj.matrix_world.inverted() @ place)
    if min(joint.length, wanted.length) < 1e-3 * (end - root).length:
        return None     # straight, or the pole is on the line: no direction
    off = math.atan2(joint.cross(wanted).dot(axis), joint.dot(wanted))
    if abs(off) < math.radians(5):
        return None
    return (f"The chain bends {math.degrees(abs(off)):.0f} degrees away from the pole target '{pole.name}'. Set pole_angle to "
            f"{math.remainder(c.pole_angle + off, 2 * math.pi):.4f} radians to make it point there.")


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
    bones = _bones(armature_obj)        # a bone deleted in Edit Mode can still be in the pose
    pose_bone = armature_obj.pose.bones.get(bone_name) if armature_obj.pose else None
    if pose_bone is None or bone_name not in bones:
        return armature_obj, None, {
            "status": "error",
            "message": f"Bone '{bone_name}' not found in armature '{armature_name}'. "
                       f"Bones: {[b.name for b in armature_obj.data.bones if b.name in bones]}"
                       + (f". Bones made in Edit Mode are missing here: {_flat_note(armature_obj)}" if _flat(armature_obj) else ""),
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
    checks.editable(armature_obj)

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

    if existing is not None and if_exists == "replace" and len(getattr(existing, "targets", ())):
        return {"status": "error", "message": f"'{existing.name}' of '{bone_name}' has a list of targets, which cannot be set with this "
                                              "tool and would be lost. Use if_exists=\"update\", or remove_bone_constraint first."}

    action = "updated"
    if existing is None or if_exists == "add":
        target = None
        action = "created"
    elif if_exists == "replace":
        target = None       # the old one goes when the new one is complete
        action = "replaced"
    else:
        target = existing

    created = False
    active = pose_bone.constraints.active
    if target is None:
        try:
            target = pose_bone.constraints.new(type=ctype)
        except TypeError:
            valid = [i.identifier for i in bpy.types.Constraint.bl_rna.properties["type"].enum_items]
            return {"status": "error", "message": f"Invalid constraint type '{constraint_type}'. Valid: {valid}"}
        created = True
        if name:
            target.name = name

    warnings = []
    errors = _apply_constraint_props(target, props, bool(degrees), warnings)
    if errors:
        settable = _settable(target)
        if created:
            pose_bone.constraints.remove(target)
            pose_bone.constraints.active = active
        return {
            "status": "error",
            "message": ("No constraint added: " if created else "Constraint not changed: ") + "; ".join(errors),
            "settable_properties": settable,
        }

    if action == "replaced" and getattr(target, "target", None) and not target.is_valid:
        pose_bone.constraints.remove(target)
        pose_bone.constraints.active = active
        return {"status": "error", "message": f"Not replaced: Blender marks the new {ctype} constraint as invalid, so it would do "
                                              "nothing. Check the target and the combination of properties (two axes must differ)."}
    if action == "replaced":
        pose_bone.constraints.remove(existing)
        if "name" not in props:
            target.name = name or re.sub(r"\.\d{3}$", "", target.name)
    elif created and name and "name" not in props:
        warnings.append(checks.differs("name", name, target.name))
    warnings += [*_idle_notes(target, props), _pole_note(armature_obj, pose_bone, target)]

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
    return checks.with_warnings(result, warnings)


def set_bone_constraint_properties(armature_name, bone_name, constraint_name, properties, degrees=False):
    """Set properties on an existing bone constraint (all are validated before any is set)."""
    try:
        props = _parse_props(properties)
    except ValueError as e:
        return {"status": "error", "message": str(e)}
    if not props:
        return {"status": "error", "message": "properties is empty: nothing to set"}
    armature_obj, pose_bone, err = _get_pose_bone(armature_name, bone_name)
    if err:
        return err
    checks.editable(armature_obj)
    c = pose_bone.constraints.get(constraint_name)
    if c is None:
        return {"status": "error", "message": f"Constraint '{constraint_name}' not found on '{bone_name}'. "
                                              f"Constraints: {[x.name for x in pose_bone.constraints]}"}
    warnings = []
    errors = _apply_constraint_props(c, props, bool(degrees), warnings)
    if errors:
        return {"status": "error", "message": "; ".join(errors), "settable_properties": _settable(c)}
    warnings += [*_idle_notes(c, props), _pole_note(armature_obj, pose_bone, c)]
    return checks.with_warnings({"status": "success", "armature": armature_name, "bone_name": bone_name,
                                 "constraint": _constraint_info(c)}, warnings)


def remove_bone_constraint(armature_name, bone_name, constraint_name=None, constraint_type=None):
    """Remove a bone constraint by name, or every constraint of a type. With both, both must match."""
    if not constraint_name and not constraint_type:
        return {"status": "error", "message": "Give constraint_name or constraint_type"}
    armature_obj, pose_bone, err = _get_pose_bone(armature_name, bone_name)
    if err:
        return err
    checks.editable(armature_obj)
    doomed = [c for c in pose_bone.constraints if constraint_name in (None, "", c.name)
              and (not constraint_type or c.type == str(constraint_type).upper())]
    if not doomed:
        return {"status": "error", "message": f"No matching constraint on '{bone_name}'. "
                                              f"Constraints: {[f'{x.name} ({x.type})' for x in pose_bone.constraints]}"}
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
        present = _bones(armature_obj)
        bones = [pb for pb in armature_obj.pose.bones if len(pb.constraints) and pb.name in present]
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

    checks.editable(obj.data)
    checks.text("group_name", group_name)
    checks.number("weight", weight, low=0)
    if obj.data.is_editmode:
        return {"status": "error", "message": f"Mesh '{object_name}' is in Edit Mode. Switch to Object Mode first."}
    count = len(obj.data.vertices)
    vertices = sorted({checks.number("vertex_indices", i, low=0, high=count - 1, integer=True) for i in vertex_indices or ()})

    vgroup = obj.vertex_groups.new(name=group_name)
    if vertices:
        vgroup.add(vertices, weight, 'REPLACE')
    actual = min(weight, 1.0)

    return checks.with_warnings({
        "status": "success",
        "object": object_name,
        "group_name": vgroup.name,
        "vertex_count": len(vertices),
        "weight": actual,
    }, [checks.differs("group_name", group_name, vgroup.name), checks.differs("weight", weight, actual),
        checks.shared_note(obj)])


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
