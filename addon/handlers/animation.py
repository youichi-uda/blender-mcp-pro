import math
import re

import bpy

from . import checks


def _get_fcurves(action):
    """Get fcurves from an action, supporting both legacy and Blender 5.0 layered API."""
    # Blender 5.0+: layered action (layers -> strips -> channelbags -> fcurves)
    if hasattr(action, "layers") and len(action.layers) > 0:
        for layer in action.layers:
            if hasattr(layer, "strips"):
                for strip in layer.strips:
                    if hasattr(strip, "channelbags"):
                        for cbag in strip.channelbags:
                            if hasattr(cbag, "fcurves"):
                                yield from cbag.fcurves
        return
    # Legacy (Blender 3.x / 4.x): action.fcurves
    if hasattr(action, "fcurves"):
        yield from action.fcurves


def _own_curves(owner):
    """F-curves that move this data-block: an action can hold curves (slots) of other objects too."""
    ad = getattr(owner, "animation_data", None)
    action = ad.action if ad else None
    if action is None:
        return []
    if not hasattr(ad, "action_slot"):
        return list(_get_fcurves(action))
    if ad.action_slot is None:
        return []
    return _slot_curves(action, ad.action_slot)


def _slot_curves(action, slot):
    return [fc for layer in action.layers for strip in layer.strips for bag in getattr(strip, "channelbags", ())
            if bag.slot_handle == slot.handle for fc in bag.fcurves]


def _strip_curves(strip):
    """The F-curves that a strip plays: those of its own slot."""
    if not strip.action:
        return []
    if not hasattr(strip, "action_slot"):
        return list(_get_fcurves(strip.action))
    return _slot_curves(strip.action, strip.action_slot) if strip.action_slot else []


def _nla_curves(ad):
    """[(strip, its curves)] of the strips that play."""
    return [(s, _strip_curves(s)) for track in ad.nla_tracks if ad.use_nla and not track.mute for s in track.strips if not s.mute]


def _animated_blocks(obj):
    """(path prefix from the object, data-block) of everything that insert_keyframe can animate."""
    blocks = [("", obj), ("data", obj.data)]
    blocks.append(("data.shape_keys", getattr(obj.data, "shape_keys", None)))
    blocks.append(("data.node_tree", getattr(obj.data, "node_tree", None)))
    for i, slot in enumerate(obj.material_slots):
        if slot.material:
            blocks.append((f"material_slots[{i}].material", slot.material))
            blocks.append((f"material_slots[{i}].material.node_tree", slot.material.node_tree))
    out, seen = [], []
    for prefix, block in blocks:
        if block is not None and block not in seen:
            seen.append(block)
            out.append((prefix, block))
    return out


def _join(prefix, path):
    return prefix + path if not prefix or path.startswith("[") else f"{prefix}.{path}"


def _split_index(data_path, index):
    """"location.x" and "location[0]" -> ("location", 0)."""
    checks.text("data_path", data_path)
    m = re.match(r"(.+)\[(\d+)\]$", data_path)
    if m:
        return m.group(1), int(m.group(2))
    base, _, axis = data_path.rpartition(".")
    if base and axis.lower() in ("x", "y", "z", "w"):
        w_first = base.endswith(("rotation_quaternion", "rotation_axis_angle"))
        return base, ("wxyz" if w_first else "xyzw").index(axis.lower())
    return data_path, index


def _resolve(obj, data_path):
    """(struct, property, data-block that owns the keys, path from that data-block)."""
    if data_path.endswith(("\"]", "']")):       # custom property: ["name"]
        cut = max(data_path.rfind('["'), data_path.rfind("['"))
        parent, name = data_path[:cut], data_path[cut:]
    else:
        parent, _, name = data_path.rpartition(".")
    missing = ValueError(f"Property '{data_path}' not found on object '{obj.name}'.")
    try:
        struct = obj.path_resolve(parent) if parent else obj
    except ValueError:
        raise missing from None
    if not isinstance(struct, bpy.types.bpy_struct):
        raise missing
    if name.startswith("["):
        if name[2:-2] not in struct.keys():
            raise missing
    elif name not in struct.bl_rna.properties:
        raise missing
    owner = struct.id_data
    return struct, name, owner, _join("" if struct == owner else struct.path_from_id(), name)


def _curves_of(obj, data_path, index):
    """(data_path without its axis, index, F-curves of that channel)."""
    data_path, index = _split_index(data_path, index)
    try:
        _struct, _name, owner, path = _resolve(obj, data_path)
    except ValueError:
        # Keys of something that is gone (a deleted bone) can still be read.
        owner, path = obj, data_path
        if not any(fc.data_path == path for fc in _own_curves(obj)):
            raise
    checks.number("index", index, low=-1, integer=True)
    found = [fc for fc in _own_curves(owner) if fc.data_path == path and index in (-1, fc.array_index)]
    return data_path, index, found


def _no_keys(obj, data_path, index, frame=None):
    """The reason why there is nothing to change."""
    _path, _index, found = _curves_of(obj, data_path, index)
    if not any(_own_curves(block) for _prefix, block in _animated_blocks(obj)):
        return {"status": "error", "message": f"Object '{obj.name}' has no animation data"}
    what = f"'{data_path}' of '{obj.name}'" + (f", index {index}" if index >= 0 else "")
    frames = sorted({round(kp.co[0], 3) for fc in found for kp in fc.keyframe_points})
    if not frames:
        return {"status": "error", "message": f"No keyframes found for {what}."}
    shown = ", ".join(f"{f:g}" for f in frames[:20]) + (", ..." if len(frames) > 20 else "")
    note = _tweak_note(found[0].id_data, obj)
    return {"status": "error", "message": f"No keyframe found at frame {frame} for {what}. Keyframes are at: {shown}."
                                          + (f" {note}" if note else "")}


def _tweak_note(action, obj):
    """How the frames of a strip that is edited in the NLA relate to those of the scene."""
    for _prefix, block in _animated_blocks(obj):
        ad = getattr(block, "animation_data", None)
        if ad and ad.use_tweak_mode and ad.action == action:
            first = action.frame_range[0]
            return (f"'{block.name}' is in NLA Tweak Mode and these are frames of the action: its frame {first:g} is frame "
                    f"{ad.nla_tweak_strip_time_to_scene(first):g} of the scene.")
    return None


def _owner(obj, data_path):
    """The data-block that has the keys of this path (see _curves_of)."""
    try:
        return _resolve(obj, data_path)[2]
    except ValueError:
        return obj


def _shared_note(owner):
    """Who else the keyframes of this data-block reach."""
    ad = getattr(owner, "animation_data", None)
    action = ad and ad.action
    if not action:
        return None
    if hasattr(ad, "action_slot"):
        others = [user.name for user in ad.action_slot.users() if user != owner] if ad.action_slot else []
        if others:
            return f"These keyframes also move {', '.join(others[:10])}: a change on one object changes the others."
    elif action.users - action.use_fake_user > 1:       # the map of all users takes time in a large file
        # Before Blender 4.4 an action has no slots, so its curves reach everything that uses it: as action, strip or constraint.
        others = sorted(user.name for user in bpy.data.user_map(subset=[action])[action]
                        if user != owner and getattr(user, "node_tree", None) != owner)
        if others:
            more = f" and {len(others) - 10} more" if len(others) > 10 else ""
            return f"The action '{action.name}' is also used by {', '.join(others[:10])}{more}: a change of its keyframes can show there too."
    return None


def _own_strip(owner):
    """The first NLA strip that plays the active action, or None."""
    ad = getattr(owner, "animation_data", None)
    if not ad or not ad.action or ad.use_tweak_mode:
        return None
    return next((s for track in ad.nla_tracks for s in track.strips if _plays_active(s, ad)), None)


def _plays_active(strip, ad):
    """True if the strip plays the same keys as the active action: its action, and the same slot of it."""
    return strip.action == ad.action and getattr(strip, "action_slot", None) == getattr(ad, "action_slot", None)


def _fills_strip(owner):
    """True while the strip of the active action plays all of its keys."""
    strip = _own_strip(owner)
    if not strip:
        return False
    first, last = strip.action.frame_range
    return strip.action_frame_start - 0.01 <= first and last <= strip.action_frame_end + 0.01


_told = set()       # (data-block, action, note) that insert_keyframe has already said


def _uid(block):
    """A number that no other data-block gets, not even in another file (Blender 3.6: nearly)."""
    return getattr(block, "session_uid", None) or block.as_pointer()


def _strip_note(owner):
    """The active action is a strip too: new keyframes change what was put into the NLA."""
    strip = _own_strip(owner)
    if strip:
        return (f"'{strip.action.name}' is also the action of the NLA strip '{strip.name}', so the strip changed too. For another "
                "clip, use create_action and assign_action first.")
    return None


def _editable(owner):
    checks.editable(owner, owner.animation_data and owner.animation_data.action)


_ROTATIONS = {"QUATERNION": "rotation_quaternion", "AXIS_ANGLE": "rotation_axis_angle"}     # the others are Euler orders


def _bone_of(path):
    """(name of the bone, rest of the path) of the path of an F-curve or driver, or None."""
    m = re.match(r'pose\.bones\["((?:[^"\\]|\\.)*)"\]\.?(.*)', path)
    return m and (bpy.utils.unescape_identifier(m.group(1)), m.group(2))


def _misfits(curves, obj):
    """Warnings about the curves of an action that cannot move this object."""
    bones = obj.pose.bones if obj.pose else {}
    missing, rotations = {}, {}
    for fc in curves:
        name, prop = _bone_of(fc.data_path) or (None, fc.data_path)
        if name is not None and name not in bones:
            missing[name] = True
        elif prop.startswith("rotation_") and prop != "rotation_mode":
            rotations.setdefault(name, set()).add(prop)
    if missing:
        yield (f"{len(missing)} bone(s) of the action are not in '{obj.name}', so their keyframes move nothing: "
               f"{', '.join(repr(n) for n in list(missing)[:10])}.")
    wrong = {}
    for name, props in rotations.items():
        mode = (obj if name is None else bones[name]).rotation_mode
        if _ROTATIONS.get(mode, "rotation_euler") not in props:
            wrong[obj.name if name is None else name] = f"{', '.join(sorted(props))} for mode {mode}"
    if wrong:
        yield (f"The rotation keyframes do not fit the rotation_mode and turn nothing: "
               f"{'; '.join(f'{n!r} has {what}' for n, what in list(wrong.items())[:10])}. Change rotation_mode.")


def _keys_at(curves, frame, warnings):
    """[(F-curve, key)] at a frame; without one exactly there, those between it and the next frame."""
    keys = [(fc, kp) for fc in curves for kp in fc.keyframe_points]
    if frame is None:
        return keys
    checks.number("frame", frame)
    exact = [(fc, kp) for fc, kp in keys if abs(kp.co[0] - frame) < 0.01]
    if exact:
        return exact
    near = [(fc, kp) for fc, kp in keys if frame < kp.co[0] < frame + 1]
    if near:
        frames = ", ".join(f"{f:g}" for f in sorted({round(kp.co[0], 3) for _fc, kp in near}))
        warnings.append(f"No keyframe is exactly at frame {frame}; changed the one(s) at {frames}.")
    return near


def _check_fits(action, obj):
    """Refuse an action that holds curves of other kinds of data-blocks only."""
    kinds = {s.target_id_type for s in action.slots} if hasattr(action, "slots") else {action.id_root}
    kinds -= {"", "UNSPECIFIED"}
    if kinds and "OBJECT" not in kinds:
        raise ValueError(f"Action '{action.name}' animates {', '.join(sorted(kinds))} data, not objects: "
                         f"it would not move '{obj.name}'.")


def _unkeyable(fc):
    """Why Blender adds no keyframe to this F-curve, or None."""
    if fc.lock or (fc.group and fc.group.lock):
        return "is locked. Unlock it first."
    if len(fc.sampled_points):
        return "holds baked samples, which take no keyframes."
    for m in fc.modifiers:
        if (m.type in ("GENERATOR", "FNGENERATOR", "ENVELOPE", "LIMITS", "SMOOTH") and m.is_valid and not m.mute
                and not getattr(m, "use_additive", False)):
            return f"has a {m.type} modifier, with which Blender takes no keyframes. Remove or mute it first."
    return None


def _locked(keys, data_path, obj):
    """The error when one of these keys is on a locked channel."""
    if any(fc.lock or (fc.group and fc.group.lock) for fc, _kp in keys):
        return {"status": "error", "message": f"The animation channel '{data_path}' of '{obj.name}' is locked. Unlock it first."}
    return None


def set_frame(frame):
    """Set the current frame of the scene."""
    frame = checks.number("frame", frame, integer=True)
    bpy.context.scene.frame_set(frame)
    current = bpy.context.scene.frame_current
    return checks.with_warnings({"status": "ok", "current_frame": current}, [checks.differs("frame", frame, current)])


def set_frame_range(start, end, fps=None):
    """Set the scene frame range and optionally the FPS."""
    scene = bpy.context.scene
    start = checks.number("start", start, integer=True)
    end = checks.number("end", end, integer=True)
    if start > end:
        raise ValueError(f"start ({start}) must not be after end ({end}).")
    if fps is not None:
        fps = checks.number("fps", fps, low=1, integer=True)
    scene.frame_start = start
    scene.frame_end = end
    warnings = [checks.differs("start", start, scene.frame_start), checks.differs("end", end, scene.frame_end)]
    if fps is not None:
        old = scene.render.fps
        checks.assign(scene.render, "fps", fps, warnings=warnings)
        if scene.render.fps != old and any(not fc.is_empty for action in bpy.data.actions for fc in _get_fcurves(action)):
            warnings.append(f"Existing keyframes stay on their frames, so the animation now plays {scene.render.fps / old:.3g} times as fast.")
        if not checks.same(scene.render.fps_base, 1.0):
            warnings.append(f"The scene has an FPS base of {scene.render.fps_base:g}, so it plays at "
                            f"{scene.render.fps / scene.render.fps_base:.3f} frames per second.")
    if scene.use_preview_range and (scene.frame_preview_start, scene.frame_preview_end) != (scene.frame_start, scene.frame_end):
        warnings.append(f"The preview range {scene.frame_preview_start} to {scene.frame_preview_end} is on, so playback still uses that. "
                        "Renders use the new range. Set scene.use_preview_range = False to play it.")
    return checks.with_warnings({
        "status": "ok",
        "frame_start": scene.frame_start,
        "frame_end": scene.frame_end,
        "fps": scene.render.fps,
    }, warnings)


def _is_array(struct, name):
    rna = None if name.startswith("[") else struct.bl_rna.properties[name]
    if hasattr(rna, "is_array"):
        return rna.is_array
    current = struct[name[2:-2]] if rna is None else getattr(struct, name)
    return hasattr(current, "__len__") and not isinstance(current, str)


def _key_value(struct, name, data_path, index, value):
    """The value for the whole property, checked against its type."""
    rna = None if name.startswith("[") else struct.bl_rna.properties[name]
    if rna and not rna.is_animatable:
        raise ValueError(f"'{data_path}' cannot be animated.")
    current = struct[name[2:-2]] if rna is None else getattr(struct, name)
    is_array = _is_array(struct, name)
    if is_array:
        size = len(current)
        checks.number("index", index, low=-1, high=size - 1, integer=True)
    elif index not in (-1, 0):      # get_keyframes lists the only channel as 0
        raise ValueError(f"'{data_path}' has no channels, leave out the index (got {index}).")
    if value is None:
        return None

    fraction = rna is None and (isinstance(current, float) or getattr(current, "typecode", "") in ("f", "d"))

    def number(v):
        if isinstance(v, str):
            try:
                v = float(v)
            except ValueError:
                pass
        if rna and rna.type == "BOOLEAN" or rna is None and isinstance(current, bool):
            return checks.flag(data_path, v)
        v = checks.number(data_path, v, integer=bool(rna and rna.type == "INT"))
        return float(v) if fraction else v      # whole numbers would make it a property of whole numbers

    if not is_array:
        if rna and rna.type in ("ENUM", "STRING"):
            return value
        return number(value)
    if isinstance(value, (list, tuple)):
        if rna and "COLOR" in rna.subtype and size == 4 and len(value) == 3:
            value = [*value, current[3]]
        if len(value) != size:
            raise ValueError(f"'{data_path}' has {size} channels, so value must be a list of {size} numbers, got {value!r}.")
        value = [number(v) for v in value]
        return value if index < 0 else [v if i == index else old for i, (v, old) in enumerate(zip(value, current))]
    if index < 0:
        raise ValueError(f"'{data_path}' has {size} channels: give a list of {size} numbers, or the index of one channel "
                         f"with a single number (got {value!r}).")
    whole = list(current)
    whole[index] = number(value)
    return whole


# Properties of a material that only Solid view and Workbench show, and the input of the shader that renders
_VIEWPORT_ONLY = {"diffuse_color": "Base Color", "roughness": "Roughness", "metallic": "Metallic", "specular_intensity": "Specular IOR Level"}


def _viewport_note(mat, name, data_path):
    if bpy.context.scene.render.engine == "BLENDER_WORKBENCH" or not (mat.use_nodes and mat.node_tree):
        return None
    note = f"'{name}' of a material is only the viewport display (Solid view): it does not render."
    node = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED" and _VIEWPORT_ONLY[name] in n.inputs), None)
    if node:
        note += (f" Key {data_path.rpartition('.')[0]}.node_tree.nodes[\"{bpy.utils.escape_identifier(node.name)}\"]"
                 f".inputs[\"{_VIEWPORT_ONLY[name]}\"].default_value")
    return note


def _full(c):
    """Does this constraint replace the whole value now, and at all frames?"""
    ad = c.id_data.animation_data
    path = c.path_from_id("influence")
    keyed = any(fc.data_path == path for fc in [*_own_curves(c.id_data), *(ad.drivers if ad else ())])
    return not c.mute and c.influence == 1 and not keyed and c.is_valid


def _overriding(struct, name):
    """The constraint that leaves nothing of the location, rotation or scale of this object or bone, or None."""
    kind = name.partition("_")[0]
    types = {"location": ("COPY_LOCATION", "COPY_TRANSFORMS"), "scale": ("COPY_SCALE", "COPY_TRANSFORMS"),
             "rotation": ("COPY_ROTATION", "COPY_TRANSFORMS", "TRACK_TO")}[kind]
    for c in struct.constraints:
        if (c.type in types and c.target and _full(c) and getattr(c, "mix_mode", "REPLACE") == "REPLACE" and not getattr(c, "use_offset", False)
                and (c.type in ("COPY_TRANSFORMS", "TRACK_TO") or c.use_x and c.use_y and c.use_z)):
            return c
    return None


def _ik_over(pose_bone):
    """The IK constraint that turns this bone, or None."""
    for pb in [pose_bone, *pose_bone.children_recursive]:
        for c in pb.constraints:
            if c.type == "IK" and c.target and _full(c):
                chain = [pb, *pb.parent_recursive][0 if c.use_tail else 1:]
                if pose_bone in (chain[:c.chain_count] if c.chain_count else chain):
                    return c
    return None


def _no_effect(struct, name):
    """Why keyframes on the transform of this object or bone do not show."""
    bone = isinstance(struct, bpy.types.PoseBone)
    if not (bone or isinstance(struct, bpy.types.Object)) or name not in ("location", "scale", "rotation_euler", "rotation_quaternion", "rotation_axis_angle"):
        return
    if bone and struct.id_data.data.pose_position == "REST":
        yield f"'{struct.id_data.name}' is in Rest Position, so no bone moves. Set data.pose_position to POSE."
    if bone and name == "location" and struct.bone.use_connect and struct.parent:
        yield f"'{struct.name}' is connected to its parent, so keys on location do not move it. Turn use_connect off or key the rotation."
    c = _overriding(struct, name)
    if c:
        yield f"The {c.type} constraint '{c.name}' of '{struct.name}' overrides {name}: these keys do not show."
    ik = _ik_over(struct) if bone and name.startswith("rotation") else None
    if ik:
        yield f"The IK constraint '{ik.name}' turns '{struct.name}', so these keys hardly show. Key the IK target instead."


def _key_warnings(struct, name, owner, path, index):
    yield from _no_effect(struct, name)
    ad = owner.animation_data
    groups = not hasattr(ad, "action_slot") or _strips(owner)      # since Blender 4.4 a muted group plays without strips
    if any(fc.data_path == path and index in (-1, fc.array_index) and (fc.mute or groups and getattr(fc.group, "mute", False))
           for fc in _own_curves(owner)):
        yield f"The animation channel '{path}' is muted, so its keyframes have no effect."
    mode = getattr(struct, "rotation_mode", None)
    if mode and name in ("rotation_euler", "rotation_quaternion", "rotation_axis_angle"):
        used = _ROTATIONS.get(mode, "rotation_euler")
        if name != used:
            yield f"'{struct.name}' has rotation mode {mode}: keys on {name} do not turn it. Use {used}."
    if any(d.data_path == path and (index < 0 or d.array_index == index) and not d.mute for d in owner.animation_data.drivers):
        yield f"'{path}' has a driver, which overrides the keyframes."


def insert_keyframe(object_name, frame, data_path, value=None, index=-1):
    """Insert a keyframe on an object property at a given frame.

    data_path starts at the object and may lead to its data, materials, modifiers or bones:
    "location.x", "data.energy", 'modifiers["Bevel"].width', 'pose.bones["Arm.L"].location'.
    """
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    checks.number("frame", frame)
    data_path, index = _split_index(data_path, index)
    struct, name, owner, path = _resolve(obj, data_path)
    value = _key_value(struct, name, data_path, index, value)
    checks.editable(owner)
    if getattr(owner, "animation_data", None):
        _editable(owner)
    for fc in _own_curves(owner):
        reason = _unkeyable(fc) if fc.data_path == path and index in (-1, fc.array_index) else None
        if reason:
            return {"status": "error", "message": f"The animation channel '{data_path}' (index {fc.array_index}) of "
                                                  f"'{object_name}' {reason}"}

    custom = name.startswith("[")
    old = checks.plain(struct[name[2:-2]] if custom else getattr(struct, name))
    had_animation = getattr(owner, "animation_data", None) is not None
    had_action = had_animation and owner.animation_data.action
    before = {_channel(fc) for fc in _own_curves(owner)}
    fills = _fills_strip(owner)
    warnings = []

    def assign(v):
        if custom:
            struct[name[2:-2]] = v
            owner.update_tag()      # else the animation does not reach a property that was made a moment ago
            return v
        setattr(struct, name, v)        # not checks.assign: it warns that the property has keyframes
        actual = checks.plain(getattr(struct, name))
        warnings.append(checks.differs(data_path, v, actual))
        return actual

    try:
        if value is not None:
            assign(value)
        if not struct.keyframe_insert(data_path=name, frame=frame, index=index if _is_array(struct, name) else -1):
            raise ValueError(f"Blender did not insert a keyframe for '{data_path}' of '{object_name}'.")
    except Exception:
        if value is not None:
            assign(old)
        if not had_animation and getattr(owner, "animation_data", None) is not None:
            owner.animation_data_clear()
        raise
    warnings += _key_warnings(struct, name, owner, path, index)
    if isinstance(struct, bpy.types.Material) and name in _VIEWPORT_ONLY:
        warnings.append(_viewport_note(struct, name, data_path))
    if owner != obj:
        shared = [o.name for o in bpy.data.objects if o != obj and (o.data == owner or owner in [s.material for s in o.material_slots])]
        if shared:
            warnings.append(f"'{owner.name}' is also used by {', '.join(shared[:10])}: it is animated there too.")
    # said once: not again at every key of the same channel
    notes = [_shared_note(owner), _strip_note(owner)]
    first = [note for note in notes if note and (_uid(owner), _uid(owner.animation_data.action), note) not in _told]
    _told.update((_uid(owner), _uid(owner.animation_data.action), note) for note in first)
    new = {_channel(fc) for fc in _own_curves(owner)} - before
    if new:
        ad = owner.animation_data
        over = _over_nla(ad)
        both = [(s, over & {_channel(fc) for fc in own}) for s, own in _nla_curves(ad) if not _plays_active(s, ad)]
        hidden = [s.name for s, channels in both if channels and channels <= new]       # else it was hidden before this key
        if hidden:
            warnings.append((f"The action '{ad.action.name}' plays" if had_action else f"This made a new action '{ad.action.name}', which plays")
                            + f" over the NLA tracks and hides {', '.join(map(repr, hidden[:10]))}. "
                            "When all its keyframes are in, call push_action_to_nla and clear the active action (animation_data.action = None).")
    again = new, new or fills and not _fills_strip(owner)
    warnings += [note for note, more in zip(notes, again) if more or note in first]
    return checks.with_warnings({
        "status": "ok",
        "object": object_name,
        "data_path": data_path,
        "frame": frame,
        "index": index,
    }, warnings)


def delete_keyframe(object_name, frame, data_path, index=-1):
    """Delete a keyframe from an object property at a given frame."""
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    checks.number("frame", frame)
    data_path, index, curves = _curves_of(obj, data_path, index)
    at = frame
    if curves:
        ad = _resolve(obj, data_path)[2].animation_data
        if ad.use_tweak_mode:       # Blender takes the frame of the scene, the keys have those of the action
            at = ad.nla_tweak_strip_time_to_scene(frame, invert=True)
    keys = [(fc, kp) for fc in curves for kp in fc.keyframe_points if abs(kp.co[0] - at) < 0.01]
    if not keys:
        return _no_keys(obj, data_path, index, frame)
    locked = _locked(keys, data_path, obj)
    if locked:
        return locked
    struct, name, owner, path = _resolve(obj, data_path)
    _editable(owner)
    notes = [_shared_note(owner), _strip_note(owner)]       # with its last key the object loses the action
    if not owner.keyframe_delete(data_path=path, frame=frame, index=index if _is_array(struct, name) else -1):
        return {"status": "error", "message": f"Blender did not delete the keyframe at frame {frame} for '{data_path}'."}

    return checks.with_warnings({
        "status": "ok",
        "object": object_name,
        "data_path": data_path,
        "frame": frame,
        "index": index,
    }, notes)


def set_keyframe_interpolation(object_name, data_path, mode, frame=None):
    """Set the interpolation mode on keyframes for a given data path."""
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    mode = checks.choice("mode", mode, [i.identifier for i in bpy.types.Keyframe.bl_rna.properties["interpolation"].enum_items])
    warnings = []
    _path, index, curves = _curves_of(obj, data_path, -1)
    keys = _keys_at(curves, frame, warnings)
    if not keys:
        return _no_keys(obj, data_path, index, frame)
    locked = _locked(keys, data_path, obj)
    if locked:
        return locked
    owner = _owner(obj, _path)
    _editable(owner)
    warnings += [_shared_note(owner), _strip_note(owner)]
    for _fc, kp in keys:
        kp.interpolation = mode
    for fc in curves:
        fc.update()

    return checks.with_warnings({
        "status": "ok",
        "object": object_name,
        "data_path": data_path,
        "mode": mode,
        "keyframes_modified": len(keys),
    }, warnings)


def _strips(owner):
    ad = getattr(owner, "animation_data", None)
    return [s.name for track in ad.nla_tracks for s in track.strips] if ad else []


def get_keyframes(object_name, data_path=None):
    """Get keyframe data from an object, its data and its materials, optionally filtered by data path."""
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    if data_path is not None:
        path, _index, curves = _curves_of(obj, data_path, -1)
        curves = [(path, fc) for fc in curves]
    else:
        curves = [(_join(prefix, fc.data_path), fc) for prefix, block in _animated_blocks(obj) for fc in _own_curves(block)]

    result = []
    for path, fcurve in curves:
        keyframes = []
        for kp in fcurve.keyframe_points:
            keyframes.append({
                "frame": kp.co[0],
                "value": kp.co[1],
                "interpolation": kp.interpolation,
                "handle_left": [kp.handle_left[0], kp.handle_left[1]],
                "handle_right": [kp.handle_right[0], kp.handle_right[1]],
            })

        result.append({
            "data_path": path,
            "index": fcurve.array_index,
            "keyframes": keyframes,
        })

    warnings = []
    ad = obj.animation_data
    strips = [name for _prefix, block in _animated_blocks(obj) for name in _strips(block)]
    if strips:
        warnings.append(f"'{object_name}' also has NLA strips ({', '.join(strips[:10])}); the keys in them are not listed.")
    if ad and ad.action and getattr(ad, "action_slot", True) is None and len(ad.action.slots):
        warnings.append(f"Action '{ad.action.name}' is assigned without a slot, so it does not move '{object_name}'. "
                        "assign_action sets one.")
    warnings += dict.fromkeys(_tweak_note(fc.id_data, obj) for _path, fc in curves)
    return checks.with_warnings({"status": "ok", "object": object_name, "fcurves": result}, warnings)


def clear_animation(object_name):
    """Clear all animation data from an object."""
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    checks.editable(obj)
    warnings = []
    if obj.animation_data is None:
        warnings.append(f"Object '{object_name}' had no animation data.")
    obj.animation_data_clear()
    others = [_join(prefix, path) for prefix, block in _animated_blocks(obj)[1:]
              for path in dict.fromkeys(fc.data_path for fc in _own_curves(block))]
    if others:
        warnings.append(f"The data or materials of '{object_name}' are still animated: {', '.join(others[:10])}. "
                        "Use delete_keyframe for those.")
    strips = [f"{name} ({prefix})" for prefix, block in _animated_blocks(obj)[1:] for name in _strips(block)]
    if strips:
        warnings.append(f"NLA strips on the data or materials of '{object_name}' stay: {', '.join(strips[:10])}.")
    return checks.with_warnings({"status": "ok", "object": object_name, "message": "Animation data cleared"}, warnings)


def create_action(name):
    """Create a new action."""
    checks.text("name", name)
    action = bpy.data.actions.new(name=name)
    return checks.with_warnings({"status": "ok", "action": action.name}, [checks.differs("name", name, action.name)])


def assign_action(object_name, action_name):
    """Assign an action to an object."""
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    action = bpy.data.actions.get(action_name)
    if action is None:
        return {"status": "error", "message": f"Action '{action_name}' not found"}
    checks.editable(obj)
    _check_fits(action, obj)

    ad = obj.animation_data or obj.animation_data_create()
    old = ad.action
    ad.action = action
    reply = {
        "status": "ok",
        "object": object_name,
        "action": action_name,
    }
    warnings = []
    if old and old != action and not old.library and old.users == 0 and any(not fc.is_empty for fc in _get_fcurves(old)):
        old.use_fake_user = True
        warnings.append(f"Nothing uses '{old.name}' any more; it got a fake user so that it is kept in the file.")
    if getattr(action, "slots", None):
        # Blender picks a slot by the object's name. Without a slot the action moves nothing.
        if ad.action_slot is None:
            suitable = list(ad.action_suitable_slots)
            ad.action_slot = suitable[0]
            if len(suitable) > 1:
                warnings.append(f"The action has several slots ({', '.join(s.name_display for s in suitable)}); "
                                f"'{suitable[0].name_display}' is used.")
        reply["slot"] = ad.action_slot.name_display
    warnings += [*_misfits(_own_curves(obj), obj), _shared_note(obj)]
    return checks.with_warnings(reply, warnings)


def list_actions():
    """List all actions with their frame ranges."""
    actions = []
    for action in bpy.data.actions:
        actions.append({
            "name": action.name,
            "frame_start": action.frame_range[0],
            "frame_end": action.frame_range[1],
        })
    return {"status": "ok", "actions": actions}


def _slot_to_push(action, obj, warnings):
    """Of an action with several slots: the one that moves the object now, else the one with its name, else the first."""
    ad = obj.animation_data
    if ad and ad.action == action and ad.action_slot:
        return ad.action_slot
    suitable = [s for s in action.slots if s.target_id_type in ("OBJECT", "UNSPECIFIED")]
    named = [s for s in suitable if s.name_display == obj.name]
    if not named:
        warnings.append(f"The action has several slots ({', '.join(s.name_display for s in suitable)}); "
                        f"'{suitable[0].name_display}' is used.")
    return (named or suitable)[0]


def _new_strip(track, action, start, slot, span):
    """A strip that plays this slot. Blender itself takes the slot with the name of the object, or none.

    span: first and last frame of a slot that Blender would not take.
    """
    own = (action.use_frame_range, action.frame_start, action.frame_end)
    if span and not own[0]:
        action.use_frame_range = True       # the strip gets its length when it is made
        action.frame_start, action.frame_end = span
    try:
        strip = track.strips.new(name=action.name, start=start, action=action)
    finally:
        if span and not own[0]:
            action.frame_start, action.frame_end = own[1:]
            action.use_frame_range = False
    if slot:
        strip.action_slot = slot
    return strip


def _channel(fc):
    return fc.data_path, fc.array_index


def _paths(curves):
    paths = list(dict.fromkeys(fc.data_path for fc in curves))
    return ", ".join(paths[:5]) + (f" and {len(paths) - 5} more" if len(paths) > 5 else "")


def _starts_at_default(owner, fc):
    """True when the first key has the value that Blender gives a channel that no strip plays."""
    base, _dot, name = fc.data_path.rpartition(".")
    try:
        prop = (owner.path_resolve(base) if base else owner).bl_rna.properties[name]
    except (KeyError, ValueError):
        return False        # a custom property, or nothing that exists
    default = prop.default_array[fc.array_index] if getattr(prop, "is_array", False) else getattr(prop, "default", None)
    return checks.same(fc.evaluate(fc.range()[0]), default)


def _over_nla(ad):
    """The channels in which the active action hides the NLA tracks, on every frame or after its first key."""
    if not ad.action or any(tr.is_solo for tr in ad.nla_tracks) or ad.action_blend_type != "REPLACE" \
            or not checks.same(ad.action_influence, 1.0) or ad.action_extrapolation == "NOTHING":
        return set()
    return {_channel(fc) for fc in _own_curves(ad.id_data) if not fc.mute and not getattr(fc.group, "mute", False) and not fc.is_empty}


def _spans_above(ad, track):
    """{channel: [(first frame, last frame, strip)]} where the tracks above decide alone what the channel shows."""
    spans, tracks = {}, list(ad.nla_tracks)
    if any(tr.is_solo for tr in tracks):
        return spans
    for tr in tracks[tracks.index(track) + 1:]:
        strips = list(tr.strips) if not tr.mute else []
        for i, s in enumerate(strips):      # a track plays one strip at a time
            if s.mute or s.blend_type != "REPLACE" or s.use_animated_influence or s.use_auto_blend or s.blend_in or s.blend_out:
                continue
            first = -math.inf if s.extrapolation == "HOLD" and i == 0 else s.frame_start
            last = s.frame_end if s.extrapolation == "NOTHING" else strips[i + 1].frame_start if i + 1 < len(strips) else math.inf
            for fc in _strip_curves(s):
                if not fc.mute and not fc.is_empty and not getattr(fc.group, "mute", False):
                    spans.setdefault(_channel(fc), []).append((first, last, s))
    return spans


def _covering(spans, first, last):
    """The strips that together hide all frames from first to last; [] when a frame stays free."""
    used = []
    for start, end, strip in sorted(spans, key=lambda span: span[:2]):
        if start > first + 0.01:
            break
        if end > first or end >= last:
            used.append(strip)
            first = max(first, end)
        if first >= last:
            return used
    return []


def _order_strip(ad, track, strip, curves):
    """A strip holds its first pose backwards and its last one forwards, over the tracks below.

    An earlier strip that moves the same must stay visible; the reply names later ones that the last pose hides,
    what falls back to its default value where no strip plays it, and strips above that hide this one.
    """
    def channels(strips):
        return {_channel(fc) for s in strips for fc in _strip_curves(s)}

    tracks = list(ad.nla_tracks)
    below = [s for tr in tracks[:tracks.index(track)] if not tr.mute for s in tr.strips if not s.mute]
    beside = [s for s in track.strips if s != strip and not s.mute]
    own = {_channel(fc): fc for fc in curves}
    start = strip.frame_start
    above = _spans_above(ad, track)
    begin, end = min([start, *(s.frame_start for s in below + beside)]), max(s.frame_end for s in track.strips)

    def seen(ch, first, last):
        return not _covering(above.get(ch, ()), first, last)

    before = channels(s for s in below + beside if s.frame_start < start)
    lost = []
    if before & own.keys():
        strip.extrapolation = "HOLD_FORWARD"
        lost = [fc for ch, fc in own.items() if ch not in before and not _starts_at_default(ad.id_data, fc) and seen(ch, begin, start)]
        if lost:
            yield (f"Before frame {start:g}, {_paths(lost)} has its default value: this strip leaves those frames to the clips before it, "
                   "which do not move that. Key it in an earlier clip too, or push it as an action of its own.")
    others = {_channel(fc): fc for s in beside for fc in _strip_curves(s)}
    if any(s.frame_start < start for s in beside):
        lost = [fc for ch, fc in own.items() if ch not in before and fc not in lost and not _starts_at_default(ad.id_data, fc)
                and seen(ch, begin, end)]
    else:
        lost = []
    lost += [fc for ch, fc in others.items() if ch not in own and ch not in channels(below) and seen(ch, start, end)]
    if lost:
        yield (f"A track plays one strip at a time: {_paths(lost)} has its default value while the other strips of '{track.name}' play. "
               "Push clips that move different things with another track_name.")
    hidden = [repr(s.name) for s in below if s.frame_end > strip.frame_end and channels([s]) & own.keys()]
    if hidden and strip.blend_type == "REPLACE":
        yield (f"The strip holds its last pose after frame {strip.frame_end:g} and hides {', '.join(hidden[:10])} in a track below. "
               "Push the clips in the order of time, or set the extrapolation of this strip to NOTHING.")
    covers = {ch: _covering(above.get(ch, ()), start, strip.frame_end) for ch in own}
    over = [fc for ch, fc in own.items() if covers[ch]]
    if over and not strip.mute and not track.mute:
        names = dict.fromkeys(repr(s.name) for used in covers.values() for s in used)
        yield (f"{', '.join(list(names)[:10])} in a track above plays or holds its pose over this strip, so it is not seen"
               + ("" if len(over) == len(own) else f" on {_paths(over)}")
               + ". Undo and push it with a new track_name, which goes on top, or set the extrapolation of the strip above to NOTHING.")


def push_action_to_nla(object_name, action_name=None, start_frame=None, track_name=None):
    """Push an action to the NLA editor as a strip.

    The object's active action stays assigned and plays over the NLA tracks.
    """
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    ad = obj.animation_data
    # Determine which action to push
    if action_name is not None:
        action = bpy.data.actions.get(action_name)
        if action is None:
            return {"status": "error", "message": f"Action '{action_name}' not found"}
    else:
        action = ad.action if ad else None
        if action is None:
            return {"status": "error", "message": "Object has no active action to push"}
    checks.editable(obj)
    _check_fits(action, obj)
    if track_name is not None:
        checks.text("track_name", track_name)

    warnings = []
    slot = span = None
    curves = list(_get_fcurves(action))
    if len(getattr(action, "slots", ())) > 1:
        slot = _slot_to_push(action, obj, warnings)
        curves = _slot_curves(action, slot)
        ranges = [fc.range() for fc in curves if len(fc.keyframe_points) or len(fc.sampled_points)]
        if ranges:
            span = (min(r[0] for r in ranges), max(r[1] for r in ranges))

    # Determine start frame
    if start_frame is None:
        first = span[0] if span and not action.use_frame_range else action.frame_range[0]
        start_frame = int(first)
        if not checks.same(start_frame, first):
            warnings.append(f"The action starts at frame {first:g}, the strip at {start_frame}.")
    else:
        start_frame = checks.number("start_frame", start_frame, integer=True)

    # Get or create NLA track
    ad = ad or obj.animation_data_create()
    track = ad.nla_tracks.get(track_name) if track_name is not None else None
    if track is None:
        track = ad.nla_tracks.new()
        track.name = track_name if track_name is not None else action.name

    try:
        strip = _new_strip(track, action, start_frame, slot, span if slot and slot.name_display != obj.name else None)
    except RuntimeError:
        return {"status": "error", "message": f"Track '{track.name}' has no room for '{action.name}' at frame {start_frame}: "
                                              "another strip is there. Use another start_frame or track_name."}
    if getattr(action, "slots", None) and strip.action_slot is None:
        strip.action_slot = strip.action_suitable_slots[0]

    warnings += [*_order_strip(ad, track, strip, curves), *_misfits(curves, obj)]
    if not curves:
        warnings.append(f"Action '{action.name}' has no keyframes.")
    if track.mute or not ad.use_nla:
        warnings.append(f"{'Track ' + repr(track.name) if track.mute else 'The NLA of this object'} is muted, so the strip has no effect.")
    solo = any(tr.is_solo for tr in ad.nla_tracks)       # switches the active action off
    if ad.action and not solo and ad.action_blend_type == "REPLACE" and checks.same(ad.action_influence, 1.0):
        active = [fc for fc in _own_curves(obj) if not fc.is_empty]
        first = min((fc.range()[0] for fc in active), default=0)
        over = set()
        if ad.action_extrapolation == "HOLD" or ad.action_extrapolation == "HOLD_FORWARD" and strip.frame_start >= first:
            over = {(fc.data_path, fc.array_index) for fc in active if not fc.mute and not getattr(fc.group, "mute", False)}
        hidden = [fc for fc in curves if (fc.data_path, fc.array_index) in over]
        if hidden:
            part = "" if len(hidden) == len(curves) else " on " + ", ".join(dict.fromkeys(fc.data_path for fc in hidden))
            warnings.append(f"'{ad.action.name}' is still the active action of '{object_name}' and plays over the NLA tracks, so the "
                            f"strip is not seen{part}. To see it, clear the active action (animation_data.action = None). The next keyframe "
                            "then makes a new action, which plays over the tracks again: push that one too, and clear it.")

    return checks.with_warnings({
        "status": "ok",
        "object": object_name,
        "track": track.name,
        "strip": strip.name,
        "action": action.name,
        "frame_start": strip.frame_start,
        "frame_end": strip.frame_end,
    }, warnings)


def set_keyframe_handle_type(object_name, data_path, frame, handle_type, index=-1):
    """Set the handle type on a specific keyframe."""
    obj = bpy.data.objects.get(object_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{object_name}' not found"}

    handle_type = checks.choice("handle_type", handle_type,
                                [i.identifier for i in bpy.types.Keyframe.bl_rna.properties["handle_left_type"].enum_items])
    warnings = []
    _path, index, curves = _curves_of(obj, data_path, index)
    keys = _keys_at(curves, frame, warnings)
    if not keys:
        return _no_keys(obj, data_path, index, frame)
    locked = _locked(keys, data_path, obj)
    if locked:
        return locked
    owner = _owner(obj, _path)
    _editable(owner)
    warnings += [_shared_note(owner), _strip_note(owner)]
    for _fc, kp in keys:
        kp.handle_left_type = handle_type
        kp.handle_right_type = handle_type
    other = sorted({kp.interpolation for _fc, kp in keys} - {"BEZIER"})     # update() makes new keys: these are gone then
    for fc in curves:
        fc.update()     # puts the handles where the new type wants them
    if other:
        warnings.append(f"The interpolation is {', '.join(other)}; handles only shape BEZIER keys.")

    return checks.with_warnings({
        "status": "ok",
        "object": object_name,
        "data_path": data_path,
        "frame": frame,
        "handle_type": handle_type,
        "keyframes_modified": len(keys),
    }, warnings)


HANDLERS = {
    "set_frame": set_frame,
    "set_frame_range": set_frame_range,
    "insert_keyframe": insert_keyframe,
    "delete_keyframe": delete_keyframe,
    "set_keyframe_interpolation": set_keyframe_interpolation,
    "get_keyframes": get_keyframes,
    "clear_animation": clear_animation,
    "create_action": create_action,
    "assign_action": assign_action,
    "list_actions": list_actions,
    "push_action_to_nla": push_action_to_nla,
    "set_keyframe_handle_type": set_keyframe_handle_type,
}
