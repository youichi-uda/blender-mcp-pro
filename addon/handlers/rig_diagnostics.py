"""Blender addon handler for rig diagnostics and repair operations."""

import math
import re

import bpy
from mathutils import Matrix, Vector
from mathutils.kdtree import KDTree

from . import checks
from .rigging import _bones, _edit_bones, _ends, _flat_note, _follows, _meshes_of, _moved, _shape, _sync


# Names that say left or right, but not "Bright" or "copyright"
_SIDE = re.compile(r'(?<![A-Za-z])(left|right)(?![a-z])|Left(?![a-z])|Right(?![a-z])|LEFT|RIGHT')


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

    _sync(armature_obj)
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
        if _SIDE.search(name) and not (name.endswith('.L') or name.endswith('.R')):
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
        if obj.type == 'MESH'
        and any(m.type == 'ARMATURE' for m in obj.modifiers) and _follows(obj, armature_obj)
    ]
    for mesh_obj in skinned_meshes:
        if mesh_obj.mode == 'EDIT':
            mesh_obj.update_from_editmode()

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
    for pbone in armature_obj.pose.bones:
        for con in pbone.constraints:
            if hasattr(con, 'target') and con.target is None or hasattr(con, 'targets') and not len(con.targets):
                constraint_issues.append({
                    "bone": pbone.name,
                    "constraint": con.name,
                    "type": con.type,
                    "issue": "missing_target",
                })
            pairs = [(getattr(con, pointer, None), getattr(con, sub, ""))
                     for pointer, sub in (("target", "subtarget"), ("pole_target", "pole_subtarget"))]
            for entry in getattr(con, 'targets', ()):       # Armature constraint: needs a bone in each entry
                if entry.target and entry.target.type == 'ARMATURE' and entry.subtarget:
                    pairs.append((entry.target, entry.subtarget))
                else:
                    constraint_issues.append({
                        "bone": pbone.name,
                        "constraint": con.name,
                        "type": con.type,
                        "issue": "missing_subtarget" if entry.target and entry.target.type == 'ARMATURE' else "missing_target",
                        "subtarget": entry.subtarget,
                    })
            for target, name in pairs:
                if not target or not name:
                    continue
                # An armature has bones, a mesh or lattice vertex groups; other targets ignore the subtarget
                names = {'ARMATURE': getattr(target.data, "bones", ()), 'MESH': target.vertex_groups,
                         'LATTICE': target.vertex_groups}.get(target.type)
                if names is not None and name not in names:
                    constraint_issues.append({
                        "bone": pbone.name,
                        "constraint": con.name,
                        "type": con.type,
                        "issue": "missing_subtarget",
                        "subtarget": name,
                    })

    if constraint_issues:
        issues.append({
            "type": "constraint_issues",
            "severity": "error",
            "message": f"{len(constraint_issues)} constraint(s) with missing targets or subtargets",
            "details": constraint_issues,
        })

    # --- Bone roll symmetry check ---
    roll_issues = []
    rolls = {b.name: bpy.types.Bone.AxisRollFromMatrix(b.matrix_local.to_3x3())[1] for b in armature_obj.data.bones}
    pairs = set()
    for name, roll in rolls.items():
        mirror = _mirror_name(name)
        if mirror in rolls and frozenset((name, mirror)) not in pairs:
            pairs.add(frozenset((name, mirror)))
            # Symmetric bones should have opposite rolls (with some tolerance); a full turn is no difference
            if abs(math.remainder(roll + rolls[mirror], 2 * math.pi)) > 0.05:
                roll_issues.append({
                    "bone": name,
                    "roll": round(roll, 4),
                    "mirror_bone": mirror,
                    "mirror_roll": round(rolls[mirror], 4),
                })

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

    flat = _flat_note(armature_obj)
    return checks.with_warnings({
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
    }, [flat and f"This is the rig from before Edit Mode. {flat}"])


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
    convention = checks.choice("convention", convention, conventions)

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

    _sync(armature_obj)
    renames = {}  # old_name -> new_name
    warnings = []
    meshes = _meshes_of(armature_obj)
    groups_before = [[vg.name for vg in obj.vertex_groups] for obj in meshes]

    with _edit_bones(armature_obj) as edit_bones:
        for ebone in edit_bones:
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
                        wanted, number = new_name, 1
                        while new_name in edit_bones:       # Blender's own way to a free name
                            new_name, number = f"{wanted}.{number:03d}", number + 1
                        taken = [o.name for o, before in zip(meshes, groups_before) if name in before and new_name in before]
                        if taken:
                            warnings.append(f"'{name}' was not renamed: {', '.join(repr(o) for o in taken)} has vertex groups for "
                                            f"both '{name}' and '{new_name}', and the bone would move the wrong one. Rename or "
                                            "delete one of them first.")
                            break
                        ebone.name = new_name
                        renames[name] = ebone.name
                        if ebone.name != wanted:
                            warnings.append(f"'{name}' became '{ebone.name}' because another bone has the name '{wanted}'.")
                    break
            else:
                if _SIDE.search(name):
                    warnings.append(f"'{name}' names a side in a form that is not known here and was not renamed.")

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

    return checks.with_warnings({
        "status": "success",
        "armature": armature_name,
        "convention": convention,
        "bones_renamed": len(renames),
        "vertex_groups_renamed": sum(vg_renames.values()),
        "vertex_groups_renamed_per_mesh": vg_renames,
        "renames": renames,
    }, warnings)


def normalize_weights(object_name, armature_name=None, limit_per_vertex=4):
    """Normalize vertex weights and optionally limit influences per vertex.

    Operations performed:
    1. Remove zero-weight entries
    2. Limit to N highest-weight bones per vertex (default 4)
    3. Normalize so weights sum to 1.0

    Only the groups of deform bones are processed. The rig is armature_name, or
    the one that the mesh follows. A mesh without a rig: all groups. Locked
    groups keep their weights; the others share the rest.
    """
    obj = bpy.data.objects.get(object_name)
    if obj is None or obj.type != 'MESH':
        return {"status": "error", "message": f"Mesh object '{object_name}' not found"}
    limit_per_vertex = checks.number("limit_per_vertex", limit_per_vertex, low=1, integer=True)
    if obj.data.is_editmode:
        return {"status": "error", "message": f"Mesh '{object_name}' is in Edit Mode. Switch to Object Mode first."}

    if armature_name:
        rigs = [bpy.data.objects.get(armature_name)]
        if rigs[0] is None or rigs[0].type != 'ARMATURE':
            return {"status": "error", "message": f"Armature '{armature_name}' not found"}
    else:
        rigs = [m.object for m in obj.modifiers if m.type == 'ARMATURE' and m.object]
        if not rigs and obj.parent and obj.parent.type == 'ARMATURE':
            rigs = [obj.parent]
    deform_groups = {b.name for rig in rigs for b in _bones(rig) if b.use_deform}

    warnings = []
    deform_indices = {vg.index for vg in obj.vertex_groups if vg.name in deform_groups}
    if not deform_indices:
        if rigs:
            names = "', '".join(rig.name for rig in rigs)
            return {"status": "error", "message": f"No vertex group of '{object_name}' belongs to a deform bone of '{names}'."}
        deform_indices = {vg.index for vg in obj.vertex_groups}
        if deform_indices:
            warnings.append("The mesh follows no rig, so all vertex groups were normalized together. "
                            "Give armature_name to leave groups that are not bones alone.")
    locked = {i for i in deform_indices if obj.vertex_groups[i].lock_weight}
    if locked:
        warnings.append(f"Locked vertex groups kept their weights: {', '.join(obj.vertex_groups[i].name for i in sorted(locked))}.")

    cleaned_count = 0
    limited_count = 0
    normalized_count = 0
    unweighted_count = 0
    off_count = 0

    for vert in obj.data.vertices:
        entries = {g.group: g.weight for g in vert.groups if g.group in deform_indices}
        fixed = [w for gi, w in entries.items() if gi in locked and w > 0]
        free = {gi: w for gi, w in entries.items() if gi not in locked}

        # Remove zero weights
        kept = {gi: w for gi, w in free.items() if w > 0.001}
        if not kept and not fixed:
            kept = {gi: w for gi, w in free.items() if w > 0}     # very small is better than none
        if len(kept) < len(free):
            cleaned_count += 1

        # Limit influences
        room = max(limit_per_vertex - len(fixed), 0)
        if len(kept) > room:
            kept = dict(sorted(kept.items(), key=lambda x: x[1], reverse=True)[:room])
            limited_count += 1

        # Normalize to what the locked groups leave
        rest = 1.0 - sum(fixed)
        total = sum(kept.values())
        if kept and abs(total - max(rest, 0.0)) > 0.001:
            kept = {gi: w * rest / total for gi, w in kept.items()} if rest > 0.001 else {}
            normalized_count += 1
        if not kept and not fixed:
            unweighted_count += 1
        elif abs(sum(kept.values()) - rest) > 0.002:
            off_count += 1

        for gi, w in free.items():
            if gi not in kept:
                obj.vertex_groups[gi].remove([vert.index])
            elif kept[gi] != w:
                obj.vertex_groups[gi].add([vert.index], kept[gi], 'REPLACE')

    if unweighted_count:
        warnings.append(f"{unweighted_count} {'vertex has' if unweighted_count == 1 else 'vertices have'} no weights at all "
                        "and will not follow the bones.")
    if off_count:
        warnings.append(f"{off_count} {'vertex does' if off_count == 1 else 'vertices do'} not sum to 1 because of the locked groups.")
    warnings.append(checks.shared_note(obj))

    return checks.with_warnings({
        "status": "success",
        "object": object_name,
        "total_vertices": len(obj.data.vertices),
        "zero_weights_cleaned": cleaned_count,
        "influences_limited": limited_count,
        "weights_normalized": normalized_count,
        "limit_per_vertex": limit_per_vertex,
    }, warnings)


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
    bones = _bones(armature_obj)
    groups = mesh_obj.vertex_groups

    def flip(name):
        for a, b in ((src_suffix, dst_suffix), (dst_suffix, src_suffix)):
            if name.endswith(a) and name[:-len(a)] + b in bones:
                return name[:-len(a)] + b
        return name

    # Usually .L is on +X, but imported rigs can face the other way: look where the source bones are.
    source = [b for b in bones if b.name.endswith(src_suffix)]
    lean = sum(_ends(b)[0].x + _ends(b)[1].x for b in source)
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

    tree = KDTree(len(points))      # of the source half
    for i, p in enumerate(points):
        if p.x * sign > on_plane:
            tree.insert(p, i)
    tree.balance()

    index_to_name = {vg.index: vg.name for vg in groups if vg.name in bones}
    old = [{index_to_name[g.group]: g.weight for g in v.groups if g.group in index_to_name}
           for v in mesh_obj.data.vertices]
    mirror = Matrix.Scale(-1, 3, Vector((1, 0, 0)))
    mirrored = centre = alone = 0
    changed = False

    # One twin for each vertex, nearest first. It matters where several vertices share a place (split seams,
    # overlapping parts): each has to get the weights of another one.
    edges, choices = [], {}
    for i, p in enumerate(points):
        if p.x * sign < -on_plane:
            number, near = 16, tree.find_n(mirror @ p, 16)
            furthest = min(reach, near[0][2] + on_plane) if near else 0
            while len(near) == number and near[-1][2] <= furthest and number < 1024:
                number *= 4
                near = tree.find_n(mirror @ p, number)
            near = [(distance, index) for _c, index, distance in near if distance <= furthest]
            choices[i] = [index for _distance, index in near]
            edges += [(distance, i, index) for distance, index in near]
    twins, taken = {}, set()
    for _distance, i, index in sorted(edges):
        if i not in twins and index not in taken:
            twins[i] = index
            taken.add(index)
    for i, near in choices.items():
        if near and i not in twins and all(old[index] == old[near[0]] for index in near):
            twins[i] = near[0]      # more vertices than on the other half, but no doubt about the weights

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
            twin = twins.get(i)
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

    def flip(name):
        return name[:-len(src_suffix)] + dst_suffix

    # A bone connected to an overwritten one, and not mirrored itself, gets a new head
    bones = _bones(armature_obj)
    mirrored = {flip(b.name): b for b in bones if b.name.endswith(src_suffix)}
    flat = [b.name for b in mirrored.values() if b.length <= 1e-6]
    if flat:
        return {"status": "error", "message": f"Bones without length cannot be mirrored: {', '.join(flat)}. Give them a length or "
                                              "delete them first. Nothing was changed."}
    for name, src in mirrored.items():
        tail = _ends(src)[1]
        tail = Vector((-tail.x, tail.y, tail.z))
        for child in bones[name].children if name in bones else ():
            if child.use_connect and child.name not in mirrored and (_ends(child)[1] - tail).length <= 1e-6:
                return {"status": "error", "message": f"Bone '{child.name}' is connected to '{name}' and would have no length: "
                                                      "its tail is where the mirrored bone ends. Disconnect it (use_connect) "
                                                      "or move its tail first. Nothing was changed."}

    with _edit_bones(armature_obj, one_side=True) as edit_bones:
        before = _shape(edit_bones)
        source_bones = [b for b in edit_bones if b.name.endswith(src_suffix)]
        pairs = [(src, edit_bones.get(flip(src.name)) or edit_bones.new(flip(src.name))) for src in source_bones]
        for _src, dst in pairs:
            dst.use_connect = False     # connected ends would move each other

        for src, dst in pairs:
            # Mirror positions (flip X)
            dst.head = (-src.head.x, src.head.y, src.head.z)
            dst.tail = (-src.tail.x, src.tail.y, src.tail.z)
            dst.roll = -src.roll
            dst.use_deform = src.use_deform

            # Mirror parent; a center bone is the parent of both sides
            if src.parent and src.parent.name.endswith(src_suffix):
                dst.parent = edit_bones[flip(src.parent.name)]
            else:
                dst.parent = src.parent

        loose = []
        for src, dst in pairs:
            # Connecting moves the head to the tail of the parent, which can be off the mirror plane
            dst.use_connect = src.use_connect and (dst.parent.tail - dst.head).length < 1e-4
            if src.use_connect and not dst.use_connect:
                loose.append(dst.name)
        created = [dst.name for _src, dst in pairs]
        moved = [name for name in _moved(before, edit_bones, None) if name not in created]

    meshes = _meshes_of(armature_obj)
    weights, warnings = [], []
    if moved:
        warnings.append(f"Connected bones moved along: {', '.join(moved)}.")
    if loose:
        warnings.append(f"{', '.join(loose)}: not connected to the parent (use_connect), because its tail is not at the mirrored place.")
    if not created:
        warnings.append(f"No bone name ends in {src_suffix}, so nothing was mirrored. fix_bone_names changes names like "
                        "Arm_L or l_Arm to Arm.L.")
    pose = armature_obj.pose.bones
    constrained = [pb.name for pb in pose if flip(pb.name) in created and pb.name.endswith(src_suffix) and len(pb.constraints)
                   and not (flip(pb.name) in pose and len(pose[flip(pb.name)].constraints))]
    if constrained:
        warnings.append(f"The constraints of {', '.join(constrained)} were not mirrored (constraints never are).")
    if mirror_weights and created:
        weights = [_mirror_weights(m, armature_obj, src_suffix, dst_suffix)
                   for m in meshes if len(m.data.vertices)]
        for w in weights:
            if "skipped" in w:
                warnings.append(f"Weights of mesh '{w['mesh']}' were not mirrored: {w['skipped']}. Its weights are unchanged.")
            elif w["vertices_without_twin"]:
                warnings.append(f"Mesh '{w['mesh']}' is not symmetrical: {w['vertices_without_twin']} vertex(es) on the "
                                f"{dst_suffix} side have no mirrored twin and kept their old weights.")

    bones = _bones(armature_obj)
    deform = [name for name in created if bones[name].use_deform]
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
