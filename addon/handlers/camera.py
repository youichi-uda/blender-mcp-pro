import bpy
import mathutils
import math

from . import checks


def create_camera(name=None, location=(0, 0, 5), rotation=(0, 0, 0), lens=50.0):
    """Create a camera and add it to the scene."""
    asked = name
    if name is None:
        name = "Camera"
    checks.text("name", name)
    location = checks.vector("location", location)
    rotation = checks.vector("rotation", rotation)
    checks.number("lens", lens, above=0)

    warnings = []
    cam_data = bpy.data.cameras.new(name=name)
    checks.assign(cam_data, "lens", lens, warnings=warnings)

    cam_obj = bpy.data.objects.new(name=name, object_data=cam_data)
    cam_obj.location = location
    cam_obj.rotation_euler = rotation

    bpy.context.collection.objects.link(cam_obj)
    warnings += [checks.differs("name", asked, cam_obj.name) if asked else None, checks.seen_note(cam_obj)]

    return checks.with_warnings({
        "status": "success",
        "name": cam_obj.name,
        "location": list(cam_obj.location),
        "lens": cam_data.lens,
    }, warnings)


def set_camera_lens(camera_name, lens_type=None, focal_length=None, value=None,
                    clip_start=None, clip_end=None, shift_x=None, shift_y=None,
                    sensor_width=None, dof_focus_distance=None,
                    dof_focus_object=None, dof_aperture_fstop=None):
    """Configure lens, clipping, shift, sensor, and DOF settings on a camera."""
    obj = bpy.data.objects.get(camera_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{camera_name}' not found."}
    if obj.type != 'CAMERA':
        return {"status": "error", "message": f"Object '{camera_name}' is not a camera."}

    cam = obj.data

    # Support both 'focal_length' and legacy 'value' parameter names
    focal = focal_length if focal_length is not None else value

    # Check everything before anything is changed
    if lens_type is not None:
        lens_type = checks.choice("lens_type", lens_type, ("PERSP", "ORTHO", "PANO"))
    for label, number in (("focal_length", focal), ("clip_start", clip_start), ("clip_end", clip_end),
                          ("sensor_width", sensor_width), ("dof_aperture_fstop", dof_aperture_fstop)):
        if number is not None:
            checks.number(label, number, above=0)
    for label, number in (("shift_x", shift_x), ("shift_y", shift_y)):
        if number is not None:
            checks.number(label, number)
    if dof_focus_distance is not None:
        checks.number("dof_focus_distance", dof_focus_distance, low=0)
    near = cam.clip_start if clip_start is None else clip_start
    far = cam.clip_end if clip_end is None else clip_end
    if (clip_start is not None or clip_end is not None) and near >= far:
        raise ValueError(f"clip_start ({near:g}) must be smaller than clip_end ({far:g}), or the camera sees nothing.")
    focus_obj = None
    if dof_focus_object is not None:
        focus_obj = bpy.data.objects.get(dof_focus_object)
        if focus_obj is None:
            return {"status": "error", "message": f"DOF focus object '{dof_focus_object}' not found."}
    checks.editable(cam)

    warnings = []
    if lens_type is not None:
        cam.type = lens_type
    if focal is not None:
        if cam.type == "PERSP":
            checks.assign(cam, "lens", focal, "focal_length", warnings)
        elif cam.type == "ORTHO":
            checks.assign(cam, "ortho_scale", focal, "focal_length (the orthographic scale)", warnings)
        else:
            warnings.append("focal_length is not used by a PANO camera and was not set.")

    for prop, number in (("clip_start", clip_start), ("clip_end", clip_end), ("shift_x", shift_x),
                         ("shift_y", shift_y), ("sensor_width", sensor_width)):
        if number is not None:
            checks.assign(cam, prop, number, warnings=warnings)
    if sensor_width is not None and cam.sensor_fit == "VERTICAL":
        warnings.append("The sensor fit is VERTICAL, so the picture depends on the sensor height and sensor_width has no effect.")

    # DOF settings
    if dof_focus_distance is not None or dof_focus_object is not None or dof_aperture_fstop is not None:
        cam.dof.use_dof = True

        if dof_focus_distance is not None:
            checks.assign(cam.dof, "focus_distance", dof_focus_distance, "dof_focus_distance", warnings)
        if focus_obj is not None:
            cam.dof.focus_object = focus_obj
        if dof_aperture_fstop is not None:
            checks.assign(cam.dof, "aperture_fstop", dof_aperture_fstop, "dof_aperture_fstop", warnings)
        if dof_focus_distance is not None and cam.dof.focus_object:
            warnings.append(f"The camera focuses on the object '{cam.dof.focus_object.name}', so dof_focus_distance has no effect.")
    warnings.append(checks.shared_note(obj))

    return checks.with_warnings({
        "status": "success",
        "name": camera_name,
        "type": cam.type,
        "focal_length": cam.lens,
        "ortho_scale": cam.ortho_scale,
        "clip_start": cam.clip_start,
        "clip_end": cam.clip_end,
        "shift_x": cam.shift_x,
        "shift_y": cam.shift_y,
        "sensor_width": cam.sensor_width,
        "dof_enabled": cam.dof.use_dof,
        "dof_focus_distance": cam.dof.focus_distance,
        "dof_focus_object": cam.dof.focus_object.name if cam.dof.focus_object else None,
        "dof_aperture_fstop": cam.dof.aperture_fstop,
    }, warnings)


def set_active_camera(camera_name):
    """Set the named camera as the active scene camera."""
    obj = bpy.data.objects.get(camera_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{camera_name}' not found."}
    if obj.type != 'CAMERA':
        return {"status": "error", "message": f"Object '{camera_name}' is not a camera."}

    scene = bpy.context.scene
    scene.camera = obj

    warnings = []
    if scene.objects.get(camera_name) != obj:
        warnings.append(f"'{camera_name}' is not in the scene '{scene.name}'.")
    frames = [str(m.frame) for m in scene.timeline_markers if m.camera]
    if frames:
        warnings.append(f"Timeline markers with a camera (frame {', '.join(frames[:10])}) switch the active camera "
                        "when the frame changes or an animation is rendered.")
    return checks.with_warnings({
        "status": "success",
        "message": f"'{camera_name}' is now the active camera.",
    }, warnings)


def frame_selected_objects(camera_name, object_names):
    """Position and orient a camera to frame the listed objects."""
    obj = bpy.data.objects.get(camera_name)
    if obj is None:
        return {"status": "error", "message": f"Camera '{camera_name}' not found."}
    if obj.type != 'CAMERA':
        return {"status": "error", "message": f"Object '{camera_name}' is not a camera."}

    targets = []
    for oname in object_names:
        t = bpy.data.objects.get(oname)
        if t is None:
            return {"status": "error", "message": f"Object '{oname}' not found."}
        targets.append(t)

    if not targets:
        return {"status": "error", "message": "No objects specified."}

    if obj in targets:
        return {"status": "error", "message": f"Camera '{camera_name}' cannot frame itself."}
    checks.editable(obj)

    # Combined bounding box in world space
    bpy.context.view_layer.update()
    warnings = []
    all_coords, bbox_min, bbox_max = _bounds(targets)
    center = (bbox_min + bbox_max) / 2.0
    max_extent = max(bbox_max - bbox_min)
    if max_extent < 1e-6:
        max_extent = 2.0
        warnings.append("The listed objects have no size (an empty, a light or an object without geometry): "
                        "the camera frames a space of 2 m around them.")

    # Calculate distance based on camera FOV
    cam = obj.data
    fov = 2.0 * math.atan(cam.sensor_width / (2.0 * cam.lens))
    distance = (max_extent / 2.0) / math.tan(fov / 2.0)
    distance *= 1.5  # Add padding

    # Look at the center from the front (-Y) and above; go back until everything is in the picture
    back = mathutils.Vector((0, -1, 0.5))
    distance *= back.length
    back.normalize()
    rotation = (-back).to_track_quat('-Z', 'Y')
    points = [rotation.inverted() @ (c - center) for c in all_coords]
    if cam.type != 'PANO':
        distance = _fit(cam, points, distance, warnings)
    cam_pos = center + back * distance

    scale = obj.scale.copy()
    obj.matrix_world = mathutils.Matrix.LocRotScale(cam_pos, rotation, obj.matrix_world.to_scale())
    obj.scale = scale

    # What the camera really sees, after constraints and parents
    bpy.context.view_layer.update()
    matrix = obj.matrix_world
    planned = center
    all_coords, bbox_min, bbox_max = _bounds(targets)
    center = (bbox_min + bbox_max) / 2.0
    if (center - planned).length > 1e-4 * max(1.0, distance):
        warnings.append(f"Some of the objects move along with '{camera_name}' (they are parented to it), so it cannot frame them.")
    seen = [matrix.normalized().inverted() @ c for c in all_coords]
    note = None
    if cam.dof.use_dof:
        target = cam.dof.focus_object
        focus = -(matrix.normalized().inverted() @ target.matrix_world.translation).z if target else cam.dof.focus_distance
        near, far = min(-p.z for p in seen), max(-p.z for p in seen)
        if not near * 0.95 <= focus <= far * 1.05:
            note = (f"The camera has depth of field and focuses at {focus:.4g}, but the objects are {near:.4g} to {far:.4g} away. "
                    "Set dof_focus_distance or dof_focus_object with set_camera_lens.")
    if cam.type != 'PANO' and not _in_picture(cam, seen):
        names = ", ".join(c.name for c in obj.constraints if not c.mute)
        warnings.append(f"Not all of the objects are in the picture of '{camera_name}'"
                        + (f": its constraints ({names}) move or turn it." if names else "."))
    ad = obj.animation_data
    if ad and (ad.action or ad.drivers or len(ad.nla_tracks)):
        warnings.append(f"'{camera_name}' has keyframes or drivers, which can move it away at the next frame change.")

    return checks.with_warnings({
        "status": "success",
        "camera": camera_name,
        "position": list(matrix.translation),
        "framed_objects": object_names,
        "bounding_box_center": list(center),
        **({"note": note} if note else {}),
    }, warnings)


def _bounds(targets):
    """(points, minimum, maximum) of objects in world space."""
    points = []
    for t in targets:
        points += checks.world_corners(t) or [t.matrix_world.translation.copy()]
    return (points, mathutils.Vector([min(p[i] for p in points) for i in range(3)]),
            mathutils.Vector([max(p[i] for p in points) for i in range(3)]))


def _picture(cam):
    """(left, right, bottom, top) of the picture: at a distance of 1, or the real size when orthographic."""
    corners = cam.view_frame(scene=bpy.context.scene)
    depth = 1.0 if cam.type == 'ORTHO' else -corners[0].z
    xs, ys = [c.x / depth for c in corners], [c.y / depth for c in corners]
    return min(xs), max(xs), min(ys), max(ys)


def _in_picture(cam, points):
    """True when all points (in camera space) are inside the picture and the clipping range."""
    left, right, bottom, top = _picture(cam)
    for p in points:
        depth = -p.z
        size = 1.0 if cam.type == 'ORTHO' else depth
        slack = 1e-3 * abs(size) * (right - left)
        if not (cam.clip_start <= depth <= cam.clip_end and left * size - slack <= p.x <= right * size + slack
                and bottom * size - slack <= p.y <= top * size + slack):
            return False
    return True


def _fit(cam, points, distance, warnings):
    """The distance from which all points (turned like the camera, around the center) are seen.

    Changes the orthographic scale and the clipping range of the camera when the objects need it.
    """
    left, right, bottom, top = _picture(cam)
    near, far = max(p.z for p in points), min(p.z for p in points)
    sides = [(p.x, right, p.z) for p in points] + [(-p.x, -left, p.z) for p in points] \
        + [(p.y, top, p.z) for p in points] + [(-p.y, -bottom, p.z) for p in points]
    if cam.type == 'ORTHO':
        used = max((v / limit for v, limit, _z in sides if limit > 0), default=0)
        if used > 1 or 0 < used < 0.25:
            checks.assign(cam, "ortho_scale", cam.ortho_scale * used * 1.1, warnings=warnings)
            warnings.append(f"ortho_scale was set to {cam.ortho_scale:.4g} to fit the objects.")
        distance = max(distance, near * 1.1)
    else:
        needed = max((z + v / limit for v, limit, z in sides if limit > 0), default=0)
        if needed > distance:
            distance = max(z + v / (limit * 0.95) for v, limit, z in sides if limit > 0)
    if distance - near < cam.clip_start:
        cam.clip_start = (distance - near) / 2
        warnings.append(f"clip_start was set to {cam.clip_start:.4g}: the objects are nearer than it was.")
    if distance - far > cam.clip_end:
        cam.clip_end = (distance - far) * 1.5
        warnings.append(f"clip_end was set to {cam.clip_end:.4g}: the objects are farther than it was.")
    return distance


def add_camera_track_to(camera_name, target_object):
    """Add a Track To constraint to a camera, targeting the named object."""
    obj = bpy.data.objects.get(camera_name)
    if obj is None:
        return {"status": "error", "message": f"Camera '{camera_name}' not found."}
    if obj.type != 'CAMERA':
        return {"status": "error", "message": f"Object '{camera_name}' is not a camera."}

    target = bpy.data.objects.get(target_object)
    if target is None:
        return {"status": "error", "message": f"Target object '{target_object}' not found."}

    if target == obj:
        return {"status": "error", "message": f"Camera '{camera_name}' cannot track itself."}
    checks.editable(obj)

    def all_seen():
        bpy.context.view_layer.update()
        return obj.data.type != 'PANO' and _in_picture(obj.data, [obj.matrix_world.normalized().inverted() @ c for c in _bounds([target])[0]])

    seen = all_seen()
    constraint = obj.constraints.new(type='TRACK_TO')
    constraint.target = target
    constraint.track_axis = 'TRACK_NEGATIVE_Z'
    constraint.up_axis = 'UP_Y'

    warnings = []
    tracks = [c for c in obj.constraints if c.type == 'TRACK_TO']
    if len(tracks) > 1:
        warnings.append(f"'{camera_name}' now has {len(tracks)} Track To constraints "
                        f"({', '.join(c.target.name if c.target else 'no target' for c in tracks)}); the last one decides.")
    bpy.context.view_layer.update()
    to_target = target.matrix_world.translation - obj.matrix_world.translation
    looks = obj.matrix_world.to_quaternion() @ mathutils.Vector((0, 0, -1))
    if to_target.length < 1e-6 or looks.angle(to_target) > 0.01:
        warnings.append(f"'{camera_name}' does not point at '{target_object}' now: they are at the same place, depend on each "
                        "other, or the camera is not in this view layer.")

    elif seen and not all_seen():
        warnings.append(f"All of '{target_object}' was in the picture, and now it is no longer: the camera aims at its origin, not at its middle. "
                        "Track an empty in the middle of the object instead.")

    return checks.with_warnings({
        "status": "success",
        "message": f"Track To constraint added to '{camera_name}' targeting '{target_object}'.",
        "camera": camera_name,
        "target": target_object,
    }, warnings)


def _rotation(obj):
    """The local rotation as Euler angles, also for an object in quaternion or axis-angle mode."""
    if obj.rotation_mode in ('QUATERNION', 'AXIS_ANGLE'):
        return list(obj.matrix_basis.to_euler())
    return list(obj.rotation_euler)


def list_cameras():
    """Return a list of all camera objects in the file."""
    bpy.context.view_layer.update()
    active_camera = bpy.context.scene.camera
    cameras = []

    for obj in bpy.data.objects:
        if obj.type == 'CAMERA':
            cameras.append({
                "name": obj.name,
                "type": obj.data.type,
                "location": list(obj.location),
                "rotation": _rotation(obj),
                "world_location": list(obj.matrix_world.translation),
                "focal_length": obj.data.lens,
                "is_active": (obj == active_camera),
                "in_scene": bpy.context.scene.objects.get(obj.name) == obj,
            })

    return {
        "status": "success",
        "cameras": cameras,
        "count": len(cameras),
    }


def get_camera_info(camera_name):
    """Return detailed information about a camera."""
    obj = bpy.data.objects.get(camera_name)
    if obj is None:
        return {"status": "error", "message": f"Object '{camera_name}' not found."}
    if obj.type != 'CAMERA':
        return {"status": "error", "message": f"Object '{camera_name}' is not a camera."}

    bpy.context.view_layer.update()
    cam = obj.data
    constraints_info = []
    for c in obj.constraints:
        cinfo = {"type": c.type, "name": c.name}
        if hasattr(c, "target") and c.target:
            cinfo["target"] = c.target.name
        constraints_info.append(cinfo)

    return {
        "status": "success",
        "name": obj.name,
        "type": cam.type,
        "focal_length": cam.lens,
        "ortho_scale": cam.ortho_scale,
        "clip_start": cam.clip_start,
        "clip_end": cam.clip_end,
        "sensor_width": cam.sensor_width,
        "shift_x": cam.shift_x,
        "shift_y": cam.shift_y,
        "location": list(obj.location),
        "rotation": _rotation(obj),
        "world_location": list(obj.matrix_world.translation),
        "world_rotation": list(obj.matrix_world.to_euler()),
        "dof": {
            "enabled": cam.dof.use_dof,
            "focus_distance": cam.dof.focus_distance,
            "focus_object": cam.dof.focus_object.name if cam.dof.focus_object else None,
            "aperture_fstop": cam.dof.aperture_fstop,
        },
        "constraints": constraints_info,
        "is_active": (obj == bpy.context.scene.camera),
    }


HANDLERS = {
    "create_camera": create_camera,
    "set_camera_lens": set_camera_lens,
    "set_active_camera": set_active_camera,
    "frame_selected_objects": frame_selected_objects,
    "add_camera_track_to": add_camera_track_to,
    "list_cameras": list_cameras,
    "get_camera_info": get_camera_info,
}
