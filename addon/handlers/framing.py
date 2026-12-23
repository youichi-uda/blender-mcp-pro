"""Where an object is in the world, and whether a camera sees all of it (no tool handlers of its own)."""

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

from . import checks, export_utils, io_handlers, render


def world_corners(obj):
    """Bounding box corners in world space. An empty or armature stands for its children."""
    bpy.context.view_layer.update()
    corners = [] if obj.type == 'ARMATURE' else checks.world_corners(obj)
    if not corners:
        corners = [corner for child in obj.children_recursive for corner in checks.world_corners(child)]
    if not corners:
        raise ValueError(f"Object '{obj.name}' has no geometry, and neither have its children.")
    return corners


def hidden_note(obj):
    """A sentence when the object does not show in renders, or None."""
    rendered = io_handlers._rendered_objects(bpy.context.view_layer.layer_collection)
    parts = [o for o in [obj, *obj.children_recursive] if o.type not in {'EMPTY', 'ARMATURE', 'LIGHT', 'CAMERA'}]
    if parts and all(o.hide_render or o not in rendered for o in parts):
        return f"'{obj.name}' is disabled in renders (hide_render, or its collection), so the pictures do not show it."
    return None


def floor_under(subject, corners):
    """The floor that carries the subject (an instance: what makes it), or None. subject None: the 2 m around the origin.

    A face that looks up (or a sheet, either way) has to be under most of the box of the subject, at its lowest point, and
    go on around it. So a part, a copy, a pedestal or the packing of the subject is none.
    """
    center, size = center_and_size(corners)
    low, slack = center.z - size.z / 2, 0.01 * max(size)
    points = [Vector((center.x + size.x * (i / 4 - 0.5) * 0.98, center.y + size.y * (j / 4 - 0.5) * 0.98, low + slack))
              for i in range(5) for j in range(5)]
    under = len(points)
    points += [Vector((center.x + i / 2 * max(size), center.y + j / 2 * max(size), low + slack))
               for i in range(-2, 3) for j in range(-2, 3) if 2 in (abs(i), abs(j))]
    own = {subject, *subject.children_recursive} if subject else set()
    rendered = io_handlers._rendered_objects(bpy.context.view_layer.layer_collection)
    hits = {}
    for inst in bpy.context.evaluated_depsgraph_get().object_instances:
        obj, maker = inst.object, (inst.parent or inst.object).original
        if obj.type != 'MESH' or maker in own or maker.hide_render or maker not in rendered or not obj.data.polygons:
            continue
        matrix = inst.matrix_world.copy()
        box = [matrix @ Vector(c) for c in obj.bound_box]
        if any(min(c[i] for c in box) > center[i] + size[i] / 2 or max(c[i] for c in box) < center[i] - size[i] / 2 for i in (0, 1)) \
                or min(c.z for c in box) > low + slack or max(c.z for c in box) < low - slack or abs(matrix.determinant()) < 1e-12:
            continue
        sheet = max(c.z for c in box) - min(c.z for c in box) < slack
        inverse = matrix.inverted()
        down = inverse.to_3x3() @ Vector((0, 0, -1))
        for i, point in enumerate(points):
            hit, place, normal, _index = obj.ray_cast(inverse @ point, down)
            up = (inverse.to_3x3().transposed() @ normal).normalized().z if hit else 0
            if hit and (matrix @ place).z >= low - slack and (abs(up) if sheet else up) > 0.9:
                hits.setdefault(maker, set()).add(i)
    floors = [o for o, seen in hits.items() if sum(i < under for i in seen) > under * 0.6
              and sum(i >= under for i in seen) > (len(points) - under) * 0.6]
    return max(floors, key=lambda o: len(hits[o]), default=None)


def _see_through(obj, face):
    """True when the camera can see something behind this face: glass, a transparent shader, or no surface at all."""
    slots, faces = obj.material_slots, getattr(obj.data, "polygons", ())
    if 0 <= face < len(faces) and len(slots):
        slots = [slots[min(faces[face].material_index, len(slots) - 1)]]
    trees = [slot.material.node_tree for slot in slots if slot.material and slot.material.node_tree]
    if any(render._glass(slot.material) for slot in slots if slot.material):
        return True
    for tree in trees:          # grows by the node groups
        for node in tree.nodes:
            alpha = node.inputs.get("Alpha") if node.type == 'BSDF_PRINCIPLED' else None
            if node.type in ('BSDF_TRANSPARENT', 'BSDF_GLASS', 'BSDF_REFRACTION') or alpha and (alpha.is_linked or alpha.default_value < 1) \
                    or node.type == 'OUTPUT_MATERIAL' and not node.inputs["Surface"].is_linked:
                return True
            if node.type == 'GROUP' and node.node_tree and node.node_tree not in trees:
                trees.append(node.node_tree)
    return False


class _Rays:
    """Rays through what the viewport shows and a render has too. The subject and the objects in *skip* are not in the way."""

    def __init__(self, skip):
        self.scene, self.skip = bpy.context.scene, skip
        bpy.context.view_layer.update()
        self.depsgraph = bpy.context.evaluated_depsgraph_get()
        self.rendered = io_handlers._rendered_objects(bpy.context.view_layer.layer_collection)
        self.makers = {}
        for inst in self.depsgraph.object_instances:
            if inst.is_instance and inst.parent:
                self.makers.setdefault(inst.object.original, inst.parent.original)

    def _shown(self, obj):
        return obj is not None and obj in self.rendered and not obj.hide_render

    def hits(self, start, end):
        """(object or what instances it, evaluated object, place, normal, face) of each surface from start to end."""
        way = end - start
        step, along = way.normalized(), 0.0
        for _ in range(100):
            left = way.length - along
            if left <= 0:
                return
            hit, place, normal, face, obj, _matrix = self.scene.ray_cast(self.depsgraph, start + step * along, step, distance=left)
            if not hit:
                return
            along = (place - start).length + max(way.length, *map(abs, place)) * 1e-5
            own = obj.original
            maker = own if self._shown(own) else self.makers.get(own)
            if self._shown(maker):
                yield maker, obj, place, normal, face


def view_note(camera, subject, corners):
    """A sentence when other objects stand between the camera and nearly all of the subject, or None."""
    center, size = center_and_size(corners)
    own = {subject, *subject.children_recursive}
    rays, eye = _Rays(own), camera.location.copy()
    near = 0.05 * max(size)         # clothes, a coat of paint: still a picture of the subject
    points = [center + Vector((x * size.x, y * size.y, z * size.z)) * 0.45 for x in (-1, 0, 1) for y in (-1, 0, 1) for z in (-1, 0, 1)]
    blocked, names = 0, {}
    for point in points:
        found = []
        start = eye + (point - eye).normalized() * camera.data.clip_start
        for maker, obj, place, _normal, face in rays.hits(start, point):
            if maker in own or all(abs(place[i] - center[i]) <= size[i] / 2 + near for i in range(3)):
                break
            if maker.visible_camera and not maker.is_shadow_catcher and not _see_through(obj, face):
                found.append(maker.name)
                break       # each further surface costs as much as the first: leaves of a tree
        blocked += bool(found)
        names.update(dict.fromkeys(found))
    if blocked < 0.9 * len(points):
        return None
    return (f"The picture shows little or nothing of '{subject.name}': between the new camera and it there is {export_utils._names(names)}. "
            "Hide what is in the way in renders (hide_render), or move the camera.")


def under_ground(center, half, height, size, skip):
    """Names of the objects that a ground of this height hides from above. size: of the subject; skip: objects not to name."""
    rays, names = _Rays(skip), {}
    deep = Vector((0, 0, max(half * 20, 1000)))
    for reach, n in ((half * 0.95, 4), (size, 2)):
        for i in range(-n, n + 1):
            for j in range(-n, n + 1):
                point = Vector((center.x + i / n * reach, center.y + j / n * reach, height))
                below = next((h for h in rays.hits(point, point - deep) if h[0] not in skip), None)
                if below is None or below[0].name in names:
                    continue
                maker, obj, place, normal, _face = below
                top = next((h for h in rays.hits(point, point + Vector((0, 0, size))) if h[0] not in skip), None)
                if normal.z < 0 and obj.dimensions.z > 0.01 * size:      # inside of something: a pedestal shows only its top
                    if not top or top[0] != maker or top[2].z - height > 0.01 * size or height - place.z < 0.06 * size:
                        continue
                elif top and top[2].z - height < 0.1 * size:        # another floor is a little higher and hides the ground here
                    continue
                names[maker.name] = True
    return list(names)


def center_and_size(corners):
    """(middle, (width, depth, height)) of the box around world space points."""
    low = Vector([min(c[i] for c in corners) for i in range(3)])
    high = Vector([max(c[i] for c in corners) for i in range(3)])
    return (low + high) / 2, high - low


def sees_all(scene, camera, corners):
    """True if every point is in the picture, at the resolution the scene has now."""
    bpy.context.view_layer.update()
    views = [world_to_camera_view(scene, camera, corner) for corner in corners]
    return all(0 <= v.x <= 1 and 0 <= v.y <= 1 and v.z > camera.data.clip_start for v in views)


def look_at(camera, place, target):
    camera.location = place
    camera.rotation_euler = (target - Vector(place)).to_track_quat('-Z', 'Y').to_euler()


def set_clipping(data, size, distance):
    """Let the camera see from just in front of it to well behind the object."""
    data.clip_start = min(data.clip_start, distance / 100)
    data.clip_end = max(data.clip_end, (distance + size) * 10)
