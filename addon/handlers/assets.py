"""
Blender addon handler for external asset services: Poly Haven, Sketchfab.

Provides functions to search, download, and import assets from these services
directly into Blender scenes.
"""

import bpy
import json
import os
import re
import shutil
import tempfile
import urllib.request
import urllib.parse
import urllib.error
import zipfile

from . import checks


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_DEFAULT_TIMEOUT = 30  # seconds


def _fetch_json(url, headers=None, method="GET", data=None, timeout=_DEFAULT_TIMEOUT):
    """Perform an HTTP request and return parsed JSON."""
    req = urllib.request.Request(url, method=method)
    req.add_header("User-Agent", "BlenderMCPPro/1.0")
    if headers:
        for key, value in headers.items():
            req.add_header(key, value)
    if data is not None:
        if isinstance(data, dict):
            data = json.dumps(data).encode("utf-8")
            req.add_header("Content-Type", "application/json")
        elif isinstance(data, str):
            data = data.encode("utf-8")
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return {"error": f"HTTP {exc.code}: {exc.reason}"}
    except urllib.error.URLError as exc:
        return {"error": f"URL error: {exc.reason}"}
    except Exception as exc:
        return {"error": str(exc)}


def _download_file(url, dest_path, timeout=_DEFAULT_TIMEOUT):
    """Download *url* to *dest_path*. Raises ValueError and leaves no file when it fails."""
    try:
        req = urllib.request.Request(url)
        req.add_header("User-Agent", "BlenderMCPPro/1.0")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
        if not data:
            raise ValueError("the answer was empty")
        with open(dest_path, "wb") as fh:
            fh.write(data)
    except Exception as exc:
        if os.path.exists(dest_path):
            os.remove(dest_path)
        raise ValueError(f"{os.path.basename(urllib.parse.urlsplit(url).path)}: {exc}") from exc


def _load_image(url, prefix, extension):
    """Download an image into the temporary folder and load it. The file stays: the image refers to it."""
    handle, path = tempfile.mkstemp(suffix=extension, prefix=prefix)
    os.close(handle)
    _download_file(url, path, timeout=120)
    image = bpy.data.images.load(path)
    if image.size[0] == 0:
        bpy.data.images.remove(image)
        os.remove(path)
        raise ValueError(f"{os.path.basename(urllib.parse.urlsplit(url).path)}: the answer is not an image")
    return image


def _temp_note(images):
    return (f"The image files are in the temporary folder: {', '.join(i.filepath for i in images)}. "
            "Pack them into the .blend file or move them, or they can be lost when the folder is cleaned.")


_IMPORT_DATA = ("objects", "meshes", "materials", "images", "node_groups", "armatures", "actions", "collections",
                "cameras", "lights", "curves", "textures")


def _import_gltf(path, warnings):
    """Import a .gltf/.glb and return the names of the new objects; a failed import leaves nothing behind."""
    before = {name: set(getattr(bpy.data, name)) for name in _IMPORT_DATA}
    view_layer = bpy.context.view_layer
    active = view_layer.objects.active
    selected = [o for o in view_layer.objects if o.select_get()]
    mode = active.mode if active else 'OBJECT'

    def restore():
        for o in view_layer.objects:
            o.select_set(o in selected)
        view_layer.objects.active = active
        if mode != 'OBJECT':
            bpy.ops.object.mode_set(mode=mode)

    if mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    try:
        bpy.ops.import_scene.gltf(filepath=path)
        new_objects = sorted(o.name for o in set(bpy.data.objects) - before["objects"])
        if not new_objects:
            raise ValueError("the file holds no objects")
        # The downloaded files are deleted afterwards
        for image in set(bpy.data.images) - before["images"]:
            if image.packed_file is None and image.source == 'FILE':
                try:
                    image.pack()
                except RuntimeError:
                    warnings.append(f"The texture file of the image '{image.name}' is missing in the download.")
    except Exception:
        for name, known in before.items():
            for item in set(getattr(bpy.data, name)) - known:
                getattr(bpy.data, name).remove(item)
        restore()
        raise
    if mode != 'OBJECT':
        restore()
    return new_objects


# ---------------------------------------------------------------------------
# Poly Haven
# ---------------------------------------------------------------------------

def get_polyhaven_status():
    """Ask the Poly Haven API whether it answers."""
    result = _fetch_json("https://api.polyhaven.com/types", timeout=10)
    if isinstance(result, dict) and "error" in result:
        return {"available": False, "service": "Poly Haven", "reason": result["error"]}
    return {"available": True, "service": "Poly Haven"}


_ASSET_TYPES = ("hdris", "textures", "models")


def _asset_type(value, *more):
    if value not in _ASSET_TYPES + more:
        raise ValueError(f"asset_type must be one of {', '.join(_ASSET_TYPES + more)}, got {value!r}.")
    return value


def _pick_file(section, resolution, formats):
    """Choose a file from a section of the API's answer: (url entry, format, resolution) or (None, None, None).

    The API nests files as section[resolution][format]. Without the resolution that was asked for, the nearest one.
    """
    found = {}
    for outer, inner in (section.items() if isinstance(section, dict) else ()):
        for key, entry in (inner.items() if isinstance(inner, dict) else ()):
            if isinstance(entry, dict) and entry.get("url"):
                res, fmt = (outer, key) if re.fullmatch(r"\d+k", outer) else (key, outer)
                if re.fullmatch(r"\d+k", res) and fmt in formats:
                    found[(int(res[:-1]), fmt)] = entry
    if not found:
        return None, None, None
    asked = int(resolution[:-1])
    size = min((r for r, _f in found), key=lambda r: (abs(r - asked), r))
    fmt = next(f for f in formats if (size, f) in found)
    return found[(size, fmt)], fmt, f"{size}k"


def _resolution_note(asked, got, what):
    return None if asked == got else f"{what} is not available in {asked}; {got} was used."


def get_polyhaven_categories(asset_type):
    """Return a list of categories for the given *asset_type*.

    Parameters
    ----------
    asset_type : str
        One of ``"hdris"``, ``"textures"``, ``"models"``.
    """
    url = f"https://api.polyhaven.com/categories/{_asset_type(asset_type)}"
    result = _fetch_json(url)
    if isinstance(result, dict) and "error" in result:
        return result
    # The API returns a dict of {category_name: count}; return just the names.
    if isinstance(result, dict):
        return sorted(result.keys())
    return result


def search_polyhaven_assets(query=None, asset_type="all", categories=None):
    """Search Poly Haven assets.

    Parameters
    ----------
    query : str or None
        Substring to match against asset names.
    asset_type : str
        Asset type filter (``"hdris"``, ``"textures"``, ``"models"``, or ``"all"``).
    categories : list, str or None
        Category names (a list, or comma-separated) to filter by: any of them.

    Returns
    -------
    list[dict]
        Up to 20 results with keys ``id``, ``name``, ``type`` (the number of the API: 0 HDRI,
        1 texture, 2 model), ``asset_type``, ``categories``.
    """
    _asset_type(asset_type, "all")
    if isinstance(categories, str):
        categories = categories.split(",")
    category_set = {checks.text("category", c).strip().lower() for c in categories or []}
    url = f"https://api.polyhaven.com/assets?t={asset_type}"
    result = _fetch_json(url)
    if isinstance(result, dict) and "error" in result:
        return result

    if not isinstance(result, dict):
        return {"error": "Poly Haven sent an answer that is not a list of assets"}

    assets = []
    for asset_id, info in result.items():
        name = info.get("name", asset_id)

        # Substring filter on name
        if query and query.lower() not in name.lower():
            continue

        # Category filter
        asset_cats = info.get("categories", [])
        if category_set:
            asset_cat_lower = {c.lower() for c in asset_cats}
            if not category_set & asset_cat_lower:
                continue

        assets.append({
            "id": asset_id,
            "name": name,
            "type": info.get("type", asset_type),
            "asset_type": dict(enumerate(_ASSET_TYPES)).get(info.get("type"), asset_type),
            "categories": asset_cats,
        })

        if len(assets) >= 20:
            break

    return assets


def download_polyhaven_asset(asset_id, asset_type, resolution="1k"):
    """Download and import a Poly Haven asset into the current Blender scene.

    Parameters
    ----------
    asset_id : str
        The Poly Haven asset identifier.
    asset_type : str
        One of ``"hdris"``, ``"textures"``, ``"models"``.
    resolution : str
        Desired resolution, e.g. ``"1k"``, ``"2k"``, ``"4k"``.

    Returns
    -------
    dict
        Confirmation with details of what was added or an error message.
    """
    _asset_type(asset_type)
    checks.text("asset_id", asset_id)
    if not isinstance(resolution, str) or not re.fullmatch(r"[1-9]\d*k", resolution):
        raise ValueError(f"resolution must be like '1k', '2k' or '4k', got {resolution!r}.")
    files_url = f"https://api.polyhaven.com/files/{urllib.parse.quote(asset_id, safe='')}"
    files_data = _fetch_json(files_url)
    if isinstance(files_data, dict) and "error" in files_data:
        return files_data
    if not isinstance(files_data, dict):
        return {"error": f"Poly Haven sent an answer without files for '{asset_id}'"}

    try:
        if asset_type == "hdris":
            return _import_polyhaven_hdri(asset_id, files_data, resolution)
        elif asset_type == "textures":
            return _import_polyhaven_texture(asset_id, files_data, resolution)
        elif asset_type == "models":
            return _import_polyhaven_model(asset_id, files_data, resolution)
        else:
            return {"error": f"Unknown asset_type: {asset_type}"}
    except Exception as exc:
        return {"error": f"Failed to import asset '{asset_id}': {exc}"}


def _as_new(node):
    """True when the settings of a node (not its inputs, image, name and place) are those of a new one."""
    trial = bpy.data.worlds.new("trial")
    try:
        trial.use_nodes = True
        fresh = trial.node_tree.nodes.new(node.bl_idname)
        skip = {"name", "label", "select", "location", "location_absolute", "width", "height", "is_active_output", "warning_propagation"}
        for path in ("", "texture_mapping", "color_mapping"):
            a, b = (getattr(n, path, None) if path else n for n in (node, fresh))
            for prop in a.bl_rna.properties if a and b else ():
                if (prop.identifier not in skip and not prop.is_readonly and prop.type != 'POINTER'
                        and checks.plain(getattr(a, prop.identifier)) != checks.plain(getattr(b, prop.identifier))):
                    return False
        return True
    finally:
        bpy.data.worlds.remove(trial)


def _is_unchanged(world):
    """True for a world as Blender makes it, or as this tool made it: nothing of the user's is in it."""
    tree = world.node_tree
    if tree is None:
        return not world.use_nodes and all(abs(c - 0.05) < 0.002 for c in world.color)
    nodes = {n.bl_idname: n for n in tree.nodes}
    background = nodes.get("ShaderNodeBackground")
    output = nodes.get("ShaderNodeOutputWorld")
    if (not background or not output or not world.use_nodes or tree.animation_data
            or any(link.is_muted for link in tree.links) or background.inputs["Strength"].default_value != 1
            or not output.inputs["Surface"].is_linked):
        return False
    if len(tree.nodes) == 2 and len(tree.links) == 1:
        as_made = all(abs(c - 0.05) < 0.002 for c in background.inputs["Color"].default_value[:3])
    else:
        picture = nodes.get("ShaderNodeTexEnvironment")
        as_made = (len(tree.nodes) == 3 and len(tree.links) == 2 and picture and picture.image
                   and background.inputs["Color"].is_linked and world.get(_HDRI_MARK) == picture.image.name)
    return bool(as_made and all(_as_new(n) for n in tree.nodes))


_HDRI_MARK = "polyhaven_hdri"  # custom property of a world that this tool made: the name of its image


def _import_polyhaven_hdri(asset_id, files_data, resolution):
    """Download an HDRI and set it as the world environment texture."""
    entry, fmt, got = _pick_file(files_data.get("hdri"), resolution, ("exr", "hdr"))
    if entry is None:
        return {"error": f"'{asset_id}' has no HDRI files."}
    try:
        img = _load_image(entry["url"], f"ph_{asset_id}_", "." + fmt)
    except ValueError as exc:
        return {"error": f"Failed to download HDRI file: {exc}"}

    # A world that the user changed, or that another scene uses, stays as it is.
    scene = bpy.context.scene
    world = scene.world
    kept = None
    if world is None or world.library or world.users > 1 + world.use_fake_user or not _is_unchanged(world):
        former = world
        world = bpy.data.worlds.new("World")
        scene.world = world
        if former and not former.library and former.users == 0:
            # Without a user it would be gone after saving and opening the file.
            former.use_fake_user = True
            kept = f"The former world '{former.name}' is kept in the file (with a fake user)."
    world.use_nodes = True
    tree = world.node_tree
    tree.nodes.clear()

    bg_node = tree.nodes.new(type="ShaderNodeBackground")
    env_node = tree.nodes.new(type="ShaderNodeTexEnvironment")
    output_node = tree.nodes.new(type="ShaderNodeOutputWorld")
    env_node.image = img
    world[_HDRI_MARK] = img.name
    tree.links.new(env_node.outputs["Color"], bg_node.inputs["Color"])
    tree.links.new(bg_node.outputs["Background"], output_node.inputs["Surface"])

    return checks.with_warnings({
        "success": True,
        "asset_id": asset_id,
        "type": "hdri",
        "resolution": got,
        "world": world.name,
        "image": img.name,
        "message": f"HDRI '{asset_id}' set as world environment.",
    }, [_resolution_note(resolution, got, f"'{asset_id}'"), _temp_note([img]), kept])


def _import_polyhaven_texture(asset_id, files_data, resolution):
    """Download texture maps and create a PBR material."""
    tex_section = files_data.get("Diffuse") or files_data.get("diffuse", {})
    nor_section = files_data.get("nor_gl") or files_data.get("Normal", {})
    rough_section = files_data.get("Rough") or files_data.get("rough", {})
    metal_section = files_data.get("Metal") or files_data.get("metal", {})
    known = {"diffuse", "nor_gl", "normal", "rough", "metal", "nor_dx", "blend", "gltf", "mtlx", "usd", "fbx"}
    unused = [k for k, v in files_data.items() if k.lower() not in known and isinstance(v, dict)]

    downloaded, used, warnings = {}, {}, []
    for map_name, section in [("diffuse", tex_section), ("normal", nor_section), ("roughness", rough_section),
                              *([("metallic", metal_section)] if metal_section else [])]:
        entry, fmt, got = _pick_file(section, resolution, ("jpg", "png", "exr"))
        if entry is None:
            warnings.append(f"'{asset_id}' has no {map_name} map.")
            continue
        try:
            downloaded[map_name] = _load_image(entry["url"], f"ph_{asset_id}_{map_name}_", "." + fmt)
        except ValueError as exc:
            warnings.append(f"The {map_name} map could not be downloaded: {exc}")
            continue
        used[map_name] = got
        warnings.append(_resolution_note(resolution, got, f"The {map_name} map"))

    if not downloaded:
        return {"error": f"No texture maps could be downloaded. {' '.join(w for w in warnings if w)}"}

    mat = bpy.data.materials.new(name=f"PH_{asset_id}")
    mat.use_nodes = True
    tree = mat.node_tree
    nodes = tree.nodes
    links = tree.links
    nodes.clear()

    output_node = nodes.new(type="ShaderNodeOutputMaterial")
    bsdf = nodes.new(type="ShaderNodeBsdfPrincipled")
    links.new(bsdf.outputs["BSDF"], output_node.inputs["Surface"])

    if "diffuse" in downloaded:
        tex_node = nodes.new(type="ShaderNodeTexImage")
        tex_node.image = downloaded["diffuse"]
        links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])

    if "roughness" in downloaded:
        rough_node = nodes.new(type="ShaderNodeTexImage")
        rough_node.image = downloaded["roughness"]
        rough_node.image.colorspace_settings.name = "Non-Color"
        links.new(rough_node.outputs["Color"], bsdf.inputs["Roughness"])

    if "metallic" in downloaded:
        metal_node = nodes.new(type="ShaderNodeTexImage")
        metal_node.image = downloaded["metallic"]
        metal_node.image.colorspace_settings.name = "Non-Color"
        links.new(metal_node.outputs["Color"], bsdf.inputs["Metallic"])
    elif "arm" in unused:
        warnings.append(f"'{asset_id}' has no separate metallic map, so Metallic is 0. If this is a metal, set Metallic, or use the blue channel "
                        "of its 'arm' map.")

    if "normal" in downloaded:
        nor_img_node = nodes.new(type="ShaderNodeTexImage")
        nor_img_node.image = downloaded["normal"]
        nor_img_node.image.colorspace_settings.name = "Non-Color"
        nor_map_node = nodes.new(type="ShaderNodeNormalMap")
        links.new(nor_img_node.outputs["Color"], nor_map_node.inputs["Color"])
        links.new(nor_map_node.outputs["Normal"], bsdf.inputs["Normal"])

    warnings.append(_temp_note(downloaded.values()))
    return checks.with_warnings({
        "success": True,
        "asset_id": asset_id,
        "type": "texture",
        "resolution": next(iter(used.values())),
        "material_name": mat.name,
        "maps_downloaded": list(downloaded.keys()),
        "maps_not_used": unused,
        "message": f"Material '{mat.name}' created with maps: {', '.join(downloaded.keys())}.",
    }, warnings)


def _import_polyhaven_model(asset_id, files_data, resolution):
    """Download a GLTF model and import it into the scene."""
    entry, _fmt, got = _pick_file(files_data.get("gltf"), resolution, ("gltf", "glb"))
    if entry is None:
        return {"error": f"'{asset_id}' has no GLTF files."}

    # A .gltf comes with the files it refers to (mesh data, textures) under "include".
    files = {os.path.basename(urllib.parse.urlsplit(entry["url"]).path) or "model.glb": entry["url"]}
    main = next(iter(files))
    files.update({name: part.get("url") for name, part in (entry.get("include") or {}).items()})
    tmp_dir = tempfile.mkdtemp(prefix="ph_model_")
    try:
        for name, url in files.items():
            path = os.path.realpath(os.path.join(tmp_dir, name))
            if os.path.commonpath([path, os.path.realpath(tmp_dir)]) != os.path.realpath(tmp_dir):
                return {"error": f"The model names a file outside its folder: {name}"}
            os.makedirs(os.path.dirname(path), exist_ok=True)
            try:
                _download_file(url, path, timeout=180)
            except ValueError as exc:
                return {"error": f"Failed to download model file: {exc}"}
        warnings = []
        new_objects = _import_gltf(os.path.join(tmp_dir, main), warnings)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return checks.with_warnings({
        "success": True,
        "asset_id": asset_id,
        "type": "model",
        "resolution": got,
        "imported_objects": new_objects,
        "message": f"Model '{asset_id}' imported. Objects: {', '.join(new_objects)}.",
    }, [_resolution_note(resolution, got, f"'{asset_id}'"), *warnings])


# ---------------------------------------------------------------------------
# Sketchfab
# ---------------------------------------------------------------------------

def get_sketchfab_status():
    """Tell whether an API key is set and, if so, whether Sketchfab accepts it."""
    api_key = os.environ.get("SKETCHFAB_API_KEY", "")
    result = {
        "available": True,
        "service": "Sketchfab",
        "note": "Requires SKETCHFAB_API_KEY env var",
        "api_key_set": bool(api_key),
    }
    if not api_key:
        return checks.with_warnings(result, [f"{_NO_KEY} Searching works without it, downloading does not."])
    answer = _fetch_json("https://api.sketchfab.com/v3/me", headers={"Authorization": f"Token {api_key}"}, timeout=10)
    if isinstance(answer, dict) and "error" in answer:
        result["available"] = False
        result["reason"] = answer["error"]
    return result


_NO_KEY = "SKETCHFAB_API_KEY is not set in the environment that Blender was started in."


def search_sketchfab_models(query, categories=None, count=10, downloadable=True):
    """Search Sketchfab for 3D models.

    Parameters
    ----------
    query : str
        Search query string.
    categories : str or None
        Comma-separated category slugs.
    count : int
        Maximum number of results (default 10). Sketchfab sends 24 at most.
    downloadable : bool
        If True, only return downloadable models.

    Returns
    -------
    list[dict]
        Results with keys ``uid``, ``name``, ``description``, ``thumbnail_url``,
        ``vertex_count``, ``face_count``.
    """
    count = checks.number("count", count, low=1, integer=True)
    api_key = os.environ.get("SKETCHFAB_API_KEY", "")
    params = {
        "type": "models",
        "q": query,
        "downloadable": str(downloadable).lower(),
        "count": str(count),
    }
    if categories:
        params["categories"] = categories

    url = "https://api.sketchfab.com/v3/search?" + urllib.parse.urlencode(params)
    headers = {}
    if api_key:
        headers["Authorization"] = f"Token {api_key}"

    result = _fetch_json(url, headers=headers)
    if isinstance(result, dict) and "error" in result:
        return result

    if not isinstance(result, dict):
        return {"error": "Sketchfab sent an answer that is not a list of models"}

    models = []
    for item in result.get("results", [])[:count]:
        thumbnail_url = ""
        thumbs = item.get("thumbnails", {}).get("images", [])
        if thumbs:
            thumbnail_url = thumbs[0].get("url", "")

        models.append({
            "uid": item.get("uid", ""),
            "name": item.get("name", ""),
            "description": (item.get("description") or "")[:200],
            "thumbnail_url": thumbnail_url,
            "vertex_count": item.get("vertexCount", 0),
            "face_count": item.get("faceCount", 0),
        })

    return models


def download_sketchfab_model(model_uid):
    """Download and import a Sketchfab model into Blender.

    Parameters
    ----------
    model_uid : str
        The Sketchfab model UID.

    Returns
    -------
    dict
        Imported object names or an error message.
    """
    checks.text("model_uid", model_uid)
    api_key = os.environ.get("SKETCHFAB_API_KEY", "")
    if not api_key:
        return {"error": _NO_KEY}

    headers = {"Authorization": f"Token {api_key}"}

    # Request download URL
    download_api_url = f"https://api.sketchfab.com/v3/models/{urllib.parse.quote(model_uid, safe='')}/download"
    result = _fetch_json(download_api_url, headers=headers)
    if isinstance(result, dict) and "error" in result:
        return result

    # Prefer GLTF format
    gltf_info = (result.get("gltf") or result.get("glb")) if isinstance(result, dict) else None
    if not gltf_info or not gltf_info.get("url"):
        return {"error": "No downloadable GLTF/GLB format available for this model."}

    download_url = gltf_info["url"]

    tmp_dir = tempfile.mkdtemp(prefix="sf_model_")
    try:
        archive_path = os.path.join(tmp_dir, "model.zip")
        try:
            _download_file(download_url, archive_path, timeout=180)
        except ValueError as exc:
            return {"error": f"Failed to download Sketchfab model archive: {exc}"}

        # Extract archive; it might be a raw GLB file instead of a zip
        with open(archive_path, "rb") as fh:
            is_glb = fh.read(4) == b"glTF"
        if is_glb:
            os.rename(archive_path, os.path.join(tmp_dir, "model.glb"))
        else:
            try:
                with zipfile.ZipFile(archive_path, "r") as zf:
                    zf.extractall(tmp_dir)
            except zipfile.BadZipFile as exc:
                return {"error": f"The downloaded archive is damaged: {exc}"}

        # Find the GLTF/GLB file
        import_path = None
        for root, _dirs, files in os.walk(tmp_dir):
            for fname in files:
                if fname.lower().endswith((".gltf", ".glb")):
                    import_path = os.path.join(root, fname)
                    break
            if import_path:
                break

        if not import_path:
            return {"error": "Could not find a GLTF/GLB file in the downloaded archive."}

        try:
            warnings = []
            new_objects = _import_gltf(import_path, warnings)
        except Exception as exc:  # noqa: BLE001
            return {"error": f"Failed to import the model: {exc}"}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return checks.with_warnings({
        "success": True,
        "model_uid": model_uid,
        "imported_objects": new_objects,
        "message": f"Sketchfab model imported. Objects: {', '.join(new_objects)}.",
    }, warnings)


# ---------------------------------------------------------------------------
# Handler registry
# ---------------------------------------------------------------------------

HANDLERS = {
    "get_polyhaven_status": get_polyhaven_status,
    "get_polyhaven_categories": get_polyhaven_categories,
    "search_polyhaven_assets": search_polyhaven_assets,
    "download_polyhaven_asset": download_polyhaven_asset,
    "get_sketchfab_status": get_sketchfab_status,
    "search_sketchfab_models": search_sketchfab_models,
    "download_sketchfab_model": download_sketchfab_model,
}
