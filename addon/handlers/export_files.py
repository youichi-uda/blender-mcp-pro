"""What an exporter leaves out or changes without a word (no tool handlers of its own).

- unique_names(), pictures(), flipped_mirrors(), moving(): change the scene while the exporter runs, and put it back.
- place_gltf(): a .gltf and its images from a temporary folder to where they belong.
- losses(), material_losses(), still_objects(), ...: read-only, sentences for the warnings of the reply.
"""

import contextlib
import filecmp
import json
import os
import re
import shutil
import tempfile
import urllib.parse

import bpy
import numpy as np
from mathutils import Matrix

from . import export_utils
from .animation import _get_fcurves

_names = export_utils._names


# ============================================================
# Names
# ============================================================

def _file_name(name, unicode):
    """The name as USD and Alembic write it."""
    if not unicode:
        name = "".join(c if c.isascii() else "_" * len(c.encode()) for c in name)
    name = "".join(c if ("a" + c).isidentifier() else "_" for c in name) or "_"
    if name[0].isidentifier():
        return name
    return "_" + (name if bpy.app.version >= (4, 5) else name[1:])


@contextlib.contextmanager
def unique_names(format, objects, unicode, warnings):
    """Give other names to what would get the same name in a USD or Alembic file: one would replace the other."""
    groups = {}     # each name can be there once in its group
    inside = set(objects)
    for obj in objects:
        parent = obj.parent if obj.parent in inside else None
        if bpy.app.version < (4, 5):        # newer versions number the objects themselves
            groups.setdefault(("object", parent), []).append((obj, bpy.data.objects))
        if format == "USD" and parent and parent.data:
            family = groups.setdefault(("data", parent), [(parent.data, None)])
            family.append((obj, bpy.data.objects))
    if format == "USD":
        groups["material"] = [(m, bpy.data.materials) for m in _materials(objects)]
    renamed = []
    try:
        for key, members in groups.items():
            members = list(dict.fromkeys(members))
            taken = {_file_name(block.name, unicode) for block, _ in members}
            used = {}
            # Those that keep their name come first
            for block, collection in sorted(members, key=lambda m: (m[1] is not None and not m[0].library, _file_name(m[0].name, unicode) != m[0].name)):
                name = _file_name(block.name, unicode)
                first = used.setdefault(name, block)
                if first == block or key[0] == "data" and first != key[1].data:
                    continue
                if block.library:
                    warnings.append(f"'{block.name}' and '{first.name}' have the same name in {format} files, so one of them is missing "
                                    "there. They are linked: rename them in their own file.")
                    continue
                base, number = name[:40 if name.isascii() else 13], 2
                while (new := f"{base}_{number}") in taken or new in collection:
                    number += 1
                old = block.name
                block.name = new
                renamed.append((block, old))
                taken.add(new)
                warnings.append(f"'{old}' is called '{new}' in the file: {format} would give it the same name as '{first.name}'.")
        yield
    finally:
        for block, old in reversed(renamed):
            block.name = old


# ============================================================
# Pictures
# ============================================================

def _materials(objects):
    found = [s.material for o in objects for s in o.material_slots]
    made = [o for o in objects if o.type == 'MESH' and any(m.type == 'NODES' for m in export_utils.live_modifiers(o))]
    if made:        # nodes can bring materials of other objects
        graph = bpy.context.evaluated_depsgraph_get()
        found += [m.original for o in made for m in o.evaluated_get(graph).data.materials if m]
    return list(dict.fromkeys(m for m in found if m))


def _trees(materials):
    todo, seen = [m.node_tree for m in materials if m.node_tree], set()
    while todo:
        tree = todo.pop()
        if tree in seen:
            continue
        seen.add(tree)
        yield tree
        todo += [n.node_tree for n in tree.nodes if getattr(n, "node_tree", None)]


def _picture_nodes(objects):
    """{image: nodes that show it} of still pictures."""
    found = {}
    for tree in _trees(_materials(objects)):
        for node in tree.nodes:
            image = node.image if node.bl_idname == "ShaderNodeTexImage" else None
            if image and image.source in {'FILE', 'GENERATED'}:
                found.setdefault(image, []).append(node)
    return found


def _on_disk(image):
    return bpy.path.abspath(image.filepath, library=image.library) if image.filepath else ""


def only_in_blender(image):
    """True if no file on the disk has the picture as it is now: packed, generated or painted on."""
    if image.source == 'GENERATED' or image.packed_file or image.is_dirty:
        return True
    return not os.path.isfile(_on_disk(image)) and image.has_data and image.size[0] > 0


_KINDS = ((b"\x89PNG", ".png"), (b"\xff\xd8\xff", ".jpg"), (b"\x76\x2f\x31\x01", ".exr"), (b"#?R", ".hdr"), (b"DDS ", ".dds"),
          (b"BM", ".bmp"), (b"II*\0", ".tif"), (b"MM\0*", ".tif"), (b"RIFF", ".webp"))


def _write_picture(image, folder, stem):
    """Write the picture as it is now to folder; returns the path, or None when it has no pixels. The image stays as it is."""
    if image.packed_file and not image.is_dirty:
        data = image.packed_file.data
        ext = next((e for start, e in _KINDS if data.startswith(start)), os.path.splitext(image.filepath)[1] or ".tga")
        path = os.path.join(folder, stem + ext)
        with open(path, "wb") as f:
            f.write(data)
        return path
    width, height = image.size
    if not width or not height:
        return None
    channels = image.channels
    pixels = np.empty(width * height * channels, np.float32)
    image.pixels.foreach_get(pixels)
    full = np.ones((width * height, 4), np.float32)
    pixels = pixels.reshape(-1, channels)
    if channels < 3:
        full[:, :3] = pixels[:, :1]
    else:
        full[:, :channels] = pixels
    copy = bpy.data.images.new("Export_Picture", width, height, alpha=bool((full[:, 3] < 1).any()), float_buffer=image.is_float)
    try:
        copy.colorspace_settings.name = image.colorspace_settings.name
        copy.pixels.foreach_set(full.ravel())
        path = os.path.join(folder, stem + (".exr" if image.is_float else ".png"))
        copy.filepath_raw = path
        copy.file_format = 'OPEN_EXR' if image.is_float else 'PNG'
        copy.save()
    finally:
        bpy.data.images.remove(copy)
    return path


@contextlib.contextmanager
def _shown_from(nodes, files):
    """Let the nodes show the files instead of their images. files: {image: path}"""
    stand_ins, changed = [], []
    try:
        for image, path in files.items():
            new = bpy.data.images.load(path)
            stand_ins.append((image, new, image.name))
            new.colorspace_settings.name = image.colorspace_settings.name
            new.alpha_mode = image.alpha_mode
            if not image.library:
                name = image.name
                image.name = "Export_Original"
                new.name = name
            for node in nodes[image]:
                changed.append((node, image))
                node.image = new
        yield
    finally:
        for node, image in changed:
            node.image = image
        for image, new, name in reversed(stand_ins):
            bpy.data.images.remove(new)
            if not image.library:
                image.name = name


def _stem(image):
    name = os.path.basename(image.filepath.replace("\\", "/")) if image.filepath else image.name
    name = re.sub(r"\.(png|jpe?g|tga|exr|hdr|tiff?|bmp|webp|dds)$", "", name, flags=re.IGNORECASE)
    return re.sub(r'[<>:"/\\|?*%#\x00-\x1f\s]', "_", name).strip("._")[:60] or "image"


def _free_name(path, folder, taken, own=()):
    """A name for the file at path in folder: its own, or a numbered one when another picture has that. taken: {name: path}

    own: names in the folder that may be replaced.
    """
    stem, ext = os.path.splitext(os.path.basename(path))
    number, name = 1, stem + ext
    while True:
        there = [p for p in (taken.get(name.casefold()), None if name in own else os.path.join(folder, name)) if p and os.path.lexists(p)]
        if all(os.path.exists(p) and _same_file(p, path) for p in there):       # not a link to nothing: a copy would make its target
            taken[name.casefold()] = path
            return name
        number += 1
        name = f"{stem}_{number}{ext}"


def _same_file(a, b):
    return os.path.samefile(a, b) or filecmp.cmp(a, b, shallow=False)


@contextlib.contextmanager
def pictures(format, objects, path, warnings):
    """Files for the pictures that the exporter would lose. Yields options for the exporter."""
    nodes = _picture_nodes(objects) if format in ("FBX", "OBJ") or format == "USD" and not path.lower().endswith(".usdz") else {}
    lost = [image for image in nodes if only_in_blender(image)]
    if not lost and (format != "USD" or not nodes):
        yield {}
        return
    folder = os.path.dirname(path)
    with tempfile.TemporaryDirectory() as temp:
        def written(image, place):
            os.makedirs(place)
            return _write_picture(image, place, _stem(image))
        files = {image: file for i, image in enumerate(lost) if (file := written(image, os.path.join(temp, str(i))))}
        if format == "FBX":     # all pictures go into the file, and it tells them apart by their file names
            taken, place = {}, os.path.join(temp, "names")
            os.makedirs(place)
            for image in [i for i in nodes if i not in files] + list(files):
                file = files.get(image) or _on_disk(image)
                if os.path.isfile(file) and (name := _free_name(file, place, taken)) != os.path.basename(file):
                    files[image] = shutil.copyfile(file, os.path.join(place, name))
            with _shown_from(nodes, files):
                yield {"path_mode": 'COPY', "embed_textures": True} if files else {}
            return
        if format == "OBJ":     # the .mtl file names them, so they go next to it
            taken, made, renamed, saved, own = {}, [], [], [], _own_pictures(path)
            try:
                for image, file in files.items():
                    name = _free_name(file, folder, taken, own)
                    target = os.path.join(folder, name)
                    if name != os.path.basename(file):
                        renamed.append((os.path.basename(file), name))
                    if not os.path.exists(target):
                        made.append(target)
                        shutil.copyfile(file, target)
                    elif not _same_file(file, target):
                        saved.append((shutil.copyfile(target, os.path.join(temp, f"old{len(saved)}")), target))
                        shutil.copyfile(file, target)
                    files[image] = target
                with _shown_from(nodes, files):
                    yield {}
            except BaseException:
                _remove(made)
                for old, target in saved:
                    shutil.copyfile(old, target)
                raise
            try:
                with open(os.path.splitext(path)[0] + ".mtl", encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                text = ""
            _remove([p for p in made if os.path.basename(p) not in text])
            _tell_renamed([(old, new) for old, new in renamed if new in text], folder, warnings)
            return
        # Blender copies the pictures to textures/, and keeps what has the same name there: another picture, or an old one
        place, taken, swap, renamed = os.path.join(folder, "textures"), {}, {}, []
        for i, image in enumerate(sorted(nodes, key=lambda im: im in files)):
            file = files.get(image) or _on_disk(image)
            if not os.path.isfile(file):
                continue
            name = _free_name(file, place, taken)
            if name != os.path.basename(file):
                other = os.path.join(temp, f"n{i}")
                os.makedirs(other)
                renamed.append((os.path.basename(file), name))
                file = shutil.copyfile(file, os.path.join(other, name))
            elif image not in files:
                continue
            swap[image] = file
        with _shown_from(nodes, swap):
            yield {}
        _tell_renamed([(old, new) for old, new in renamed if os.path.exists(os.path.join(place, new))], place, warnings)


_MTL_OPTION = re.compile(r"-(?:[ost](?:\s+[-+.\deE]+){1,3}|mm\s+\S+\s+\S+|[a-z]+\s+\S+)\s+", re.IGNORECASE)


def _mtl_pictures(path, there):
    """Names of the pictures next to a .mtl file that it uses. Not of those in other folders. there: {name in small letters: names}"""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [line.split(None, 1) for line in f]
    except OSError:
        return set()
    folder, names = os.path.dirname(path), set()
    kinds = {"norm", "bump", "disp", "decal", "refl"}
    for file in (line[1].strip() for line in lines if len(line) > 1 and (line[0].lower() in kinds or line[0].lower().startswith("map_"))):
        while option := _MTL_OPTION.match(file):
            file = file[option.end():]
        file = os.path.join(folder, file)
        place, name = os.path.split(file)
        if name.casefold() in there and os.path.isfile(file) and os.path.samefile(place, folder):
            # a disk may tell a.png from A.png, or not
            names.update(n for n in there[name.casefold()] if os.path.exists(p := os.path.join(folder, n)) and os.path.samefile(p, file))
    return names


def _own_pictures(path):
    """Pictures that only the .obj file at path uses, from the last time it was written."""
    mtl, folder, there = os.path.splitext(path)[0] + ".mtl", os.path.dirname(path), {}
    if not os.path.isfile(mtl):
        return set()
    for name in os.listdir(folder):
        there.setdefault(name.casefold(), []).append(name)
    # What is written to a link, or to a file with a second name, changes a file somewhere else
    own = {n for n in _mtl_pictures(mtl, there) if not os.path.islink(p := os.path.join(folder, n)) and os.stat(p).st_nlink == 1}
    for name in [n for names in there.values() for n in names if n.lower().endswith(".mtl")]:
        other = os.path.join(folder, name)
        if own and os.path.exists(other) and not os.path.samefile(other, mtl):
            own -= _mtl_pictures(other, there)
    shown = {os.path.normcase(os.path.realpath(_on_disk(i))) for i in bpy.data.images if i.filepath and not i.packed_file}
    return {n for n in own if os.path.normcase(os.path.realpath(os.path.join(folder, n))) not in shown}


def _remove(paths):
    for path in paths:
        with contextlib.suppress(OSError):
            os.remove(path)


def _tell_renamed(renamed, folder, warnings):
    if renamed:
        warnings.append(f"{folder} already has other pictures with these names, which stay as they are. The file uses "
                        + ", ".join(f"'{new}' instead of '{old}'" for old, new in renamed[:10]) + ".")


def _pictures_of(gltf):
    """Paths of the images that a .gltf file uses."""
    try:
        if os.path.getsize(gltf) > 100_000_000:
            return []
        with open(gltf, encoding="utf-8") as f:
            images = json.load(f).get("images", [])
        uris = [i["uri"] for i in images if isinstance(i.get("uri"), str) and not i["uri"].startswith("data:")]
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return []
    return [os.path.normcase(os.path.realpath(os.path.join(os.path.dirname(gltf), urllib.parse.unquote(u)))) for u in uris]


def place_gltf(source, target, warnings):
    """Move source (a .gltf alone with its files in a folder) to target. Pictures of others are not replaced."""
    temp, folder = os.path.dirname(source), os.path.dirname(target)
    with open(source, encoding="utf-8") as f:
        data = json.load(f)
    # A first try can have left files here that this one does not use
    used = {urllib.parse.unquote(i["uri"]) for kind in ("images", "buffers") for i in data.get(kind, []) if "uri" in i}
    others = [n for n in os.listdir(temp) if n in used]
    uris = {urllib.parse.unquote(i["uri"]): i for i in data.get("images", []) if "uri" in i and not i["uri"].startswith("data:")}
    own = set(_pictures_of(target))
    for name in os.listdir(folder) if own else ():
        path = os.path.join(folder, name)
        if name.lower().endswith(".gltf") and os.path.normcase(os.path.realpath(path)) != os.path.normcase(os.path.realpath(target)):
            own -= set(_pictures_of(path))

    def taken(place):
        return [n for n in uris if n in others and os.path.exists(p := os.path.join(place, n))
                and not _same_file(p, os.path.join(temp, n)) and os.path.normcase(os.path.realpath(p)) not in own]
    place, conflict = folder, taken(folder)
    if conflict:
        base = os.path.splitext(os.path.basename(target))[0] + "_textures"
        number, sub = 1, base
        while taken(os.path.join(folder, sub)) or os.path.isfile(os.path.join(folder, sub)):
            number += 1
            sub = f"{base}_{number}"
        place = os.path.join(folder, sub)
        for name, image in uris.items():
            image["uri"] = urllib.parse.quote(f"{sub}/{name}")
        with open(source, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, ensure_ascii=False)
        warnings.append(f"{folder} already has other pictures named {_names(conflict)}, which stay as they are. The pictures of this file "
                        f"are in the folder {sub}.")
    moves = [(os.path.join(temp, n), os.path.join(place if n in uris else folder, n)) for n in others] + [(source, target)]
    for old, new in moves:
        if os.path.exists(new):
            with open(new, "r+b"):      # refuses what may not be written, before anything is replaced
                pass
            shutil.copymode(new, old)
    os.makedirs(place, exist_ok=True)
    for old, new in moves:
        os.replace(old, new)


# ============================================================
# Geometry Nodes instances
# ============================================================

_POINT_LIMIT = 5_000_000
_CURVES = {'CURVE', 'FONT', 'SURFACE'}


def _instance_points(owners):
    """{object: points of its instances when they are real geometry}."""
    points = dict.fromkeys(owners, 0)
    for inst in bpy.context.evaluated_depsgraph_get().object_instances:
        if inst.is_instance and inst.parent and inst.parent.original in points and inst.object.type == 'MESH':
            points[inst.parent.original] += len(inst.object.data.vertices)
    return points


_MAKES_INSTANCES = {"GeometryNodeInstanceOnPoints", "GeometryNodeGeometryToInstance", "GeometryNodeCollectionInfo", "GeometryNodeObjectInfo",
                    "GeometryNodeStringToCurves"}


def _copies_of_itself(objects, inside):
    """Those whose instances have geometry of their own. USD export writes the object itself in the place of these; instances of objects
    and collections (Object Info with As Instance, Collection Info) are right there."""
    objects, own, levels = set(objects), set(), {}
    for inst in bpy.context.evaluated_depsgraph_get().object_instances:
        if not inst.is_instance or not inst.parent:
            continue
        made, parent = inst.object.original, inst.parent.original
        if made == parent and parent in objects and (parent.type == 'MESH' or inst.matrix_world != inst.parent.matrix_world):
            own.add(parent)
        elif made in inside:        # deeper than the object itself: made by its nodes
            levels.setdefault(made, set()).add(sum(i != 0x7fffffff for i in inst.persistent_id))
    return own | {o for o, found in levels.items() if len(found) > 1}


_MAKES_FACES = {"GeometryNodeCurveToMesh", "GeometryNodeFillCurve", "GeometryNodeConvexHull", "GeometryNodeVolumeToMesh"}


def _no_armatures(real, objects, warnings):
    """Options for USD export when instances became part of a mesh with an armature: it would write that as a skin, without them."""
    def rigged(obj):
        return any(m.type == 'ARMATURE' and m.object and (m.show_viewport or m.show_render) for m in obj.modifiers)

    bent = [o.name for o in real if rigged(o)]
    if not bent:
        return {}
    others = {o for obj in objects for o in (obj, *(obj.instance_collection.all_objects if obj.instance_collection else ()))} - set(real)
    keys = any(o.type == 'MESH' and o.data.shape_keys and rigged(o) for o in others)      # with them, the armature would do nothing
    warnings.append(f"Armatures{' and shape keys' if keys else ''} are not in the file; the meshes have their deformed shape, with its motion. USD "
                    f"export cannot write the Geometry Nodes instances of {_names(bent)} together with an armature.")
    return {"export_armatures": False, **({"export_shapekeys": False} if keys else {})}


def _tell_written(texts, warnings):
    if texts:
        warnings.append(f"Geometry Nodes instances were written as part of their object: {', '.join(list(texts)[:10])}.")


def tell_copies(path, copies, warnings):
    """After a USD export: tell which instances are in the file. copies: {object: (text, faces of its data, faces with the instances)}

    USD export drops the modifiers of some meshes (shape keys, armatures). Then the file has the faces of the data only.
    """
    look, found = {o.name: o for o, (_text, own, made) in copies.items() if made != own}, {}
    try:
        from pxr import Usd, UsdGeom
        # A large text file takes longer to read than to write
        stage = look and not (path.lower().endswith(".usda") and os.path.getsize(path) > 2_000_000) and Usd.Stage.Open(path)
        for prim in stage.TraverseAll() if stage else ():
            # Blender numbers the prims of similar names itself, so only this has the name of the object
            obj = prim.IsA(UsdGeom.Mesh) and look.get(prim.GetParent().GetAttribute("userProperties:blender:object_name").Get())
            if obj:
                counts = UsdGeom.Mesh(prim).GetFaceVertexCountsAttr().Get(bpy.context.scene.frame_current)
                found.setdefault(obj, []).append(len(counts or ()))
    except Exception:       # the file is written: a check that fails must not make that an error (or a Blender without pxr)
        found = {}
    # A linked object can have the same name
    lost = [o for o, faces in found.items() if all(n == copies[o][1] for n in faces)]
    unsure = [o for o in look.values() if o not in found]
    _tell_written([text for o, (text, *_faces) in copies.items() if o not in lost and o not in unsure], warnings)
    if unsure:
        warnings.append(f"The Geometry Nodes instances of {_names(o.name for o in unsure)} should be in the file as part of their object, "
                        "but that could not be checked. Import the file to be sure.")
    if lost:
        warnings.append(f"The Geometry Nodes instances of {_names(o.name for o in lost)} are NOT in the file: USD export left them out. "
                        "Use GLB or FBX, or apply the modifiers first.")


def _without_material(objects):
    """Those with a material whose instances have none."""
    found = set()
    for inst in bpy.context.evaluated_depsgraph_get().object_instances:
        if inst.is_instance and inst.parent and inst.parent.original in objects and inst.object.type == 'MESH':
            obj = inst.parent.original
            if not len(inst.object.data.materials) and any(s.material for s in obj.material_slots):
                found.add(obj)
    return [o for o in objects if o in found]


def _has_node(tree, kinds, seen=()):
    return tree is not None and tree not in seen and any(
        n.bl_idname in kinds or _has_node(getattr(n, "node_tree", None), kinds, (*seen, tree)) for n in tree.nodes if not n.mute)


def _nodes_have(obj, kinds):
    return any(m.type == 'NODES' and _has_node(m.node_group, kinds) for m in export_utils.live_modifiers(obj))


def _drawn_as_mesh(objects, format):
    """Curves that Blender shows as a mesh, which the exporter leaves out (USD, Alembic: what nodes make) or writes two times (OBJ)."""
    curves = {o for o in objects if o.type in _CURVES}
    meshes = {i.parent.original for i in bpy.context.evaluated_depsgraph_get().object_instances
              if i.is_instance and i.parent and i.parent.original in curves and i.object.type == 'MESH' and len(i.object.data.polygons)}
    if format == "OBJ":
        return [o for o in objects if o in meshes and o.type != 'FONT']

    def solid(curve):       # these exporters write a bevel as the width of the curve
        return curve.bevel_depth or curve.extrude or curve.bevel_object or curve.dimensions == '2D' and curve.fill_mode != 'NONE'
    return [o for o in objects if o in meshes and any(m.type == 'NODES' for m in export_utils.live_modifiers(o))
            and (o.type == 'CURVE' and not solid(o.data) or _nodes_have(o, _MAKES_FACES))]


def _in_collections(objects, format):
    """Objects inside of collection instances whose nodes make what the exporter cannot write."""
    todo, seen = [o.instance_collection for o in objects if o.instance_type == 'COLLECTION' and o.instance_collection], set()
    while todo:
        collection = todo.pop()
        if collection not in seen:
            seen.add(collection)
            todo += [o.instance_collection for o in collection.all_objects if o.instance_type == 'COLLECTION' and o.instance_collection]
    return sorted({o for c in seen for o in c.all_objects if (o.type in _CURVES or o.type == 'MESH') and _nodes_have(o, _MAKES_INSTANCES)
                   or o.type in _CURVES and format in ("USD", "ABC") and _nodes_have(o, _MAKES_FACES)}, key=lambda o: o.name)


@contextlib.contextmanager
def real_instances(format, objects, apply_modifiers, warnings, usd=None):
    """Geometry Nodes instances as real geometry while the exporter runs. Yields the objects to write.

    usd: a dict that gets the "options" for USD export and the "copies" for tell_copies(), which has to be called after a USD export.

    FBX leaves instances out. USD (see _copies_of_itself()) and Alembic write the object itself in the place of each instance; Alembic
    also loses instances of objects at times. OBJ is right for meshes;
    with curves it crashes Blender.
    """
    if format not in ("FBX", "USD", "ABC", "OBJ"):
        yield objects
        return
    inside = [] if format == "FBX" and apply_modifiers is False else _in_collections(objects, format)
    curves = [o.name for o in inside if o.type != 'MESH']
    if curves and format == "OBJ":
        raise ValueError(f"Blender crashes when it writes a collection instance with {_names(curves)} to OBJ, because Geometry Nodes put instances "
                         "on these curves. Use GLB, or make the collection instance real first (bpy.ops.object.duplicates_make_real).")
    inside = [o for o in inside if o.type == 'MESH' and not o.library and not o.override_library and o not in objects] if format != "OBJ" else []
    if curves:
        warnings.append(f"What Geometry Nodes make of {_names(curves)}, inside of a collection instance, is not right in the file. Use GLB, or make "
                        "the collection instance real first (bpy.ops.object.duplicates_make_real).")
    if format == "FBX" and apply_modifiers is False:
        yield objects
        return
    layer = bpy.context.view_layer
    with contextlib.ExitStack() as stack:
        if format == "OBJ" and apply_modifiers is False:
            stack.enter_context(_unmodified([o for o in objects if o.type in _CURVES]))
        nodes = [o for o in objects if (o.type in _CURVES or o.type == 'MESH' and format != "OBJ")
                 and any(m.type == 'NODES' for m in export_utils.live_modifiers(o))]
        scope = {o: [(bpy.context.scene, layer)] for o in objects}
        counts = export_utils._instances(nodes, scope) if nodes else {}
        if format == "USD":
            own = _copies_of_itself(counts, inside)
            counts, inside = {o: n for o, n in counts.items() if o in own}, [o for o in inside if o in own]
        solid = [o for o in _drawn_as_mesh(objects, format) if o not in counts] if format != "FBX" else []
        if not counts and not inside and not solid:
            yield objects
            return
        holders = [o for o in objects if o.instance_type == 'COLLECTION'] if inside else []
        big = {o: n for o, n in _instance_points([*counts, *holders]).items() if n > _POINT_LIMIT}
        if big:
            raise ValueError(f"The Geometry Nodes instances of {_names(o.name for o in big)} would become {sum(big.values()):,} points, because "
                             f"{format} export cannot write instances. Lower their number (density, count).")
        local = [o for o in counts if not o.library and not o.override_library]
        linked = [o.name for o in counts if o not in local]
        if linked and format == "OBJ":
            raise ValueError(f"Blender crashes when it writes the Geometry Nodes instances of the curve {_names(linked)} to OBJ. It is linked from "
                             "another file: make it local, or leave it out.")
        if linked:
            warnings.append(f"Geometry Nodes instances of {_names(linked)} are not right in the file: the object is linked from another .blend "
                            "file. Make it local first.")
        kept = [o.name for o in solid if o.library or o.override_library]
        if kept:
            warnings.append(f"{_names(kept)} is linked from another .blend file, and " + (
                "OBJ export writes the faces of such a curve two times." if format == "OBJ" else
                f"{format} export writes only the curve, not the mesh that Geometry Nodes make of it.") + " Make it local first.")
            solid = [o for o in solid if o.name not in kept]
        replace = [o for o in local if o.type != 'MESH' and format != "FBX"] + solid        # these exporters write the curve itself
        if local or inside:
            told = {**{o: f"'{o.name}' ({counts[o]} instances)" for o in local}, **{o: f"'{o.name}'" for o in inside}}
            if format != "USD":
                _tell_written(told.values(), warnings)
        motion = Motion()
        frozen = [o.name for o in replace if format != "OBJ" and (motion.shape(o) or _changing(o.data))]
        if frozen:
            warnings.append(f"The shape of {_names(frozen)} does not move in the file; it is the one of the current frame. Convert to a mesh first, "
                            "or use a mesh object for the nodes.")
        stack.callback(layer.update)
        group = export_utils._realize_group()
        stack.callback(bpy.data.node_groups.remove, group)
        baked = export_utils._bake_meshes(replace, scope)
        stack.callback(bpy.data.batch_remove, list(baked.values()))
        bare = _without_material([*local, *inside]) if format in ("FBX", "USD") else []
        real = [o for o in [*local, *inside] if o not in replace]
        own = {o: (len(o.data.polygons), o.data.shape_keys) for o in real if o.type == 'MESH'}
        if format in ("FBX", "USD"):
            for obj in real:        # before the copies are joined: they can have the material that a slot of the object hides
                shown = [s.material for s in obj.material_slots]
                if shown != list(obj.data.materials):
                    stack.enter_context(_slots_as(obj, shown))
        for obj in real:
            stack.enter_context(export_utils._realized(obj, group))
        layer.update()
        if format == "USD":
            usd["options"] = _no_armatures(real, objects, warnings)
            usd["copies"] = {o: (text, 0, 0) for o, text in told.items()} if local or inside else {}
        if format != "ABC":
            graph = bpy.context.evaluated_depsgraph_get()
            made, looks, other = {}, {}, []
            for obj in real:
                made[obj], looks[obj] = _made(obj, graph)
                if format == "USD":
                    usd["copies"][obj] = told[obj], own[obj][0], len(looks[obj][1])
            bare = [o.name for o in bare if any(made[o] if o in made else baked[o].materials if o in baked else ())]
            if bare:
                warnings.append(f"The instances on {_names(bare)} have no material, so they get the one of that object in the file. "
                                "Give the instanced object a material.")
            lists = [*made.values(), *(baked[o].materials for o in replace if o in baked)]
            if format != "OBJ" and any(any(m) and not all(m) for m in map(list, lists)):      # these exporters skip empty slots
                empty = bpy.data.materials.new("Default")
                stack.callback(bpy.data.materials.remove, empty)
                for materials in lists:
                    if any(materials):
                        for i, material in enumerate(materials):
                            materials[i] = material or empty
            for obj, materials in made.items():
                keys = format == "USD" and own[obj][1]
                if keys and len(keys.key_blocks) > 1:
                    still = "; its shape does not move in the file" if motion.changing_keys(keys) else ""
                    warnings.append(f"The shape keys of '{obj.name}' are not in the file, only its shape of now{still}: USD export cannot write "
                                    "them together with the Geometry Nodes instances.")
                slots = [s.material for s in obj.material_slots]
                if materials != slots:
                    with contextlib.ExitStack() as trial:
                        trial.enter_context(_slots_as(obj, materials, bool(keys)))
                        layer.update()
                        if not export_utils._looks_other(_made(obj, bpy.context.evaluated_depsgraph_get())[1], looks[obj]):
                            stack.push(trial.pop_all())
                            continue
                    other.append(obj.name)      # its nodes ask for a material, and make something else with these slots
                if keys:
                    stack.enter_context(_slots_as(obj, slots, True))
            if other:
                warnings.append(f"Check the materials of {_names(other)} in the file: its nodes select by material, so the slots stay as they are, "
                                "and some faces can get the material of another slot. Use GLB, or apply the modifiers first.")
        moves, stays = Motion(), format == "ABC" and not hides_curves()
        stand_ins = {obj: stack.enter_context(_stand_in(obj, baked[obj], stays, moves.moves(obj)))
                     for obj in replace if obj in baked}
        layer.update()
        yield [stand_ins.get(o, o) for o in objects]


def _made(obj, graph):
    """(materials, (places of the points, material index of each face)) of the mesh that the modifiers make"""
    mesh = bpy.data.meshes.new_from_object(obj.evaluated_get(graph), depsgraph=graph)
    points, slots = np.empty(len(mesh.vertices) * 3, np.float32), np.empty(len(mesh.polygons), np.int32)
    mesh.vertices.foreach_get("co", points)
    mesh.polygons.foreach_get("material_index", slots)
    materials = list(mesh.materials)
    bpy.data.meshes.remove(mesh)
    return materials, (points, slots)


@contextlib.contextmanager
def _unmodified(objects, armatures=False):
    """Switch the modifiers off. armatures: also those, and the deforming parents."""
    shown = [m for o in objects for m in (o.modifiers if armatures else export_utils.live_modifiers(o)) if m.show_viewport]
    parents = [(o, o.parent_type) for o in objects if armatures and o.parent_type in {'ARMATURE', 'LATTICE', 'CURVE'}]
    try:
        for obj, _kind in parents:
            obj.parent_type = 'OBJECT'
        for mod in shown:
            mod.show_viewport = False
        bpy.context.view_layer.update()
        yield
    finally:
        for obj, kind in parents:
            obj.parent_type = kind
        for mod in shown:
            mod.show_viewport = True


def _path_offset(obj):
    """Where a curve with "Path Animation" has its children, seen from the curve."""
    probe = bpy.data.objects.new("Export_Probe", None)
    try:
        bpy.context.scene.collection.objects.link(probe)
        probe.parent = obj
        bpy.context.view_layer.update()
        return obj.matrix_world.inverted_safe() @ probe.matrix_world
    finally:
        bpy.data.objects.remove(probe)


def hides_curves():
    """True if Alembic export can leave a hidden curve out: Blender 4 does it only for all hidden objects at once."""
    return bpy.app.version >= (5, 0) or not any(not o.visible_get() and not o.hide_get() for o in bpy.context.view_layer.objects)


@contextlib.contextmanager
def _slots_as(obj, materials, bake_keys=False):
    """Give the object the material slots of what its nodes make: the exporters look at the slots.

    bake_keys: also its shape of now instead of the shape keys, with which USD export drops the modifiers.
    """
    data, name = obj.data, obj.data.name
    kept = getattr(obj, "active_shape_key_index", 0), obj.active_material_index, [(s.link, s.material) for s in obj.material_slots]
    if bake_keys:       # shape_key_clear() on a copy leaves a broken data-block in Blender 4
        with _unmodified([obj], armatures=True):
            graph = bpy.context.evaluated_depsgraph_get()
            copy = bpy.data.meshes.new_from_object(obj.evaluated_get(graph), preserve_all_data_layers=True, depsgraph=graph)
        for key, value in data.items():
            copy[key] = value
    else:
        copy = data.copy()
    try:
        if not data.library:
            data.name = "Export_Original"
        copy.name = name
        for i, material in enumerate(materials):
            if i < len(copy.materials):
                copy.materials[i] = material
            else:
                copy.materials.append(material)
        obj.data = copy
        for slot, material in zip(obj.material_slots, materials):
            if slot.link == 'OBJECT':
                slot.material = material
        yield
    finally:
        obj.data = data
        for slot, (link, material) in zip(obj.material_slots, kept[2]):
            slot.link = link
            if link == 'OBJECT':
                slot.material = material
        if obj.type == 'MESH':
            obj.active_shape_key_index = kept[0]
        obj.active_material_index = kept[1]
        getattr(bpy.data, "meshes" if obj.type == 'MESH' else "curves").remove(copy)
        if not data.library:
            data.name = name


@contextlib.contextmanager
def _stand_in(obj, mesh, stays, moves):
    """A mesh object in the place of a curve, which is hidden meanwhile. stays: the curve will be in the file too, so it keeps its name."""
    layer = bpy.context.view_layer
    name, view, render, hidden, selected = obj.name, obj.hide_viewport, obj.hide_render, obj.hide_get(), obj.select_get()
    data = obj.data
    if bpy.app.version < (4, 5) and not mesh.materials:       # not copied there
        for slot in obj.material_slots:
            mesh.materials.append(slot.material)
    if not any(mesh.materials):
        mesh.materials.clear()      # OBJ export makes a material of an empty slot
    for i, (slot, material, original) in enumerate(zip(obj.material_slots, list(mesh.materials), list(data.materials))):
        if slot.link == 'OBJECT' and material == original:
            mesh.materials[i] = slot.material
    animation = data.animation_data
    follow = getattr(data, "use_path", False) and animation and any(
        c.data_path == "eval_time" for c in [*_curves(data), *animation.drivers])       # children move along the curve
    children = [] if follow else [
        (c, c.matrix_parent_inverse.copy()) for c in obj.children if not c.library and not c.override_library and c.parent_type == 'OBJECT']
    offset = _path_offset(obj) if children and getattr(data, "use_path", False) else Matrix()
    stays = stays or follow
    if not stays:
        obj.name = "Export_Original"
    new = None
    try:
        new = bpy.data.objects.new(f"{name}_mesh" if stays else name, mesh)
        for collection in obj.users_collection:
            collection.objects.link(new)
        new.parent, new.parent_type, new.parent_bone = obj.parent, obj.parent_type, obj.parent_bone
        new.matrix_parent_inverse = obj.matrix_parent_inverse
        new.matrix_basis = obj.matrix_basis
        if moves:
            new.constraints.new('COPY_TRANSFORMS').target = obj
        else:
            layer.update()
            new.matrix_world = obj.matrix_world
        new.hide_viewport, new.hide_render = view, render
        for child, inverse in children:
            child.parent = new
            child.matrix_parent_inverse = offset @ inverse
        layer.update()
        new.hide_set(hidden)
        new.select_set(selected)
        obj.hide_viewport = obj.hide_render = True
        yield new
    finally:
        for child, inverse in children:
            child.parent = obj
            child.matrix_parent_inverse = inverse
        if new:
            bpy.data.objects.remove(new)
        obj.name, obj.hide_viewport, obj.hide_render = name, view, render
        layer.update()
        obj.hide_set(hidden)
        obj.select_set(selected)


# ============================================================
# Mirrored objects in PLY
# ============================================================

def _flip_group():
    """A node group that turns all faces around."""
    group = bpy.data.node_groups.new("Export_Flip", 'GeometryNodeTree')
    for in_out in ('INPUT', 'OUTPUT'):
        group.interface.new_socket("Geometry", in_out=in_out, socket_type='NodeSocketGeometry')
    start, flip, end = (group.nodes.new(t) for t in ('NodeGroupInput', 'GeometryNodeFlipFaces', 'NodeGroupOutput'))
    group.links.new(start.outputs[0], flip.inputs["Mesh"])
    group.links.new(flip.outputs["Mesh"], end.inputs[0])
    return group


@contextlib.contextmanager
def flipped_mirrors(objects, apply_modifiers, warnings):
    """PLY export keeps the order of the corners, so a negative scale turns the faces inside out. Turn them around before."""
    mirrored = [o for o in objects if o.type in {'MESH', 'CURVE', 'FONT', 'SURFACE', 'META'} and o.matrix_world.determinant() < 0]
    can = [o for o in mirrored if o.type == 'MESH' and not o.library and not o.override_library
           and bpy.app.version >= (4, 0)]
    rest = [o.name for o in mirrored if o not in can]
    if rest:
        warnings.append(f"The faces of {_names(rest)} point inward in the file: PLY export does not turn them around for a negative scale. "
                        "Convert to a mesh and apply the scale, or use another format.")
    if not can:
        yield
        return
    group, swapped = None, []
    with contextlib.ExitStack() as stack:
        try:
            if apply_modifiers is False:
                for obj in can:
                    mesh = obj.data.copy()
                    swapped.append((obj, obj.data, mesh, obj.active_shape_key_index, obj.active_material_index))
                    mesh.flip_normals()
                    obj.data = mesh
            else:
                group = _flip_group()
                for obj in can:
                    stack.enter_context(export_utils._realized(obj, group))
            bpy.context.view_layer.update()
            yield
        finally:
            stack.close()
            for obj, mesh, copy, key, slot in swapped:
                obj.data = mesh
                obj.active_shape_key_index, obj.active_material_index = key, slot
                bpy.data.meshes.remove(copy)
            if group:
                bpy.data.node_groups.remove(group)


# ============================================================
# Motion
# ============================================================

def _played(user):
    """F-curves of an action that is active or in an NLA strip."""
    if not user.action:
        return []
    if hasattr(user.action, "slots"):
        return [c for slot, curves in export_utils._curve_groups(user.action)
                if slot and user.action_slot and slot.handle == user.action_slot.handle for c in curves]
    return list(_get_fcurves(user.action))


def _curves(block):
    """F-curves that play on a data-block now, those of NLA strips included."""
    animation = getattr(block, "animation_data", None)
    return [c for user in (animation, *_strips(block)) for c in _played(user)] if animation else []


def _changes(curve):
    if curve.mute:
        return False
    values = [p.co.y for p in (curve.keyframe_points or curve.sampled_points)]
    if values and max(values) - min(values) <= 1e-6:        # the handles can make an arc between equal keys
        keys = list(curve.keyframe_points)
        values += [y for a, b in zip(keys, keys[1:]) if a.interpolation == 'BEZIER' for y in (a.handle_right.y, b.handle_left.y)]
    return bool(values) and max(values) - min(values) > 1e-6 or any(m.type in {'NOISE', 'GENERATOR', 'FNGENERATOR'} for m in curve.modifiers)


def _changing(block):
    """Those of _curves() whose value changes with time: in the curve, or because NLA strips come, go and differ."""
    found, strips = [c for c in _curves(block) if _changes(c)], _strips(block)
    values = {}
    for strip in strips:
        comes = (strip.use_animated_influence or strip.use_auto_blend or strip.blend_in or strip.blend_out or strip.extrapolation != 'HOLD'
                 or strip.blend_type != 'REPLACE')
        for curve in _played(strip):
            points = curve.keyframe_points or curve.sampled_points
            if curve.mute or not points or curve in found:
                continue
            value = points[0].co.y
            if comes or abs(values.setdefault((curve.data_path, curve.array_index), value) - value) > 1e-6:
                found.append(curve)
    return found


_OWN_PLACE = re.compile(r"(delta_)?(location|rotation_\w+|scale)|constraints\[.*")
_PLACE = re.compile(_OWN_PLACE.pattern + r"|pose\.bones\[.*")
_SIMULATIONS = {'CLOTH': "cloth", 'SOFT_BODY': "soft body", 'FLUID': "fluid", 'MESH_SEQUENCE_CACHE': "mesh cache", 'WAVE': "Wave modifier"}


class Motion:
    """What moves without own keyframes: the exporters of glTF and FBX write only keyframes."""

    def __init__(self):
        self._moves = {}
        world = bpy.context.scene.rigidbody_world
        self._rigid = world is not None and world.enabled

    def moves(self, obj):
        """True if the place of the object, or its pose, changes with time."""
        if obj not in self._moves:
            self._moves[obj] = False        # for circles
            self._moves[obj] = (any(_PLACE.fullmatch(c.data_path) for c in _changing(obj))
                                or bool(self.why(obj)) or bool(obj.parent and self.moves(obj.parent)))
        return self._moves[obj]

    def _driven(self, block, path):
        animation = getattr(block, "animation_data", None)
        return any(path.fullmatch(c.data_path) and not c.mute and self._runs(c.driver) for c in animation.drivers) if animation else False

    def _runs(self, driver):
        if driver.type == 'SCRIPTED' and re.search(r"\bframe\b", driver.expression):
            return True
        for variable in driver.variables:
            for target in variable.targets:
                if re.search(r"\bframe_(current|float)", target.data_path) or variable.type == 'CONTEXT_PROP' and "frame" in target.data_path:
                    return True
                if isinstance(target.id, bpy.types.Object) and self.moves(target.id):
                    return True
                if target.id and any(c.data_path in target.data_path for c in _changing(target.id)):
                    return True
        return False

    def carries(self, obj):
        """True if the object moves with its parent. Bones move only what hangs on them."""
        parent = obj.parent
        if not parent:
            return False
        bone = parent.pose.bones.get(obj.parent_bone) if obj.parent_type == 'BONE' and parent.pose else None
        if bone and not any(b.constraints for b in parent.pose.bones):         # with them, any bone can move this one
            chain = tuple(f'pose.bones["{bpy.utils.escape_identifier(b.name)}"]' for b in (bone, *bone.parent_recursive))
            if any(c.data_path.startswith(chain) for c in _changing(parent)) or self._driven(parent, re.compile("(" + "|".join(map(re.escape, chain)) + ").*")):
                return True
        elif obj.parent_type in {'BONE', 'ARMATURE'}:
            return self.moves(parent)
        path = parent.type == 'CURVE' and parent.data.use_path and self.runs(parent.data)
        return bool(path or any(_OWN_PLACE.fullmatch(c.data_path) for c in _changing(parent)) or self.why(parent, bones=False) or self.carries(parent))

    def runs(self, curve):
        """True if what follows the path of this curve moves along it."""
        return any(c.data_path == "eval_time" for c in _changing(curve)) or self._driven(curve, re.compile("eval_time"))

    def why(self, obj, bones=True):
        """What moves the object itself besides keyframes, or None."""
        if self._driven(obj, _PLACE if bones else _OWN_PLACE):
            return "a driver"
        for owner in (obj, *(obj.pose.bones if bones and obj.pose else ())):
            for con in owner.constraints:
                if con.mute or not con.influence:
                    continue
                targets = [getattr(con, n, None) for n in ("target", "pole_target")] + [t.target for t in getattr(con, "targets", ())]
                follows = con.type == 'FOLLOW_PATH' and con.target and con.target.data and (_changing(con.target.data) or self.runs(con.target.data))
                if con.type == 'TRANSFORM_CACHE' or follows or any(self.moves(t) for t in targets if t and t != obj):
                    return f"constraint '{con.name}'"
        if self._rigid and obj.rigid_body and obj.rigid_body.type == 'ACTIVE' and obj.rigid_body.enabled and not obj.rigid_body.kinematic:
            return "rigid body physics"
        return None

    def shape(self, obj):
        """What changes the shape with time besides shape keys and armatures, or None."""
        for mod in export_utils.live_modifiers(obj):
            if mod.type in _SIMULATIONS and not (mod.type == 'FLUID' and mod.fluid_type != 'DOMAIN'):
                return _SIMULATIONS[mod.type]
        keyed = next((c for c in _changing(obj) if c.data_path.startswith("modifiers[")), None)
        if keyed or self._driven(obj, re.compile(r"modifiers\[.*")):
            return "an animated modifier"
        return None

    def changing_keys(self, keys):
        return bool(_changing(keys)) or self._driven(keys, re.compile(".*"))

    def anything(self, objects):
        """True if any of the objects, or what they hang on, changes with time."""
        for obj in objects:
            keys = getattr(obj.data, "shape_keys", None)
            rigs = [m.object for m in obj.modifiers if m.type == 'ARMATURE' and m.object]
            if self.moves(obj) or self.shape(obj) or any(self.moves(r) for r in rigs) or keys and self.changing_keys(keys):
                return True
        return False


@contextlib.contextmanager
def moving(objects):
    """Options that make USD export write the motion, when there is any. The frame range covers the keyframes meanwhile."""
    motion, scene = Motion(), bpy.context.scene
    if not motion.anything(objects):
        yield {}
        return
    blocks = []
    for obj in objects:
        rigs = [m.object for m in obj.modifiers if m.type == 'ARMATURE' and m.object]
        for o in (obj, *rigs):
            while o:
                blocks += [o, getattr(o.data, "shape_keys", None)]
                o = o.parent
    ranges = [tuple(user.action.frame_range) if user == b.animation_data else (user.frame_start, user.frame_end)
              for b in dict.fromkeys(blocks) if b and b.animation_data
              for user in (b.animation_data, *(s for t in b.animation_data.nla_tracks if not t.mute for s in t.strips if not s.mute))
              if user.action]
    frames = scene.frame_start, scene.frame_end
    if any(motion.why(o) or motion.shape(o) for o in objects) or not ranges:
        ranges.append(frames)
    current = scene.frame_current, scene.frame_subframe
    try:
        scene.frame_start, scene.frame_end = int(min(r[0] for r in ranges)), int(np.ceil(max(r[1] for r in ranges)))
        yield {"export_animation": True}
    finally:
        scene.frame_start, scene.frame_end = frames
        if (scene.frame_current, scene.frame_subframe) != current:
            scene.frame_set(current[0], subframe=current[1])


def _strips(obj):
    animation = getattr(obj, "animation_data", None)
    return [s for t in animation.nla_tracks if not t.mute for s in t.strips if s.action and not s.mute] if animation else []


def _plain(strip):
    """The strip plays its action as it is."""
    first, last = strip.action.frame_range
    return (strip.repeat == strip.scale == 1 and not strip.use_reverse and not strip.use_animated_influence
            and not strip.use_animated_time and strip.blend_type == 'REPLACE' and not strip.blend_in and not strip.blend_out
            and abs(strip.action_frame_start - first) < 1e-3 and abs(strip.action_frame_end - last) < 1e-3)


def _material_indices(data):
    """(faces, letters or splines, the material index of each)"""
    parts = next((p for p in (getattr(data, n, None) for n in ("polygons", "body_format", "splines")) if p), ())
    indices = np.zeros(len(parts), np.int32)
    if len(parts):
        parts.foreach_get("material_index", indices)
    return parts, indices


@contextlib.contextmanager
def own_actions(objects, warnings):
    """FBX export plays every action of the file on every object where its channels exist, so a wheel gets the motion of the door too.

    While it runs, actions of objects get a channel that only their own objects have. Actions of bones stay as they are: with
    them a rig gets a clip for each. Yields options for the exporter.
    """
    animated = [o for o in objects if o.animation_data]
    guards, props, added, unsure = [], [], [], []
    for action in bpy.data.actions:
        paths = [c.data_path for c in _get_fcurves(action)]
        if not paths or any(p.startswith("pose.bones[") for p in paths) or 'OBJECT' not in export_utils._action_kinds(action):
            continue
        fits = [o for o in animated if export_utils._fits(o, action)]
        made_for = {s.name_display for s in getattr(action, "slots", ()) if s.target_id_type == 'OBJECT'}
        own = [o for o in fits if o.animation_data.action == action or any(s.action == action for t in o.animation_data.nla_tracks for s in t.strips)]
        own += [o for o in fits if o not in own and o.name in made_for]
        if len(own) == len(fits):
            continue
        if not own and len(fits) == 1 and not made_for:
            continue
        if action.library or not own and not made_for:
            unsure.append(action.name)
            continue
        guards.append((action, own))
    strips = [s for o in animated for s in _strips(o)]
    bare = [(o, _material_indices(o.data)) for o in animated if hasattr(o.data, "materials") and not o.data.library and not o.material_slots]
    twice = strips and all(_plain(s) for s in strips) and not _still(objects)
    used, names, number = {k for o in bpy.data.objects for k in o.keys()}, [], 0
    while len(names) < len(guards):
        if f"export_owner_{number}" not in used:
            names.append(f"export_owner_{number}")
        number += 1
    try:
        for name, (action, own) in zip(names, guards):
            for obj in own:
                if not obj.library:
                    obj[name] = 0.0
                    props.append((obj, name))
        for name, (action, own) in zip(names, guards):
            for curves in [c for _slot, c in export_utils._curve_groups(action) if len(c)]:
                added.append((curves, curves.new(f'["{name}"]')))
        yield {"bake_anim_use_nla_strips": False} if twice else {}      # or each is in the file two times
    finally:
        for curves, curve in added:
            curves.remove(curve)
        for obj, name in props:
            del obj[name]
        for obj, (parts, indices) in bare:      # the exporter adds an empty slot to what moves and has none
            if obj.material_slots:
                obj.data.materials.clear()      # this sets the indices to 0, and nodes can read them
                if indices.any():
                    parts.foreach_set("material_index", indices)
    if unsure:
        warnings.append(f"Action {_names(unsure)} is on every animated object in the file, because Blender does not know which one it was made for "
                        "and FBX export plays it on all that it fits. Assign it to its object, or delete it if it is not needed.")


def together_note(objects, format):
    """A sentence when things that move at the same time are in clips of their own, or None."""
    if format not in ("GLTF", "GLB", "FBX"):
        return None
    clips = {}
    for obj in objects:
        for block in (obj, getattr(obj.data, "shape_keys", None) if format != "FBX" else None):
            animation = getattr(block, "animation_data", None)
            if animation and animation.action and _changing(block):
                clips.setdefault(animation.action.name, obj.name)
    if len(clips) < 2:
        return None
    return (f"What moves at the same time is in {len(clips)} clips: " + ", ".join(f"'{a}' ({o})" for a, o in list(clips.items())[:10])
            + ". Play them together in the engine.")


def still_objects(objects, format):
    """A sentence about objects that move in Blender and not in a glTF or FBX file, or None."""
    if format not in ("GLTF", "GLB", "FBX"):
        return None
    if format == "FBX" and any(_strips(o) for o in objects):
        return None         # each strip is written with everything that moves meanwhile
    found = _still(objects)
    if not found:
        return None
    more = f" and {len(found) - 10} more" if len(found) > 10 else ""
    return (f"These move in Blender but not in the file, because {format} export writes only keyframes: {', '.join(found[:10])}{more}. "
            "Bake the motion to keyframes first (bpy.ops.nla.bake with visual_keying=True, bpy.ops.rigidbody.bake_to_keyframes); "
            "for changing shapes use USD or ABC.")


def _still(objects):
    motion, inside, found = Motion(), set(objects), []
    for obj in objects:
        why = motion.shape(obj)
        if not any(_PLACE.fullmatch(c.data_path) for c in _curves(obj)):       # else the exporter samples the whole motion
            parent = obj.parent
            why = motion.why(obj) or why or (parent and parent not in inside and motion.moves(parent)
                                             and f"its parent '{parent.name}', which is not in the file") or None
        if why:
            found.append(f"'{obj.name}' ({why})")
    return found


# ============================================================
# Materials
# ============================================================

_STORED = {     # nodes between a picture and the shader that a format can store
    "FBX": set(), "OBJ": set(),
    "USD": {"ShaderNodeSeparateColor", "ShaderNodeSeparateRGB"},
    "GLB": {"ShaderNodeSeparateColor", "ShaderNodeSeparateRGB", "ShaderNodeRGB", "ShaderNodeValue", "ShaderNodeVertexColor",
            "ShaderNodeAttribute"},
}
_STORED["GLTF"] = _STORED["GLB"]
_TESTS = {'ROUND', 'LESS_THAN', 'GREATER_THAN', 'SUBTRACT', 'MULTIPLY'}     # Math nodes for alpha clipping


def _is_stored(node, format, socket):
    kind = node.bl_idname
    if kind == "ShaderNodeTexImage" or kind in _STORED[format] or kind == "ShaderNodeNormalMap" and socket == "Normal":
        return True
    if kind == "ShaderNodeMath":
        return format in ("GLB", "GLTF") and (node.operation == 'MULTIPLY' or socket == "Alpha" and node.operation in _TESTS) or (
            format == "USD" and socket == "Alpha" and node.operation in _TESTS)
    if kind in {"ShaderNodeMix", "ShaderNodeMixRGB"}:       # a color or vertex color times the picture
        return format in ("GLB", "GLTF") and node.blend_type == 'MULTIPLY'
    return False


def changed_inputs(material, format):
    """{input of the Principled BSDF: labels of the nodes that the format cannot store}."""
    tree = material.node_tree if format in _STORED else None
    output = tree.get_output_node('ALL') if tree else None
    link = output.inputs["Surface"].links[0] if output and output.inputs["Surface"].is_linked else None
    if not link or link.from_node.bl_idname != "ShaderNodeBsdfPrincipled":
        return {}
    found = {}
    for start in link.from_node.inputs:
        stack, seen = [(start, ())], set()
        while stack:
            socket, groups = stack.pop()
            for link in socket.links:
                node = link.from_node
                if link.is_muted or (node, link.from_socket.identifier, groups) in seen:
                    continue
                seen.add((node, link.from_socket.identifier, groups))
                kind = node.bl_idname
                if kind in export_utils._PROCEDURAL:
                    continue        # procedural_inputs() tells about these
                if kind == "ShaderNodeGroup" and node.node_tree and not node.mute:
                    inner = next((n for n in node.node_tree.nodes if n.bl_idname == "NodeGroupOutput" and n.is_active_output), None)
                    stack += [(s, groups + (node,)) for s in (inner.inputs if inner else ()) if s.identifier == link.from_socket.identifier]
                elif kind == "NodeGroupInput":
                    stack += [(s, groups[:-1]) for s in (groups[-1].inputs if groups else ()) if s.identifier == link.from_socket.identifier]
                elif kind != "ShaderNodeTexImage":      # what is behind a picture is only its place
                    if kind != "NodeReroute" and not node.mute and not _is_stored(node, format, start.name):
                        found.setdefault(start.name, []).append(node.bl_label)
                    stack += [(s, groups) for s in node.inputs if s.is_linked]
    return {name: list(dict.fromkeys(labels)) for name, labels in found.items()}


def material_losses(objects, format):
    """Sentences about materials that look different in the file."""
    users, out = {}, []
    for obj in objects:
        for material in _materials([obj]):
            users.setdefault(material, []).append(obj.name)
    for material, names in users.items():
        for socket, textures in export_utils.procedural_inputs(material).items():
            out.append(f"Material '{material.name}' on {_names(names)}: '{socket}' comes from a procedural texture "
                       f"({', '.join(sorted(textures))}). {format} files cannot store it, so the exported material loses it. "
                       "Bake it to an image and connect the image instead")
        changed = changed_inputs(material, format)
        if changed:
            what = ", ".join(f"'{socket}' ({', '.join(labels)})" for socket, labels in changed.items())
            effect = "lose their picture or color" if format in ("FBX", "OBJ") else "look as without these nodes"
            out.append(f"Material '{material.name}' on {_names(names)}: {format} files cannot store the nodes before {what}, so in the file "
                       f"these inputs {effect}. Bake them to images and connect those instead")
    clear = [m.name for m in users if format == "FBX" and _transmits(m)]
    if clear:
        out.append(f"Material {_names(clear)} is opaque in the file: FBX has no transmission. Use GLB, or lower Alpha instead")
    return out


def _transmits(material):
    for node in material.node_tree.nodes if material.node_tree else ():
        if node.bl_idname == "ShaderNodeBsdfPrincipled" and node.outputs[0].is_linked:
            socket = node.inputs.get("Transmission Weight") or node.inputs.get("Transmission")
            return socket is not None and not socket.is_linked and socket.default_value > 0
    return False


# ============================================================
# Everything that is said after an export
# ============================================================

_SHAPES = {'MESH', 'CURVE', 'SURFACE', 'META', 'FONT', 'CURVES', 'VOLUME', 'POINTCLOUD', 'GPENCIL', 'GREASEPENCIL'}


def losses(format, objects, by_name, together=()):
    """Sentences about the objects in the file. together: names that the same call writes to other files."""
    out = []
    if by_name:
        inside = set(objects)
        children = [c.name for o in objects for c in o.children_recursive if c not in inside and c.name not in together]
        if children:
            out.append(f"Not in the file: {_names(dict.fromkeys(children))}, the children of these objects. Add them to object_names if they belong to it.")
        rigs = [m.object.name for o in objects for m in o.modifiers if m.type == 'ARMATURE' and m.object and m.object not in inside
                and m.object.name not in children] if format in ("GLB", "GLTF", "FBX", "USD") else []
        if rigs:
            out.append(f"Not in the file: {_names(dict.fromkeys(rigs))}, so these meshes have no skeleton and weights there. Add the armature to object_names.")
    elif format in ("GLB", "GLTF", "FBX"):
        hidden = [o.name for o in objects if o.type in _SHAPES and (o.hide_render or not o.visible_get())]
        if hidden:
            out.append(f"{_names(hidden)}: hidden in Blender, but in the file, because {format} export of a whole scene writes hidden objects too. "
                       "To leave them out, name the objects you want in export_object().")
    floor = [o.name for o in objects if re.fullmatch(r"Studio_Ground(\.\d+)?", o.name)] if not by_name else []
    if floor:
        out.append(f"{_names(floor)}, the floor of setup_studio_render(), is in the file too. To leave it out, name the objects you want in export_object().")
    unit = bpy.context.scene.unit_settings
    if abs(unit.scale_length - 1) > 1e-6 and unit.system != 'NONE' and format not in ("FBX", "DAE"):
        out.append(f"The Unit Scale of the scene is {unit.scale_length:g}, and {format} export does not use it: a length of 1 unit "
                   f"({unit.scale_length:g} m) is written as 1. A program that reads meters shows the model {1 / unit.scale_length:g} times as large.")
    out += material_losses(objects, format) if format in _STORED else []
    still = still_objects(objects, format)
    if still:
        out.append(still)
    if format in ("GLB", "GLTF", "FBX", "USD"):
        reasons = {}
        for name, reason in export_utils.lost_actions(objects, format):
            reasons.setdefault(re.sub(r"^made for '.*?', ", "", reason), []).append(name)
        out += [f"Not in the file: action {_names(names)}, {reason}." for reason, names in reasons.items()]
    return out
