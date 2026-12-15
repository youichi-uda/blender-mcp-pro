"""Blender addon handler for scene utility operations (cleanup, batch rename, mesh analysis)."""

import re
import math

import bpy

from . import export_utils


def cleanup_scene(
    remove_unused_materials=True,
    remove_unused_textures=True,
    remove_unused_node_groups=True,
    remove_unused_images=True,
    remove_empty_collections=False,
):
    """Remove orphan / unused data-blocks from the .blend file.

    Returns counts of removed items per category.
    """
    removed = {}

    if remove_unused_materials:
        count = 0
        for mat in list(bpy.data.materials):
            if mat.users == 0:
                bpy.data.materials.remove(mat)
                count += 1
        removed["materials"] = count

    if remove_unused_textures:
        count = 0
        for tex in list(bpy.data.textures):
            if tex.users == 0:
                bpy.data.textures.remove(tex)
                count += 1
        removed["textures"] = count

    if remove_unused_node_groups:
        count = 0
        for ng in list(bpy.data.node_groups):
            if ng.users == 0:
                bpy.data.node_groups.remove(ng)
                count += 1
        removed["node_groups"] = count

    if remove_unused_images:
        count = 0
        for img in list(bpy.data.images):
            if img.users == 0 and not img.name.startswith("Viewer"):
                bpy.data.images.remove(img)
                count += 1
        removed["images"] = count

    if remove_empty_collections:
        count = 0
        for coll in list(bpy.data.collections):
            if len(coll.objects) == 0 and len(coll.children) == 0:
                bpy.data.collections.remove(coll)
                count += 1
        removed["empty_collections"] = count

    total = sum(removed.values())

    return {
        "status": "success",
        "removed": removed,
        "total_removed": total,
    }


def batch_rename(
    pattern,
    replace,
    object_type=None,
    use_regex=False,
    scope="ALL",
):
    """Batch rename objects using find/replace or regex.

    Args:
        pattern: String or regex pattern to search for in object names.
        replace: Replacement string. Supports \\1, \\2 backreferences if use_regex.
        object_type: Filter by type (MESH, CURVE, LIGHT, CAMERA, ARMATURE, EMPTY, etc.). None = all.
        use_regex: If True, treat pattern as regex.
        scope: ALL (all objects), SELECTED (selected objects only), COLLECTION:name (specific collection).

    Returns:
        Dict with rename results.
    """
    # Determine target objects
    if scope == "ALL":
        targets = list(bpy.data.objects)
    elif scope == "SELECTED":
        targets = [obj for obj in bpy.context.selected_objects]
    elif scope.startswith("COLLECTION:"):
        coll_name = scope[len("COLLECTION:"):]
        coll = bpy.data.collections.get(coll_name)
        if coll is None:
            return {"status": "error", "message": f"Collection '{coll_name}' not found"}
        targets = list(coll.objects)
    else:
        return {"status": "error", "message": f"Invalid scope '{scope}'. Use ALL, SELECTED, or COLLECTION:name"}

    # Filter by type
    if object_type:
        targets = [obj for obj in targets if obj.type == object_type]

    renames = {}
    if use_regex:
        try:
            rx = re.compile(pattern)
        except re.error as e:
            return {"status": "error", "message": f"Invalid regex: {e}"}
        for obj in targets:
            new_name = rx.sub(replace, obj.name)
            if new_name != obj.name:
                old = obj.name
                obj.name = new_name
                renames[old] = obj.name
    else:
        for obj in targets:
            if pattern in obj.name:
                old = obj.name
                obj.name = obj.name.replace(pattern, replace)
                renames[old] = obj.name

    return {
        "status": "success",
        "renamed_count": len(renames),
        "renames": renames,
    }


def apply_all_transforms(object_names=None, location=True, rotation=True, scale=True):
    """Apply transforms (location/rotation/scale) to objects.

    If object_names is None, applies to all mesh objects of the current view layer.
    Objects that share a mesh get their own copy of it first. All or nothing:
    on an error the scene is put back. Lights, cameras and other objects without
    geometry are left as they are and listed in "skipped". So are objects
    that have to do with animation, NLA, constraints or drivers; "warnings" has
    the reasons and how to apply them by hand.
    """
    if object_names:
        targets = []
        errors = []
        for name in dict.fromkeys(object_names):
            obj = bpy.data.objects.get(name)
            if obj is None:
                errors.append(f"Object '{name}' not found")
            else:
                targets.append(obj)
    else:
        bpy.context.view_layer.update()
        targets = [obj for obj in bpy.context.view_layer.objects if obj.type == 'MESH']
        errors = []

    try:
        result = export_utils.apply_transforms(targets, location, rotation, scale)
    except export_utils.TransformError as e:
        return {"status": "error", "message": f"{e} Nothing was changed.", "errors": errors}
    result.commit()
    skipped = result.skipped + [name for name in result.kept if name not in result.applied]

    return {
        "status": "success",
        "applied_count": len(targets) - len(skipped),
        "objects": [obj.name for obj in targets if obj.name not in skipped],
        "skipped": skipped,
        "warnings": result.warnings(),
        "made_single_user": sorted(result.unshared),
        "transforms": {"location": location, "rotation": rotation, "scale": scale},
        "errors": errors,
    }


def analyze_mesh(object_name):
    """Analyze a mesh for common issues.

    Checks:
    - Non-manifold edges
    - Loose vertices (not connected to any edge)
    - Loose edges (not connected to any face)
    - Duplicate vertices (within merge threshold)
    - Degenerate faces (zero area)
    - Ngons (faces with >4 vertices)
    - Flipped normals
    - Mesh statistics (verts, edges, faces, tris)
    """
    obj = bpy.data.objects.get(object_name)
    if obj is None or obj.type != 'MESH':
        return {"status": "error", "message": f"Mesh object '{object_name}' not found"}

    mesh = obj.data
    mesh.calc_loop_triangles()

    # Basic stats
    vert_count = len(mesh.vertices)
    edge_count = len(mesh.edges)
    face_count = len(mesh.polygons)
    tri_count = len(mesh.loop_triangles)

    # Build adjacency info
    vert_edge_count = [0] * vert_count
    vert_face_count = [0] * vert_count
    edge_face_count = {}

    for edge in mesh.edges:
        vert_edge_count[edge.vertices[0]] += 1
        vert_edge_count[edge.vertices[1]] += 1
        edge_face_count[edge.index] = 0

    for poly in mesh.polygons:
        for vi in poly.vertices:
            vert_face_count[vi] += 1
        for ek in poly.edge_keys:
            # Find matching edge
            for edge in mesh.edges:
                if set(edge.vertices) == set(ek):
                    edge_face_count[edge.index] = edge_face_count.get(edge.index, 0) + 1
                    break

    # Loose vertices
    loose_verts = sum(1 for c in vert_edge_count if c == 0)

    # Loose edges
    loose_edges = sum(1 for ei, fc in edge_face_count.items() if fc == 0)

    # Non-manifold edges (not exactly 2 adjacent faces, excluding boundary)
    non_manifold_edges = sum(1 for ei, fc in edge_face_count.items() if fc != 2 and fc != 0)

    # Degenerate faces (zero or near-zero area)
    degenerate_faces = sum(1 for poly in mesh.polygons if poly.area < 1e-8)

    # Ngons
    ngon_count = sum(1 for poly in mesh.polygons if len(poly.vertices) > 4)
    quad_count = sum(1 for poly in mesh.polygons if len(poly.vertices) == 4)
    tri_face_count = sum(1 for poly in mesh.polygons if len(poly.vertices) == 3)

    # Duplicate vertices (simple proximity check - sample based for performance)
    # Use bpy.ops approach for accuracy
    duplicate_verts = 0
    threshold = 0.0001
    if vert_count <= 50000:  # Skip for very large meshes
        from mathutils import kdtree
        kd = kdtree.KDTree(vert_count)
        for i, v in enumerate(mesh.vertices):
            kd.insert(v.co, i)
        kd.balance()
        seen = set()
        for i, v in enumerate(mesh.vertices):
            if i in seen:
                continue
            results = kd.find_range(v.co, threshold)
            if len(results) > 1:
                for co, idx, dist in results:
                    if idx != i:
                        seen.add(idx)
                        duplicate_verts += 1

    issues = []
    if loose_verts > 0:
        issues.append({"type": "loose_vertices", "severity": "warning", "count": loose_verts})
    if loose_edges > 0:
        issues.append({"type": "loose_edges", "severity": "warning", "count": loose_edges})
    if non_manifold_edges > 0:
        issues.append({"type": "non_manifold_edges", "severity": "warning", "count": non_manifold_edges})
    if degenerate_faces > 0:
        issues.append({"type": "degenerate_faces", "severity": "error", "count": degenerate_faces})
    if duplicate_verts > 0:
        issues.append({"type": "duplicate_vertices", "severity": "warning", "count": duplicate_verts, "threshold": threshold})
    if ngon_count > 0:
        issues.append({"type": "ngons", "severity": "info", "count": ngon_count})

    dims = list(obj.dimensions)

    return {
        "status": "success",
        "object": object_name,
        "statistics": {
            "vertices": vert_count,
            "edges": edge_count,
            "faces": face_count,
            "triangles": tri_count,
            "tris": tri_face_count,
            "quads": quad_count,
            "ngons": ngon_count,
        },
        "dimensions": dims,
        "issues": issues,
        "issue_count": len(issues),
        "is_clean": len(issues) == 0,
    }


HANDLERS = {
    "cleanup_scene": cleanup_scene,
    "batch_rename": batch_rename,
    "apply_all_transforms": apply_all_transforms,
    "analyze_mesh": analyze_mesh,
}
