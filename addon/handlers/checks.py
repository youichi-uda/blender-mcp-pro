"""Shared checks: refuse a value that cannot work before anything is changed, and
say what Blender really kept when it clamps, rounds or renames a value.

Blender limits many properties without a word (a roughness of 5 becomes 1). The
handlers use these helpers so that a reply never claims more than what happened:
- a value that has no meaning (wrong type, empty name, unknown choice) raises
  ValueError before the scene is touched;
- a value that Blender limits is applied, and the reply says what it became.
"""

import math

import bpy
from mathutils import Matrix, Vector


def text(label, value, allow_empty=False):
    """A string; names and paths must not be empty."""
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string, got {value!r}.")
    if not allow_empty and not value.strip():
        raise ValueError(f"{label} must not be empty.")
    return value


def flag(label, value):
    if isinstance(value, bool) or value in (0, 1):
        return bool(value)
    raise ValueError(f"{label} must be true or false, got {value!r}.")


def number(label, value, low=None, high=None, above=None, integer=False):
    """A finite number; low and high are inclusive, above is exclusive."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a number, got {value!r}.")
    if integer:
        if int(value) != value:
            raise ValueError(f"{label} must be a whole number, got {value!r}.")
        value = int(value)
    if above is not None and value <= above:
        raise ValueError(f"{label} must be greater than {above}, got {value!r}.")
    if low is not None and value < low:
        raise ValueError(f"{label} must be at least {low}, got {value!r}.")
    if high is not None and value > high:
        raise ValueError(f"{label} must be at most {high}, got {value!r}.")
    return value


def vector(label, value, size=3):
    """A list of exactly *size* finite numbers."""
    if isinstance(value, (str, dict)) or not hasattr(value, "__len__") or len(value) != size:
        raise ValueError(f"{label} must be a list of {size} numbers, got {value!r}.")
    return [number(f"{label}[{i}]", v) for i, v in enumerate(value)]


def color(label, value, alpha=1.0):
    """[r, g, b] or [r, g, b, a] as four numbers. Values above 1 are allowed (HDR)."""
    if isinstance(value, (str, dict)) or not hasattr(value, "__len__") or len(value) not in (3, 4):
        raise ValueError(f"{label} must be [r, g, b] or [r, g, b, a], got {value!r}.")
    out = [number(f"{label}[{i}]", v, low=0.0) for i, v in enumerate(value)]
    return out if len(out) == 4 else out + [alpha]


def choice(label, value, allowed, aliases=None):
    """One of *allowed* (upper case); *aliases* maps other spellings to them."""
    allowed = list(allowed)
    key = value.strip().upper() if isinstance(value, str) else value
    key = (aliases or {}).get(key, key)
    if key not in allowed:
        raise ValueError(f"{label} must be one of {', '.join(map(str, allowed))}, got {value!r}.")
    return key


def find(collection, label, name):
    """The item of a bpy.data collection (or any named collection), or ValueError."""
    item = collection.get(name) if isinstance(name, str) else None
    if item is None:
        raise ValueError(f"{label} {name!r} not found.")
    return item


def find_object(name, *types):
    obj = find(bpy.data.objects, "Object", name)
    if types and obj.type not in types:
        raise ValueError(f"Object '{name}' is a {obj.type}; this needs {' or '.join(types)}.")
    return obj


def editable(*blocks):
    """Refuse data-blocks that are linked from another file: what is changed there is gone when the file is opened again.

    Give what really changes: the object, or its data, material or action. A library override is not linked itself.
    """
    for block in blocks:
        if block is not None and block.library:
            raise ValueError(f"{block.bl_rna.name} '{block.name}' is linked from {block.library.filepath}, so a change would be lost "
                             "when this file is opened again. Make it local or a library override first.")


def unique(label, names):
    """A non-empty list of names without repeats."""
    if isinstance(names, (str, dict)) or not hasattr(names, "__iter__"):
        raise ValueError(f"{label} must be a list, got {names!r}.")
    out = list(dict.fromkeys(names))
    if not out:
        raise ValueError(f"{label} must not be empty.")
    return out


def plain(value):
    """An RNA value as something JSON can hold."""
    if isinstance(value, bpy.types.ID):
        return value.name
    if isinstance(value, (str, bytes, bool, int, float, type(None))):
        return value
    if isinstance(value, set):
        return sorted(value)
    if hasattr(value, "__len__") and hasattr(value, "__getitem__"):
        return [plain(v) for v in value]
    return str(value)


def same(a, b):
    """Equal, with the precision of a 32-bit float."""
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-5, abs_tol=1e-6)
    return a == b


def differs(label, asked, actual):
    """None, or the sentence that says Blender kept another value than the one asked for."""
    asked, actual = plain(asked), plain(actual)
    if same(asked, actual):
        return None
    return f"{label}: asked for {asked!r}, Blender kept {actual!r}."


def assign(struct, prop, value, label=None, warnings=None):
    """Set an RNA property and return what it became; a difference goes into *warnings*."""
    setattr(struct, prop, value)
    actual = plain(getattr(struct, prop))
    if warnings is not None:
        warnings += [note for note in (differs(label or prop, value, actual), animated_note(struct, prop, label or prop)) if note]
    return actual


def animated_note(struct, prop, label):
    """A sentence when keyframes or a driver decide this property, so that a new value does not stay, or None."""
    ad = getattr(struct.id_data, "animation_data", None)
    if ad is None:
        return None
    from .animation import _get_fcurves, _own_curves
    try:
        path = struct.path_from_id(prop)
    except ValueError:
        return None
    if any(fc.data_path == path and not fc.mute for fc in ad.drivers):
        return f"{label} has a driver, which sets the value again. Remove or change the driver."
    curves = [*_own_curves(struct.id_data), *(fc for track in ad.nla_tracks for strip in track.strips if strip.action
                                              for fc in _get_fcurves(strip.action))]
    if any(fc.data_path == path and not fc.mute for fc in curves):
        return f"{label} has keyframes, so this value is gone at the next frame change. Change the keyframes instead."
    return None


def with_warnings(reply, warnings):
    """Add "warnings" to a reply only when there are any (older replies had no such key)."""
    warnings = [w for w in warnings if w]
    if warnings:
        reply["warnings"] = list(reply.get("warnings", [])) + warnings
    return reply


# ------------------------------------------------------------------ node sockets
_SOCKET_KINDS = (("NodeSocketInt", "INT"), ("NodeSocketFloat", "VALUE"), ("NodeSocketBool", "BOOLEAN"),
                 ("NodeSocketVector", "VECTOR"), ("NodeSocketColor", "RGBA"), ("NodeSocketRotation", "ROTATION"),
                 ("NodeSocketString", "STRING"), ("NodeSocketMenu", "MENU"), ("NodeSocketObject", "OBJECT"),
                 ("NodeSocketCollection", "COLLECTION"), ("NodeSocketMaterial", "MATERIAL"),
                 ("NodeSocketImage", "IMAGE"), ("NodeSocketTexture", "TEXTURE"))
_SOCKET_DATA = {"OBJECT": ("objects", "Object"), "COLLECTION": ("collections", "Collection"),
                "MATERIAL": ("materials", "Material"), "IMAGE": ("images", "Image"), "TEXTURE": ("textures", "Texture"),
                "FONT": ("fonts", "Font")}


def socket(sockets, key, owner, warnings):
    """The socket with this name, identifier or number ("0" is a number when no socket has that name).

    Several sockets can have one name: those that the node uses now come first.
    """
    items = list(sockets)
    found = [s for s in items if s.name == key]
    used = [s for s in found if s.enabled]
    if found:
        sock = (used or found)[0]
        if len(used) > 1:
            ids = ", ".join(f"{items.index(s)} = {s.identifier}" for s in used)
            warnings.append(f"'{owner}' has {len(used)} sockets named '{key}'; the first one was used. "
                            f"Give the number or the identifier to choose: {ids}.")
    else:
        sock = next((s for s in items if s.identifier == key), None)
        if sock is None and (isinstance(key, int) or isinstance(key, str) and key.lstrip("-").isdigit()):
            index = int(key)
            if not -len(items) <= index < len(items):
                raise KeyError(f"Socket {index} is out of range on '{owner}', which has {len(items)}: {[s.name for s in items]}")
            sock = items[index]
    if sock is None:
        raise KeyError(f"Socket '{key}' not found on '{owner}'. Available: {[s.name for s in items]}")
    if not sock.enabled or getattr(sock, "is_inactive", False):
        warnings.append(f"Socket '{sock.name}' ({sock.identifier}) of '{owner}' is not in use with the node's current settings.")
    return sock


def link_sockets(tree, output, inp, warnings):
    """Link two sockets; a link that Blender marks as invalid is taken back and refused."""
    def invalid():
        return {(ln.from_socket.as_pointer(), ln.to_socket.as_pointer()) for ln in tree.links if not ln.is_valid}

    previous = [] if inp.is_multi_input else [(ln.from_socket, ln.is_muted) for ln in inp.links if ln.from_socket != output]
    before = invalid()
    link = tree.links.new(output, inp)
    # A link to a socket that is not in use is never valid; socket() has told that already.
    if (previous or output.enabled and inp.enabled) and invalid() - before:
        tree.links.remove(link)
        for other, muted in previous:
            tree.links.new(other, inp).is_muted = muted
        raise ValueError(f"'{output.node.name}'.'{output.name}' ({output.type}) cannot be connected to "
                         f"'{inp.node.name}'.'{inp.name}' ({inp.type}): the types do not fit, the nodes would form a loop, "
                         "the input takes a single value and not a field, or one of the sockets is not in use with the node's settings.")
    for other, _muted in previous:
        warnings.append(f"The link from '{other.node.name}'.'{other.name}' to this input was replaced.")


def socket_kind(sock):
    """INT, VALUE, BOOLEAN, VECTOR, RGBA, ... of a node socket or a group interface socket."""
    idname = getattr(sock, "socket_type", None) or getattr(sock, "bl_socket_idname", None) or ""
    for prefix, kind in _SOCKET_KINDS:
        if idname.startswith(prefix):
            return kind
    return getattr(sock, "type", None)


def socket_value(kind, label, value, warnings, size=3):
    """*value* as something a socket of this kind takes, or ValueError."""
    if kind == "VALUE":
        return float(number(label, value))
    if kind == "INT":
        whole = int(round(number(label, value)))
        if whole != value:
            warnings.append(f"{label} takes whole numbers: {value!r} became {whole}.")
        return whole
    if kind == "BOOLEAN":
        return flag(label, value)
    if kind in ("VECTOR", "ROTATION"):
        return vector(label, value, size)
    if kind == "RGBA":
        return color(label, value)
    if kind in ("STRING", "MENU"):
        return text(label, value, allow_empty=True)
    if kind in _SOCKET_DATA:
        coll, word = _SOCKET_DATA[kind]
        return find(getattr(bpy.data, coll), word, value) if value else None
    raise ValueError(f"{label} ({kind}) has no value of its own; it can only be linked.")


def set_socket(sock, value, label, warnings):
    """Set the default value of a node socket or interface socket; returns what Blender kept."""
    if not hasattr(sock, "default_value"):
        raise ValueError(f"{label} has no value of its own; it can only be linked.")
    kind = socket_kind(sock)
    size = len(sock.default_value) if kind in ("VECTOR", "ROTATION") else 3
    value = socket_value(kind, label, value, warnings, size)
    sock.default_value = value
    actual = plain(sock.default_value)
    warnings += [differs(label, value, actual), animated_note(sock, "default_value", label)]
    if kind in ("VALUE", "INT"):
        prop = sock.bl_rna.properties.get("default_value")
        if prop is not None and not prop.hard_min <= actual <= prop.hard_max:
            warnings.append(f"{label}: {actual:g} is outside the range of this input, {prop.hard_min:g} to {prop.hard_max:g}.")
    if getattr(sock, "is_linked", False):
        warnings.append(f"{label} is linked, so this value has no effect until the link is removed.")
    return actual


def unused_links(node):
    """A sentence about links that a node no longer uses after a setting was changed, or None."""
    dead = [s for s in [*node.inputs, *node.outputs] if s.is_linked and not s.enabled]
    if dead:
        return (f"These linked sockets of '{node.name}' are not in use with the new setting: "
                f"{', '.join(f'{s.name} ({s.identifier})' for s in dead)}. Connect them again.")
    return None


# ------------------------------------------------------------------ objects in the world
def shared_note(obj):
    """A sentence when other objects use the same data (mesh, camera, light), or None."""
    others = [o.name for o in bpy.data.objects if o != obj and obj.data is not None and o.data == obj.data]
    if others:
        return f"'{obj.name}' shares its data with {', '.join(others[:10])}: this changed there too."
    return None


def used_note(block):
    """A sentence when several objects use this material or node group, or None."""
    blocks, new = {block}, {block}
    while new and isinstance(block, bpy.types.NodeTree):     # a group can be in other groups and in materials
        new = {user for users in bpy.data.user_map(subset=new).values() for user in users
               if isinstance(user, (bpy.types.NodeTree, bpy.types.Material))} - blocks
        blocks |= new
    names = [o.name for o in bpy.data.objects if any(s.material in blocks for s in o.material_slots)
             or any(getattr(m, "node_group", None) in blocks for m in o.modifiers)]
    if len(names) < 2:
        return None
    some = ", ".join(names[:10]) + (", ..." if len(names) > 10 else "")
    return (f"'{block.name}' is used by {len(names)} objects ({some}): this changed on all of them. To change only one, give it "
            f"{'a copy of the node group' if isinstance(block, bpy.types.NodeTree) else 'another material'} first.")


def seen_note(obj):
    """A sentence when a new object is in a collection that the view layer leaves out, or None."""
    bpy.context.view_layer.update()
    if obj.name in bpy.context.view_layer.objects:
        return None
    return (f"'{obj.name}' is in collection '{obj.users_collection[0].name}', which is excluded from the view layer, "
            "so it is not visible and does not render.")


def edit_mode_can_end():
    """Refuse when a rig in Edit Mode has a bone without length: Blender deletes or changes it when Edit Mode ends."""
    for obj in bpy.context.view_layer.objects:
        if obj.type == 'ARMATURE' and obj.mode == 'EDIT':
            flat = [b.name for b in obj.data.edit_bones if b.length <= 1e-6]
            if flat:
                raise ValueError(f"'{obj.name}' is in Edit Mode and has bones without length: {', '.join(flat)}. Blender can delete "
                                 "them when Edit Mode ends; give them a length with set_bone_property, or delete them first.")


_NO_SIZE = {"EMPTY", "LIGHT", "CAMERA", "SPEAKER", "LIGHT_PROBE"}


def world_corners(obj):
    """World-space corners of what an object shows, modifiers included; [] when it has no size.

    An empty stands for its children and the collection that it instances.
    """
    out = []
    family = [obj, *obj.children_recursive] if obj.type == "EMPTY" else [obj]
    parts = [(o, o.matrix_world) for o in family]
    makers = [o for o in family if o.instance_type == "COLLECTION"
              or any(m.type == "NODES" and m.show_viewport for m in getattr(o, "modifiers", ()))]
    if makers:      # what Geometry Nodes scatter is not in the box of the object
        for inst in bpy.context.evaluated_depsgraph_get().object_instances:
            if inst.is_instance and inst.parent and inst.parent.original in makers and inst.object.type not in _NO_SIZE:
                out += [inst.matrix_world @ Vector(c) for c in inst.object.bound_box]
    for o, matrix in parts:         # grows: an instanced collection can hold other instances
        coll = o.instance_collection if o.type == "EMPTY" and o.instance_type == "COLLECTION" else None
        if coll:
            base = matrix @ Matrix.Translation(-coll.instance_offset)
            parts += [(part, base @ part.matrix_world) for part in coll.all_objects]
        if o.type in _NO_SIZE:
            continue
        box = [Vector(c) for c in o.bound_box]
        if any(c != box[0] for c in box):
            out += [matrix @ c for c in box]
    return out
