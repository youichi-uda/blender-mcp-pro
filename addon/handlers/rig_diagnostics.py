"""Blender addon handler for rig diagnostics and repair operations."""

import re

import bpy


def diagnose_rig(armature_name):
    """Run a comprehensive diagnostic on an armature and its skinned meshes.

    Checks:
    - Bone naming conventions (L/R symmetry)
    - Disconnected bone chains
    - Deform bones with missing vertex groups
    - Vertices with zero total weight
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
            if influence_count > 4:
                over_influenced_count += 1

        if zero_weight_count > 0:
            issues.append({
                "type": "zero_weight_vertices",
                "severity": "error",
                "message": f"Mesh '{mesh_obj.name}' has {zero_weight_count} vertex(es) with zero deform weight",
                "details": {"vertex_count": zero_weight_count, "total_vertices": len(mesh_obj.data.vertices)},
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

    Also renames matching vertex groups on skinned meshes.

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
                        renames[name] = new_name
                        ebone.name = new_name
                    break
    finally:
        bpy.ops.object.mode_set(mode='OBJECT')

    # Rename matching vertex groups on skinned meshes
    vg_renames = 0
    if renames:
        skinned_meshes = [
            obj for obj in bpy.data.objects
            if obj.type == 'MESH' and obj.parent == armature_obj
        ]
        for mesh_obj in skinned_meshes:
            for vg in mesh_obj.vertex_groups:
                if vg.name in renames:
                    vg.name = renames[vg.name]
                    vg_renames += 1

    return {
        "status": "success",
        "armature": armature_name,
        "convention": convention,
        "bones_renamed": len(renames),
        "vertex_groups_renamed": vg_renames,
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


def mirror_bones(armature_name, direction="LEFT_TO_RIGHT"):
    """Mirror bones from one side to the other.

    direction:
    - LEFT_TO_RIGHT: Copy .L bones to .R
    - RIGHT_TO_LEFT: Copy .R bones to .L

    Mirrors head/tail positions (flips X axis), roll, and parent relationships.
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

    return {
        "status": "success",
        "armature": armature_name,
        "direction": direction,
        "bones_mirrored": len(created),
        "bones": created,
    }


HANDLERS = {
    "diagnose_rig": diagnose_rig,
    "fix_bone_names": fix_bone_names,
    "normalize_weights": normalize_weights,
    "mirror_bones": mirror_bones,
}
