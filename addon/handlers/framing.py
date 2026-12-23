"""Where an object is in the world, and whether a camera sees all of it (no tool handlers of its own)."""

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

from . import checks, io_handlers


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
