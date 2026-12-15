"""Shared helpers for the export tools (no tool handlers of its own).

- apply_transforms(): transform_apply for a list of objects, all or nothing.
- modifier_plan() / evaluated_meshes(): modifiers on glTF export without losing shape keys.
- flipped_normals(), procedural_inputs(), lost_actions(): read-only export checks.
"""

import contextlib

import bpy
import numpy as np

from .animation import _get_fcurves


# ============================================================
# Transforms
# ============================================================

_TRANSFORM_PROPS = (
    "location", "rotation_euler", "rotation_quaternion", "rotation_axis_angle", "scale",
    "delta_location", "delta_rotation_euler", "delta_rotation_quaternion", "delta_scale",
    "matrix_parent_inverse",
)


def _real_users(data):
    return data.users - (1 if data.use_fake_user else 0)


def _has_transform(obj, location, rotation, scale):
    if location and any(obj.location):
        return True
    if scale and any(s != 1 for s in obj.scale):
        return True
    if rotation:
        if obj.rotation_mode == 'QUATERNION':
            return tuple(obj.rotation_quaternion) != (1, 0, 0, 0)
        if obj.rotation_mode == 'AXIS_ANGLE':
            return obj.rotation_axis_angle[0] != 0
        return any(obj.rotation_euler)
    return False


class TransformError(RuntimeError):
    """Raised after everything was put back."""


class AppliedTransforms:
    """What apply_transforms() did, and how to take it back."""

    def __init__(self):
        self.applied = []       # object names
        self.unshared = {}      # object name -> name of the data it shared before
        self.skipped = []       # object names Blender had nothing to apply to
        self._transforms = []   # (object, {prop: value})
        self._data = []         # (object, holder of the original data, backup or None)

    def _save(self, obj, holders):
        for o in [obj, *obj.children]:
            values = {}
            for prop in _TRANSFORM_PROPS:
                value = getattr(o, prop)
                values[prop] = value.copy() if hasattr(value, "copy") else tuple(value)
            self._transforms.append((o, values))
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
                name = changed.name
                changed.user_remap(backup)
                backup.use_fake_user = changed.use_fake_user
                holder[0] = backup
            bpy.data.batch_remove([changed])
            if backup is not None:
                backup.name = name
        for obj, values in reversed(self._transforms):
            for prop, value in values.items():
                setattr(obj, prop, value)
        self._data = []
        self._transforms = []
        bpy.context.view_layer.update()


def apply_transforms(objects, location=True, rotation=True, scale=True):
    """Apply transforms to every object, or to none of them.

    Objects that share their mesh get their own copy first. Selection, active
    object and visibility are not touched. Returns AppliedTransforms: call
    commit() to finish or rollback() to undo. On an error everything is rolled
    back and TransformError is raised.
    """
    objects = list(dict.fromkeys(objects))
    todo = [o for o in objects if _has_transform(o, location, rotation, scale)]

    for obj in todo:
        if obj.mode != 'OBJECT':
            raise TransformError(f"'{obj.name}' is in {obj.mode} mode. Switch to Object Mode first.")
        if obj.library or (obj.data is not None and obj.data.library):
            raise TransformError(f"'{obj.name}' is linked from another .blend file. Make it local first.")

    state = AppliedTransforms()
    holders = {}
    try:
        for obj in todo:    # first all copies: each one makes Blender rebuild its dependency graph
            state._save(obj, holders)
        bpy.context.view_layer.update()
        for obj in todo:
            with bpy.context.temp_override(object=obj, active_object=obj,
                                           selected_objects=[obj], selected_editable_objects=[obj]):
                result = bpy.ops.object.transform_apply(location=location, rotation=rotation, scale=scale)
            (state.applied if 'FINISHED' in result else state.skipped).append(obj.name)
    except Exception as e:
        state.rollback()
        raise TransformError(f"Could not apply transforms on '{obj.name}': {str(e).strip()}") from e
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


def _names(items):
    items = list(items)
    return ", ".join(f"'{i}'" for i in items[:10]) + (f" and {len(items) - 10} more" if len(items) > 10 else "")


def modifier_plan(objects, apply_modifiers=None):
    """Decide how a glTF export handles modifiers.

    Blender's exporter has one switch for the whole file, and with it on every
    mesh that has any modifier (an Armature counts) loses its shape keys.
    Returns (export_apply, objects to bake one by one, warnings).
    """
    objects = list(objects)
    keyed = [o for o in objects if o.type == 'MESH' and has_shape_keys(o) and len(o.modifiers)]
    if apply_modifiers is False:
        return False, [], []
    if apply_modifiers:
        return True, [], [
            f"Shape keys of {_names(o.name for o in keyed)} were not exported, because apply_modifiers=True. "
            "Leave apply_modifiers out to keep them."] if keyed else []
    if not keyed:
        return True, [], []

    bake, left_out = [], []
    for obj in objects:
        live = [m.name for m in live_modifiers(obj) if m.type != 'TRIANGULATE']
        if not live:
            continue
        if obj.type == 'MESH' and obj not in keyed and not obj.library:
            bake.append(obj)
        else:
            left_out.append(f"'{obj.name}' ({', '.join(live)})")
    warnings = [
        f"Modifiers not applied on {', '.join(left_out)}: glTF export cannot apply them without losing shape keys. "
        "Apply them in Blender first (apply_modifier), or pass apply_modifiers=True to export without shape keys."] if left_out else []
    return False, bake, warnings


@contextlib.contextmanager
def evaluated_meshes(objects):
    """Give the objects their modifier results as mesh data while the block runs."""
    objects = list(objects)
    if not objects:
        yield
        return
    if bpy.context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    meshes, swapped = [], []
    armatures = [(m, m.show_viewport) for o in objects for m in o.modifiers if m.type == 'ARMATURE']
    names = [o.data.name for o in objects]
    try:
        try:
            for mod, _shown in armatures:    # rest shape: the skin carries the pose
                mod.show_viewport = False
            depsgraph = bpy.context.evaluated_depsgraph_get()
            for obj in objects:
                meshes.append(bpy.data.meshes.new_from_object(
                    obj.evaluated_get(depsgraph), preserve_all_data_layers=True, depsgraph=depsgraph))
        finally:
            for mod, shown in armatures:
                mod.show_viewport = shown
        for obj, mesh in zip(objects, meshes):
            swapped.append((obj, obj.data, [(s.link, s.material) for s in obj.material_slots]))
            obj.data = mesh
        # The file should carry the original mesh names
        for (_obj, original, _slots), mesh, name in zip(swapped, meshes, names):
            if original.name == name and not original.library:
                original.name = name + "_original"
            mesh.name = name
        yield
    finally:
        for obj, original, slots in swapped:
            obj.data = original
            for slot, (link, material) in zip(obj.material_slots, slots):
                slot.link = link
                slot.material = material
        if meshes:
            bpy.data.batch_remove(meshes)
        for (_obj, original, _slots), name in zip(swapped, names):
            if not original.library:
                original.name = name
        bpy.context.view_layer.update()


def export_gltf(objects, apply_modifiers=None, **kwargs):
    """bpy.ops.export_scene.gltf with modifiers handled by modifier_plan(). Returns the reply fields."""
    export_apply, bake, warnings = modifier_plan(objects, apply_modifiers)
    with evaluated_meshes(bake):
        bpy.ops.export_scene.gltf(export_apply=export_apply, **kwargs)
    return {"modifiers_applied": export_apply or (bool(bake) and "partly"), "warnings": warnings}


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


def flipped_normals(mesh):
    """Return (faces pointing inward, faces, edges where neighbouring faces disagree).

    A connected part counts as inward when it is closed or nearly closed and its
    signed volume is negative. Open surfaces such as planes and terrain have no
    inside, so only disagreeing neighbours are counted there.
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
    _, part = np.unique(labels[loop_vert[starts]], return_inverse=True)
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
    animated = []
    for obj in related.values():
        animated.append(obj.animation_data)
        animated.append(getattr(getattr(obj.data, "shape_keys", None), "animation_data", None))
    animated = [ad for ad in animated if ad]

    if fmt in ("OBJ", "STL", "PLY", "USD"):
        names = {ad.action.name for ad in animated if ad.action}
        names |= {s.action.name for ad in animated for t in ad.nla_tracks for s in t.strips if s.action}
        return [(n, f"a {fmt} export writes no animation") for n in sorted(names)]
    if fmt == "FBX" and any(o.animation_data for o in related.values()):
        return []       # the FBX exporter writes every action that fits an animated object
    if fmt not in ("FBX", "GLTF", "GLB"):
        return []

    kept, crowded = set(), {}
    for ad in animated:
        if ad.action and getattr(ad, "action_slot", True):
            kept.add(ad.action.name)
        for track in ad.nla_tracks:
            strips = [s for s in track.strips if s.action and not s.mute]
            for strip in strips:
                if len(strips) == 1:
                    kept.add(strip.action.name)
                else:
                    crowded[strip.action.name] = track.name
    rigs = [o for o in related.values() if o.type == 'ARMATURE']
    if len(rigs) == 1 and rigs[0].animation_data:     # exporter option "Export all Armature Actions"
        kept |= {a.name for a in bpy.data.actions
                 if any(fc.data_path.startswith("pose.bones[") for fc in _get_fcurves(a))}

    actions = [a for a in bpy.data.actions if a.name not in kept and _action_kinds(a) & {'OBJECT', 'KEY'}]
    users = bpy.data.user_map(subset=actions) if actions else {}
    lost = []
    for action in actions:
        if action.name in crowded:
            lost.append((action.name, f"NLA track '{crowded[action.name]}' holds several strips, "
                                      "and glTF export only writes tracks with one strip"))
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
