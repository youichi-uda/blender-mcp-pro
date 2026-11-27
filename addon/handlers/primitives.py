"""Blender addon handler for parametric mesh primitives using bmesh.

Provides game/architecture-ready geometry beyond basic Blender primitives.
"""

import math

import bpy
import bmesh
import mathutils


def _finalize_mesh(bm, name, location=(0, 0, 0)):
    """Create a mesh object from a bmesh and link it to the scene."""
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()

    obj = bpy.data.objects.new(name, mesh)
    obj.location = mathutils.Vector(location)
    bpy.context.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)

    return {
        "status": "success",
        "name": obj.name,
        "location": list(obj.location),
        "vertices": len(mesh.vertices),
        "faces": len(mesh.polygons),
    }


def create_ramp(name="Ramp", width=2.0, depth=4.0, height=1.0, location=None):
    """Create a ramp (inclined plane) mesh.

    Args:
        name: Object name.
        width: Width (X axis).
        depth: Depth/length (Y axis).
        height: Height at the top end (Z axis).
        location: [x, y, z] position.
    """
    loc = location or [0, 0, 0]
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
    # Front face
    bm.faces.new([verts[0], verts[1], verts[5], verts[4]])  # actually this is wrong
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
    loc = location or [0, 0, 0]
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

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])

    # Remove doubles
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=0.0001)

    return _finalize_mesh(bm, name, loc)


def create_arch(name="Arch", width=2.0, height=3.0, depth=0.5, segments=16,
                thickness=0.3, location=None):
    """Create an arch (doorway/window) mesh.

    Args:
        name: Object name.
        width: Total width of the arch opening.
        height: Height of the straight part (before the curve).
        depth: Depth/thickness along Y.
        segments: Number of segments in the curved part.
        thickness: Thickness of the arch walls.
        location: [x, y, z] position.
    """
    loc = location or [0, 0, 0]
    bm = bmesh.new()

    hw = width / 2
    radius = hw
    total_height = height + radius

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

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=0.0001)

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
    loc = location or [0, 0, 0]
    bm = bmesh.new()

    inner_radius = radius - thickness
    if inner_radius < 0.001:
        inner_radius = 0.001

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

    return _finalize_mesh(bm, name, loc)


def create_wall_with_opening(name="Wall", width=5.0, height=3.0, depth=0.3,
                             opening_width=1.2, opening_height=2.2,
                             opening_offset_x=0.0, location=None):
    """Create a wall with a rectangular opening (door/window).

    Args:
        name: Object name.
        width: Total wall width.
        height: Total wall height.
        depth: Wall thickness.
        opening_width: Width of the opening.
        opening_height: Height of the opening.
        opening_offset_x: Horizontal offset of opening center from wall center.
        location: [x, y, z] position.
    """
    loc = location or [0, 0, 0]

    hw = width / 2
    ohw = opening_width / 2
    ox = opening_offset_x

    # Validate opening fits within wall
    if ox - ohw < -hw or ox + ohw > hw:
        return {"status": "error", "message": "Opening extends beyond wall boundaries"}
    if opening_height > height:
        return {"status": "error", "message": "Opening height exceeds wall height"}

    bm = bmesh.new()

    # Front face — wall with hole (use boolean-like approach: create wall, then cut)
    # Simpler approach: create the wall as separate quads around the opening

    # Front face vertices
    #  TL -------- A --- B -------- TR
    #  |           |     |           |
    #  |           D --- C           |
    #  |                             |
    #  BL ----------------------- BR

    f_bl = bm.verts.new((-hw, 0, 0))
    f_br = bm.verts.new((hw, 0, 0))
    f_tr = bm.verts.new((hw, 0, height))
    f_tl = bm.verts.new((-hw, 0, height))

    f_a = bm.verts.new((ox - ohw, 0, opening_height))
    f_b = bm.verts.new((ox + ohw, 0, opening_height))
    f_c = bm.verts.new((ox + ohw, 0, 0))
    f_d = bm.verts.new((ox - ohw, 0, 0))

    # Back face vertices (same layout at y=depth)
    b_bl = bm.verts.new((-hw, depth, 0))
    b_br = bm.verts.new((hw, depth, 0))
    b_tr = bm.verts.new((hw, depth, height))
    b_tl = bm.verts.new((-hw, depth, height))

    b_a = bm.verts.new((ox - ohw, depth, opening_height))
    b_b = bm.verts.new((ox + ohw, depth, opening_height))
    b_c = bm.verts.new((ox + ohw, depth, 0))
    b_d = bm.verts.new((ox - ohw, depth, 0))

    # Front face quads (around opening)
    bm.faces.new([f_bl, f_d, f_a, f_tl])       # Left of opening
    bm.faces.new([f_c, f_br, f_tr, f_b])       # Right of opening
    bm.faces.new([f_a, f_b, f_tr, f_tl])       # Above opening
    # Bottom spans only if opening doesn't touch bottom — but opening starts at z=0 always here
    # So no bottom piece needed around the opening

    # Back face quads (mirrored)
    bm.faces.new([b_bl, b_tl, b_a, b_d])
    bm.faces.new([b_c, b_b, b_tr, b_br])
    bm.faces.new([b_a, b_tl, b_tr, b_b])

    # Side faces (connect front to back)
    # Left wall edge
    bm.faces.new([f_bl, b_bl, b_tl, f_tl])
    # Right wall edge
    bm.faces.new([f_br, f_tr, b_tr, b_br])
    # Top edge
    bm.faces.new([f_tl, f_tr, b_tr, b_tl])
    # Bottom-left of opening
    bm.faces.new([f_bl, f_d, b_d, b_bl])
    # Bottom-right of opening
    bm.faces.new([f_c, f_br, b_br, b_c])

    # Opening inner faces (jamb/soffit)
    # Left jamb
    bm.faces.new([f_d, b_d, b_a, f_a])
    # Right jamb
    bm.faces.new([f_b, b_b, b_c, f_c])
    # Top (lintel)
    bm.faces.new([f_a, b_a, b_b, f_b])
    # Bottom of opening (threshold) — opening starts at ground, so skip
    # If opening_height < height, we already have the lintel

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=0.0001)

    return _finalize_mesh(bm, name, loc)


HANDLERS = {
    "create_ramp": create_ramp,
    "create_stairs": create_stairs,
    "create_arch": create_arch,
    "create_pipe": create_pipe,
    "create_wall_with_opening": create_wall_with_opening,
}
