"""Blender addon handler for parametric mesh primitives using bmesh.

Provides game/architecture-ready geometry beyond basic Blender primitives.
"""

import math

import bpy
import bmesh
import mathutils

from . import checks
from .objects import for_new_object, link_new


def _check(name, location, **sizes):
    """Refuse a name, a location or sizes that make no object; returns the location."""
    checks.text("name", name)
    for label, value in sizes.items():
        checks.number(label, value, above=0)
    return [0, 0, 0] if location is None else checks.vector("location", location)


def _merge(bm):
    """Join the corners that faces have in common, without joining the corners of a small object."""
    sizes = [e.calc_length() for e in bm.edges]
    shortest = min((s for s in sizes if s > 1e-9), default=1)
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=min(0.0001, shortest / 10))


def _finalize_mesh(bm, name, location=(0, 0, 0), warnings=()):
    """Create a mesh object from a bmesh and link it to the scene."""
    warnings = list(warnings)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()

    with for_new_object(warnings):
        obj = bpy.data.objects.new(name, mesh)
        obj.location = mathutils.Vector(location)
        link_new(obj)
        for other in bpy.context.view_layer.objects:
            other.select_set(False)
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
    warnings.append(checks.differs("name", name, obj.name))

    return checks.with_warnings({
        "status": "success",
        "name": obj.name,
        "location": list(obj.location),
        "vertices": len(mesh.vertices),
        "faces": len(mesh.polygons),
    }, warnings)


def create_ramp(name="Ramp", width=2.0, depth=4.0, height=1.0, location=None):
    """Create a ramp (inclined plane) mesh.

    Args:
        name: Object name.
        width: Width (X axis).
        depth: Depth/length (Y axis).
        height: Height at the top end (Z axis).
        location: [x, y, z] position.
    """
    loc = _check(name, location, width=width, depth=depth, height=height)
    bm = bmesh.new()

    hw = width / 2
    # Bottom-left-front, bottom-right-front, top-right-back, top-left-back
    verts = [
        bm.verts.new((-hw, 0, 0)),
        bm.verts.new((hw, 0, 0)),
        bm.verts.new((hw, depth, height)),
        bm.verts.new((-hw, depth, height)),
        # Bottom face
        bm.verts.new((-hw, depth, 0)),
        bm.verts.new((hw, depth, 0)),
    ]

    # Top face (ramp surface)
    bm.faces.new([verts[0], verts[1], verts[2], verts[3]])
    # Bottom face
    bm.faces.new([verts[0], verts[4], verts[5], verts[1]])
    # Back face
    bm.faces.new([verts[3], verts[2], verts[5], verts[4]])
    # Left side
    bm.faces.new([verts[0], verts[3], verts[4]])
    # Right side
    bm.faces.new([verts[1], verts[2], verts[5]])

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    return _finalize_mesh(bm, name, loc)


def create_stairs(name="Stairs", width=2.0, step_height=0.2, step_depth=0.3,
                  step_count=10, location=None):
    """Create a staircase mesh.

    Args:
        name: Object name.
        width: Width of stairs (X axis).
        step_height: Height of each step.
        step_depth: Depth of each step.
        step_count: Number of steps.
        location: [x, y, z] position.
    """
    loc = _check(name, location, width=width)
    for label, value in (("step_height", step_height), ("step_depth", step_depth)):     # negative: downwards
        if checks.number(label, value) == 0:
            raise ValueError(f"{label} must not be 0.")
    step_count = checks.number("step_count", step_count, low=1, integer=True)
    bm = bmesh.new()

    hw = width / 2

    for i in range(step_count):
        z0 = i * step_height
        z1 = (i + 1) * step_height
        y0 = i * step_depth
        y1 = (i + 1) * step_depth

        # Step top face
        v0 = bm.verts.new((-hw, y0, z1))
        v1 = bm.verts.new((hw, y0, z1))
        v2 = bm.verts.new((hw, y1, z1))
        v3 = bm.verts.new((-hw, y1, z1))
        bm.faces.new([v0, v1, v2, v3])

        # Step front face (riser)
        v4 = bm.verts.new((-hw, y0, z0))
        v5 = bm.verts.new((hw, y0, z0))
        bm.faces.new([v4, v5, v1, v0])

    _merge(bm)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])

    return _finalize_mesh(bm, name, loc)


def create_arch(name="Arch", width=2.0, height=3.0, depth=0.5, segments=16,
                thickness=0.3, location=None):
    """Create an arch (doorway/window) mesh.

    Args:
        name: Object name.
        width: Width of the opening; the outer width is width + 2 * thickness.
        height: Height of the straight part; the curve adds width / 2, plus the thickness.
        depth: Depth/thickness along Y.
        segments: Number of segments in the curved part.
        thickness: Thickness of the arch walls.
        location: [x, y, z] position.
    """
    loc = _check(name, location, width=width, height=height, depth=depth, thickness=thickness)
    segments = checks.number("segments", segments, low=2, integer=True)
    bm = bmesh.new()

    hw = width / 2
    radius = hw

    # Generate arch profile (2D cross-section, then extrude)
    # Outer profile
    outer_verts = []
    # Left pillar bottom-left
    outer_verts.append((-hw - thickness, 0))
    # Left pillar top-left
    outer_verts.append((-hw - thickness, height))
    # Arch curve (outer)
    for i in range(segments + 1):
        angle = math.pi - (math.pi * i / segments)
        x = (radius + thickness) * math.cos(angle)
        z = height + (radius + thickness) * math.sin(angle)
        outer_verts.append((x, z))
    # Right pillar top-right
    outer_verts.append((hw + thickness, height))
    # Right pillar bottom-right
    outer_verts.append((hw + thickness, 0))

    # Inner profile (opening)
    inner_verts = []
    inner_verts.append((-hw, 0))
    inner_verts.append((-hw, height))
    for i in range(segments + 1):
        angle = math.pi - (math.pi * i / segments)
        x = radius * math.cos(angle)
        z = height + radius * math.sin(angle)
        inner_verts.append((x, z))
    inner_verts.append((hw, height))
    inner_verts.append((hw, 0))

    # Create front face vertices
    front_outer = [bm.verts.new((x, 0, z)) for x, z in outer_verts]
    front_inner = [bm.verts.new((x, 0, z)) for x, z in inner_verts]

    # Create back face vertices
    back_outer = [bm.verts.new((x, depth, z)) for x, z in outer_verts]
    back_inner = [bm.verts.new((x, depth, z)) for x, z in inner_verts]

    n = len(outer_verts)

    # Connect outer front-to-back faces
    for i in range(n - 1):
        bm.faces.new([front_outer[i], front_outer[i + 1], back_outer[i + 1], back_outer[i]])

    # Connect inner front-to-back faces
    for i in range(n - 1):
        bm.faces.new([front_inner[i], back_inner[i], back_inner[i + 1], front_inner[i + 1]])

    # Connect outer-to-inner on front
    for i in range(n - 1):
        bm.faces.new([front_outer[i], front_inner[i], front_inner[i + 1], front_outer[i + 1]])

    # Connect outer-to-inner on back
    for i in range(n - 1):
        bm.faces.new([back_outer[i], back_outer[i + 1], back_inner[i + 1], back_inner[i]])

    # Bottom face (left)
    bm.faces.new([front_outer[0], back_outer[0], back_inner[0], front_inner[0]])
    # Bottom face (right)
    bm.faces.new([front_outer[-1], front_inner[-1], back_inner[-1], back_outer[-1]])

    _merge(bm)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])

    return _finalize_mesh(bm, name, loc)


def create_pipe(name="Pipe", radius=0.5, thickness=0.05, length=4.0,
                segments=24, location=None):
    """Create a hollow pipe/tube mesh.

    Args:
        name: Object name.
        radius: Outer radius.
        thickness: Wall thickness.
        length: Length along Y axis.
        segments: Number of segments around the circumference.
        location: [x, y, z] position.
    """
    loc = _check(name, location, radius=radius, thickness=thickness, length=length)
    segments = checks.number("segments", segments, low=3, integer=True)
    warnings = []
    bm = bmesh.new()

    inner_radius = radius - thickness
    if inner_radius <= 0:
        inner_radius = min(0.001, radius / 2)
        warnings.append(f"thickness {thickness} leaves no hole in a pipe with the outer radius {radius}: "
                        f"the hole has a radius of {inner_radius} and the wall a thickness of {radius - inner_radius:g}.")

    # Create rings of vertices
    front_outer = []
    front_inner = []
    back_outer = []
    back_inner = []

    for i in range(segments):
        angle = 2 * math.pi * i / segments
        cos_a = math.cos(angle)
        sin_a = math.sin(angle)

        front_outer.append(bm.verts.new((radius * cos_a, 0, radius * sin_a)))
        front_inner.append(bm.verts.new((inner_radius * cos_a, 0, inner_radius * sin_a)))
        back_outer.append(bm.verts.new((radius * cos_a, length, radius * sin_a)))
        back_inner.append(bm.verts.new((inner_radius * cos_a, length, inner_radius * sin_a)))

    for i in range(segments):
        ni = (i + 1) % segments
        # Outer wall
        bm.faces.new([front_outer[i], front_outer[ni], back_outer[ni], back_outer[i]])
        # Inner wall
        bm.faces.new([front_inner[i], back_inner[i], back_inner[ni], front_inner[ni]])
        # Front cap
        bm.faces.new([front_outer[i], front_inner[i], front_inner[ni], front_outer[ni]])
        # Back cap
        bm.faces.new([back_outer[i], back_outer[ni], back_inner[ni], back_inner[i]])

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])

    return _finalize_mesh(bm, name, loc, warnings)


def create_wall_with_opening(name="Wall", width=5.0, height=3.0, depth=0.3,
                             opening_width=1.2, opening_height=2.2,
                             opening_offset_x=0.0, location=None):
    """Create a wall with a rectangular opening that starts at the floor.

    Args:
        name: Object name.
        width: Total wall width.
        height: Total wall height.
        depth: Wall thickness.
        opening_width: Width of the opening.
        opening_height: Height of the opening, measured from the floor.
        opening_offset_x: Horizontal offset of opening center from wall center.
        location: [x, y, z] position.
    """
    loc = _check(name, location, width=width, height=height, depth=depth,
                 opening_width=opening_width, opening_height=opening_height)
    checks.number("opening_offset_x", opening_offset_x)

    hw = width / 2
    ohw = opening_width / 2
    ox = opening_offset_x
    tiny = 1e-6 * width

    # Validate opening fits within wall
    if ox - ohw < -hw - tiny or ox + ohw > hw + tiny:
        return {"status": "error", "message": "Opening extends beyond wall boundaries"}
    if opening_height > height:
        return {"status": "error", "message": "Opening height exceeds wall height"}

    # An opening that reaches an edge of the wall leaves nothing on that side
    left = ox - ohw > -hw + tiny
    right = ox + ohw < hw - tiny
    above = opening_height < height - 1e-6 * height
    if not (left or right or above):
        return {"status": "error", "message": "The opening is as large as the wall, nothing would be left"}

    x0, x1, x2, x3 = -hw, ox - ohw, ox + ohw, hw
    z1, z2 = opening_height, height
    bm = bmesh.new()

    #  (x0,z2) ---------------- (x3,z2)
    #     |      above             |
    #     |   (x1,z1)--(x2,z1)     |
    #     |left  | opening | right |
    #  (x0,0)-(x1,0)    (x2,0)-(x3,0)
    front = []
    if left:
        front.append([(x0, 0), (x1, 0), (x1, z1), (x0, z2)])
    if right:
        front.append([(x2, 0), (x3, 0), (x3, z2), (x2, z1)])
    if above:
        front.append([(x1 if left else x0, z1), (x2 if right else x3, z1), (x3, z2), (x0, z2)])

    corners = {}

    def vert(x, y, z):
        if (x, y, z) not in corners:
            corners[x, y, z] = bm.verts.new((x, y, z))
        return corners[x, y, z]

    for quad in front:
        for y in (0, depth):
            bm.faces.new([vert(x, y, z) for x, z in quad])
        for a, b in zip(quad, quad[1:] + quad[:1]):
            if sum(a in q and b in q for q in front) == 1:      # an outer edge: front to back
                bm.faces.new([vert(a[0], 0, a[1]), vert(b[0], 0, b[1]), vert(b[0], depth, b[1]), vert(a[0], depth, a[1])])

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])

    return _finalize_mesh(bm, name, loc)


HANDLERS = {
    "create_ramp": create_ramp,
    "create_stairs": create_stairs,
    "create_arch": create_arch,
    "create_pipe": create_pipe,
    "create_wall_with_opening": create_wall_with_opening,
}
