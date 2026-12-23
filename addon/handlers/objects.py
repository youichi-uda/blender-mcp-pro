import contextlib
import re

import bpy
from mathutils import Euler, Matrix, Quaternion, Vector

from . import checks, export_files, export_utils
from .animation import _own_curves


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
    if obj.parent_type in {'ARMATURE', 'LATTICE'} or obj.parent_type == 'OBJECT' and not _on_path(obj):
        return world_matrix(obj.parent) @ obj.matrix_parent_inverse
    bone = _bone_of(obj)
    if bone and not is_evaluated(obj):
        return world_matrix(obj.parent) @ bone.matrix @ Matrix.Translation((0, bone.bone.length, 0)) @ obj.matrix_parent_inverse
    return obj.matrix_world @ obj.matrix_basis.inverted_safe()


def _on_path(obj):
    return obj.parent.type == 'CURVE' and obj.parent.data.use_path


def _bone_of(obj):
    """The pose bone that holds the object, or None. Not for "Relative Parenting", which works in another way."""
    bone = obj.parent.pose.bones.get(obj.parent_bone) if obj.parent_type == 'BONE' and obj.parent.pose else None
    return None if bone and bone.bone.use_relative_parent else bone


def place_is_known(obj):
    """False where world_matrix() can only give an old place: not calculated, and on a point, a path or an uncalculated rig."""
    if not obj.parent or is_evaluated(obj):
        return True
    if obj.parent_type == 'BONE':
        return bool(_bone_of(obj)) and is_evaluated(obj.parent)
    return obj.parent_type not in {'VERTEX', 'VERTEX_3'} and not _on_path(obj) and place_is_known(obj.parent)


def world_matrix(obj):
    """The world matrix, also of an object that Blender does not calculate. Update the view layer first."""
    if is_evaluated(obj):
        return obj.matrix_world.copy()
    return _parent_space(obj) @ obj.matrix_basis


def set_world_matrix(obj, world):
    """Like obj.matrix_world = world, also for an object that Blender does not calculate. Update the view layer first."""
    if is_evaluated(obj):
        obj.matrix_world = world
    else:
        obj.matrix_basis = _parent_space(obj).inverted_safe() @ world


def from_parent(obj):
    """Where the object is, measured from its parent. The location says something else when set_parent kept it in place."""
    return world_matrix(obj.parent).inverted_safe() @ world_matrix(obj)


def _is_identity(matrix):
    return all(abs(a - b) < 1e-5 for x, y in zip(matrix, Matrix.Identity(len(matrix))) for a, b in zip(x, y))


def _offset_note(obj, asked):
    """None, or the sentence that says that these values count neither from the world nor from the parent."""
    if not obj.parent:
        return None
    spaces = (_parent_space(obj), obj.matrix_parent_inverse)
    names = [name for name in asked if not any(_is_identity(m if name == "location" else m.to_3x3()) for m in spaces)]
    if not names:
        return None
    return (f"'{obj.name}' kept its place when it was connected to '{obj.parent.name}', so its {' and '.join(names)} count from neither "
            "the world nor the parent. world_location is where it is now.")


def dimensions_of(obj):
    bpy.context.view_layer.update()
    if is_evaluated(obj):
        return list(obj.dimensions)
    corners = [Vector(c) for c in obj.bound_box]
    return [(max(c[i] for c in corners) - min(c[i] for c in corners)) * axis.length
            for i, axis in enumerate(world_matrix(obj).to_3x3().col)]


def world_size_of(obj):
    """The size along the axes of the world, with modifiers, or None for an object that shows nothing."""
    bpy.context.view_layer.update()
    if not is_evaluated(obj):
        points = [world_matrix(obj) @ Vector(c) for c in obj.bound_box] if obj.type not in checks._NO_SIZE else []
    elif obj.type in {'MESH', 'CURVE', 'SURFACE', 'FONT'} and not any(m.type == 'NODES' and m.show_viewport for m in obj.modifiers):
        points = export_utils._shape(obj)       # the corners of a turned box would be too far out
        points = [points.min(0).tolist(), points.max(0).tolist()] if len(points) else []
    else:
        points = checks.world_corners(obj)
    if not points:
        return None
    return [max(p[i] for p in points) - min(p[i] for p in points) for i in range(3)]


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


def _moved_by(obj):
    """({property: driver}, {property: action}, {property: name of the NLA strip}) that set values of the object."""
    anim = obj.animation_data
    if not anim:
        return {}, {}, {}

    def paths(action, slot):
        return {c.data_path for owner, curves in export_utils._curve_groups(action) if owner is None or owner == slot for c in curves}

    strips = {path: strip.name for track in anim.nla_tracks if anim.use_nla and not track.mute for strip in track.strips
              if strip.action and not strip.mute for path in paths(strip.action, getattr(strip, "action_slot", None))}
    keyed = dict.fromkeys(paths(anim.action, getattr(anim, "action_slot", None)), anim.action) if anim.action else {}
    return {c.data_path: c for c in anim.drivers}, keyed, strips


def _not_kept(obj, names):
    """Sentences about the things that decide over a transform besides the values in the object."""
    notes = []
    driven, keyed, strips = _moved_by(obj)
    for name in names:
        if name in driven:
            notes.append(f"{name} has a driver, which overrides this value.")
        elif name in keyed:
            notes.append(f"{name} is animated: its keyframes set it again. Insert a keyframe to keep a new value.")
        elif name in strips:
            notes.append(f"{name} is animated by the NLA strip '{strips[name]}', which sets it again. Change or mute that strip to keep a new value.")
    active = [c.name for c in obj.constraints if not c.mute and c.influence]
    if active:
        notes.append(f"Constraints act on top of these values: {', '.join(active)}.")
    return notes


def _pointers(struct):
    """(name, data-block) of everything a modifier, constraint, curve or camera setting points to."""
    found = [(p.identifier, getattr(struct, p.identifier)) for p in struct.bl_rna.properties if p.type == 'POINTER' and p.identifier != "rna_type"]
    found += [("targets", target.target) for target in getattr(struct, "targets", ())]
    if getattr(struct, "type", "") == 'NODES':
        inputs = getattr(getattr(struct, "properties", None), "inputs", None)       # Blender 5.2: no custom properties any more
        if inputs is None:
            found += [(key, value) for key, value in struct.items() if isinstance(value, bpy.types.ID)]
        else:
            found += [(p.identifier, getattr(getattr(inputs, p.identifier), "value", None)) for p in inputs.bl_rna.properties
                      if p.type == 'POINTER' and p.identifier != "rna_type"]
    return found


def _uses(user, gone):
    """[(what of *user* points to one of the objects in *gone*, True for a modifier)]"""
    found = []

    def look(struct, words, modifier=False):
        if any(value in gone for _name, value in _pointers(struct) if isinstance(value, bpy.types.Object)):
            found.append((words, modifier))

    if isinstance(user, bpy.types.Object):
        for mod in user.modifiers:
            look(mod, f"modifier '{mod.name}' of '{user.name}'", True)
        for con in user.constraints:
            look(con, f"constraint '{con.name}' of '{user.name}'")
        for bone in user.pose.bones if user.pose else ():
            for con in bone.constraints:
                look(con, f"constraint '{con.name}' of bone '{bone.name}' in '{user.name}'")
            if bone.custom_shape in gone:
                found.append((f"shape of bone '{bone.name}' in '{user.name}'", False))
        joint, drivers = user.rigid_body_constraint, user.animation_data.drivers if user.animation_data else ()
        if joint and (joint.object1 in gone or joint.object2 in gone):
            found.append((f"rigid body constraint of '{user.name}'", False))
        if any(target.id in gone for d in drivers for v in d.driver.variables for target in v.targets):
            found.append((f"driver of '{user.name}'", False))
        if any(isinstance(value, bpy.types.Object) and value in gone for value in user.values()):
            found.append((f"custom property of '{user.name}'", False))
        if found or user.parent in gone:
            return found
    elif isinstance(user, bpy.types.Curve):
        found += [(f"{key[:5]} of curve '{user.name}'", False) for key in ("bevel_object", "taper_object") if getattr(user, key) in gone]
    elif isinstance(user, bpy.types.Camera):
        look(user.dof, f"focus of camera '{user.name}'")
    elif isinstance(user, bpy.types.Scene):
        found += [(f"active camera of scene '{user.name}'", False)] if user.camera in gone else []
        found += [(f"camera marker '{m.name}' of scene '{user.name}'", False) for m in user.timeline_markers if m.camera in gone]
        return found
    elif isinstance(user, (bpy.types.Collection, bpy.types.WindowManager, bpy.types.Screen, bpy.types.WorkSpace)):
        return []
    return found or [(f"{user.bl_rna.name.lower()} '{user.name}' (a driver, node or setting)", False)]


def lost_by_users(gone):
    """None, or the sentence that says what stops working when these objects are gone. Call it before."""
    uses = {user for users in bpy.data.user_map(subset=gone).values() for user in users if user not in gone}
    found = [use for user in sorted(uses, key=lambda u: u.name) for use in _uses(user, gone)]
    if not found:
        return None
    names = [words for words, _modifier in found]
    more = f" and {len(names) - 10} more" if len(names) > 10 else ""
    return (f"This was used by, and is missing now in: {', '.join(names[:10])}{more}."
            + (" What a modifier made with it (the hole of a Boolean) is gone too: undo and call apply_modifier first to keep it."
               if any(modifier for _words, modifier in found) else ""))


# ------------------------------------------------------------------ join
def _curve_note(target, others):
    """Joined curves all get the settings of the first one. Blender only evens out two different bevel depths."""
    lost = []
    for obj in others:
        a, b = target.data, obj.data
        names = [key for key in ("dimensions", "extrude", "offset", "bevel_object", "taper_object") if getattr(a, key) != getattr(b, key)]
        if b.bevel_depth and not a.bevel_depth:
            names.append("bevel_depth")
        if names:
            lost.append(f"'{obj.name}' ({', '.join(names)})")
    if not lost:
        return None
    return (f"These have other curve settings than '{target.name}' and got its settings, so their thickness, height or fill can be gone: "
            f"{'; '.join(lost)}. Undo and put the curve with the right settings first in object_names, or convert them to meshes before joining.")


def _draw_uv(mesh):
    """The UV map that a render uses, or None."""
    return next((layer for layer in mesh.uv_layers if layer.active_render), None)


def _asks_for_uv(obj, name):
    """True if a material or modifier of the object names this UV map."""
    trees = [slot.material.node_tree for slot in obj.material_slots if slot.material and slot.material.node_tree]
    for tree in trees:      # grows: groups inside groups
        for node in tree.nodes:
            if name in (getattr(node, "uv_map", None), getattr(node, "attribute_name", None)):
                return True
            inner = getattr(node, "node_tree", None)
            if inner and inner not in trees:
                trees.append(inner)
    return any(getattr(mod, p.identifier) == name for mod in obj.modifiers for p in mod.bl_rna.properties
               if p.type == 'STRING' and p.identifier != "name")


def _one_uv_map(target, others, own, warnings):
    """Blender joins UV maps by name. Give the ones that a render uses one name; own(obj) is a mesh that may be changed."""
    first = _draw_uv(target.data)
    if first is None:
        first = next((layer for o in others for layer in [_draw_uv(o.data)] if layer), None)
        if first is None:
            return None
        warnings.append(f"'{target.name}' had no UV map: its faces all lie at one point of '{first.name}'. Unwrap them if they need a texture.")
    main, renamed = first.name, []
    for obj in others:
        layer = _draw_uv(obj.data)
        if layer is None or layer.name == main:
            continue
        name = layer.name
        if main in obj.data.uv_layers or _asks_for_uv(obj, name):
            taken = main in obj.data.uv_layers
            warnings.append(f"The texture of '{obj.name}' uses the UV map '{name}', that of '{target.name}' uses '{main}'. They were not "
                            f"put together, because '{obj.name}' " + (f"also has a '{main}'" if taken else f"names '{name}' in a material or modifier")
                            + ". Look at the texture; if it is wrong, undo and "
                            + (f"rename '{main}' of '{obj.name}' to another name, then '{name}' to '{main}'." if taken else
                               f"rename '{name}' of '{obj.name}' to '{main}', in that material or modifier too."))
            continue
        own(obj).uv_layers[name].name = main
        renamed.append(f"'{name}' of '{obj.name}'")
    if renamed:
        warnings.append(f"UV maps were put together under the name '{main}', so that all textures stay in place: {', '.join(renamed)}.")
    return main


def _draw_color(mesh):
    """The name of the colour attribute that a render uses, or None."""
    colors = mesh.color_attributes
    return colors[colors.render_color_index].name if 0 <= colors.render_color_index < len(colors) else None


def _colour_note(target, others):
    """None, or the sentence about colour attributes that stay apart, because Blender joins them by name."""
    main = _draw_color(target.data)
    apart = [f"'{name}' of '{o.name}'" for o in others for name in [_draw_color(o.data)] if main and name and name != main]
    if not apart:
        return None
    return (f"'{target.name}' has the colour attribute '{main}'; these stay apart from it, without colour on the other faces: "
            f"{', '.join(apart)}. Undo and give them one name first if one material shows them.")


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
    warnings.append(lost_by_users({obj}))

    others = [s.name for s in bpy.data.scenes if s != bpy.context.scene and s.objects.get(name) == obj]
    if others:
        warnings.append(f"'{name}' was also in other scenes and is gone there too: {', '.join(others)}.")

    bpy.data.objects.remove(obj, do_unlink=True)

    return checks.with_warnings({"deleted": name}, warnings)


def _physics_collections():
    """The collections in which Blender keeps rigid bodies and their constraints. They are not a place in the scene."""
    worlds = [s.rigidbody_world for s in bpy.data.scenes if s.rigidbody_world]
    return [col for world in worlds for col in (world.collection, world.constraints) if col]


def _own_copy(obj, copy):
    """The object that is a copy of *obj* and that nothing but *copy* could belong to, or None when that is not clear."""
    stem = re.sub(r"\.\d{3,}$", "", obj.name)
    found = [o for o in bpy.data.objects if o not in (obj, copy) and o.type == obj.type and o.name > obj.name
             and re.fullmatch(re.escape(stem) + r"\.\d{3,}", o.name)
             and (obj.type != 'ARMATURE' or o.data.bones.keys() == obj.data.bones.keys())]
    if len(found) > 1:
        used = {o.parent for o in bpy.data.objects} | {m.object for o in bpy.data.objects for m in o.modifiers if m.type == 'ARMATURE'}
        found = [o for o in found if o not in used]
    return found[0] if len(found) == 1 else None


def _follows_note(new_obj):
    """(warning, note), each None or the sentence that says that a copy still belongs to the parent or the rig of the original."""
    rigs = {m.object: m.name for m in new_obj.modifiers if m.type == 'ARMATURE' and m.object}
    parent, on = new_obj.parent, new_obj.parent_type
    leader = next(iter(rigs), parent)
    if leader is None:
        return None, None
    links = ([f"its Armature modifier '{rigs[leader]}' uses it"] if rigs else []) + (
        [f"it is on its bone '{new_obj.parent_bone}'" if on == 'BONE' else "it is its parent"] if parent == leader else [])
    own = _own_copy(leader, new_obj)
    if not rigs and (not own or on != 'BONE'):      # one more wheel for the same car
        return None, f"'{new_obj.name}' follows '{leader.name}' too: {links[0]}" + (
            f". If it belongs to '{own.name}', call set_parent(child='{new_obj.name}', parent='{own.name}')" if own else "")
    to = repr(own.name) if own else f"<the copy of '{leader.name}'>"
    steps = [f"set_modifier_param(object_name='{new_obj.name}', modifier_name='{rigs[leader]}', param='object', value={to})"] if rigs else []
    if parent == leader:
        steps.append(f"set_parent(child='{new_obj.name}', parent={to})" if on == 'OBJECT'
                     else f"set the parent to {to} with execute_python (keep parent_type and parent_bone)")
    first = "" if own else f"duplicate_object(name='{leader.name}') if it has no copy yet, then "
    return f"'{new_obj.name}' still follows '{leader.name}': {' and '.join(links)}. To make it follow a copy: {first}{' and '.join(steps)}.", None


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

    homes = [col for col in obj.users_collection if not col.library and col not in _physics_collections()]
    if not homes:
        homes = [bpy.context.scene.collection]
        warnings.append(f"'{name}' is in no collection of this file; the copy is in the scene collection.")
    for col in homes:
        if col not in new_obj.users_collection:
            col.objects.link(new_obj)

    if new_obj.animation_data and new_obj.animation_data.action:
        warnings.append(f"Both objects play the action '{new_obj.animation_data.action.name}': "
                        "changing its keyframes changes both.")
    follows, note = _follows_note(new_obj)
    warnings.append(follows)
    reply = {
        "original": name,
        "new_name": new_obj.name,
        "linked": linked,
    }
    notes = [note] if note else []
    if any(slot.material for slot in new_obj.material_slots):
        notes.append(f"materials are shared with '{name}'; for another colour create and assign a new material")
    if notes:
        reply["note"] = "; ".join(notes)
    return checks.with_warnings(reply, warnings)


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

    wanted = {prop: checks.plain(getattr(obj, prop)) for prop in asked}
    bpy.context.view_layer.update()     # a driver sets its own value here
    note = _offset_note(obj, [key for key, value in (("location", location), ("rotation", rotation), ("scale", scale)) if value is not None])
    return checks.with_warnings({
        "name": name,
        "location": list(obj.location),
        "rotation": rotation_of(obj),
        "scale": list(obj.scale),
        "world_location": list(world_matrix(obj).translation),
        **({"note": note} if note else {}),
    }, _not_kept(obj, asked) + [checks.differs(prop, value, getattr(obj, prop)) for prop, value in wanted.items()]
       + [linked_note(obj)] if asked else [])


def _off_animation(obj):
    """The object or the parent of it that is not where its keyframes put it at this frame, or None."""
    scene = bpy.context.scene
    while obj:
        ad = obj.animation_data
        if ad and ad.action and ad.action_blend_type == 'REPLACE' and ad.action_influence == 1 and not ad.use_tweak_mode:
            for fc in _own_curves(obj):
                if fc.data_path not in _moving_props(obj) or fc.mute or fc.is_empty or getattr(fc.group, "mute", False):
                    continue
                now, keyed = getattr(obj, fc.data_path)[fc.array_index], fc.evaluate(scene.frame_current_final)
                if abs(now - keyed) > 1e-4 * max(1.0, abs(keyed)):
                    return obj
        obj = obj.parent
    return None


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

    off, now = _off_animation(parent_obj), bpy.context.scene.frame_current
    return checks.with_warnings({
        "child": child_obj.name,
        "parent": parent_obj.name,
    }, [_moved(child_obj, before, "constraints act on it"), linked_note(child_obj),
        off and f"'{off.name}' is not where its keyframes put it at frame {now}, so '{child}' moves with it at the next frame change. "
                f"To keep '{child}' here: clear_parent(name='{child}'), set_frame(frame={now}), then set_parent again."])


def _moving_props(obj):
    """The properties that decide where the object is. Not the rotations of the other rotation modes."""
    rotation = {'QUATERNION': "rotation_quaternion", 'AXIS_ANGLE': "rotation_axis_angle"}.get(obj.rotation_mode, "rotation_euler")
    delta = "delta_rotation_quaternion" if obj.rotation_mode == 'QUATERNION' else "delta_rotation_euler"
    return "location", rotation, "scale", "delta_location", delta, "delta_scale"


def _parent_acts_on(space, prop):
    """True if keyframes of this property give another result without the matrix of the parent."""
    if prop == "location":
        return not _is_identity(space)
    if prop == "delta_location":
        return not _is_identity(space.to_3x3())
    turned = space.to_3x3()
    size = turned.col[0].length
    if size < 1e-9 or turned.determinant() < 0 or not _is_identity(turned.transposed() @ turned * (1 / size ** 2)):
        return True         # stretched or mirrored
    if prop.endswith("scale"):
        return prop == "scale" and abs(size - 1) > 1e-5
    return not _is_identity(turned * (1 / size))


def clear_parent(name, keep_transform=True):
    """Clear the parent of an object, optionally keeping its world transform."""
    obj = bpy.data.objects.get(name)
    if not obj:
        return {"error": f"Object '{name}' not found"}

    if not obj.parent:
        return {"error": f"Object '{name}' has no parent"}

    old_parent, scene = obj.parent.name, bpy.context.scene
    warnings = []

    bpy.context.view_layer.update()
    before = world_matrix(obj)
    basis = obj.matrix_basis.copy()
    space = _parent_space(obj)
    own, carried = space @ basis, export_files.Motion().moves(obj.parent)
    obj.parent = None
    obj.parent_type = 'OBJECT'
    if keep_transform:
        obj.matrix_world = own
        warnings.append(_moved(obj, before, "it has shear from its parent, or constraints"))
        moving = [path for paths in _moved_by(obj) for path in paths if path in _moving_props(obj) and (carried or _parent_acts_on(space, path))]
        if moving:
            warnings.append(f"{', '.join(dict.fromkeys(moving))} of '{name}' is animated, with values that start at the parent: from the next "
                            f"frame on it is in another place. Undo, select only '{name}', make it active and bake it without the parent instead: "
                            f"bpy.ops.nla.bake(frame_start={scene.frame_start}, frame_end={scene.frame_end}, visual_keying=True, "
                            "clear_parents=True, bake_types={'OBJECT'})")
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


def _scenes_of(obj):
    return [s.name for s in bpy.data.scenes if any(o == obj for o in s.objects)]


def move_to_collection(object_name, collection_name):
    """Move an object to a target collection, out of the others of this scene (and of the scenes that show the target)."""
    obj = bpy.data.objects.get(object_name)
    if not obj:
        return {"error": f"Object '{object_name}' not found"}

    target = bpy.data.collections.get(collection_name)
    if not target:
        return {"error": f"Collection '{collection_name}' not found"}

    physics = _physics_collections()
    fixed = [col.name for col in (target, *obj.users_collection) if col.library]
    if fixed:
        return {"error": f"Collection '{fixed[0]}' is linked from another .blend file and cannot be changed."}

    layer = bpy.context.view_layer
    was_seen, was_listed = obj.visible_get(), layer.objects.get(object_name) == obj
    shown_in = _scenes_of(obj)
    here = set()        # the collections of the scenes that this move is about
    for scene in bpy.data.scenes:
        inside = {scene.collection, *scene.collection.children_recursive}
        if scene == bpy.context.scene or target in inside:
            here |= inside
    # first the new collection: an object that is in none loses its selection
    if target not in obj.users_collection:
        target.objects.link(obj)
    for col in list(obj.users_collection):
        if col in here and col != target and col not in physics:
            col.objects.unlink(obj)

    layer.update()
    warnings = []
    now_in = _scenes_of(obj)
    lost = [name for name in shown_in if name not in now_in and name != bpy.context.scene.name]
    if lost:
        warnings.append(f"'{object_name}' is gone from other scenes too, because they share the collection it was in: {', '.join(lost)}.")
    loose = [col.name for col in obj.users_collection if col not in here and col not in physics
             and not any(col in {s.collection, *s.collection.children_recursive} for s in bpy.data.scenes)]
    if loose:
        warnings.append(f"'{object_name}' also stays in {', '.join(loose)}, which no scene holds: collection instances can show it.")
    if was_listed and layer.objects.get(object_name) != obj:
        warnings.append(f"'{object_name}' is not in the current view layer any more: '{collection_name}' is excluded "
                        "or belongs to another scene.")
    elif was_seen and not obj.visible_get():
        warnings.append(f"'{object_name}' is hidden now, because '{collection_name}' is hidden.")
    return checks.with_warnings({
        "object": obj.name,
        "collection": target.name,
    }, warnings)


def _weights_note(target, others):
    """None, or the sentence that names what will not follow the rig of the object that it is joined to."""
    rig = next((m.object for m in target.modifiers if m.type == 'ARMATURE' and m.object and m.use_vertex_groups and not m.use_bone_envelopes), None)
    if not rig or target.type != 'MESH':
        return None
    bones = {b.name for b in rig.data.bones if b.use_deform}
    still, partly = [], []
    for obj in others:
        groups = {g.index for g in obj.vertex_groups if g.name in bones}
        has = {any(g.weight > 0 and g.group in groups for g in v.groups) for v in obj.data.vertices} if groups else {False}
        if False in has:
            (partly if True in has else still).append(obj.name)
    notes = []
    if still:
        notes.append(f"{export_utils._names(still)} had no weights for the bones of '{rig.name}': the vertices stay behind when it moves. "
                     f"Undo, call parent_mesh_to_armature(mesh_name=..., armature_name='{rig.name}') for each, then join again.")
    if partly:
        notes.append(f"Some vertices of {export_utils._names(partly)} had no weights for the bones of '{rig.name}': those stay behind when it moves.")
    return " ".join(notes) or None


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
        if obj.type == 'ARMATURE' and any(s != bpy.context.scene and any(o == obj for o in s.objects) for s in bpy.data.scenes):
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
    lost = []
    for obj in others:
        own_keys = [key for key in obj.keys() if key not in obj.bl_rna.properties]
        if obj.animation_data or own_keys:
            lost.append(f"'{obj.name}' ({', '.join((['animation'] if obj.animation_data else []) + own_keys)})")
    if lost:
        warnings.append(f"Animation and custom properties of the joined objects are gone: {'; '.join(lost)}.")
    mirrored = [o.name for o in objects if world_matrix(o).determinant() < 0]
    above = [o.name for o in objects if o.name in mirrored and o.matrix_basis.determinant() > 0]     # its parent mirrors it
    if target.type == 'MESH' and 0 < len(mirrored) < len(objects):
        warnings.append(f"{export_utils._names(mirrored)} had a mirrored (negative) scale and the others not, so some faces point inward now. "
                        "Undo and call " + "".join(f"clear_parent(name='{n}'), " for n in above)
                        + f"apply_all_transforms(object_names={mirrored}, location=False, rotation=False) first.")
    children = [c for o in others for c in o.children if c not in objects]
    if children:
        moving = _will_move(children)
        warnings.append(f"These objects have no parent any more: {', '.join(c.name for c in children)}."
                        + (f" They moved: {', '.join(moving)}." if moving else ""))
    def elsewhere(obj):
        return [s.name for s in bpy.data.scenes if s != bpy.context.scene and any(o == obj for o in s.objects)]

    # One that is also in another scene stays there
    sharing = [o.name for o in bpy.data.objects if o.data == target.data and (o not in objects or o != target and elsewhere(o))]
    shown = {o.as_pointer(): elsewhere(o) for o in others if elsewhere(o)}
    pointers = {o.as_pointer(): o.name for o in others}
    shared = target.data if sharing else None
    if sharing:
        target.data = target.data.copy()
        warnings.append(f"'{target.name}' shared its data with {', '.join(sharing)} and got its own copy, "
                        "so those did not change.")
    warnings.append(_weights_note(target, others))
    live = [m.name for m in target.modifiers if (m.show_viewport or m.show_render) and m.type != 'ARMATURE']
    if live:
        warnings.append(f"The modifiers of '{target.name}' ({', '.join(live)}) act on everything that was joined to it now. "
                        "Undo and call apply_modifier first if they should not.")
    warnings.append(lost_by_users({o for o in others if not elsewhere(o)}))
    before_join = {}        # object -> its mesh, where a copy is joined

    def own(obj):
        if obj not in before_join:
            before_join[obj] = obj.data
            obj.data = obj.data.copy()
        return obj.data

    uv = color = None
    if target.type == 'CURVE':
        warnings.append(_curve_note(target, others))
    if target.type == 'MESH':
        warnings.append(_colour_note(target, others))
        color = next(filter(None, (_draw_color(o.data) for o in objects)), None)
        uv = _one_uv_map(target, others, own, warnings)
        if bpy.app.version < (4, 5) and any(o.material_slots for o in objects):     # it gives faces without a slot the material of another object
            for obj in objects:
                if not obj.material_slots:
                    (target.data if obj == target else own(obj)).materials.append(None)
    copies, before_join = [o.data for o in before_join], {o.as_pointer(): mesh for o, mesh in before_join.items()}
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
    for obj in bpy.data.objects:
        if obj.as_pointer() in before_join:
            obj.data = before_join[obj.as_pointer()]
    bpy.data.batch_remove(copies)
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
    if uv and _draw_uv(target.data) is None:        # newer versions choose none when the first had none
        target.data.uv_layers[uv].active_render = True
        target.data.uv_layers.active = target.data.uv_layers[uv]
    if color and _draw_color(target.data) is None:
        target.data.color_attributes.render_color_index = target.data.color_attributes.find(color)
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
