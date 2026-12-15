"""Blender addon handler for rig diagnostics and repair operations."""

import re

import bpy
from mathutils import Matrix, Vector
from mathutils.kdtree import KDTree


def _meshes_of(armature_obj):
    """Local mesh objects that follow the armature: parented to it, or with an Armature modifier on it.

    Objects that share a mesh also share its vertex groups, so each mesh is returned once.
    """
    found = {}
    for obj in bpy.data.objects:
        if obj.type == 'MESH' and not obj.data.library and (
                obj.parent == armature_obj
                or any(m.type == 'ARMATURE' and m.object == armature_obj for m in obj.modifiers)):
            found.setdefault(obj.data, obj)
    return list(found.values())


def diagnose_rig(armature_name):
    """Run a comprehensive diagnostic on an armature and its skinned meshes.

    Checks:
    - Bone naming conventions (L/R symmetry)
    - Disconnected bone chains
    - Deform bones with missing vertex groups
    - Vertices with zero total weight
    - Vertices whose weights do not sum to 1
    - Vertices influenced by too many bones (>4)
    - Constraints with missing targets
    - Bone roll inconsistencies between symmetrical pairs
    """
    armature_obj = bpy.data.objects.get(armature_name)
    if armature_obj is None or armature_obj.type != 'ARMATURE':
        return {"status": "error", "message": f"Armature '{armature_name}' not found"}

    issues = []

    # --- Bone naming check ---
    bone_names = [b.name for b in armature_obj.data.bones]
    _L_PATTERNS = re.compile(r'([\.\-_ ])(L|Left|left|l)$|^(L|Left|left)[\.\-_ ]')
    _R_PATTERNS = re.compile(r'([\.\-_ ])(R|Right|right|r)$|^(R|Right|right)[\.\-_ ]')

    left_bones = [n for n in bone_names if _L_PATTERNS.search(n)]
    right_bones = [n for n in bone_names if _R_PATTERNS.search(n)]

    def _mirror_name(name):
        """Attempt to produce the mirror name for a bone."""
        # .L <-> .R, _L <-> _R, -L <-> -R, Left <-> Right
        for sep in ['.', '_', '-', ' ']:
            for l, r in [('L', 'R'), ('Left', 'Right'), ('left', 'right'), ('l', 'r')]:
                if name.endswith(f"{sep}{l}"):
                    return name[:-len(l)] + r
                if name.endswith(f"{sep}{r}"):
                    return name[:-len(r)] + l
                if name.startswith(f"{l}{sep}"):
                    return r + name[len(l):]
                if name.startswith(f"{r}{sep}"):
                    return l + name[len(r):]
        return None

    unpaired = []
    for name in left_bones:
        mirror = _mirror_name(name)
        if mirror and mirror not in bone_names:
            unpaired.append({"bone": name, "expected_mirror": mirror})
    for name in right_bones:
        mirror = _mirror_name(name)
        if mirror and mirror not in bone_names:
            # Avoid duplicates if L was already flagged
            if not any(u["expected_mirror"] == name for u in unpaired):
                unpaired.append({"bone": name, "expected_mirror": mirror})

    if unpaired:
        issues.append({
            "type": "unpaired_bones",
            "severity": "warning",
            "message": f"{len(unpaired)} bone(s) missing symmetrical counterpart",
            "details": unpaired,
        })

    # Non-standard naming (bones that look like they should be L/R but don't use Blender convention)
    non_standard = []
    for name in bone_names:
        lower = name.lower()
        if any(s in lower for s in ['left', 'right']) and not (name.endswith('.L') or name.endswith('.R')):
            non_standard.append(name)
    if non_standard:
        issues.append({
            "type": "non_standard_naming",
            "severity": "info",
            "message": f"{len(non_standard)} bone(s) use 'Left'/'Right' instead of '.L'/'.R'",
            "details": non_standard,
        })

    # --- Disconnected chains ---
    root_bones = [b for b in armature_obj.data.bones if b.parent is None]
    if len(root_bones) > 1:
        issues.append({
            "type": "multiple_root_bones",
            "severity": "info",
            "message": f"{len(root_bones)} root bone(s) found (common for complex rigs, but verify intent)",
            "details": [b.name for b in root_bones],
        })

    # --- Deform bone / vertex group check ---
    deform_bones = {b.name for b in armature_obj.data.bones if b.use_deform}
    skinned_meshes = [
        obj for obj in bpy.data.objects
        if obj.type == 'MESH' and obj.parent == armature_obj
        and any(m.type == 'ARMATURE' for m in obj.modifiers)
    ]

    for mesh_obj in skinned_meshes:
        vgroup_names = {vg.name for vg in mesh_obj.vertex_groups}

        # Missing vertex groups for deform bones
        missing_groups = sorted(deform_bones - vgroup_names)
        if missing_groups:
            issues.append({
                "type": "missing_vertex_groups",
                "severity": "warning",
                "message": f"Mesh '{mesh_obj.name}' missing vertex groups for {len(missing_groups)} deform bone(s)",
                "details": missing_groups[:20],  # limit output
            })

        # Extra vertex groups with no matching bone
        extra_groups = sorted(vgroup_names - {b.name for b in armature_obj.data.bones})
        if extra_groups:
            issues.append({
                "type": "extra_vertex_groups",
                "severity": "info",
                "message": f"Mesh '{mesh_obj.name}' has {len(extra_groups)} vertex group(s) with no matching bone",
                "details": extra_groups[:20],
            })

        # Zero-weight and over-influenced vertices
        zero_weight_count = 0
        over_influenced_count = 0
        bad_sums = []
        for vert in mesh_obj.data.vertices:
            total_weight = 0.0
            influence_count = 0
            for g in vert.groups:
                if g.group < len(mesh_obj.vertex_groups):
                    group_name = mesh_obj.vertex_groups[g.group].name
                    if group_name in deform_bones:
                        total_weight += g.weight
                        if g.weight > 0.001:
                            influence_count += 1
            if total_weight < 0.001:
                zero_weight_count += 1
            elif abs(total_weight - 1.0) > 0.01:
                bad_sums.append(total_weight)
            if influence_count > 4:
                over_influenced_count += 1

        if zero_weight_count > 0:
            issues.append({
                "type": "zero_weight_vertices",
                "severity": "error",
                "message": f"Mesh '{mesh_obj.name}' has {zero_weight_count} vertex(es) with zero deform weight",
                "details": {"vertex_count": zero_weight_count, "total_vertices": len(mesh_obj.data.vertices)},
            })

        if bad_sums:
            issues.append({
                "type": "unnormalized_weights",
                "severity": "warning",
                "message": f"Mesh '{mesh_obj.name}' has {len(bad_sums)} vertex(es) whose deform weights do not sum to 1 "
                           f"({min(bad_sums):.2f} to {max(bad_sums):.2f}). Run normalize_weights()",
                "details": {"vertex_count": len(bad_sums), "total_vertices": len(mesh_obj.data.vertices),
                            "min_sum": round(min(bad_sums), 4), "max_sum": round(max(bad_sums), 4)},
            })

        if over_influenced_count > 0:
            issues.append({
                "type": "over_influenced_vertices",
                "severity": "warning",
                "message": f"Mesh '{mesh_obj.name}' has {over_influenced_count} vertex(es) influenced by >4 bones (perf issue for game engines)",
                "details": {"vertex_count": over_influenced_count},
            })

    # --- Constraint issues ---
    constraint_issues = []
    bpy.context.view_layer.objects.active = armature_obj
    for pbone in armature_obj.pose.bones:
        for con in pbone.constraints:
            if hasattr(con, 'target') and con.target is None:
                constraint_issues.append({
                    "bone": pbone.name,
                    "constraint": con.name,
                    "type": con.type,
                    "issue": "missing_target",
                })
            if hasattr(con, 'subtarget') and con.target and con.subtarget:
                if con.subtarget not in con.target.data.bones:
                    constraint_issues.append({
                        "bone": pbone.name,
                        "constraint": con.name,
                        "type": con.type,
                        "issue": "missing_subtarget",
                        "subtarget": con.subtarget,
                    })

    if constraint_issues:
        issues.append({
            "type": "constraint_issues",
            "severity": "error",
            "message": f"{len(constraint_issues)} constraint(s) with missing targets",
            "details": constraint_issues,
        })

    # --- Bone roll symmetry check ---
    roll_issues = []
    bpy.context.view_layer.objects.active = armature_obj
    bpy.ops.object.mode_set(mode='EDIT')
    try:
        for ebone in armature_obj.data.edit_bones:
            mirror = _mirror_name(ebone.name)
            if mirror:
                mirror_bone = armature_obj.data.edit_bones.get(mirror)
                if mirror_bone:
                    # Symmetric bones should have opposite rolls (with some tolerance)
                    if abs(ebone.roll + mirror_bone.roll) > 0.05:
                        roll_issues.append({
                            "bone": ebone.name,
                            "roll": round(ebone.roll, 4),
                            "mirror_bone": mirror_bone.name,
                            "mirror_roll": round(mirror_bone.roll, 4),
                        })
    finally:
        bpy.ops.object.mode_set(mode='OBJECT')

    if roll_issues:
        issues.append({
            "type": "roll_asymmetry",
            "severity": "info",
            "message": f"{len(roll_issues)} bone pair(s) with asymmetric roll values",
            "details": roll_issues[:10],
        })

    # --- Summary ---
    error_count = sum(1 for i in issues if i["severity"] == "error")
    warning_count = sum(1 for i in issues if i["severity"] == "warning")
    info_count = sum(1 for i in issues if i["severity"] == "info")

    return {
        "status": "success",
        "armature": armature_name,
        "bone_count": len(bone_names),
        "deform_bone_count": len(deform_bones),
        "skinned_meshes": [m.name for m in skinned_meshes],
        "summary": {
            "errors": error_count,
            "warnings": warning_count,
            "info": info_count,
            "total_issues": len(issues),
        },
        "issues": issues,
    }


def fix_bone_names(armature_name, convention="BLENDER"):
    """Rename bones to follow Blender naming convention (.L/.R).

    Also renames matching vertex groups on skinned meshes. Blender renames
    them itself on meshes whose Armature modifier points to this rig; the
    other meshes parented to the rig are done here. Both are counted in
    vertex_groups_renamed.

    convention:
    - BLENDER: Suffix .L / .R (default)
    - UE: Prefix l_ / r_ (Unreal Engine)
    - UNITY: Suffix _L / _R
    """
    armature_obj = bpy.data.objects.get(armature_name)
    if armature_obj is None or armature_obj.type != 'ARMATURE':
        return {"status": "error", "message": f"Armature '{armature_name}' not found"}

    conventions = {
        "BLENDER": (".L", ".R"),
        "UE": ("l_", "r_"),
        "UNITY": ("_L", "_R"),
    }
    if convention not in conventions:
        return {"status": "error", "message": f"Unknown convention '{convention}'. Valid: {list(conventions.keys())}"}

    l_suffix, r_suffix = conventions[convention]
    is_prefix = convention == "UE"

    # Patterns to detect left/right in various styles
    patterns = [
        # (regex, is_left, group_to_keep)
        (re.compile(r'^(.+?)[\.\-_ ](Left|left|L|l)$'), True),
        (re.compile(r'^(.+?)[\.\-_ ](Right|right|R|r)$'), False),
        (re.compile(r'^(Left|left|L|l)[\.\-_ ](.+)$'), True),
        (re.compile(r'^(Right|right|R|r)[\.\-_ ](.+)$'), False),
    ]

    renames = {}  # old_name -> new_name
    meshes = _meshes_of(armature_obj)
    groups_before = [[vg.name for vg in obj.vertex_groups] for obj in meshes]

    bpy.context.view_layer.objects.active = armature_obj
    bpy.ops.object.mode_set(mode='EDIT')

    try:
        for ebone in armature_obj.data.edit_bones:
            name = ebone.name
            # Skip if already in target convention
            if is_prefix:
                if name.startswith(l_suffix) or name.startswith(r_suffix):
                    continue
            else:
                if name.endswith(l_suffix) or name.endswith(r_suffix):
                    continue

            for pattern, is_left in patterns:
                m = pattern.match(name)
                if m:
                    # Extract base name
                    groups = m.groups()
                    if len(groups) == 2:
                        # Determine which group is the base
                        base = groups[0] if groups[1].lower() in ('left', 'right', 'l', 'r') else groups[1]
                    else:
                        base = groups[0]

                    suffix = l_suffix if is_left else r_suffix
                    if is_prefix:
                        new_name = suffix + base
                    else:
                        new_name = base + suffix

                    if new_name != name:
                        ebone.name = new_name
                        renames[name] = ebone.name      # ".001" when the name was taken
                    break
    finally:
        bpy.ops.object.mode_set(mode='OBJECT')

    # Vertex groups: rename what Blender left alone, then count what changed
    vg_renames = {}
    if renames:
        for mesh_obj, before in zip(meshes, groups_before):
            for vg, old_name in zip(mesh_obj.vertex_groups, before):
                if vg.name == old_name and old_name in renames:
                    vg.name = renames[old_name]
            changed = sum(vg.name != old_name for vg, old_name in zip(mesh_obj.vertex_groups, before))
            if changed:
                vg_renames[mesh_obj.name] = changed

    return {
        "status": "success",
        "armature": armature_name,
        "convention": convention,
        "bones_renamed": len(renames),
        "vertex_groups_renamed": sum(vg_renames.values()),
        "vertex_groups_renamed_per_mesh": vg_renames,
        "renames": renames,
    }


def normalize_weights(object_name, armature_name=None, limit_per_vertex=4):
    """Normalize vertex weights and optionally limit influences per vertex.

    Operations performed:
    1. Remove zero-weight entries
    2. Limit to N highest-weight bones per vertex (default 4)
    3. Normalize so weights sum to 1.0

    If armature_name is provided, only deform bone groups are processed.
    """
    obj = bpy.data.objects.get(object_name)
    if obj is None or obj.type != 'MESH':
        return {"status": "error", "message": f"Mesh object '{object_name}' not found"}

    deform_groups = None
    if armature_name:
        armature_obj = bpy.data.objects.get(armature_name)
        if armature_obj and armature_obj.type == 'ARMATURE':
            deform_groups = {b.name for b in armature_obj.data.bones if b.use_deform}

    # Determine which group indices are deform groups
    deform_indices = set()
    for i, vg in enumerate(obj.vertex_groups):
        if deform_groups is None or vg.name in deform_groups:
            deform_indices.add(i)

    cleaned_count = 0
    limited_count = 0
    normalized_count = 0

    for vert in obj.data.vertices:
        # Collect deform weights
        deform_entries = []
        other_entries = []
        for g in vert.groups:
            if g.group in deform_indices:
                deform_entries.append((g.group, g.weight))
            else:
                other_entries.append((g.group, g.weight))

        # Remove zero weights
        original_len = len(deform_entries)
        deform_entries = [(gi, w) for gi, w in deform_entries if w > 0.001]
        if len(deform_entries) < original_len:
            cleaned_count += 1

        # Limit influences
        if len(deform_entries) > limit_per_vertex:
            deform_entries.sort(key=lambda x: x[1], reverse=True)
            deform_entries = deform_entries[:limit_per_vertex]
            limited_count += 1

        # Normalize
        total = sum(w for _, w in deform_entries)
        if total > 0 and abs(total - 1.0) > 0.001:
            deform_entries = [(gi, w / total) for gi, w in deform_entries]
            normalized_count += 1
        elif total == 0 and deform_entries:
            # All near-zero, distribute evenly
            even = 1.0 / len(deform_entries)
            deform_entries = [(gi, even) for gi, _ in deform_entries]
            normalized_count += 1

        # Apply changes
        # First remove all deform group assignments for this vertex
        for gi in deform_indices:
            if gi < len(obj.vertex_groups):
                try:
                    obj.vertex_groups[gi].remove([vert.index])
                except RuntimeError:
                    pass

        # Re-assign cleaned weights
        for gi, w in deform_entries:
            obj.vertex_groups[gi].add([vert.index], w, 'REPLACE')

    return {
        "status": "success",
        "object": object_name,
        "total_vertices": len(obj.data.vertices),
        "zero_weights_cleaned": cleaned_count,
        "influences_limited": limited_count,
        "weights_normalized": normalized_count,
        "limit_per_vertex": limit_per_vertex,
    }


def _bones_without_weights(mesh_obj, bone_names):
    """Names in bone_names that move no vertex of the mesh."""
    index_to_name = {vg.index: vg.name for vg in mesh_obj.vertex_groups if vg.name in bone_names}
    weighted = {index_to_name[g.group] for v in mesh_obj.data.vertices for g in v.groups
                if g.group in index_to_name and g.weight > 0.001}
    return sorted(set(bone_names) - weighted)


def _mirror_weights(mesh_obj, armature_obj, src_suffix, dst_suffix, limit=4):
    """Copy bone weights to the mirrored vertices, X = 0 of the armature being the mirror plane.

    Only vertex groups named after bones of the rig are changed. Vertices on
    the plane get the average of both sides. Destination vertices without a
    mirrored twin keep their weights. Returns {"mesh", "skipped": reason} and
    changes nothing when it is not clear which half to copy.
    """
    bones = armature_obj.data.bones
    groups = mesh_obj.vertex_groups

    def flip(name):
        for a, b in ((src_suffix, dst_suffix), (dst_suffix, src_suffix)):
            if name.endswith(a) and name[:-len(a)] + b in bones:
                return name[:-len(a)] + b
        return name

    # Usually .L is on +X, but imported rigs can face the other way: look where the source bones are.
    source = [b for b in bones if b.name.endswith(src_suffix)]
    lean = sum(b.head_local.x + b.tail_local.x for b in source)
    if abs(lean) <= 1e-6 * sum(b.length for b in source):
        return {"mesh": mesh_obj.name, "skipped": f"the {src_suffix} bones are not on one side of the armature's X = 0"}
    sign = 1 if lean > 0 else -1
    to_rig = armature_obj.matrix_world.inverted() @ mesh_obj.matrix_world
    points = [to_rig @ v.co for v in mesh_obj.data.vertices]
    size = max(max(p[i] for p in points) - min(p[i] for p in points) for i in range(3))
    on_plane, reach = size * 1e-5, size * 1e-3
    source_groups = {vg.index for vg in groups if vg.name in bones and vg.name.endswith(src_suffix)}
    side = [0.0, 0.0]       # weight of the source bones on their own half, on the other half
    for p, v in zip(points, mesh_obj.data.vertices):
        if abs(p.x) > on_plane:
            side[p.x * sign < 0] += sum(g.weight for g in v.groups if g.group in source_groups)
    if side[1] > side[0]:
        return {"mesh": mesh_obj.name,
                "skipped": f"most of its {src_suffix} weights are on the other half than the {src_suffix} bones"}

    created = []
    for name in [vg.name for vg in groups]:
        if name in bones and name.endswith(src_suffix) and flip(name) not in groups:
            created.append(groups.new(name=flip(name)).name)

    tree, others = KDTree(len(points)), KDTree(len(points))     # source half, other half
    for i, p in enumerate(points):
        if abs(p.x) > on_plane:
            (tree if p.x * sign > 0 else others).insert(p, i)
    tree.balance()
    others.balance()

    index_to_name = {vg.index: vg.name for vg in groups if vg.name in bones}
    old = [{index_to_name[g.group]: g.weight for g in v.groups if g.group in index_to_name}
           for v in mesh_obj.data.vertices]
    mirror = Matrix.Scale(-1, 3, Vector((1, 0, 0)))
    mirrored = centre = alone = 0
    pairs = {}      # vertex -> its twin, or None, where several vertices with different weights share a place

    def spread(kd, found):
        """All vertices connected to the found ones by steps of on_plane."""
        found, queue = set(found), list(found)
        while queue:
            for _c, index, _d in kd.find_range(points[queue.pop()], on_plane):
                if index not in found:
                    found.add(index)
                    queue.append(index)
        return found

    changed = False

    for i, p in enumerate(points):
        if p.x * sign > on_plane:
            continue
        if abs(p.x) <= on_plane:
            new = {}
            for name, weight in old[i].items():
                for n in (name, flip(name)):
                    new[n] = new.get(n, 0.0) + weight / 2
            # Averaging can add bones. Drop the weakest, always both sides of a pair.
            if len(new) > max(limit, len(old[i])):
                total, kept = sum(new.values()), {}
                for pair in sorted({tuple(sorted({n, flip(n)})) for n in new},
                                   key=lambda pair: (-sum(new[n] for n in pair), pair)):
                    if len(kept) + len(pair) <= max(limit, len(old[i])):
                        kept.update((n, new[n]) for n in pair)
                rest = sum(kept.values())
                new = {n: w * total / rest for n, w in kept.items()} if rest else new
            centre += 1
        else:
            _co, twin, distance = tree.find(mirror @ p)
            if twin is None or distance > reach:
                alone += 1
                continue
            # Several vertices in one place (split seams, overlapping parts): pair each with one, nearest first
            if i not in pairs and any(old[index] != old[twin] for _c, index, _d in tree.find_range(points[twin], on_plane)):
                here = spread(others, [i])
                same = spread(tree, {tree.find(mirror @ points[a])[1] for a in here})
                taken = set()
                pairs.update(dict.fromkeys(here))
                for _d, a, b in sorted(((mirror @ points[a] - points[b]).length, a, b) for a in here for b in same):
                    if pairs[a] is None and b not in taken:
                        pairs[a] = b
                        taken.add(b)
            twin = pairs.get(i, twin)
            if twin is None:
                alone += 1
                continue
            new = {flip(name): weight for name, weight in old[twin].items()}
            mirrored += 1
        changed = changed or new.keys() != old[i].keys() or any(abs(new[n] - old[i][n]) > 1e-6 for n in new)
        for name in old[i]:
            if name not in new:
                groups[name].remove([i])
        for name, weight in new.items():
            if name not in groups:      # .R weights on the .L half of a mesh without an .L group
                created.append(groups.new(name=name).name)
            groups[name].add([i], weight, 'REPLACE')

    return {
        "mesh": mesh_obj.name,
        "changed": changed,
        "groups_created": created,
        "vertices_mirrored": mirrored,
        "vertices_on_mirror_plane": centre,
        "vertices_without_twin": alone,
    }


def mirror_bones(armature_name, direction="LEFT_TO_RIGHT", mirror_weights=False):
    """Mirror bones from one side to the other.

    direction:
    - LEFT_TO_RIGHT: Copy .L bones to .R
    - RIGHT_TO_LEFT: Copy .R bones to .L

    Mirrors head/tail positions (flips X axis), roll, and parent relationships.

    mirror_weights: also copy the vertex weights of every mesh that follows the
    rig to the mirrored vertices (replaces the bone weights on that side; the
    mesh must be symmetrical around the armature's X = 0). Without it only
    bones are made, and the reply lists the bones that move nothing yet.
    """
    armature_obj = bpy.data.objects.get(armature_name)
    if armature_obj is None or armature_obj.type != 'ARMATURE':
        return {"status": "error", "message": f"Armature '{armature_name}' not found"}

    if direction == "LEFT_TO_RIGHT":
        src_suffix, dst_suffix = ".L", ".R"
    elif direction == "RIGHT_TO_LEFT":
        src_suffix, dst_suffix = ".R", ".L"
    else:
        return {"status": "error", "message": f"Invalid direction '{direction}'. Use LEFT_TO_RIGHT or RIGHT_TO_LEFT"}

    if mirror_weights:
        editing = [m.name for m in _meshes_of(armature_obj) if m.data.is_editmode]
        if editing:
            return {"status": "error", "message": f"Mesh '{editing[0]}' is in Edit Mode. Switch to Object Mode "
                                                  "first. Nothing was changed."}

    bpy.context.view_layer.objects.active = armature_obj
    bpy.ops.object.mode_set(mode='EDIT')

    created = []
    try:
        edit_bones = armature_obj.data.edit_bones
        source_bones = [b for b in edit_bones if b.name.endswith(src_suffix)]

        for src in source_bones:
            dst_name = src.name[:-len(src_suffix)] + dst_suffix
            dst = edit_bones.get(dst_name)

            if dst is None:
                dst = edit_bones.new(dst_name)

            # Mirror positions (flip X)
            dst.head = (-src.head.x, src.head.y, src.head.z)
            dst.tail = (-src.tail.x, src.tail.y, src.tail.z)
            dst.roll = -src.roll
            dst.use_connect = src.use_connect
            dst.use_deform = src.use_deform

            # Mirror parent
            if src.parent:
                parent_name = src.parent.name
                if parent_name.endswith(src_suffix):
                    mirror_parent_name = parent_name[:-len(src_suffix)] + dst_suffix
                    mirror_parent = edit_bones.get(mirror_parent_name)
                    if mirror_parent:
                        dst.parent = mirror_parent
                else:
                    # Center bone, same parent
                    dst.parent = src.parent

            created.append(dst_name)
    finally:
        bpy.ops.object.mode_set(mode='OBJECT')

    meshes = _meshes_of(armature_obj)
    weights, warnings = [], []
    if mirror_weights and created:
        weights = [_mirror_weights(m, armature_obj, src_suffix, dst_suffix)
                   for m in meshes if len(m.data.vertices)]
        for w in weights:
            if "skipped" in w:
                warnings.append(f"Weights of mesh '{w['mesh']}' were not mirrored: {w['skipped']}. Its weights are unchanged.")
            elif w["vertices_without_twin"]:
                warnings.append(f"Mesh '{w['mesh']}' is not symmetrical: {w['vertices_without_twin']} vertex(es) on the "
                                f"{dst_suffix} side have no mirrored twin and kept their old weights.")

    deform = [name for name in created if armature_obj.data.bones[name].use_deform]
    for mesh_obj in meshes:
        idle = _bones_without_weights(mesh_obj, deform)
        source_idle = _bones_without_weights(
            mesh_obj, [name[:-len(dst_suffix)] + src_suffix for name in deform])
        idle = [name for name in idle if name[:-len(dst_suffix)] + src_suffix not in source_idle]
        if not idle:
            continue
        if any(m.type == 'MIRROR' and m.use_mirror_vertex_groups and m.show_viewport for m in mesh_obj.modifiers):
            if all(name in mesh_obj.vertex_groups for name in idle):
                continue    # the Mirror modifier swaps .L/.R groups on the generated half
        if mirror_weights:
            warnings.append(f"Mesh '{mesh_obj.name}' still has no weights for {', '.join(idle)}.")
        else:
            warnings.append(f"Only bones were mirrored. Mesh '{mesh_obj.name}' has no weights for {', '.join(idle)}, "
                            "so these bones move nothing. Call mirror_bones again with mirror_weights=True "
                            "(symmetrical mesh) or paint the weights.")

    return {
        "status": "success",
        "armature": armature_name,
        "direction": direction,
        "bones_mirrored": len(created),
        "bones": created,
        "weights_mirrored": any(w.get("vertices_mirrored") or w.get("changed") for w in weights),
        "meshes": weights,
        "warnings": warnings,
    }


HANDLERS = {
    "diagnose_rig": diagnose_rig,
    "fix_bone_names": fix_bone_names,
    "normalize_weights": normalize_weights,
    "mirror_bones": mirror_bones,
}
