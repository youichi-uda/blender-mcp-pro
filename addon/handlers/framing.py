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
