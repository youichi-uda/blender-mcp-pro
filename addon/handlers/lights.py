import bpy
import mathutils
import math

from . import checks


def create_light(type="POINT", name=None, location=(0, 0, 0), rotation=(0, 0, 0),
                 energy=10.0, color=(1, 1, 1)):
    """Create a light of the given type and add it to the scene."""
    type = checks.choice("type", type, ("POINT", "SUN", "SPOT", "AREA"))
    asked = name
    if name is None:
        name = f"{type.capitalize()}_Light"
    checks.text("name", name)
    location = checks.vector("location", location)
    rotation = checks.vector("rotation", rotation)
    checks.number("energy", energy)
    color = checks.color("color", color)[:3]

    warnings = []
    light_data = bpy.data.lights.new(name=name, type=type)
    checks.assign(light_data, "energy", energy, warnings=warnings)
    checks.assign(light_data, "color", color, warnings=warnings)

    if type == "SPOT":
        light_data.spot_size = 0.785
        light_data.spot_blend = 0.15
    elif type == "AREA":
        light_data.size = 1.0

    light_obj = bpy.data.objects.new(name=name, object_data=light_data)
    light_obj.location = location
    light_obj.rotation_euler = rotation

    bpy.context.collection.objects.link(light_obj)
    warnings += [checks.differs("name", asked, light_obj.name) if asked else None, checks.seen_note(light_obj)]

    return checks.with_warnings({
        "status": "success",
        "name": light_obj.name,
        "type": type,
        "location": list(light_obj.location),
        "energy": light_data.energy,
    }, warnings)


# What set_light_property takes -> the light types that have it (None = all)
_PROPERTIES = {
    "energy": None, "color": None, "specular_factor": None, "use_shadow": None, "shadow_soft_size": None,
    "use_contact_shadow": None, "radius": ("POINT", "SPOT"), "spot_size": ("SPOT",), "spot_blend": ("SPOT",), "size": ("AREA",),
}


def set_light_property(name, property, value):
    """Set a property on a light's data block. spot_size is in radians; radius is shadow_soft_size."""
    obj = bpy.data.objects.get(name)
    if obj is None:
        return {"status": "error", "message": f"Object '{name}' not found."}
    if obj.type != 'LIGHT':
        return {"status": "error", "message": f"Object '{name}' is not a light."}

    light_data = obj.data

    if property not in _PROPERTIES:
        return {"status": "error", "message": f"Unknown light property: {property}. Use one of {', '.join(_PROPERTIES)}."}
    rna_name = "shadow_soft_size" if property == "radius" else property
    types = _PROPERTIES[property]
    if types and light_data.type not in types or not hasattr(light_data, rna_name):
        return {"status": "error", "message": f"A {light_data.type} light has no '{property}'"
                                              + (f" (only {' and '.join(types)} lights)." if types else " in this version of Blender.")}

    if property == "color":
        value = checks.color(property, value)[:3]
    elif property.startswith("use_"):
        value = checks.flag(property, value)
    else:
        checks.number(property, value, low=None if property == "energy" else 0)

    checks.editable(light_data)
    warnings = []
    actual = checks.assign(light_data, rna_name, value, property, warnings)
    if warnings and property == "spot_size":
        warnings.append(f"spot_size is the cone angle in radians, at most 3.1416 (45 degrees = 0.7854). "
                        f"It is now {math.degrees(actual):.4g} degrees.")
    if rna_name == "shadow_soft_size" and light_data.type in ("SUN", "AREA"):
        other = "the angle of the sun" if light_data.type == "SUN" else "its size"
        warnings.append(f"{property} has no effect on a {light_data.type} light: the softness of its shadows comes from {other}.")
    if property == "size" and light_data.shape in ("RECTANGLE", "ELLIPSE"):
        warnings.append(f"size is only the width of a {light_data.shape} light; its height, size_y, is {light_data.size_y:.4g}.")
    warnings.append(checks.shared_note(obj))

    return checks.with_warnings({
        "status": "success",
        "message": f"Set '{property}' to {value if checks.same(value, actual) else actual} on light '{name}'.",
    }, warnings)


def delete_light(name):
    """Delete a light object from the scene and Blender data."""
    obj = bpy.data.objects.get(name)
    if obj is None:
        return {"status": "error", "message": f"Object '{name}' not found."}
    if obj.type != 'LIGHT':
        return {"status": "error", "message": f"Object '{name}' is not a light."}

    light_data = obj.data

    # Remove from all collections
    for col in obj.users_collection:
        col.objects.unlink(obj)

    bpy.data.objects.remove(obj)
    if not light_data.users:
        bpy.data.lights.remove(light_data)

    return {
        "status": "success",
        "message": f"Light '{name}' deleted.",
    }


def list_lights():
    """Return a list of all light objects in the file."""
    bpy.context.view_layer.update()
    lights = []
    for obj in bpy.data.objects:
        if obj.type == 'LIGHT':
            lights.append({
                "name": obj.name,
                "type": obj.data.type,
                "location": list(obj.location),
                "world_location": list(obj.matrix_world.translation),
                "energy": obj.data.energy,
                "color": list(obj.data.color),
                "in_scene": bpy.context.scene.objects.get(obj.name) == obj,
            })

    return {
        "status": "success",
        "lights": lights,
        "count": len(lights),
    }


def _direction_to_rotation(direction):
    """Compute an Euler rotation so that -Z axis points along the given direction vector."""
    direction = direction.normalized()
    # Blender lights emit along their local -Z axis
    track_quat = direction.to_track_quat('-Z', 'Y')
    return track_quat.to_euler()


def create_three_point_lighting(subject_name=None, key_energy=1000, fill_energy=500,
                                rim_energy=750):
    """Create a classic three-point lighting setup aimed at a subject."""
    for label, energy in (("key_energy", key_energy), ("fill_energy", fill_energy), ("rim_energy", rim_energy)):
        checks.number(label, energy)

    # Determine subject center and size
    distance = 5.0
    warnings = []
    if subject_name:
        subject = bpy.data.objects.get(subject_name)
        if subject is None:
            return {"status": "error", "message": f"Subject object '{subject_name}' not found."}
        bpy.context.view_layer.update()
        corners = checks.world_corners(subject) or [subject.matrix_world.translation.copy()]
        low, high = ([f(c[i] for c in corners) for i in range(3)] for f in (min, max))
        center = (mathutils.Vector(low) + mathutils.Vector(high)) / 2
        radius = (mathutils.Vector(high) - center).length
        if radius * 1.5 > distance:
            distance = radius * 1.5
            warnings.append(f"The subject is large, so the lights are at a distance of {distance:.4g} instead of 5. The same "
                            f"brightness as at 5 needs {(distance / 5) ** 2:.3g} times the energy.")
    else:
        center = mathutils.Vector((0, 0, 0))

    created_lights = []

    # --- Key Light: front-right, above at ~45 degrees ---
    key_angle_h = math.radians(45)
    key_angle_v = math.radians(45)
    key_pos = center + mathutils.Vector((
        distance * math.sin(key_angle_h) * math.cos(key_angle_v),
        -distance * math.cos(key_angle_h) * math.cos(key_angle_v),
        distance * math.sin(key_angle_v),
    ))
    key_dir = center - key_pos
    key_rot = _direction_to_rotation(key_dir)

    key_result = create_light(
        type="AREA",
        name="Key_Light",
        location=tuple(key_pos),
        rotation=tuple(key_rot),
        energy=key_energy,
        color=(1, 1, 1),
    )
    created_lights.append(key_result.get("name", "Key_Light"))

    # --- Fill Light: front-left, lower angle ---
    fill_angle_h = math.radians(-45)
    fill_angle_v = math.radians(20)
    fill_pos = center + mathutils.Vector((
        distance * math.sin(fill_angle_h) * math.cos(fill_angle_v),
        -distance * math.cos(fill_angle_h) * math.cos(fill_angle_v),
        distance * math.sin(fill_angle_v),
    ))
    fill_dir = center - fill_pos
    fill_rot = _direction_to_rotation(fill_dir)

    fill_result = create_light(
        type="AREA",
        name="Fill_Light",
        location=tuple(fill_pos),
        rotation=tuple(fill_rot),
        energy=fill_energy,
        color=(1, 1, 1),
    )
    created_lights.append(fill_result.get("name", "Fill_Light"))

    # --- Rim / Back Light: behind and above the subject ---
    rim_angle_h = math.radians(180)
    rim_angle_v = math.radians(45)
    rim_pos = center + mathutils.Vector((
        distance * math.sin(rim_angle_h) * math.cos(rim_angle_v),
        -distance * math.cos(rim_angle_h) * math.cos(rim_angle_v),
        distance * math.sin(rim_angle_v),
    ))
    rim_dir = center - rim_pos
    rim_rot = _direction_to_rotation(rim_dir)

    rim_result = create_light(
        type="AREA",
        name="Rim_Light",
        location=tuple(rim_pos),
        rotation=tuple(rim_rot),
        energy=rim_energy,
        color=(1, 1, 1),
    )
    created_lights.append(rim_result.get("name", "Rim_Light"))

    for result in (key_result, fill_result, rim_result):
        warnings += result.get("warnings", [])
    return checks.with_warnings({
        "status": "success",
        "message": "Three-point lighting setup created.",
        "lights": created_lights,
        "subject": subject_name if subject_name else "origin",
    }, warnings)


HANDLERS = {
    "create_light": create_light,
    "set_light_property": set_light_property,
    "delete_light": delete_light,
    "list_lights": list_lights,
    "create_three_point_lighting": create_three_point_lighting,
}
