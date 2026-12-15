"""Blender addon handler for scene utility operations (cleanup, batch rename, mesh analysis)."""

import re
import math

import bpy

from . import checks, export_utils
from .objects import dimensions_of


def cleanup_scene(
    remove_unused_materials=True,
    remove_unused_textures=True,
    remove_unused_node_groups=True,
    remove_unused_images=True,
    remove_empty_collections=False,
):
    """Remove orphan / unused data-blocks from the .blend file.

    Repeats until nothing is left that was used only by what it removed (a node
    group inside an unused node group, its images). Data with a fake user stays.
    Returns counts of removed items per category.
    """
    kinds = [(key, coll) for wanted, key, coll in (
        (remove_unused_materials, "materials", bpy.data.materials),
        (remove_unused_textures, "textures", bpy.data.textures),
        (remove_unused_node_groups, "node_groups", bpy.data.node_groups),
        (remove_unused_images, "images", bpy.data.images),
    ) if wanted]
    removed = {key: 0 for key, _coll in kinds}
    if remove_empty_collections:
        removed["empty_collections"] = 0

    found = True
    while found:
        found = False
        for key, coll in kinds:
            for item in list(coll):
                if item.users == 0 and not (key == "images" and item.type in {'RENDER_RESULT', 'COMPOSITING'}):
                    coll.remove(item)
                    removed[key] += 1
                    found = True
        if remove_empty_collections:
            for coll in list(bpy.data.collections):
                if not coll.objects and not coll.children and not coll.use_fake_user and not coll.library:
                    bpy.data.collections.remove(coll)
                    removed["empty_collections"] += 1
                    found = True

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
        scope: ALL (all objects of the file), SELECTED (selected objects only),
            COLLECTION:name (the objects directly in that collection).

    Returns:
        Dict with rename results.
    """
    if checks.text("pattern", pattern, allow_empty=True) == "":
        raise ValueError("pattern must not be empty: it would match between all letters.")
    checks.text("replace", replace, allow_empty=True)
    if object_type:
        object_type = checks.choice("object_type", object_type,
                                    [i.identifier for i in bpy.types.Object.bl_rna.properties["type"].enum_items])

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

    if use_regex:
        try:
            rx = re.compile(pattern)
            wanted = [(obj, rx.sub(replace, obj.name)) for obj in targets]
        except (re.error, IndexError) as e:
            return {"status": "error", "message": f"Invalid regex: {e}"}
    else:
        wanted = [(obj, obj.name.replace(pattern, replace)) for obj in targets]
    wanted = [(obj, new_name) for obj, new_name in wanted if new_name != obj.name]

    warnings = []
    linked = [obj.name for obj, _new in wanted if obj.library]
    if linked:
        warnings.append(f"Linked from another .blend file, cannot be renamed here: {', '.join(linked)}.")
        wanted = [(obj, new_name) for obj, new_name in wanted if not obj.library]
    for obj, new_name in wanted:
        if not new_name.strip():
            return {"status": "error", "message": f"'{obj.name}' would get an empty name. Nothing was renamed."}

    # First names that nobody has, so that a new name can be the old name of another object
    old_names = [obj.name for obj, _new in wanted]
    for i, (obj, _new) in enumerate(wanted):
        obj.name = f"batch_rename~{i}"
    renames = {}
    for old, (obj, new_name) in zip(old_names, wanted):
        obj.name = new_name
        renames[old] = obj.name
        warnings.append(checks.differs(f"'{old}'", new_name, obj.name))

    return checks.with_warnings({
        "status": "success",
        "renamed_count": len(renames),
        "renames": renames,
    }, warnings)


def apply_all_transforms(object_names=None, location=True, rotation=True, scale=True):
    """Apply transforms (location/rotation/scale) to objects.

    If object_names is None, applies to all mesh objects of the current view layer.
    Objects that share a mesh get their own copy of it first. All or nothing:
    on an error the scene is put back. Lights, cameras and other objects without
    geometry are left as they are and listed in "skipped". So are objects
    that have to do with animation, NLA, constraints or drivers; "warnings" has
    the reasons and how to apply them by hand.
    """
    if not (location or rotation or scale):
        return {"status": "error", "message": "Nothing to apply: location, rotation and scale are all false."}
    if object_names is not None:        # an empty list must not mean all objects
        targets = []
        errors = []
        for name in checks.unique("object_names", object_names):
            obj = bpy.data.objects.get(name)
            if obj is None:
                errors.append(f"Object '{name}' not found")
            else:
                targets.append(obj)
    else:
        bpy.context.view_layer.update()
        targets = [obj for obj in bpy.context.view_layer.objects if obj.type == 'MESH']
        errors = []
    if errors and not targets:
        return {"status": "error", "message": " ".join(errors), "errors": errors}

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
    - Non-manifold edges (not between exactly two faces; the open border of a surface counts)
    - Loose vertices (not connected to any edge)
    - Loose edges (not connected to any face)
    - Duplicate vertices (within merge threshold)
    - Degenerate faces (zero area)
    - Ngons (faces with >4 vertices)
    - Flipped normals (closed parts that are inside out, neighbours that disagree)
    - Mesh statistics (verts, edges, faces, tris)
    It looks at the mesh itself, without modifiers; only "dimensions" includes them.
    """
    obj = bpy.data.objects.get(object_name)
    if obj is None or obj.type != 'MESH':
        return {"status": "error", "message": f"Mesh object '{object_name}' not found"
                                              + (f" (it is a {obj.type})" if obj else "")}

    warnings = []
    obj.update_from_editmode()
    mesh = obj.data
    mesh.calc_loop_triangles()

    # Basic stats
    vert_count = len(mesh.vertices)
    edge_count = len(mesh.edges)
    face_count = len(mesh.polygons)
    tri_count = len(mesh.loop_triangles)

    # Build adjacency info
    vert_edge_count = [0] * vert_count
    edge_face_count = [0] * edge_count

    for edge in mesh.edges:
        vert_edge_count[edge.vertices[0]] += 1
        vert_edge_count[edge.vertices[1]] += 1
    for loop in mesh.loops:
        edge_face_count[loop.edge_index] += 1

    # Loose vertices
    loose_verts = sum(1 for c in vert_edge_count if c == 0)

    # Loose edges
    loose_edges = sum(1 for fc in edge_face_count if fc == 0)

    # Non-manifold edges (not exactly 2 adjacent faces, excluding loose edges)
    non_manifold_edges = sum(1 for fc in edge_face_count if fc != 2 and fc != 0)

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
                    if idx != i and idx not in seen:
                        seen.add(idx)
                        duplicate_verts += 1

    else:
        warnings.append(f"Duplicate vertices were not checked: the mesh has more than 50000 vertices ({vert_count}).")

    inward_faces, _faces, mixed_edges = export_utils.flipped_normals(mesh)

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
    if inward_faces > 0:
        issues.append({"type": "flipped_normals", "severity": "warning", "count": inward_faces})
    if mixed_edges > 0:
        issues.append({"type": "inconsistent_normals", "severity": "warning", "count": mixed_edges, "unit": "edges"})
    if ngon_count > 0:
        issues.append({"type": "ngons", "severity": "info", "count": ngon_count})

    dims = dimensions_of(obj)

    return checks.with_warnings({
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
    }, warnings)


HANDLERS = {
    "cleanup_scene": cleanup_scene,
    "batch_rename": batch_rename,
    "apply_all_transforms": apply_all_transforms,
    "analyze_mesh": analyze_mesh,
}
