import contextlib

import bpy
from mathutils import Euler, Matrix, Quaternion, Vector

from . import checks, export_utils


# ------------------------------------------------------------------ shared with the other object tools
def rotation_of(obj):
    """The rotation as euler angles in radians, whatever the rotation mode of the object is."""
    if obj.rotation_mode == 'QUATERNION':
        return list(obj.rotation_quaternion.to_euler())
    if obj.rotation_mode == 'AXIS_ANGLE':
        angle, *axis = obj.rotation_axis_angle
        return list(Quaternion(axis, angle).to_euler())
    return list(obj.rotation_euler)


def is_evaluated(obj):
    """False for an object that Blender does not calculate: disabled, excluded or in another scene."""
    return obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).is_evaluated


def _parent_space(obj):
    """The matrix that comes before the object's own location, rotation and scale."""
    if not obj.parent:
        return Matrix()
    if obj.parent_type == 'OBJECT' and not (obj.parent.type == 'CURVE' and obj.parent.data.use_path):
        return world_matrix(obj.parent) @ obj.matrix_parent_inverse
    return obj.matrix_world @ obj.matrix_basis.inverted_safe()


def world_matrix(obj):
    """The world matrix, also of an object that Blender does not calculate. Update the view layer first."""
    if is_evaluated(obj):
        return obj.matrix_world.copy()
    return _parent_space(obj) @ obj.matrix_basis


def dimensions_of(obj):
    bpy.context.view_layer.update()
    if is_evaluated(obj):
        return list(obj.dimensions)
    corners = [Vector(c) for c in obj.bound_box]
    return [(max(c[i] for c in corners) - min(c[i] for c in corners)) * axis.length
            for i, axis in enumerate(world_matrix(obj).to_3x3().col)]


def linked_note(obj):
    """None, or the sentence that says that a change to this object is not kept."""
    if obj.library:
        return (f"'{obj.name}' is linked from {obj.library.filepath}: this change is lost when the file is "
                "opened again. Make it local to keep it.")
    return None


def mode_name(mode):
    return mode.replace("_", " ").title() + " Mode"


def link_new(obj):
    """Put a new object into the active collection, or into the scene where that one cannot show it."""
    coll = bpy.context.collection
    layer = bpy.context.view_layer.active_layer_collection
    if coll.library or layer.exclude or coll.hide_viewport:
        coll = bpy.context.scene.collection
    coll.objects.link(obj)


@contextlib.contextmanager
def for_new_object(warnings):
    """Object Mode while an object is made. A user who was editing something gets back to it."""
    active = bpy.context.view_layer.objects.active
    mode = active.mode if active else 'OBJECT'
    if mode == 'OBJECT':
        yield
        return
    with export_utils.object_mode_and_selection():
        yield
    warnings.append(f"'{active.name}' is still active and in {mode_name(mode)}; the new object is not active.")


def _moved(obj, before, label):
    """None, or the sentence that says that the object is not where it was."""
    bpy.context.view_layer.update()
    after = world_matrix(obj)
    size = max(1.0, max(abs(v) for row in before for v in row))
    if all(abs(a - b) <= 1e-4 * size for x, y in zip(before, after) for a, b in zip(x, y)):
        return None
    return (f"'{obj.name}' could not keep its world transform exactly: {label}, which location, rotation and "
            "scale cannot hold.")


def _will_move(objects):
    """Those that stand somewhere else once their parent is gone."""
    return [o.name for o in objects if _moved(o, o.matrix_basis, "")]


def _not_kept(obj, names):
    """Sentences about the things that decide over a transform besides the values in the object."""
    notes = []
    anim = obj.animation_data
    if anim:
        driven = {c.data_path for c in anim.drivers}
        keyed = set()
        if anim.action:
            slot = getattr(anim, "action_slot", None)
            for owner, curves in export_utils._curve_groups(anim.action):
                if owner is None or owner == slot:
                    keyed.update(c.data_path for c in curves)
        for name in names:
            if name in driven:
                notes.append(f"{name} has a driver, which overrides this value.")
            elif name in keyed:
                notes.append(f"{name} is animated: its keyframes set it again. Insert a keyframe to keep a new value.")
    active = [c.name for c in obj.constraints if not c.mute and c.influence]
    if active:
        notes.append(f"Constraints act on top of these values: {', '.join(active)}.")
    return notes


# ------------------------------------------------------------------ tools
def create_object(type, name=None, location=(0, 0, 0), rotation=(0, 0, 0), scale=(1, 1, 1)):
    """Create a new object of the specified type."""
    type = type.upper()

    primitive_ops = {
        "CUBE": bpy.ops.mesh.primitive_cube_add,
        "SPHERE": bpy.ops.mesh.primitive_uv_sphere_add,
        "CYLINDER": bpy.ops.mesh.primitive_cylinder_add,
        "CONE": bpy.ops.mesh.primitive_cone_add,
        "TORUS": bpy.ops.mesh.primitive_torus_add,
        "PLANE": bpy.ops.mesh.primitive_plane_add,
        "CIRCLE": bpy.ops.mesh.primitive_circle_add,
        "MONKEY": bpy.ops.mesh.primitive_monkey_add,
        "TEXT": bpy.ops.object.text_add,
    }
    if type != "EMPTY" and type not in primitive_ops:
        return {"error": f"Unknown object type: {type}. Use one of: {', '.join([*primitive_ops, 'EMPTY'])}"}
    if name is not None:
        checks.text("name", name)
    location = checks.vector("location", location)
    rotation = checks.vector("rotation", rotation)
    scale = checks.vector("scale", scale)

    warnings = []
    with for_new_object(warnings):
        if type == "EMPTY":
            obj = bpy.data.objects.new(name or "Empty", None)
            link_new(obj)
        else:
            options = {} if type == "TORUS" else {"enter_editmode": False}
            primitive_ops[type](location=location, rotation=rotation, align='WORLD', **options)
            obj = bpy.context.active_object
            if obj.mode != 'OBJECT':    # the preference "Enter Edit Mode" for new objects
                bpy.ops.object.mode_set(mode='OBJECT')
            if name:
                obj.name = name
        obj.location = location
        obj.rotation_euler = rotation
        obj.scale = scale

    if name:
        warnings.append(checks.differs("name", name, obj.name))
    return checks.with_warnings({
        "name": obj.name,
        "type": type,
        "location": list(obj.location),
    }, warnings)


def delete_object(name):
    """Delete an object by name."""
    obj = bpy.data.objects.get(name)
    if not obj:
        return {"error": f"Object '{name}' not found"}

    warnings = [linked_note(obj)]
    bpy.context.view_layer.update()
    children = [c.name for c in obj.children]
    moving = _will_move(obj.children)
    if children:
        warnings.append(f"These children have no parent any more: {', '.join(children)}.")
    if moving:
        warnings.append(f"These children moved, because the transform of '{name}' does not act on them any more: "
                        f"{', '.join(moving)}. Undo and call clear_parent on them first to keep them in place.")

    bpy.data.objects.remove(obj, do_unlink=True)

    return checks.with_warnings({"deleted": name}, warnings)


def duplicate_object(name, linked=False):
    """Duplicate an object, optionally as a linked duplicate."""
    obj = bpy.data.objects.get(name)
    if not obj:
        return {"error": f"Object '{name}' not found"}

    warnings = []
    obj.update_from_editmode()
    new_obj = obj.copy()
    if obj.data and not linked:
        new_obj.data = obj.data.copy()

    homes = [col for col in obj.users_collection if not col.library]
    if not homes:
        homes = [bpy.context.scene.collection]
        warnings.append(f"'{name}' is in no collection of this file; the copy is in the scene collection.")
    for col in homes:
        col.objects.link(new_obj)

    if new_obj.animation_data and new_obj.animation_data.action:
        warnings.append(f"Both objects play the action '{new_obj.animation_data.action.name}': "
                        "changing its keyframes changes both.")
    return checks.with_warnings({
        "original": name,
        "new_name": new_obj.name,
        "linked": linked,
    }, warnings)


def set_transform(name, location=None, rotation=None, scale=None):
    """Set the transform of an object. Only provided values are updated.

    rotation: euler angles in radians, also for objects that use quaternions or axis and angle.
    """
    obj = bpy.data.objects.get(name)
    if not obj:
        return {"error": f"Object '{name}' not found"}

    if location is not None:
        location = checks.vector("location", location)
    if rotation is not None:
        rotation = checks.vector("rotation", rotation)
    if scale is not None:
        scale = checks.vector("scale", scale)

    asked = []
    if location is not None:
        obj.location = location
        asked.append("location")
    if rotation is not None:
        if obj.rotation_mode == 'QUATERNION':
            obj.rotation_quaternion = Euler(rotation).to_quaternion()
            asked.append("rotation_quaternion")
        elif obj.rotation_mode == 'AXIS_ANGLE':
            axis, angle = Euler(rotation).to_quaternion().to_axis_angle()
            obj.rotation_axis_angle = (angle, *axis)
            asked.append("rotation_axis_angle")
        else:
            obj.rotation_euler = rotation
            asked.append("rotation_euler")
    if scale is not None:
        obj.scale = scale
        asked.append("scale")

    bpy.context.view_layer.update()     # a driver sets its own value here
    return checks.with_warnings({
        "name": name,
        "location": list(obj.location),
        "rotation": rotation_of(obj),
        "scale": list(obj.scale),
    }, _not_kept(obj, asked) + [linked_note(obj)] if asked else [])


def set_parent(child, parent):
    """Set a parent-child relationship between two objects. The child stays where it is."""
    child_obj = bpy.data.objects.get(child)
    if not child_obj:
        return {"error": f"Child object '{child}' not found"}

    parent_obj = bpy.data.objects.get(parent)
    if not parent_obj:
        return {"error": f"Parent object '{parent}' not found"}

    if child_obj == parent_obj:
        return {"error": f"'{child}' cannot be its own parent"}
    if parent_obj in child_obj.children_recursive:
        return {"error": f"'{parent}' is a child of '{child}'. Clear that parent first."}

    bpy.context.view_layer.update()
    to_parent = world_matrix(parent_obj)
    if parent_obj.type == 'CURVE' and parent_obj.data.use_path:     # the place on the path counts too
        probe = bpy.data.objects.new("probe", None)
        bpy.context.scene.collection.objects.link(probe)
        probe.parent = parent_obj
        probe.track_axis, probe.up_axis = child_obj.track_axis, child_obj.up_axis       # Follow turns by these
        bpy.context.view_layer.update()
        to_parent = probe.matrix_world.copy()
        bpy.data.objects.remove(probe)
    if abs(to_parent.determinant()) < 1e-20:
        return {"error": f"'{parent}' has a scale of 0, so '{child}' could not stay in place. Give it another scale first."}
    before = world_matrix(child_obj)
    space = _parent_space(child_obj)

    child_obj.parent = parent_obj
    child_obj.parent_type = 'OBJECT'
    child_obj.matrix_parent_inverse = to_parent.inverted() @ space

    return checks.with_warnings({
        "child": child_obj.name,
        "parent": parent_obj.name,
    }, [_moved(child_obj, before, "constraints act on it"), linked_note(child_obj)])


def clear_parent(name, keep_transform=True):
    """Clear the parent of an object, optionally keeping its world transform."""
    obj = bpy.data.objects.get(name)
    if not obj:
        return {"error": f"Object '{name}' not found"}

    if not obj.parent:
        return {"error": f"Object '{name}' has no parent"}

    old_parent = obj.parent.name
    warnings = []

    bpy.context.view_layer.update()
    before = world_matrix(obj)
    own = _parent_space(obj) @ obj.matrix_basis
    obj.parent = None
    obj.parent_type = 'OBJECT'
    if keep_transform:
        obj.matrix_world = own
        warnings.append(_moved(obj, before, "it has shear from its parent, or constraints"))
    warnings.append(linked_note(obj))

    return checks.with_warnings({
        "name": name,
        "old_parent": old_parent,
        "keep_transform": keep_transform,
    }, warnings)


def create_collection(name):
    """Create a new collection and link it to the active scene."""
    checks.text("name", name)
    collection = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(collection)

    return checks.with_warnings({
        "name": collection.name,
    }, [checks.differs("name", name, collection.name)])


def move_to_collection(object_name, collection_name):
    """Move an object to a target collection, unlinking from all current collections."""
    obj = bpy.data.objects.get(object_name)
    if not obj:
        return {"error": f"Object '{object_name}' not found"}

    target = bpy.data.collections.get(collection_name)
    if not target:
        return {"error": f"Collection '{collection_name}' not found"}

    fixed = [col.name for col in (target, *obj.users_collection) if col.library]
    if fixed:
        return {"error": f"Collection '{fixed[0]}' is linked from another .blend file and cannot be changed."}

    layer = bpy.context.view_layer
    was_seen, was_listed = obj.visible_get(), layer.objects.get(object_name) == obj
    # first the new collection: an object that is in none loses its selection
    if target not in obj.users_collection:
        target.objects.link(obj)
    for col in list(obj.users_collection):
        if col != target:
            col.objects.unlink(obj)

    layer.update()
    warnings = []
    if was_listed and layer.objects.get(object_name) != obj:
        warnings.append(f"'{object_name}' is not in the current view layer any more: '{collection_name}' is excluded "
                        "or belongs to another scene.")
    elif was_seen and not obj.visible_get():
        warnings.append(f"'{object_name}' is hidden now, because '{collection_name}' is hidden.")
    return checks.with_warnings({
        "object": obj.name,
        "collection": target.name,
    }, warnings)


def join_objects(object_names):
    """Join multiple objects into one."""
    if not object_names or len(object_names) < 2:
        return {"error": "At least two object names are required"}

    objects = []
    for obj_name in object_names:
        obj = bpy.data.objects.get(obj_name)
        if not obj:
            return {"error": f"Object '{obj_name}' not found"}
        if obj not in objects:
            objects.append(obj)
    target, others = objects[0], objects[1:]
    if not others:
        return {"error": "At least two different objects are required"}

    active = bpy.context.view_layer.objects.active
    if active and active.mode != 'OBJECT':
        return {"error": f"'{active.name}' is in {mode_name(active.mode)}. Switch to Object Mode first."}
    for obj in objects:
        if obj.type != target.type:
            return {"error": f"Only objects of one type can be joined: '{target.name}' is a {target.type}, "
                             f"'{obj.name}' is a {obj.type}."}
        if obj.library or obj.data and obj.data.library:
            return {"error": f"'{obj.name}' is linked from another .blend file. Make it local first."}
        if not obj.visible_get():
            return {"error": f"'{obj.name}' is hidden or not in the current view layer. Show it first."}

    override = {"active_object": target, "object": target, "selected_objects": objects,
                "selected_editable_objects": objects}

    for obj in others:
        if obj.type == 'ARMATURE' and any(s != bpy.context.scene and obj.name in s.objects for s in bpy.data.scenes):
            return {"error": f"'{obj.name}' is also in another scene and would lose its bones there. Duplicate it and join the copy."}

    def join(op):
        if hasattr(bpy.context, "temp_override"):
            with bpy.context.temp_override(**override):
                return op()
        return op(override)

    if not join(bpy.ops.object.join.poll):
        return {"error": f"Objects of the type {target.type} cannot be joined."}

    warnings = []
    bpy.context.view_layer.update()
    names = [o.name for o in others]
    lost = [f"{o.name}: {', '.join(m.name for m in o.modifiers)}" for o in others if o.modifiers]
    if lost:
        warnings.append(f"The modifiers of the joined objects are gone, not applied ({'; '.join(lost)}).")
    children = [c for o in others for c in o.children if c not in objects]
    if children:
        moving = _will_move(children)
        warnings.append(f"These objects have no parent any more: {', '.join(c.name for c in children)}."
                        + (f" They moved: {', '.join(moving)}." if moving else ""))
    def elsewhere(obj):
        return [s.name for s in bpy.data.scenes if s != bpy.context.scene and obj.name in s.objects and s.objects[obj.name] == obj]

    # One that is also in another scene stays there
    sharing = [o.name for o in bpy.data.objects if o.data == target.data and (o not in objects or o != target and elsewhere(o))]
    shown = {o.as_pointer(): elsewhere(o) for o in others if elsewhere(o)}
    pointers = {o.as_pointer(): o.name for o in others}
    shared = target.data if sharing else None
    if sharing:
        target.data = target.data.copy()
        warnings.append(f"'{target.name}' shared its data with {', '.join(sharing)} and got its own copy, "
                        "so those did not change.")
    count = len(objects)
    selected = [o for o in bpy.context.view_layer.objects if o.select_get()]

    bpy.ops.object.select_all(action='DESELECT')
    for obj in objects:
        obj.select_set(True)
    before = {o.as_pointer() for o in selected}       # joined objects are gone afterwards
    bpy.context.view_layer.objects.active = target
    join(bpy.ops.object.join)

    left = [pointers[o.as_pointer()] for o in bpy.context.scene.objects if o.as_pointer() in pointers]
    rest = {o.as_pointer() for o in bpy.data.objects}
    warnings += [f"'{pointers[p]}' " + ("stays as it was in: " if p in rest else "is gone from other scenes too: ") + f"{', '.join(scenes)}."
                 for p, scenes in shown.items()]
    if left:
        if shared:
            copy, target.data = target.data, shared
            bpy.data.batch_remove([copy])
        for obj in bpy.context.view_layer.objects:
            obj.select_set(obj.as_pointer() in before)
        bpy.context.view_layer.objects.active = active
        return {"error": f"Blender did not join {', '.join(left)}."}
    for obj in bpy.context.view_layer.objects:
        if obj.as_pointer() in before:
            obj.select_set(True)
    return checks.with_warnings({
        "result_name": target.name,
        "joined_count": count,
    }, warnings)


HANDLERS = {
    "create_object": create_object,
    "delete_object": delete_object,
    "duplicate_object": duplicate_object,
    "set_transform": set_transform,
    "set_parent": set_parent,
    "clear_parent": clear_parent,
    "create_collection": create_collection,
    "move_to_collection": move_to_collection,
    "join_objects": join_objects,
}
