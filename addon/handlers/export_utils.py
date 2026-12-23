"""Shared helpers for the export tools (no tool handlers of its own).

- apply_transforms(): transform_apply for a list of objects, all or nothing.
- modifier_plan() / evaluated_meshes(): modifiers on glTF export without losing shape keys.
- flipped_normals(), procedural_inputs(), lost_actions(): read-only export checks.
"""

import contextlib
import json
import math
import re
import struct
from collections import Counter

import bpy
import numpy as np
from mathutils import Matrix
from mathutils.kdtree import KDTree

from . import checks
from .animation import _get_fcurves


@contextlib.contextmanager
def object_mode_and_selection(only=None):
    """Object Mode, with only these objects selected when given. Puts mode, selection and active object back."""
    layer = bpy.context.view_layer
    active = layer.objects.active
    mode = active.mode if active else 'OBJECT'
    together = [o for o in layer.objects if o.mode == mode] if mode != 'OBJECT' else []
    if mode != 'OBJECT':
        checks.edit_mode_can_end()
        bpy.ops.object.mode_set(mode='OBJECT')
    selected = [o for o in layer.objects if o.select_get()]
    locked = [o for o in only or () if o.hide_select]       # these cannot be selected
    try:
        if only is not None:
            for obj in locked:
                obj.hide_select = False
            for obj in layer.objects:
                obj.select_set(False)
            for obj in only:
                obj.select_set(True)
            layer.update()
        yield
    finally:
        if only is not None:
            for obj in layer.objects:
                obj.select_set(False)
            for obj in locked:
                obj.hide_select = True
        if mode != 'OBJECT':        # several objects can be in Edit Mode together
            if bpy.context.mode != 'OBJECT':
                bpy.ops.object.mode_set(mode='OBJECT')
            for obj in layer.objects:
                obj.select_set(obj in together)
            layer.objects.active = active
            bpy.ops.object.mode_set(mode=mode)
        if only is not None or mode != 'OBJECT':
            for obj in layer.objects:
                obj.select_set(obj in selected)
        layer.objects.active = active


# ============================================================
# Transforms
# ============================================================

_TRANSFORM_PROPS = (
    "location", "rotation_euler", "rotation_quaternion", "rotation_axis_angle", "scale",
    "delta_location", "delta_rotation_euler", "delta_rotation_quaternion", "delta_scale",
    "matrix_parent_inverse",
    "empty_display_size", "empty_image_offset",     # applying a scale changes the size of an empty
)

# Blender has nothing to apply a transform to on these
_NO_TRANSFORM_DATA = {'LIGHT', 'CAMERA', 'SPEAKER', 'LIGHT_PROBE', 'VOLUME'}


def _real_users(data):
    return data.users - (1 if data.use_fake_user else 0)


def _has_transform(obj, location, rotation, scale):
    if location and (any(obj.location) or any(obj.delta_location)):
        return True
    if scale and any(s != 1 for s in (*obj.scale, *obj.delta_scale)):
        return True
    if rotation:
        if obj.rotation_mode == 'QUATERNION':
            none = (1, 0, 0, 0)
            return tuple(obj.rotation_quaternion) != none or tuple(obj.delta_rotation_quaternion) != none
        if obj.rotation_mode == 'AXIS_ANGLE':
            return obj.rotation_axis_angle[0] != 0
        return any(obj.rotation_euler) or any(obj.delta_rotation_euler)
    return False


def _parents(obj):
    found = []
    while obj.parent:
        obj = obj.parent
        found.append(obj)
    return found


def _remap_shape_key_drivers(old, new):
    """Point driver variables from one Key data-block to another (ID.user_remap does not reach them)."""
    for user in bpy.data.user_map(subset=[old]).get(old, ()):
        for owner in (user, getattr(user, "node_tree", None)):
            animation = getattr(owner, "animation_data", None)
            for curve in animation.drivers if animation else ():
                for variable in curve.driver.variables:
                    for target in variable.targets:
                        if target.id == old:
                            target.id = new


def _flat(matrix):
    """True if a matrix squashes an axis to nothing."""
    lengths = [axis.length for axis in matrix.to_3x3().col]
    return min(lengths) <= 1e-6 * max(lengths)


def _sheared(matrix):
    """True if a matrix has no exact location, rotation and scale (its axes are not at right angles)."""
    matrix = matrix.to_3x3()
    if _flat(matrix):
        size = max(abs(v) for row in matrix for v in row)
        rebuilt = Matrix.LocRotScale(*matrix.to_4x4().decompose()).to_3x3()
        if any(abs(a - b) > 1e-5 * size for x, y in zip(matrix, rebuilt) for a, b in zip(x, y)):
            return True
    axes = [axis.normalized() for axis in matrix.col]       # a squashed axis stays (0, 0, 0)
    return any(abs(axes[i].dot(axes[j])) > 1e-4 for i, j in ((0, 1), (0, 2), (1, 2)))


def _keeps_shape(obj):
    """True if moving a transform from the object into its mesh cannot change what its modifiers make."""
    return (obj.type == 'MESH' and obj.instance_type == 'NONE'
            and all(m.type in {'ARMATURE', 'SUBSURF', 'TRIANGULATE'} for m in obj.modifiers))


def _curve_groups(action):
    """[(slot or None, curves)] of an action on any Blender version."""
    if hasattr(action, "layers"):
        slots = {slot.handle: slot for slot in action.slots}        # Blender 4.4 has no bag.slot
        return [(slots.get(bag.slot_handle), bag.fcurves)
                for layer in action.layers for strip in layer.strips for bag in strip.channelbags]
    return [(None, action.fcurves)]


_QUOTED = r"""("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')"""       # a name in a data path


def _reads_place(target, whole_object):
    """Data-blocks a driver target depends on; custom properties of the data-block itself do not count."""
    path = "" if whole_object else target.data_path
    if target.id is None or re.fullmatch(rf"\[{_QUOTED}\](\[\d+\])?", path):
        return []
    found = [target.id]
    for i, character in enumerate(path):        # parent.location, objects["A"].location, ...
        if character == ".":
            try:
                step = target.id.path_resolve(path[:i])
            except ValueError:
                continue
            if isinstance(step, bpy.types.ID):
                found.append(step)
    return found


_AGAIN = "apply its transforms with Object > Apply > All Transforms, and set it up again"


class _Motion:
    """Which objects have to do with animation, NLA, constraints or drivers.

    They keep all their transforms. This does not look at what an animation
    does: whether a value may move into the mesh depends on too many things
    (other channels, slots, spaces, what an exporter plays). Objects that have
    nothing to do with any of it are certain to stay in place.
    """

    def __init__(self, objects):
        """objects: the ones to apply. Only they and what is parented to them is looked at."""
        self._used = {}         # data-block -> (reason, how to apply by hand): read by a constraint or driver
        self._find_constraint_targets()
        self._find_driver_inputs()
        self._made_for = {}     # object name -> slots and actions made for it. Looks at no curves
        for action in bpy.data.actions:
            for slot in getattr(action, "slots", ()):
                if slot.target_id_type in {'OBJECT', 'UNSPECIFIED'}:
                    self._made_for.setdefault(slot.name_display, []).append((slot, action))
        self._bones = None      # names of bones that actions without a user move
        self._why = {}
        objects = set(objects)
        for obj in bpy.data.objects:
            if obj not in objects and not any(parent in objects for parent in _parents(obj)):
                continue
            why = self._involved(obj)
            if not why:
                continue
            self._why[obj] = why
            for parent in _parents(obj):        # applying a parent rewrites the transforms of its children
                self._why.setdefault(parent, (f"'{obj.name}' is parented to it, and {why[0]}", why[1]))

    def _find_constraint_targets(self):
        pointers = {}       # constraint type -> names of its object properties
        for obj in bpy.data.objects:
            for owner in (obj, *(obj.pose.bones if obj.pose else ())):
                for con in owner.constraints:
                    if con.type not in pointers:
                        pointers[con.type] = [p.identifier for p in con.bl_rna.properties
                                              if p.type == 'POINTER' and p.fixed_type.identifier == 'Object']
                    targets = [getattr(con, name) for name in pointers[con.type]]
                    targets += [t.target for t in getattr(con, "targets", ())]
                    for target in targets:
                        if target:
                            self._used.setdefault(target, (
                                f"constraint '{con.name}' of '{obj.name}' uses '{target.name}'",
                                f"remove that constraint from '{obj.name}', {_AGAIN}"))

    def _find_driver_inputs(self):
        for prop in bpy.data.bl_rna.properties:
            if prop.type != 'COLLECTION':
                continue
            for block in getattr(bpy.data, prop.identifier):
                for owner in (block, getattr(block, "node_tree", None)):
                    animation = getattr(owner, "animation_data", None)
                    for variable in (v for d in animation.drivers for v in d.driver.variables) if animation else ():
                        for target in variable.targets:
                            for used in _reads_place(target, variable.type != 'SINGLE_PROP'):
                                self._used.setdefault(used, (f"a driver of '{block.name}' reads '{used.name}'",
                                                             f"remove that driver from '{block.name}', {_AGAIN}"))

    def of(self, obj):
        """(reason, how to apply by hand), or None if the transforms can go into the mesh."""
        return self._why.get(obj)

    def _involved(self, obj):
        """The reason for the object itself."""
        animation, clear = obj.animation_data, f"remove the animation of '{obj.name}', {_AGAIN}"
        if animation:
            if animation.action:
                return f"'{obj.name}' is animated by action '{animation.action.name}'", clear
            if len(animation.drivers):
                return f"'{obj.name}' has drivers", f"remove the drivers of '{obj.name}', {_AGAIN}"
            if any(len(track.strips) for track in animation.nla_tracks):
                return f"'{obj.name}' has NLA strips", clear
            if len(bpy.data.actions):
                return (f"'{obj.name}' has animation data without an action, and an export can play other actions of the "
                        "file on it", f"clear the animation data of '{obj.name}' (bpy: obj.animation_data_clear()) and call this again")
        if len(obj.constraints):
            return (f"'{obj.name}' has constraints",
                    f"apply or remove the constraints of '{obj.name}' (Object > Constraints) and call this again")
        for used in (obj, obj.data):
            if used in self._used:
                return self._used[used]
        if obj.rigid_body or obj.rigid_body_constraint:
            return f"'{obj.name}' is part of the rigid body simulation", f"bake or remove the rigid body of '{obj.name}', {_AGAIN}"
        for slot, action in self._made_for.get(obj.name, ()):
            if not slot.users():
                return (f"action '{action.name}' was made for '{obj.name}' and is not assigned now",
                        "delete that action if it is not needed, and call this again")
        if getattr(obj.data, "animation_data", None):
            return f"the data of '{obj.name}' is animated", f"remove the animation of that data, {_AGAIN}"
        return self._posed(obj) if obj.type == 'ARMATURE' else None

    def _loose_bones(self):
        if self._bones is None:
            self._bones = {}
            for action in bpy.data.actions:
                for slot, curves in _curve_groups(action):
                    if slot.users() if slot else _real_users(action):
                        continue
                    for curve in curves:
                        bone = re.match(rf"pose\.bones\[{_QUOTED}\]", curve.data_path)
                        if bone:
                            self._bones.setdefault(bpy.utils.unescape_identifier(bone[1][1:-1]), action.name)
        return self._bones

    def _posed(self, obj):
        """The reason for the bones of an armature."""
        if obj.pose is None:
            return (f"Blender has not built the pose of '{obj.name}'",
                    "link it to the current view layer and call this again")
        if any(len(bone.constraints) for bone in obj.pose.bones):
            return f"bones of '{obj.name}' have constraints", f"remove the bone constraints, {_AGAIN}"
        if any(abs(a - b) > 1e-6 for bone in obj.pose.bones
               for x, y in zip(bone.matrix_basis, Matrix.Identity(4)) for a, b in zip(x, y)):
            return (f"'{obj.name}' is posed",
                    "clear the pose (Pose > Clear Transform > All) or apply it as rest pose, and call this again")
        loose = next((bone.name for bone in obj.pose.bones if bone.name in self._loose_bones()), None)
        if loose:
            return (f"action '{self._loose_bones()[loose]}' moves a bone named '{loose}' and is not assigned now",
                    "delete that action if it is not needed, and call this again")
        return None


def _shape_modifiers(obj):
    """Modifiers that can give another shape when a transform goes into the mesh."""
    return [m.name for m in live_modifiers(obj) if m.type not in {'SUBSURF', 'TRIANGULATE'}]


# These read other objects or the scene without pointing to them
_READS_SCENE = {'NODES', 'CLOTH', 'SOFT_BODY', 'FLUID', 'DYNAMIC_PAINT', 'PARTICLE_SYSTEM', 'COLLISION', 'SURFACE'}


def _shape_at_risk(moving):
    """Mesh objects whose shape can change when the objects in *moving* are applied."""
    found = []
    for obj in bpy.context.view_layer.objects:
        names = _shape_modifiers(obj) if obj.type == 'MESH' else []
        if obj.type == 'CURVE' and obj in moving and (obj.data.bevel_depth or obj.data.extrude or obj.data.bevel_object):
            found.append(obj)
            continue
        if names and (obj in moving or any(
                m.type in _READS_SCENE or any(p.type == 'POINTER' and p.identifier != "rna_type" and getattr(m, p.identifier) is not None
                                              for p in m.bl_rna.properties)
                for m in live_modifiers(obj) if m.name in names)):
            found.append(obj)
    return found


def _shape(obj):
    """Positions of the evaluated vertices of the object in the world."""
    try:
        evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
        mesh = evaluated.data if obj.type == 'MESH' else evaluated.to_mesh()
        points = np.empty(len(mesh.vertices) * 3, np.float32)
        mesh.vertices.foreach_get("co", points)
        if obj.type != 'MESH':
            evaluated.to_mesh_clear()
        turn, place = np.array(evaluated.matrix_world.to_3x3(), np.float32), np.array(evaluated.matrix_world.translation, np.float32)
        return points.reshape(-1, 3) @ turn.T + place
    except Exception as e:
        raise TransformError(f"Could not read the shape of '{obj.name}': {str(e).strip().rstrip('.')}.") from e


def _same_shape(before, after):
    """True if the points are in the same places. Their order may differ (Geometry Nodes can sort by place)."""
    if before.shape != after.shape:
        return False
    # A part of the size, and what 32-bit numbers lose far from the origin
    limit = 1e-4 * np.ptp(after, axis=0).max(initial=0) + 2e-6 * max(1, np.abs(after).max(initial=0)) if len(after) else 0
    if np.abs(before - after).max(initial=0) <= limit:
        return True
    if len(before) > 200000:        # comparing in any order would take too long
        return False
    for points, others in ((before, after), (after, before)):
        tree = KDTree(len(points))
        for i, point in enumerate(points):
            tree.insert(point, i)
        tree.balance()
        if any(tree.find(point)[2] > 2 * limit for point in others):
            return False
    return True


class TransformError(RuntimeError):
    """Raised after everything was put back."""


class AppliedTransforms:
    """What apply_transforms() did, and how to take it back."""

    def __init__(self):
        self.applied = []       # object names
        self.unshared = {}      # object name -> name of the data it shared before
        self.skipped = []       # names of lights, cameras, collection instances, ...: nothing to apply their transform to
        self.kept = {}          # object name -> (transforms that were left, reason, how to apply them by hand)
        self.reshaped = {}      # object name -> modifiers that give another shape now
        self.sections = []      # names of curves whose bevel or extrusion has another shape now
        self.reshaded = {}      # names of objects whose custom normals Blender bends
        self._transforms = []   # (object, {prop: value})
        self._data = []         # (object, holder of the original data, backup or None)
        self._saved = set()

    def _save_transforms(self, *objects):
        for obj in objects:
            values = {}
            for prop in _TRANSFORM_PROPS:
                value = getattr(obj, prop)
                values[prop] = value if isinstance(value, float) else value.copy() if hasattr(value, "copy") else tuple(value)
            self._transforms.append((obj, values))

    def _save(self, obj, holders):
        if obj in self._saved:
            return
        self._saved.add(obj)
        self._save_transforms(obj, *obj.children)
        if obj.data is None:
            return
        holder = holders.setdefault(obj.data.as_pointer(), [obj.data])
        if _real_users(obj.data) > 1:
            # transform_apply refuses shared data, so this object gets its own copy.
            self.unshared[obj.name] = obj.data.name
            self._data.append((obj, holder, None))
            obj.data = obj.data.copy()
        else:
            self._data.append((obj, holder, obj.data.copy()))

    def warnings(self):
        """What was left as it is, with the reason (at most ten messages), and shapes that changed."""
        messages = [f"'{name}' keeps its {' and '.join(', '.join(kinds or ['transforms']).rsplit(', ', 1))}, because {reason}. "
                    f"The export still puts it in the right place. By hand: {how}" for name, (kinds, reason, how) in list(self.kept.items())[:10]]
        if len(self.kept) > 10:
            messages.append(f"{len(self.kept) - 10} more objects keep their transforms for reasons like these: "
                            f"{_names(list(self.kept)[10:])}. Call this with one name to see the reason")
        if self.reshaped:
            names = [f"'{name}' ({', '.join(modifiers)})" for name, modifiers in self.reshaped.items()]
            more = f" and {len(names) - 10} more" if len(names) > 10 else ""
            messages.append(f"Applying changed the shape of {', '.join(names[:10])}{more}: these modifiers work from the origin or "
                            "the scale of an object. If the new shape is wrong, undo, then apply these modifiers first "
                            "(apply_modifier) or leave the transforms as they are")
        if self.sections:
            messages.append(f"The bevel or extrusion of {_names(self.sections)} has another shape now: the scale went into the points of the "
                            "curve, which cannot hold a cross-section that is stretched. If it is wrong, undo and convert the curve to a mesh "
                            "first, or leave its scale")
        if self.reshaded:
            messages.append(f"The shading of {_names(self.reshaded)} can look different now: a mirrored or uneven scale changes "
                            "custom normals when Blender applies it. Look at it, and undo if it is wrong")
        return messages

    def commit(self):
        """Keep the result: drop the backups."""
        backups = [backup for _obj, _holder, backup in self._data if backup is not None]
        if backups:
            bpy.data.batch_remove(backups)
        self._data = []

    def rollback(self):
        """Put data and transforms back exactly as they were."""
        for obj, holder, backup in reversed(self._data):
            changed = obj.data
            if backup is None:
                obj.data = holder[0]
            else:
                name, key_name = changed.name, None
                if getattr(changed, "shape_keys", None):
                    key_name = changed.shape_keys.name
                    _remap_shape_key_drivers(changed.shape_keys, backup.shape_keys)
                if changed.asset_data:      # ID.copy() leaves it behind
                    backup.asset_mark()
                    backup.asset_data = changed.asset_data
                fake_user = changed.use_fake_user
                changed.user_remap(backup)
                backup.use_fake_user = fake_user
                holder[0] = backup
            bpy.data.batch_remove([changed])
            if backup is not None:
                backup.name = name
                if key_name:
                    backup.shape_keys.name = key_name
        for obj, values in reversed(self._transforms):
            for prop, value in values.items():
                setattr(obj, prop, value)
        self._data = []
        self._transforms = []
        bpy.context.view_layer.update()


def _winding(mesh):
    """The order of the corners of the first face."""
    return tuple(mesh.polygons[0].vertices) if len(mesh.polygons) else ()


def _bends_normals(obj, before, after):
    """True if taking the mesh from one matrix to the other changes the look of its custom normals."""
    if (obj.type != 'MESH' or not len(obj.data.loops) or not obj.data.has_custom_normals
            or before.to_3x3() == after.to_3x3()):          # only moved
        return False
    if abs(before.to_3x3().normalized().determinant()) < 1e-6:     # flattened
        return True
    stored = obj.data.attributes.get("custom_normal")
    if stored is not None and stored.data_type == 'FLOAT_VECTOR':   # free normals turn with the mesh
        return False
    change = after.to_3x3().inverted_safe() @ before.to_3x3()
    square = change.transposed() @ change           # a multiple of the identity if all angles stay
    size = max(square[i][i] for i in range(3))
    return change.determinant() < 0 or any(abs(square[i][k] - (size if i == k else 0)) > 1e-5 * size for i in range(3) for k in range(3))


def apply_transforms(objects, location=True, rotation=True, scale=True):
    """Apply transforms to every object, or to none of them.

    Parents go first, because applying a parent moves its transform to the
    children. Blender stores that as location, rotation and scale, which cannot
    hold the shear of a rotated child of a non-uniformly scaled parent. The
    rest goes into the mesh of the child; where that would not be exact the
    call is refused.
    Objects that have to do with animation, NLA, constraints or drivers are not
    touched (see _Motion, kept and warnings()).
    Objects that share their mesh get their own copy first. Selection, active
    object and visibility are not touched. Returns AppliedTransforms: call
    commit() to finish or rollback() to undo. On an error everything is rolled
    back and TransformError is raised.
    """
    from .objects import is_evaluated, place_is_known, set_world_matrix, world_matrix
    levels = {}     # number of parents -> objects
    state = AppliedTransforms()
    for obj in dict.fromkeys(objects):
        if obj.type in _NO_TRANSFORM_DATA or obj.type == 'EMPTY' and obj.instance_type == 'COLLECTION':
            state.skipped.append(obj.name)
        else:
            levels.setdefault(len(_parents(obj)), []).append(obj)

    bpy.context.view_layer.update()     # a new armature has no pose before this
    motion = _Motion(o for members in levels.values() for o in members)
    still = {o for members in levels.values() for o in members if not motion.of(o)}

    def check(obj):
        """Every object passes here before anything of it is saved or changed."""
        if obj not in still:
            raise TransformError(f"'{obj.name}' has to keep its transforms.")
        if obj.mode != 'OBJECT':
            raise TransformError(f"'{obj.name}' is in {obj.mode} mode. Switch to Object Mode first.")
        if obj.library or (obj.data is not None and obj.data.library):
            raise TransformError(f"'{obj.name}' is linked from another .blend file. Make it local first.")

    moving = set()      # what has a transform now or can get one from a parent
    for _level, members in sorted(levels.items()):
        for obj in members:
            if obj in still and (_has_transform(obj, location, rotation, scale) or any(p in moving for p in _parents(obj))):
                moving.add(obj)
                check(obj)

    holders = {}
    try:
        shapes = {obj: _shape(obj) for obj in _shape_at_risk(moving)} if moving else {}
        for _level, members in sorted(levels.items()):
            todo = [o for o in members if o in still and _has_transform(o, location, rotation, scale)]
            for obj in todo:    # first all copies: each one makes Blender rebuild its dependency graph
                check(obj)
                state._save(obj, holders)
            if not todo:
                continue
            bpy.context.view_layer.update()
            children = [(child, world_matrix(child)) for obj in todo for child in obj.children]
            for child, _world in children:
                if not place_is_known(child):
                    raise TransformError(f"'{child.name}' is parented to '{child.parent.name}' and Blender does not calculate where it is, "
                                         "because it is disabled, excluded or in another scene. Show it first.")
            sheared = [child for child, world in children if _sheared(world)]
            # Blender keeps children in place with the matrix it calculated last, which is an old one or none for these
            unseen = [(child, world) for child, world in children if child not in sheared and not is_evaluated(child)]
            below = {}      # depth -> [(object, its world matrix)] of the sheared children and all below them
            for obj in dict.fromkeys(o for child in sheared for o in (child, *child.children_recursive)):
                below.setdefault(len(_parents(obj)), []).append((obj, world_matrix(obj)))
            on_bones = [(child, world) for child, world in children if child.parent.type == 'ARMATURE' and child.parent_type == 'BONE']
            for obj in todo:
                before = obj.matrix_basis.copy()
                mirrored = scale and obj.type == 'MESH' and obj.matrix_basis.determinant() < 0 and _winding(obj.data)
                with bpy.context.temp_override(object=obj, active_object=obj,
                                               selected_objects=[obj], selected_editable_objects=[obj]):
                    result = bpy.ops.object.transform_apply(location=location, rotation=rotation, scale=scale)
                if 'FINISHED' not in result:
                    raise RuntimeError("Blender cancelled the operation")
                if mirrored and mirrored == _winding(obj.data):     # newer versions of Blender turn the faces themselves
                    obj.data.flip_normals()
                if _bends_normals(obj, before, obj.matrix_basis):
                    state.reshaded[obj.name] = True
                state.applied.append(obj.name)
            if on_bones or unseen:      # Blender keeps the ones on bones in place with the bones as they were before
                bpy.context.view_layer.update()
                for child, world in dict([*on_bones, *unseen]).items():
                    set_world_matrix(child, world)
                bpy.context.view_layer.update()
            for _depth, kept in sorted(below.items()):
                for obj, world in kept:
                    if obj.type in _NO_TRANSFORM_DATA or (obj.type == 'EMPTY' and obj.instance_type == 'NONE'):
                        state._save_transforms(obj)
                    elif obj in moving and _keeps_shape(obj) and not _flat(world):
                        check(obj)
                        state._save(obj, holders)
                    else:
                        raise RuntimeError(
                            "it is rotated under a parent with non-uniform scale, and applying that would distort it. "
                            + ("Apply its modifiers or convert it to a mesh first" if obj in moving
                               else "Include it in the objects") + ", or leave the transforms as they are")
                bpy.context.view_layer.update()
                for obj, world in kept:
                    set_world_matrix(obj, world)        # exact place; the shear is lost and goes into the mesh
                bpy.context.view_layer.update()
                for obj, world in kept:
                    if obj.type == 'MESH':
                        now = world_matrix(obj)
                        obj.data.transform(now.inverted() @ world, shape_keys=True)
                        if _bends_normals(obj, world, now):
                            state.reshaded[obj.name] = True
        if state.applied and shapes:
            bpy.context.view_layer.update()
            while shapes:       # one at a time: a scene can have many large meshes
                other, before = shapes.popitem()
                if _same_shape(before, _shape(other)):
                    continue
                if other.type == 'CURVE':
                    state.sections.append(other.name)
                else:
                    state.reshaped[other.name] = _shape_modifiers(other)
    except TransformError:
        state.rollback()
        raise
    except Exception as e:
        state.rollback()
        raise TransformError(f"Could not apply transforms on '{obj.name}': {str(e).strip().rstrip('.')}.") from e
    for obj in (o for members in levels.values() for o in members if o not in still):
        asked = (location, rotation, scale)
        kinds = [kind for i, kind in enumerate(("location", "rotation", "scale"))
                 if asked[i] and _has_transform(obj, *(i == n for n in range(3)))]
        place, turn, size = obj.matrix_local.decompose()        # also what constraints and parents make
        moved = any(abs(v) > 1e-6 for v in place), abs(turn.w) < 1 - 1e-9, any(abs(v - 1) > 1e-6 for v in size)
        if kinds or any(a and m for a, m in zip(asked, moved)):
            state.kept[obj.name] = kinds, *motion.of(obj)
    return state


# ============================================================
# Modifiers on export
# ============================================================

def has_shape_keys(obj):
    keys = getattr(obj.data, "shape_keys", None)
    return keys is not None and len(keys.key_blocks) > 1


def live_modifiers(obj):
    """Modifiers that change the exported shape (Armature modifiers become the skin instead)."""
    return [m for m in getattr(obj, "modifiers", []) if m.type != 'ARMATURE' and m.show_viewport]


def fbx_drops_shape_keys(obj):
    """True if the FBX exporter applies modifiers to this mesh, which costs its shape keys."""
    return obj.type == 'MESH' and has_shape_keys(obj) and any(
        m.type != 'ARMATURE' and (m.show_viewport or m.show_render) for m in obj.modifiers)


def _names(items):
    items = list(items)
    return ", ".join(f"'{i}'" for i in items[:10]) + (f" and {len(items) - 10} more" if len(items) > 10 else "")


def is_export_triangulate(mod):
    """True for the modifier prepare_for_export() adds (Blender may have numbered it)."""
    return mod.type == 'TRIANGULATE' and re.fullmatch(r"Export_Triangulate(\.\d+)?", mod.name) is not None


def _gltf_scope(objects, use_selection, one_scene=False):
    """{object: [(scene, view layer)]} for the objects and everything else Blender's glTF exporter writes with them.

    It also writes the contents of collection instances and, without one_scene,
    all other scenes (with use_selection: what is selected there). The exporter goes through
    the scenes in order; Blender keeps the name of the active view layer when
    it switches, or takes the first one of the scene.
    """
    current, name = bpy.context.scene, bpy.context.view_layer.name
    scope = {obj: [(current, bpy.context.view_layer)] for obj in objects}
    for scene in bpy.data.scenes if not one_scene else ():
        layer = scene.view_layers.get(name) or scene.view_layers[0]
        name = layer.name
        if (scene, layer) == (current, bpy.context.view_layer):
            continue
        for obj in scene.objects:
            if not use_selection or obj.select_get(view_layer=layer):
                scope.setdefault(obj, []).append((scene, layer))

    queue, seen, children = list(scope), set(), None
    while queue:
        obj = queue.pop()
        collection = obj.instance_collection if obj.instance_type == 'COLLECTION' else None
        if collection is None:
            continue
        if children is None:
            children = {}
            for o in bpy.data.objects:
                children.setdefault(o.parent, []).append(o)
        for place in scope[obj]:
            if (collection, place) in seen:
                continue
            seen.add((collection, place))
            # Where the exporter starts: objects without a parent, and in child
            # collections also objects whose parent is in another collection
            # (with use_selection only if they are selected; 5.3: all of these).
            members = [o for o in collection.all_objects if o.parent is None]
            anywhere = bpy.app.version >= (5, 3)
            members += [o for c in ([collection] if anywhere else []) + list(collection.children_recursive) for o in c.objects
                        if o.parent and o.parent.users_collection[:1] != o.users_collection[:1]
                        and (anywhere or not use_selection or o.select_get(view_layer=place[1]))]
            visited = set()
            while members:
                member = members.pop()
                if member in visited:
                    continue
                visited.add(member)
                members += children.get(member, ())
                places = scope.setdefault(member, [])
                if place not in places:
                    places.append(place)
                    queue.append(member)
    return scope


def modifier_plan(objects, apply_modifiers=None):
    """Decide how a glTF export handles modifiers (apply_modifiers: None or True).

    Blender's exporter has one switch for the whole file. With it on, a mesh
    that has any modifier (an Armature counts) loses its shape keys, and
    materials linked to the object instead of the mesh are replaced by those of
    the mesh. Where that matters the switch stays off and the modifier results
    are written one object at a time (evaluated_meshes).
    Returns (export_apply, objects to bake one by one, warnings).
    """
    objects = list(dict.fromkeys(objects))
    keyed = {o for o in objects if o.type == 'MESH' and has_shape_keys(o) and len(o.modifiers)}
    own_material = [o.name for o in objects if o.type == 'MESH' and len(o.modifiers)    # also switched-off ones
                    and any(s.link == 'OBJECT' for s in o.material_slots)]
    keep_keys = bool(keyed) and not apply_modifiers
    warnings = [
        f"Shape keys of {_names(o.name for o in objects if o in keyed)} were not exported, because apply_modifiers=True. "
        "Leave apply_modifiers out to keep them."] if keyed and apply_modifiers else []
    if not keep_keys and not own_material:
        return True, [], warnings

    bake, left_out = [], []
    for obj in objects:
        if obj in keyed and keep_keys:
            names = [m.name for m in live_modifiers(obj) if m.type != 'TRIANGULATE']   # glTF is triangles anyway
            if names:
                left_out.append(f"'{obj.name}' ({', '.join(names)})")
        elif obj.type == 'MESH' and not obj.library and not obj.override_library:
            if obj in keyed or live_modifiers(obj):
                bake.append(obj)
        elif live_modifiers(obj):
            left_out.append(f"'{obj.name}' ({', '.join(m.name for m in live_modifiers(obj))})")
    if left_out and not keep_keys:      # modifiers matter more than a material override
        return True, [], warnings + [
            f"Materials linked to the object on {_names(own_material)} were replaced by those of the mesh, because "
            "glTF export cannot keep them together with the modifiers of linked or non-mesh objects in the same file."]
    if left_out:
        warnings.append(
            f"Modifiers not applied on {', '.join(left_out)}: glTF export cannot apply them without losing shape keys. "
            "Apply them in Blender first (apply_modifier), or pass apply_modifiers=True to export without shape keys.")
    return False, bake, warnings


def _evaluate(objects, scope, use):
    """Call use(object, evaluated object, depsgraph) in the first view layer it is exported from that evaluates it.

    Returns the objects none of them evaluates: disabled in the viewport, or
    only in excluded collections.
    """
    places, done = {}, set()
    for obj in objects:
        for place in scope[obj]:
            places.setdefault(place, []).append(obj)
    for (scene, layer), members in places.items():
        members = [o for o in members if o not in done]
        if not members:
            continue
        with bpy.context.temp_override(scene=scene, view_layer=layer):
            depsgraph = bpy.context.evaluated_depsgraph_get()
            for obj in members:
                evaluated = obj.evaluated_get(depsgraph)
                if evaluated.is_evaluated:
                    use(obj, evaluated, depsgraph)
                    done.add(obj)
    return [o for o in objects if o not in done]


def _bake_meshes(objects, scope):
    """{object: new mesh with its modifiers applied}, for meshes without Armature modifiers (the skin carries the pose).

    Objects their view layer does not evaluate are not in the result.
    """
    armatures = {o: [m for m in o.modifiers if m.type == 'ARMATURE' and m.show_viewport]
                 for o in objects if o.type == 'MESH'}
    nodes = [o for o in objects if any(m.type == 'NODES' for m in live_modifiers(o))]
    baked = {}

    @contextlib.contextmanager
    def unposed(members):
        mods = [m for o in members for m in armatures.get(o, ())]
        try:
            for mod in mods:
                mod.show_viewport = False
            yield
        finally:
            for mod in mods:
                mod.show_viewport = True

    def bake(obj, evaluated, depsgraph):
        baked[obj] = bpy.data.meshes.new_from_object(evaluated, preserve_all_data_layers=True, depsgraph=depsgraph)

    group = None
    try:
        # Modifiers may read the pose and the instances of other objects: change only the object that is captured
        makers = _instances(objects, scope)
        exact = _reads_instances()
        alone = [o for o in nodes if o in makers or armatures.get(o) or not exact]
        if alone:
            group = _realize_group()
        for obj in alone:
            with unposed([obj]), _realized(obj, group):
                _evaluate([obj], scope, bake)
        posed = [o for o in objects if o not in alone and armatures.get(o)]
        _evaluate([o for o in objects if o not in alone and o not in posed], scope, bake)
        for batch in [[o] for o in posed] if any(_reads(o, set(posed)) for o in posed) else [posed]:
            with unposed(batch):
                _evaluate(batch, scope, bake)
    except Exception:
        bpy.data.batch_remove(list(baked.values()))
        raise
    finally:
        if group:
            bpy.data.node_groups.remove(group)
    return baked


def _modifier_switch_curves(obj):
    """Animation curves and drivers that switch modifiers of the object on and off."""
    animation = obj.animation_data
    if not animation:
        return []
    curves = list(animation.drivers)
    for user in (animation, *(s for t in animation.nla_tracks for s in t.strips)):
        if user.action and hasattr(user.action, "slots"):      # other slots belong to other objects
            curves += [curve for layer in user.action.layers for strip in layer.strips for bag in strip.channelbags
                       if user.action_slot and bag.slot_handle == user.action_slot.handle for curve in bag.fcurves]
        elif user.action:
            curves += _get_fcurves(user.action)
    return [c for c in curves if not c.mute and re.fullmatch(r'modifiers\[.*\]\.show_viewport', c.data_path)]


def _reads(obj, others):
    """True if a modifier of the object points to one of the others (Shrinkwrap, Boolean, Curve, ...)."""
    return any(prop.type == 'POINTER' and getattr(mod, prop.identifier) in others
               for mod in live_modifiers(obj) for prop in mod.bl_rna.properties)


def _result_group(holder):
    """A node group that ignores its input and outputs the mesh of the holder object."""
    group = bpy.data.node_groups.new("Export_Result", 'GeometryNodeTree')
    if hasattr(group, "interface"):
        for in_out in ('INPUT', 'OUTPUT'):
            group.interface.new_socket("Geometry", in_out=in_out, socket_type='NodeSocketGeometry')
    else:
        group.inputs.new('NodeSocketGeometry', "Geometry")
        group.outputs.new('NodeSocketGeometry', "Geometry")
    source, end = group.nodes.new('GeometryNodeObjectInfo'), group.nodes.new('NodeGroupOutput')
    source.inputs["Object"].default_value = holder
    group.links.new(source.outputs["Geometry"], end.inputs[0])
    return group


def _curve_stand_in(obj, mesh, extra):
    """Make a curve export the mesh. Returns the node group for it; extra gets what has to be deleted afterwards.

    The curve gets a copy of its data: other objects may follow the path, and
    the exporter takes one result and the material slots from the data.
    """
    own = list(obj.data.materials)
    shown = list(mesh.materials)
    for i, (slot, material, original) in enumerate(zip(obj.material_slots, shown, own)):
        if slot.link == 'OBJECT' and material == original:
            shown[i] = slot.material
    if any(shown) and not all(shown):       # the exporter skips empty slots of curves
        empty = bpy.data.materials.new("Default")
        extra.append(empty)
        shown = [m or empty for m in shown]
    data, holder = obj.data.copy(), bpy.data.objects.new("Export_Result", mesh)
    extra += [data, holder]
    obj.data = data
    for slot in obj.material_slots:
        if slot.link == 'OBJECT':
            slot.material = None        # or Blender keeps counting it as a user
            slot.link = 'DATA'
    index = np.empty(len(mesh.polygons), dtype=np.int32)
    mesh.polygons.foreach_get("material_index", index)
    for materials in (data.materials, mesh.materials):
        materials.clear()
        for material in shown:
            materials.append(material)
    mesh.polygons.foreach_set("material_index", index)      # clear() resets it
    extra.append(_result_group(holder))
    return extra[-1]


@contextlib.contextmanager
def _at_frame_0():
    """The glTF exporter reads geometry at frame 0, so plan and bake there too."""
    scene = bpy.context.scene
    frame, subframe = scene.frame_current, scene.frame_subframe
    if not frame and not subframe:
        yield
        return
    scene.frame_set(0)
    try:
        yield
    finally:
        scene.frame_set(frame, subframe=subframe)


@contextlib.contextmanager
def evaluated_meshes(objects, scope):
    """Give the objects their modifier results as mesh data while the block runs. scope: see _gltf_scope()."""
    objects = list(dict.fromkeys(objects))      # swapping an object twice would lose its own mesh
    if not objects:
        yield
        return
    if bpy.context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    baked = _bake_meshes(objects, scope)
    names = {o: o.data.name for o in baked}
    swapped, hidden, muted, extra = [], [], [], []
    stand_ins = contextlib.ExitStack()
    try:
        for obj, mesh in baked.items():
            swapped.append((obj, obj.data, [(s.link, s.material) for s in obj.material_slots],
                            (obj.active_shape_key_index, obj.active_material_index)))
            if obj.type != 'MESH':
                stand_ins.enter_context(_realized(obj, _curve_stand_in(obj, mesh, extra)))
                continue
            for curve in _modifier_switch_curves(obj):
                muted.append(curve)
                curve.mute = True
            for mod in live_modifiers(obj):     # or Blender would apply them a second time
                if mod.type != 'PARTICLE_SYSTEM':       # its instances are not in the mesh
                    hidden.append(mod)
                    mod.show_viewport = False
            obj.data = mesh
        # The file should carry the original mesh names
        for obj, original, _slots, _active in swapped:
            if original.name == names[obj] and not original.library:
                original.name = names[obj] + "_original"
            obj.data.name = names[obj]
        yield
    finally:
        stand_ins.close()
        for obj, original, slots, active in swapped:
            obj.data = original
            for slot, (link, material) in zip(obj.material_slots, slots):
                slot.link = link
                slot.material = material
            obj.active_shape_key_index, obj.active_material_index = active
        for mod in hidden:
            mod.show_viewport = True
        for curve in muted:
            curve.mute = False
        if baked:
            bpy.data.batch_remove(extra + list(baked.values()))
        for obj, original, _slots, _active in swapped:
            if not original.library:
                original.name = names[obj]
        bpy.context.view_layer.update()


def _reads_instances():
    """False on older Blender, which can miss objects that make instances."""
    return hasattr(bpy.types.Object, "evaluated_geometry")


def _replaces_materials(obj):
    """True if a node group of the object, or a group inside it, has a Replace Material node."""
    trees, seen = [m.node_group for m in live_modifiers(obj) if m.type == 'NODES'], set()
    while trees:
        tree = trees.pop()
        if tree is None or tree in seen:
            continue
        seen.add(tree)
        if any(n.bl_idname == "GeometryNodeReplaceMaterial" for n in tree.nodes):
            return True
        trees += [getattr(n, "node_tree", None) for n in tree.nodes]
    return False


def _instances(objects, scope):
    """{object: number of Geometry Nodes instances} for the objects that make any."""
    counts, listed = {}, {}

    def count(obj, evaluated, depsgraph):
        try:
            geometry = evaluated.evaluated_geometry()       # owns the point cloud, so it has to stay alive
            cloud = geometry.instances_pointcloud()
            number = len(cloud.points) if cloud else 0
        except (AttributeError, RuntimeError, TypeError):   # older Blender
            if depsgraph not in listed:
                # The faces of a curve are listed too, in the place of the curve itself
                listed[depsgraph] = Counter(
                    i.parent.original for i in depsgraph.object_instances if i.is_instance and i.parent and not (
                        i.parent.type != 'MESH' and i.object.name == i.parent.name and i.matrix_world == i.parent.matrix_world))
            number = listed[depsgraph][obj]
        if number:
            counts[obj] = number
    _evaluate([o for o in objects if any(m.type == 'NODES' for m in live_modifiers(o))], scope, count)
    return counts


def _realize_group():
    """A node group that turns instances into geometry."""
    group = bpy.data.node_groups.new("Export_Realize", 'GeometryNodeTree')
    if hasattr(group, "interface"):
        for in_out in ('INPUT', 'OUTPUT'):
            group.interface.new_socket("Geometry", in_out=in_out, socket_type='NodeSocketGeometry')
    else:
        group.inputs.new('NodeSocketGeometry', "Geometry")
        group.outputs.new('NodeSocketGeometry', "Geometry")
    start, realize, end = (group.nodes.new(t) for t in (
        'NodeGroupInput', 'GeometryNodeRealizeInstances', 'NodeGroupOutput'))
    group.links.new(start.outputs[0], realize.inputs[0])
    group.links.new(realize.outputs[0], end.inputs[0])
    return group


@contextlib.contextmanager
def _realized(obj, group):
    """Run the node group after all modifiers of one object."""
    active = obj.modifiers.active
    pinned = [m for m in obj.modifiers if getattr(m, "use_pin_to_last", False)]
    mod = None
    try:
        for m in pinned:
            m.use_pin_to_last = False
        mod = obj.modifiers.new(group.name, 'NODES')
        mod.node_group = group
        yield
    finally:
        if mod:
            obj.modifiers.remove(mod)
        for m in reversed(pinned):      # Blender puts each one before those already pinned
            m.use_pin_to_last = True
        obj.modifiers.active = active


def _one_scene(use_selection):
    """glTF export options, or it adds what is selected in other scenes."""
    has = "use_active_scene" in bpy.ops.export_scene.gltf.get_rna_type().properties
    return {"use_active_scene": True} if use_selection and has else {}


def starts_at_frame_0(objects, use_selection):
    """True if a glTF file of the objects can hold animation, or several scenes, which can be at different frames."""
    scope = _gltf_scope(objects, use_selection, bool(_one_scene(use_selection)))
    if _several_scenes(scope):
        return True
    for obj in scope:
        for block in (obj, getattr(obj.data, "shape_keys", None)):
            animation = getattr(block, "animation_data", None)
            if animation and (animation.action or any(len(t.strips) for t in animation.nla_tracks) or obj.type == 'ARMATURE'):
                return True
    return False


def _several_scenes(scope):
    return len({scene for places in scope.values() for scene, _layer in places}) > 1


def _animated_nodes(path):
    """Names of the nodes that a .glb or .gltf file animates."""
    with open(path, "rb") as f:
        head = f.read(20)
        data = json.loads(f.read(struct.unpack("<I", head[12:16])[0]) if head[:4] == b"glTF" else head + f.read())
    return {data["nodes"][c["target"]["node"]].get("name") for a in data.get("animations", ()) for c in a["channels"] if "node" in c["target"]}


def _seen_now(objects):
    """{object: (its place below its parent, its points)} for what may look different at frame 0."""
    graph, found = bpy.context.evaluated_depsgraph_get(), {}
    for obj in objects:
        evaluated = obj.evaluated_get(graph)
        if obj.parent_type == 'BONE' or not evaluated.is_evaluated:
            continue
        place = obj.parent.evaluated_get(graph).matrix_world.inverted_safe() @ evaluated.matrix_world if obj.parent else evaluated.matrix_world
        points = np.empty(0, np.float32)
        if obj.type == 'MESH' and live_modifiers(obj) and not has_shape_keys(obj) and not any(m.type == 'ARMATURE' for m in obj.modifiers):
            points = np.empty(len(evaluated.data.vertices) * 3, np.float32)
            evaluated.data.vertices.foreach_get("co", points)
        found[obj] = np.array(place), points
    return found


def _looks_other(a, b):
    return any(x.shape != y.shape or not np.allclose(x, y, rtol=1e-4, atol=1e-4) for x, y in zip(a, b))


def export_gltf(objects, apply_modifiers=None, **kwargs):
    """bpy.ops.export_scene.gltf with modifiers handled by modifier_plan(). Returns the reply fields.

    A file with animation has everything at frame 0, as Blender's exporter does it. Without animation it has the current
    frame ("current_frame" in the reply), as the other formats do.
    """
    scene = bpy.context.scene
    kwargs.update(_one_scene(kwargs.get("use_selection")))
    bpy.context.view_layer.update()
    still = not starts_at_frame_0(objects, kwargs.get("use_selection", False))
    now = None if still or not (scene.frame_current or scene.frame_subframe) else _seen_now(objects)
    reply = _write_gltf(objects, apply_modifiers, still, kwargs)
    if now is not None:
        animated = _animated_nodes(kwargs["filepath"])
        several = _several_scenes(_gltf_scope(objects, kwargs.get("use_selection", False), kwargs.get("use_active_scene", False)))
        if not animated and not several:        # the actions hold nothing that glTF can store
            still = True
            reply = _write_gltf(objects, apply_modifiers, still, kwargs)
        else:
            with _poses_kept(now), _at_frame_0():
                first = _seen_now(now)
            other = [o.name for o in now if o.name not in animated and o in first and _looks_other(now[o], first[o])]
            if other:
                reply["warnings"].append(
                    f"{_names(other)}: in the file as at frame 0, not as at the current frame {scene.frame_current}, because a glTF file "
                    f"with {'animation' if animated else 'several scenes'} starts there. For the look of now, export them alone or key it at frame 0.")
    return {**reply, "current_frame": still}


@contextlib.contextmanager
def _poses_kept(objects):
    """Objects, bones and shape keys keep their values of now, and scenes their frame.

    The glTF exporter puts bones that have no keys in their rest place, and leaves other scenes at another frame.
    """
    fields = ("location", "rotation_quaternion", "rotation_euler", "rotation_axis_angle", "scale")
    delta = ("delta_location", "delta_rotation_quaternion", "delta_rotation_euler", "delta_scale")
    owners = [(o, fields + delta) for o in objects] + [(bone, fields) for o in objects if o.pose for bone in o.pose.bones]
    poses = [(owner, {f: tuple(getattr(owner, f)) for f in names}) for owner, names in owners]
    keys = [(k, k.value) for o in objects if has_shape_keys(o) for k in o.data.shape_keys.key_blocks]
    frames = [(s, s.frame_current, s.frame_subframe) for s in bpy.data.scenes]
    try:
        yield
    finally:
        for scene, frame, subframe in frames:
            if (scene.frame_current, scene.frame_subframe) != (frame, subframe):
                scene.frame_set(frame, subframe=subframe)
        for bone, values in poses:
            for field, value in values.items():
                if tuple(getattr(bone, field)) != value:
                    setattr(bone, field, value)
        for key, value in keys:
            if key.value != value:
                key.value = value
        bpy.context.view_layer.update()


def _write_gltf(objects, apply_modifiers, still, kwargs):
    with _poses_kept(_gltf_scope(objects, kwargs.get("use_selection", False), kwargs.get("use_active_scene", False))):
        return _write_gltf_now(objects, apply_modifiers, still, kwargs)


def _write_gltf_now(objects, apply_modifiers, still, kwargs):
    if still:
        kwargs = {**kwargs, "export_current_frame": True, "export_animations": False}
    if apply_modifiers is False:
        bpy.ops.export_scene.gltf(export_apply=False, **kwargs)
        return {"modifiers_applied": False, "warnings": []}

    with contextlib.nullcontext() if still else _at_frame_0():
        scope = _gltf_scope(objects, kwargs.get("use_selection", False), kwargs.get("use_active_scene", False))
        export_apply, bake, warnings = modifier_plan(scope, apply_modifiers)
        modified = [o for o in scope if live_modifiers(o)]
        baked = set(bake)
        written = modified if export_apply else [o for o in modified if o in baked]
        hidden = _evaluate(written, scope, lambda *_: None)
        counts = _instances(written, scope)
        missing = []
        scattered = [] if _reads_instances() else [o.name for o in written if o not in counts and o.hide_get()
                                                   and any(m.type == 'NODES' for m in live_modifiers(o))]
        if scattered:
            warnings.append(f"This version of Blender cannot tell whether the hidden objects {_names(scattered)} make Geometry "
                            "Nodes instances. If they do, those are not in the file: show the objects and export again")
        if export_apply and counts:
            # The exporter skips instances by default, and its own option for them loses colors, shear and the
            # place of collection instances. So they become geometry of their object. Other objects with nodes are
            # captured too, because they may read those instances, and so are objects whose modifiers point to a mesh
            # that is swapped.
            local = [o for o in written if o.type in {'MESH', 'CURVE', 'FONT'}
                     and not o.library and not o.override_library]
            bake = [o for o in local if any(m.type == 'NODES' for m in live_modifiers(o))]
            new = bake
            while new:
                meshes = {o for o in new if o.type == 'MESH'}
                new = [o for o in local if o not in bake and _reads(o, meshes)]
                bake = bake + new
            unsure = [o.name for o in bake if o.type != 'MESH' and any(s.link == 'OBJECT' for s in o.material_slots)
                      and _replaces_materials(o)]
            if unsure:
                warnings.append(f"Check the materials of {_names(unsure)} in the file: a material that is set on the object "
                                "can be lost when the object also has a Replace Material node. If it is wrong, set the "
                                "material on the curve data instead")
            missing = [o for o in counts if o not in bake]
        with evaluated_meshes(bake, scope):
            bpy.ops.export_scene.gltf(export_apply=export_apply, **kwargs)

    if missing:
        warnings.append(f"Geometry Nodes instances of {_names(o.name for o in missing)} are not in the file: the "
                        "object is linked from another .blend file or is no mesh or curve. Make it local or convert it first.")
    if len(counts) > len(missing):
        warnings.append("Geometry Nodes instances were written as part of their object: " + ", ".join(
            f"'{o.name}' ({n} instances)" for o, n in list(counts.items())[:10] if o not in missing) + ".")
    if hidden:
        warnings.append(f"Modifiers not applied on {_names(o.name for o in hidden)}: Blender does not evaluate objects that "
                        "are disabled in the viewport or in an excluded collection. Show them, then export again.")
    done = len(written) - len(hidden)
    return {"modifiers_applied": True if done == len(modified) else (done > 0 and "partly"), "warnings": warnings}


# ============================================================
# Read-only checks
# ============================================================

def _components(vertex_count, edges):
    """Label connected vertices with the smallest vertex index of their part."""
    labels = np.arange(vertex_count)
    a, b = edges[:, 0], edges[:, 1]
    while True:
        low = np.minimum(labels[a], labels[b])
        new = labels.copy()
        np.minimum.at(new, labels[a], low)
        np.minimum.at(new, labels[b], low)
        while True:
            jumped = new[new]
            if np.array_equal(jumped, new):
                break
            new = jumped
        if np.array_equal(new, labels):
            return labels
        labels = new


def _is_cavity(mesh, vertex_part, inner, around, volume):
    """True if the closed part *inner* lies in one of the closed parts *around* that faces outward, as the inside of a hollow wall does."""
    if not len(around):
        return False
    points = np.empty(len(mesh.vertices) * 3, np.float32)
    mesh.vertices.foreach_get("co", points)
    points = points.reshape(-1, 3).astype(np.float64)
    corners = np.empty(len(mesh.loop_triangles) * 3, np.int32)
    mesh.loop_triangles.foreach_get("vertices", corners)
    corners = corners.reshape(-1, 3)
    tests = points[vertex_part == inner]
    tests = tests[::max(1, len(tests) // 60)]
    for outer in around[np.argsort(np.abs(volume[around]))]:       # the nearest one decides
        a, b, c = (points[corners[vertex_part[corners[:, 0]] == outer]][:, i] for i in range(3))
        for point in tests:     # the angle that the outer part covers: all around the point, or it is outside
            u, v, w = a - point, b - point, c - point
            lu, lv, lw = (np.linalg.norm(x, axis=1) for x in (u, v, w))
            angle = 2 * np.arctan2(np.einsum("ij,ij->i", u, np.cross(v, w)), lu * lv * lw + np.einsum("ij,ij->i", u, v) * lw
                                   + np.einsum("ij,ij->i", v, w) * lu + np.einsum("ij,ij->i", w, u) * lv).sum() / (4 * math.pi)
            if abs(angle) < 0.5:
                break
        else:
            return bool(volume[outer] > 0)
    return False


def _open_parts(mesh, edges, used, part_of_vertex, parts):
    """True for each part with an edge that has not two faces. An edge that is there twice, as at a UV seam of a glTF file, counts as one."""
    points = np.empty(len(mesh.vertices) * 3, np.float32)
    mesh.vertices.foreach_get("co", points)
    single = np.flatnonzero(used == 1)
    ends = edges[single]
    _places, place = np.unique(points.reshape(-1, 3)[ends.ravel()], axis=0, return_inverse=True)
    key = np.column_stack((part_of_vertex[ends[:, 0]], np.sort(place.reshape(-1, 2), 1)))
    _keys, which, count = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    bad = np.concatenate((single[count[which.ravel()] != 2], np.flatnonzero(used > 2)))
    found = np.zeros(parts, bool)
    found[part_of_vertex[edges[bad, 0]]] = True
    return found


def flipped_normals(mesh, cavities=None):
    """Return (faces pointing inward, faces, edges where neighbouring faces disagree).

    A connected part counts as inward when it is closed or nearly closed and its
    signed volume is negative. Open surfaces such as planes and terrain have no
    inside, so only disagreeing neighbours are counted there. The inside of a
    hollow wall is right as it is: *cavities*, a list, gets the face count of each.
    """
    faces = len(mesh.polygons)
    if not faces:
        return 0, 0, 0

    def read(collection, attr, width=1, dtype=np.int32):
        out = np.empty(len(collection) * width, dtype=dtype)
        collection.foreach_get(attr, out)
        return out.reshape(-1, width) if width > 1 else out

    edges = read(mesh.edges, "vertices", 2)
    loop_vert = read(mesh.loops, "vertex_index")
    loop_edge = read(mesh.loops, "edge_index")
    starts = read(mesh.polygons, "loop_start")
    normal = read(mesh.polygons, "normal", 3, np.float32).astype(np.float64)
    center = read(mesh.polygons, "center", 3, np.float32).astype(np.float64)
    area = read(mesh.polygons, "area", 1, np.float32).astype(np.float64)

    forward = np.where(edges[loop_edge, 0] == loop_vert, 1, -1)
    used = np.bincount(loop_edge, minlength=len(edges))
    direction = np.bincount(loop_edge, weights=forward, minlength=len(edges))
    mixed = (used == 2) & (np.abs(direction) == 2)

    labels = _components(len(mesh.vertices), edges)
    roots, part = np.unique(labels[loop_vert[starts]], return_inverse=True)
    parts = part.max() + 1

    def total(values):
        return np.bincount(part, weights=values, minlength=parts)

    part_area = np.maximum(total(area), 1e-30)
    middle = np.stack([total(area * center[:, i]) for i in range(3)], axis=1) / part_area[:, None]
    vector = np.stack([total(area * normal[:, i]) for i in range(3)], axis=1)
    volume = total(area * np.einsum("ij,ij->i", normal, center - middle[part])) / 3
    openness = np.linalg.norm(vector, axis=1) / part_area     # 0 = closed, 1 = flat sheet
    threshold = np.where(openness < 1e-3, 1e-5, 0.01) * part_area ** 1.5

    mixed_parts = np.zeros(parts, dtype=bool)
    if mixed.any():
        mixed_parts[part[np.isin(labels[loop_vert[starts]], labels[edges[mixed, 0]])]] = True
    inward = (openness < 0.3) & (volume < -threshold) & ~mixed_parts
    closed = (openness < 1e-3) & ~mixed_parts
    inner = np.flatnonzero(inward & closed)
    if len(inner) and parts > 1 and len(inner) * faces < 5e6:       # more would take too long: those count as inward
        mesh.calc_loop_triangles()
        vertex_part = np.where(np.isin(labels, roots), np.searchsorted(roots, labels), -1)
        low, high = np.full((parts, 3), np.inf), np.full((parts, 3), -np.inf)
        points = read(mesh.vertices, "co", 3, np.float32)
        np.minimum.at(low, vertex_part[loop_vert], points[loop_vert])
        np.maximum.at(high, vertex_part[loop_vert], points[loop_vert])
        closed &= ~_open_parts(mesh, edges, used, vertex_part, parts)      # normals of a tube without ends cancel out too
        around = []         # the parts whose box holds the box of the inner one
        for i in inner:
            around.append(np.flatnonzero(closed & (low < low[i]).all(1) & (high > high[i]).all(1)))
            if sum(map(len, around)) * (faces + 50000) > 1e9:       # too long as well
                around = []
                break
        for i, outer in zip(inner, around):
            if _is_cavity(mesh, vertex_part, i, outer, volume):
                inward[i] = False
                if cavities is not None:
                    cavities.append(int(np.count_nonzero(part == i)))
    return int(np.count_nonzero(inward[part])), faces, int(np.count_nonzero(mixed))


_PROCEDURAL = {
    "ShaderNodeTexNoise", "ShaderNodeTexVoronoi", "ShaderNodeTexWave", "ShaderNodeTexMagic",
    "ShaderNodeTexMusgrave", "ShaderNodeTexGradient", "ShaderNodeTexBrick", "ShaderNodeTexChecker",
    "ShaderNodeTexWhiteNoise", "ShaderNodeTexGabor",
}


def procedural_inputs(material):
    """{shader input name: {procedural texture node names}} reachable from the active material output."""
    tree = getattr(material, "node_tree", None)
    output = tree.get_output_node('ALL') if tree else None
    if output is None:
        return {}
    found, seen = {}, set()
    # (socket whose links to follow, name of the shader input it feeds, enclosing group nodes)
    stack = [(output.inputs["Surface"], None, ())]
    while stack:
        socket, via, groups = stack.pop()
        for link in socket.links:
            node = link.from_node
            key = (node.as_pointer(), link.from_socket.identifier, via, tuple(g.as_pointer() for g in groups))
            if key in seen or link.is_muted:
                continue
            seen.add(key)
            if node.bl_idname in _PROCEDURAL and not node.mute:
                found.setdefault(via or "Surface", set()).add(node.bl_label)
            if node.bl_idname == "ShaderNodeGroup" and node.node_tree and not node.mute:
                inner = next((n for n in node.node_tree.nodes
                              if n.bl_idname == "NodeGroupOutput" and n.is_active_output), None)
                inner_socket = inner and next((s for s in inner.inputs
                                               if s.identifier == link.from_socket.identifier), None)
                if inner_socket:
                    stack.append((inner_socket, via, groups + (node,)))
                continue
            if node.bl_idname == "NodeGroupInput":
                if groups:
                    outer = next((s for s in groups[-1].inputs
                                  if s.identifier == link.from_socket.identifier), None)
                    if outer:
                        stack.append((outer, via, groups[:-1]))
                continue
            is_shader = any(s.type == 'SHADER' for s in node.outputs)
            for inp in node.inputs:
                if inp.is_linked:
                    name = via
                    if via is None and is_shader and inp.type != 'SHADER':
                        name = inp.name
                    stack.append((inp, name, groups))
    return found


def _fits(obj, action):
    """True if the FBX exporter can play the action on the object: assigned, or all channels of one slot exist there."""
    if action == obj.animation_data.action:
        return bool(getattr(obj.animation_data, "action_slot", True))
    for _slot, curves in _curve_groups(action):
        try:
            for curve in curves:
                obj.path_resolve(curve.data_path + (f"[{curve.array_index}]" if curve.array_index else ""))
        except ValueError:
            continue
        if len(curves):
            return True
    return False


def _action_kinds(action):
    """Target ID types of an action ('OBJECT', 'KEY', ...) on any Blender version."""
    if hasattr(action, "slots"):
        return {s.target_id_type for s in action.slots}
    return {action.id_root}


def _made_for(action):
    """Name of the object an unassigned action was made for, when Blender still knows it (4.4+)."""
    for slot in getattr(action, "slots", []):
        if slot.target_id_type == 'OBJECT':
            return slot.name_display
    return None


def lost_actions(objects, fmt):
    """[(action name, reason)] for object, bone and shape key actions a default export leaves out."""
    related = {}
    for obj in objects:
        chain = [obj] + [m.object for m in obj.modifiers if m.type == 'ARMATURE' and m.object]
        for o in chain:
            while o:
                related[o.name] = o
                o = o.parent
    on_objects = [o.animation_data for o in related.values() if o.animation_data]
    on_keys = [getattr(getattr(o.data, "shape_keys", None), "animation_data", None) for o in related.values()]
    on_keys = [ad for ad in on_keys if ad]
    animated = on_objects + on_keys

    if fmt in ("OBJ", "STL", "PLY"):
        names = {ad.action.name for ad in animated if ad.action}
        names |= {s.action.name for ad in animated for t in ad.nla_tracks for s in t.strips if s.action}
        return [(n, f"a {fmt} export writes no animation") for n in sorted(names)]
    if fmt == "FBX" and any(
            any(s.action and not s.mute for t in o.animation_data.nla_tracks if not t.mute for s in t.strips)
            or any(_fits(o, a) for a in bpy.data.actions)
            for o in related.values() if o.animation_data):
        return []       # the FBX exporter writes every action that fits an object with animation data
    if fmt not in ("FBX", "GLTF", "GLB", "USD"):
        return []

    kept, known = set(), {}     # known: action name -> why it is left out
    if fmt == "FBX":            # it looks for actions on objects only
        for ad in on_keys:
            for action in [ad.action] + [s.action for t in ad.nla_tracks for s in t.strips]:
                if action:
                    known[action.name] = "FBX export writes shape key animation only when the object itself is animated too"
    if fmt == "USD":            # what plays in the scene, as one timeline
        kept = {u.action.name for ad in animated for u in (ad, *(s for t in ad.nla_tracks for s in t.strips)) if u.action}
    for ad in animated if fmt in ("GLTF", "GLB") else ():
        if ad.action and getattr(ad, "action_slot", True):
            kept.add(ad.action.name)
        for track in ad.nla_tracks:
            for strip in track.strips:
                if strip.action and strip.mute:
                    known[strip.action.name] = f"its strip in NLA track '{track.name}' is muted"
            strips = [s for s in track.strips if s.action and not s.mute]
            for strip in strips:
                if not getattr(strip, "action_slot", True):
                    known[strip.action.name] = f"its strip in NLA track '{track.name}' has no action slot"
                elif len(strips) == 1:
                    kept.add(strip.action.name)
                else:
                    known[strip.action.name] = (f"NLA track '{track.name}' holds several strips, "
                                                "and glTF export only writes tracks with one strip")
    rigs = [o for o in related.values() if o.type == 'ARMATURE'] if fmt in ("GLTF", "GLB") else []
    if len(rigs) == 1 and rigs[0].animation_data:     # exporter option "Export all Armature Actions"
        kept |= {a.name for a in bpy.data.actions
                 if any(fc.data_path.startswith("pose.bones[") for fc in _get_fcurves(a))}

    actions = [a for a in bpy.data.actions if a.name not in kept and _action_kinds(a) & {'OBJECT', 'KEY'}]
    users = bpy.data.user_map(subset=actions) if actions else {}
    lost = []
    for action in actions:
        if action.name in known:
            lost.append((action.name, known[action.name]))
            continue
        made_for = _made_for(action)
        if any(ad.action == action for ad in animated):
            lost.append((action.name, "assigned, but no action slot is chosen"))
            continue
        if users.get(action):
            continue    # plays on an object outside this export
        if made_for and made_for not in related and made_for in bpy.data.objects:
            continue
        lost.append((action.name, (f"made for '{made_for}', " if made_for else "")
                     + "not assigned to an object and not in an NLA track"))
    return lost
