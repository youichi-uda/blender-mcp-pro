"""Handler for rendering and viewport screenshot operations.

Fixes ahujasid/blender-mcp Issue #189 - viewport screenshot reliability.
Uses bpy.ops.render.opengl(write_still=True) with temporary render output
path swap instead of the unreliable bpy.ops.screen.screenshot approach.
"""

import base64
import contextlib
import os
import tempfile
import time

import bpy
import numpy as np

from . import checks, io_handlers


# Max dimension (px) for base64-encoded images returned to the LLM.
_THUMBNAIL_MAX_PX = 320


def _image_to_thumbnail_base64(filepath):
    """Read *filepath*, resize to fit within _THUMBNAIL_MAX_PX, return base64 JPEG."""
    handle, tmp_thumb = tempfile.mkstemp(prefix="bmpro_thumb_", suffix=".jpg")
    os.close(handle)
    settings = bpy.context.scene.render.image_settings
    quality = settings.quality      # Image.save() takes it from the scene

    img = bpy.data.images.load(filepath, check_existing=False)
    try:
        w, h = img.size
        if w > _THUMBNAIL_MAX_PX or h > _THUMBNAIL_MAX_PX:
            scale = _THUMBNAIL_MAX_PX / max(w, h)
            img.scale(max(1, int(w * scale)), max(1, int(h * scale)))
        img.filepath_raw = tmp_thumb
        img.file_format = "JPEG"
        settings.quality = 50
        img.save()
        with open(tmp_thumb, "rb") as fh:
            return base64.b64encode(fh.read()).decode("ascii")
    finally:
        settings.quality = quality
        bpy.data.images.remove(img)
        os.remove(tmp_thumb)


# ============================================================
# Output settings
# ============================================================

# Format -> extension of the files the tools name themselves
EXTENSIONS = {
    "PNG": ".png", "JPEG": ".jpg", "BMP": ".bmp", "TIFF": ".tiff", "OPEN_EXR": ".exr", "OPEN_EXR_MULTILAYER": ".exr",
    "HDR": ".hdr", "TARGA": ".tga", "WEBP": ".webp",
}
_FORMAT_OF = {**{ext: name for name, ext in EXTENSIONS.items() if name != "OPEN_EXR_MULTILAYER"}, ".jpeg": "JPEG", ".tif": "TIFF"}
_FORMAT_NAMES = {"JPG": "JPEG", "TIF": "TIFF", "EXR": "OPEN_EXR", "TGA": "TARGA", "RADIANCE": "HDR"}
_KEPT = ("media_type", "file_format", "views_format", "color_mode", "color_depth", "quality", "compression", "exr_codec")


def format_name(format):
    """"jpg" -> "JPEG"; ValueError for what is no name at all."""
    name = checks.text("format", format).strip().lstrip(".").upper()
    return _FORMAT_NAMES.get(name, name)


def set_file_format(scene, format):
    """Set the format, also when the scene is set to write video (Blender 5 keeps images and video apart)."""
    settings = scene.render.image_settings
    old = getattr(settings, "media_type", None)
    unknown = ValueError(f"Unknown format '{format}'. Use one of {', '.join(EXTENSIONS)}.")
    if format not in {item.identifier for item in settings.bl_rna.properties["file_format"].enum_items_static}:
        raise unknown
    name = settings.file_format
    video = format in {"FFMPEG", "AVI_JPEG", "AVI_RAW"}
    for media in (("VIDEO",) if video else ("IMAGE", "MULTI_LAYER_IMAGE")) if old else (None,):
        try:
            if media:
                settings.media_type = media
            settings.file_format = format
            return
        except TypeError:
            continue
    if old:
        settings.media_type = old
        settings.file_format = name
    raise unknown


@contextlib.contextmanager
def output_settings_kept(scene):
    """Put the output path and format of the scene back: a single picture has its own."""
    render, settings = scene.render, scene.render.image_settings
    path, values = render.filepath, [(name, getattr(settings, name)) for name in _KEPT if hasattr(settings, name)]
    space = getattr(settings, "linear_colorspace_settings", None)
    space_name = space and space.name
    try:
        yield
    finally:
        render.filepath = path
        for name, value in values:
            with contextlib.suppress(TypeError):    # e.g. no color depth for video
                setattr(settings, name, value)
        if space:       # a change of the format resets it
            with contextlib.suppress(TypeError):
                space.name = space_name


def camera_markers(scene):
    """[(marker, camera)]: markers on the timeline that switch the camera, also when one picture is rendered."""
    return [(marker, marker.camera) for marker in scene.timeline_markers if marker.camera]


def strips_render(scene):
    """True if a render shows the Video Sequencer and not a camera."""
    editor = scene.sequence_editor if scene.render.use_sequencer else None
    strips = getattr(editor, "strips", None) or getattr(editor, "sequences", ())      # named sequences before Blender 4.4
    return any(strip.type != 'SOUND' and not strip.mute for strip in strips)


@contextlib.contextmanager
def own_camera(scene):
    """Let the caller choose scene.camera for each picture; afterwards everything is as before."""
    active, markers, sequencer = scene.camera, camera_markers(scene), scene.render.use_sequencer
    try:
        if strips_render(scene):
            scene.render.use_sequencer = False
        for marker, _camera in markers:
            marker.camera = None
        yield
    finally:
        for marker, camera in markers:
            marker.camera = camera
        scene.render.use_sequencer = sequencer
        scene.camera = active


def _glass(mat):
    """True for a material through which other objects should be seen."""
    return any(_glass_node(node) for node in mat.node_tree.nodes) if mat.node_tree else False


def _glass_node(node, groups=()):
    """groups: the group nodes that the node is in, the outer one first."""
    weight = node.inputs.get("Transmission Weight") or node.inputs.get("Transmission") if node.type == 'BSDF_PRINCIPLED' else None
    return node.type in ('BSDF_GLASS', 'BSDF_REFRACTION') or bool(weight and input_value(weight, groups) != 0)


def input_value(socket, groups=()):
    """The value of a socket, also when it is an input of the node group or a Value node. None: something else makes it."""
    for _ in range(100):        # reroutes can go in a circle
        if not socket.is_linked:
            return socket.default_value
        link = socket.links[0] if socket.links else None
        if not link or link.is_muted:
            return None
        if link.from_node.type == 'VALUE':
            return link.from_socket.default_value
        if link.from_node.type == 'REROUTE':
            socket = link.from_node.inputs[0]
        elif link.from_node.type == 'GROUP_INPUT' and groups:
            socket, groups = next(s for s in groups[-1].inputs if s.identifier == link.from_socket.identifier), groups[:-1]
        else:
            return None
    return None


def show_behind(mat):
    """Let EEVEE show what is behind a new glass material. Returns a sentence when the scene does not do that, or None."""
    if hasattr(mat, "use_raytrace_refraction"):
        mat.use_raytrace_refraction = True
    return _behind_note(bpy.context.scene, [mat])


def _behind_note(scene, materials):
    if "EEVEE" not in scene.render.engine or not hasattr(scene.eevee, "use_raytracing"):
        return None
    names = [mat.name for mat in materials if _glass(mat) and not (scene.eevee.use_raytracing and getattr(mat, "use_raytrace_refraction", True))]
    if not names:
        return None
    return (f"EEVEE does not show the objects behind glass ({', '.join(names[:5])}). It needs scene.eevee.use_raytracing and "
            "use_raytrace_refraction of the material; or render with CYCLES. Glass behind other glass shows only in CYCLES.")


def _compositor_changes(scene):
    """True if the compositor does more than to hand the rendered picture on."""
    if bpy.app.version >= (5, 0):
        tree = getattr(scene, "compositing_node_group", None)
    else:
        tree = scene.node_tree if scene.use_nodes else None
    if tree is None or not scene.render.use_compositing:
        return False
    for node in tree.nodes:
        if node.type in ('COMPOSITE', 'GROUP_OUTPUT') and node.inputs and node.inputs[0].is_linked:
            source = node.inputs[0].links[0].from_node
            while source.type == 'REROUTE' and source.inputs[0].is_linked:
                source = source.inputs[0].links[0].from_node
            if source.type not in ('R_LAYERS', 'GROUP_INPUT'):
                return True
    return False


def set_samples(scene, samples, warnings):
    """Set the render samples of the current engine. Returns what it has now."""
    engine = scene.render.engine
    if engine == "CYCLES":
        return checks.assign(scene.cycles, "samples", samples, warnings=warnings)
    for name in ("taa_render_samples", "samples"):
        if engine in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE") and hasattr(scene.eevee, name):
            return checks.assign(scene.eevee, name, samples, "samples", warnings)
    warnings.append(f"samples has no effect in {engine}.")
    return samples


def _samples(scene):
    if scene.render.engine == "CYCLES":
        return scene.cycles.samples
    return getattr(scene.eevee, "taa_render_samples", None) if "EEVEE" in scene.render.engine else None


class Frame:
    """Checked resolution, samples and engine for rendering tools. These stay in the scene; note() says so."""

    def __init__(self, resolution_x, resolution_y, samples=None, engine=None):
        self.size = [checks.number(name, value, low=1, integer=True)
                     for name, value in (("resolution_x", resolution_x), ("resolution_y", resolution_y))]
        self.samples = None if samples is None else checks.number("samples", samples, low=1, integer=True)
        self.engine = engine
        self.warnings = []

    def _state(self, scene):
        render = scene.render
        return {"engine": render.engine, "resolution": f"{render.resolution_x}x{render.resolution_y} at {render.resolution_percentage}%",
                "samples": _samples(scene)}

    def apply(self, scene):
        render = scene.render
        self.before = self._state(scene)
        self._old = render.engine, render.resolution_x, render.resolution_y, render.resolution_percentage
        if self.engine is not None:
            _set_engine(scene, self.engine)
        self._old_samples = self.before["samples"], _samples(scene)
        checks.assign(render, "resolution_x", self.size[0], warnings=self.warnings)
        checks.assign(render, "resolution_y", self.size[1], warnings=self.warnings)
        render.resolution_percentage = 100
        if self.samples is not None:
            self.samples = set_samples(scene, self.samples, self.warnings)
        suffixes = _view_suffixes(scene)
        if suffixes:
            self.warnings.append(f"Stereoscopy writes one file per view, with {', '.join(suffixes)} behind the name. The reply has the first.")
        if render.use_border:
            self.warnings.append("The scene has a render region (Ctrl+B), so only that part is rendered.")

    def take_back(self, scene):
        render = scene.render
        if self._old_samples[1] is not None and self.samples is not None:
            set_samples(scene, self._old_samples[1], [])
        render.engine, render.resolution_x, render.resolution_y, render.resolution_percentage = self._old

    def note(self, scene):
        after = self._state(scene)
        changed = [f"{key} {self.before[key]} -> {after[key]}" for key in after if after[key] != self.before[key]]
        return f"Also changed in the scene, and kept: {', '.join(changed)}." if changed else None


def render_still(scene, path, format, warnings=None):
    """Render one picture, with an alpha channel when the background is transparent. Returns the path of the file Blender wrote.

    Call it inside output_settings_kept().
    """
    set_file_format(scene, format)
    settings = scene.render.image_settings
    if scene.render.film_transparent and settings.color_mode == 'RGB':      # JPEG leaves it at RGB, also for the PNG after it
        try:
            settings.color_mode = 'RGBA'
        except TypeError:
            note = f"The background is transparent, but {format} has no alpha channel, so it is black in the file. Use PNG to keep it."
            if warnings is not None and note not in warnings:
                warnings.append(note)
    scene.render.filepath = path
    return _written(scene, path, lambda: bpy.ops.render.render(write_still=True))


def _view_suffixes(scene):
    """What Blender puts behind the name when every view of a stereo render gets its own file."""
    render = scene.render
    if not render.use_multiview or render.image_settings.views_format != 'INDIVIDUAL':
        return []
    stereo = render.views_format == 'STEREO_3D'
    return [view.file_suffix for view in render.views if view.use and (not stereo or view.name in ("left", "right"))]


def _size(scene, path):
    """Width and height of the picture that was written."""
    render = scene.render
    if render.use_border and render.use_crop_to_border or render.use_multiview:      # two views can be side by side
        image = bpy.data.images.load(path, check_existing=False)
        try:
            return list(image.size)
        finally:
            bpy.data.images.remove(image)
    return [render.resolution_x, render.resolution_y]


def _written(scene, path, render):
    """Run an operator that writes a picture to scene.render.filepath. Returns the path of the file."""
    # Blender puts its own extension in the place of another picture extension, or behind the name
    own = scene.render.file_extension
    stem, ext = os.path.splitext(path)
    places = [name for suffix in _view_suffixes(scene) for name in (stem + suffix + ext, stem + suffix + own, path + suffix + own)]
    places = list(dict.fromkeys([*places, path, path + own, stem + own]))
    before = {place: os.stat(place).st_mtime_ns for place in places if os.path.isfile(place)}
    result = render()
    written = [p for p in places if os.path.isfile(p) and os.stat(p).st_mtime_ns != before.get(p)]
    if result == {"FINISHED"} and not written:      # some drives count time in steps of 2 s
        written = [p for p in places if os.path.isfile(p) and time.time() - os.stat(p).st_mtime < 3]
    if result != {"FINISHED"} or not written:
        raise RuntimeError(f"Render did not complete successfully: there is no new file at {path}")
    return written[0]


def _picture_path(name, value):
    """Full path for a picture. Refuses to write it over a file of another kind, e.g. a .blend file."""
    path = os.path.abspath(bpy.path.abspath(checks.text(name, value)))
    ext = os.path.splitext(path)[1].lower()
    if os.path.isdir(path):
        raise ValueError(f"{name} {path} is a folder. Add a file name.")
    if os.path.isfile(path) and ext and ext not in _FORMAT_OF:
        raise ValueError(f"{path} exists and '{ext}' is no picture format these tools write. Choose another name.")
    if os.path.isfile(path):
        same = {image for image in bpy.data.images if image.source == 'FILE' and image.filepath_raw
                and os.path.normcase(os.path.abspath(bpy.path.abspath(image.filepath_raw, library=image.library))) == os.path.normcase(path)}
        for image, users in bpy.data.user_map(subset=same).items() if same else ():
            names = [u.name for u in users if not isinstance(u, (bpy.types.Screen, bpy.types.WindowManager))
                     and not (isinstance(u, (bpy.types.Material, bpy.types.NodeTree)) and not u.users)]      # a leftover that nothing uses
            if names:
                raise ValueError(f"{path} is the picture of the image '{image.name}', which {', '.join(sorted(names)[:5])} uses. Choose another name.")
    return path


def get_viewport_screenshot(filepath=None):
    """Capture a screenshot of the active 3D viewport.

    Uses ``bpy.ops.render.opengl(write_still=True)`` which is the most
    reliable method across platforms and Blender versions.  The render
    output path is temporarily swapped so the image is written to the
    requested *filepath*, then the original path is restored.

    Args:
        filepath: Destination PNG path.  When *None* a temporary file is
            used automatically.

    Returns:
        dict with ``filepath`` and ``image_base64`` (base64-encoded PNG).
    """

    scene = bpy.context.scene
    render = scene.render

    # Determine output path
    if filepath is None:
        tmp_dir = tempfile.gettempdir()
        filepath = os.path.join(tmp_dir, "bmpro_screenshot.png")

    # Normalise to absolute path (resolves Blender '//' prefix too)
    filepath = _picture_path("filepath", filepath)

    # Ensure the directory exists
    dirpath = os.path.dirname(filepath)
    if dirpath:
        os.makedirs(dirpath, exist_ok=True)

    with output_settings_kept(scene):
        # Configure output for our screenshot
        set_file_format(scene, "PNG")
        render.filepath = filepath
        render.image_settings.color_mode = "RGBA"

        # Use opengl render – this captures the viewport reliably
        # (Fix for issue #189: bpy.ops.screen.screenshot is unreliable
        #  because it depends on window-manager context and may capture
        #  the wrong region or fail silently on headless setups.)
        filepath = _written(scene, filepath, lambda: bpy.ops.render.opengl(write_still=True))

        # Read the written file, resize, and encode to base64
        return {
            "filepath": filepath,
            "image_base64": _image_to_thumbnail_base64(filepath),
        }


_ENGINE_NAMES = {
    "EEVEE": ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"), "BLENDER_EEVEE": ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"),
    "BLENDER_EEVEE_NEXT": ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"), "WORKBENCH": ("BLENDER_WORKBENCH",),
}


def _set_engine(scene, engine):
    """EEVEE is BLENDER_EEVEE_NEXT in Blender 4.2 to 4.5, and BLENDER_EEVEE before and after."""
    for name in _ENGINE_NAMES.get(str(engine).strip().upper(), (str(engine).strip().upper(),)):
        try:
            scene.render.engine = name
            return
        except TypeError:
            continue
    raise ValueError(f"Unknown render engine: {engine!r}. Use CYCLES, EEVEE or BLENDER_WORKBENCH.")


def set_render_engine(engine):
    """Set the render engine.

    Args:
        engine: One of ``CYCLES``, ``BLENDER_EEVEE_NEXT`` (4.x),
            ``BLENDER_EEVEE`` (3.x and 5.x), or ``BLENDER_WORKBENCH``.
            For EEVEE the function tries ``BLENDER_EEVEE_NEXT`` first and
            falls back to ``BLENDER_EEVEE`` for compatibility.

    Returns:
        dict with the active ``engine`` name.
    """

    scene = bpy.context.scene
    try:
        _set_engine(scene, engine)
    except ValueError as e:
        return {"error": str(e)}
    return {"engine": scene.render.engine}


def _cut_off(scene, camera, old_x, old_y):
    """Names of objects with faces that a picture of the old size showed whole, and one of the size of now does not."""
    render = scene.render
    if abs(old_x / old_y - render.resolution_x / render.resolution_y) <= 0.01 or not camera or camera.type != 'CAMERA' or camera.data.type == 'PANO':
        return []
    graph = bpy.context.evaluated_depsgraph_get()
    lens, flat = camera.evaluated_get(graph).data, camera.data.type == 'ORTHO'
    to_camera = camera.evaluated_get(graph).matrix_world.normalized()
    if not to_camera.determinant():         # scale 0: Blender renders something, but nothing can be told about it
        return []
    to_camera = np.array(to_camera.inverted())

    def sides():
        frame = np.array(lens.view_frame(scene=scene))
        frame = frame[:, :2] / (1 if flat else -frame[0, 2])
        return frame.min(0), frame.max(0)
    now, size = sides(), (render.resolution_x, render.resolution_y)
    try:
        render.resolution_x, render.resolution_y = old_x, old_y
        before = sides()
    finally:
        render.resolution_x, render.resolution_y = size

    def inside(points, picture):
        depth = -points[:, 2:]
        place, slack = points[:, :2] / (1 if flat else np.maximum(depth, 1e-9)), 1e-3 * (picture[1] - picture[0])
        return bool((depth > 0).all() and (place >= picture[0] - slack).all() and (place <= picture[1] + slack).all())

    rendered = io_handlers._rendered_objects(bpy.context.view_layer.layer_collection)
    whole, cut = {}, {}
    points_left = 30_000_000
    if len(graph.object_instances) > 20000:     # would take longer than many a render
        return []
    for inst in graph.object_instances:
        obj, maker = inst.object, (inst.parent or inst.object).original
        if obj.type != 'MESH' or not whole.get(maker, True) or maker.hide_render or not maker.visible_camera or maker not in rendered \
                or not obj.data.polygons:
            continue
        matrix = to_camera @ np.array(inst.matrix_world)
        points = np.array(obj.bound_box)
        for exact in (False, True):         # the box is enough when all of it is in both pictures
            if exact:
                points_left -= len(obj.data.vertices)
                if points_left < 0:
                    return []
                points = np.empty(len(obj.data.vertices) * 3, np.float32)
                obj.data.vertices.foreach_get("co", points)
                points = points.reshape(-1, 3)
            seen = points @ matrix[:3, :3].T + matrix[:3, 3]
            if not exact and not inside(seen.mean(0, keepdims=True), before):
                whole[maker] = False
                break
            whole[maker] = inside(seen, before)
            if whole[maker] and inside(seen, now):
                break
        else:
            cut[maker] = whole[maker]
    return [o.name for o in cut if whole[o]]


def render_image(output_path, resolution_x=1920, resolution_y=1080,
                 samples=128, engine=None):
    """Render the current scene to an image file.

    Args:
        output_path: Destination file path.  The format is derived from
            the file extension (``.png``, ``.jpg``, ``.exr``, etc.).
        resolution_x: Horizontal resolution in pixels.
        resolution_y: Vertical resolution in pixels.
        samples: Number of render samples.
        engine: Optional render engine to use (see :func:`set_render_engine`).

    The resolution, samples and engine stay in the scene (``note`` says what
    changed); its output path and format do not change.

    Returns:
        dict with ``filepath`` (the file that was written), ``resolution``,
        ``engine``, ``samples``, and ``image_base64``.
    """

    scene = bpy.context.scene
    path = _picture_path("output_path", output_path)
    frame = Frame(resolution_x, resolution_y, samples, engine)

    ext = os.path.splitext(path)[1].lower()
    file_format = _FORMAT_OF.get(ext, "PNG")
    os.makedirs(os.path.dirname(path), exist_ok=True)

    camera = scene.camera
    with output_settings_kept(scene):
        frame.apply(scene)
        try:
            written = render_still(scene, path, file_format, frame.warnings)
        except Exception:
            frame.take_back(scene)
            raise
        finally:
            used, scene.camera = scene.camera, camera
        image_base64 = _image_to_thumbnail_base64(written)
        real_size = _size(scene, written)

    if strips_render(scene):
        frame.warnings.append("The picture shows the Video Sequencer, because it has strips. Turn off Post Processing > Sequencer in the "
                              "output properties (scene.render.use_sequencer) to render the camera.")
    elif _compositor_changes(scene):
        frame.warnings.append("The compositor of the scene changed the picture. Set scene.render.use_compositing to False to render without it.")
    if not strips_render(scene) and used != camera:
        frame.warnings.append(f"The picture is from camera '{used.name}', not from the active camera '{camera.name if camera else None}': "
                              "a timeline marker switches to it at this frame.")
    if scene.render.film_transparent and "EEVEE" in scene.render.engine:
        catchers = [obj.name for obj in scene.objects if obj.is_shadow_catcher and obj.type not in checks._NO_SIZE and not obj.hide_render]     # True for every light
        if catchers:
            frame.warnings.append(f"EEVEE shows {', '.join(catchers[:5])} as an ordinary object: only Cycles knows a shadow catcher.")
    worn = {(obj, slot.material) for obj in scene.objects if not obj.hide_render for slot in obj.material_slots if slot.material}
    glass = _behind_note(scene, sorted({mat for _obj, mat in worn}, key=lambda mat: mat.name))
    frame.warnings.append(glass)
    if ext and ext not in _FORMAT_OF:
        frame.warnings.append(f"'{ext}' is no picture format these tools write, so the file is a PNG.")
    reply = {
        "filepath": written,
        "resolution": real_size,
        "engine": scene.render.engine,
        "samples": frame.samples,
        "image_base64": image_base64,
    }
    if frame.note(scene):
        reply["note"] = frame.note(scene)
        _engine, old_x, old_y, _percent = frame._old
        cut = [] if strips_render(scene) else _cut_off(scene, used, old_x, old_y)
        if cut:
            more = f" and {len(cut) - 5} more" if len(cut) > 5 else ""
            reply["note"] += (f" The picture has another shape than before and cuts off {', '.join(map(repr, cut[:5]))}{more}, which it showed "
                              "whole before: call frame_selected_objects again and render again.")
    if not glass and "EEVEE" in scene.render.engine and hasattr(scene.eevee, "use_raytracing"):
        clear = {mat for _obj, mat in worn if _glass(mat)}
        if sum(mat in clear for _obj, mat in worn) > 1:
            reply["note"] = " ".join(filter(None, (reply.get("note"), "EEVEE does not show glass behind other glass (a drink in a glass); CYCLES does.")))
    return checks.with_warnings(reply, frame.warnings)


def set_render_output(format="PNG", path=None, color_depth=None,
                      compression=None, quality=None):
    """Configure render output settings.

    Args:
        format: Image format – ``PNG``, ``JPEG``, ``BMP``, ``TIFF``,
            ``OPEN_EXR``, ``HDR``.
        path: Optional output directory / file path.
        color_depth: Bits per channel (``8``, ``16``, ``32`` – availability
            depends on format).
        compression: PNG compression percentage (0-100).
        quality: JPEG quality percentage (0-100).

    Returns:
        dict describing the current output settings.
    """

    scene = bpy.context.scene
    render = scene.render
    img = render.image_settings

    format = format_name(format)
    if path is not None:
        checks.text("path", path)
    if compression is not None:
        compression = checks.number("compression", compression, 0, 100, integer=True)
    if quality is not None:
        quality = checks.number("quality", quality, 0, 100, integer=True)

    warnings = []
    old = [(name, getattr(img, name)) for name in _KEPT if hasattr(img, name)]
    set_file_format(scene, format)
    if color_depth is not None:
        try:
            img.color_depth = str(color_depth)
        except TypeError:
            for name, value in old:
                with contextlib.suppress(TypeError):
                    setattr(img, name, value)
            raise ValueError(f"color_depth {color_depth} is not possible in {format}. PNG and TIFF have 8 and 16, "
                             "OPEN_EXR 16 and 32, HDR 32, the others 8.") from None
    if path is not None:
        render.filepath = path

    if compression is not None:
        img.compression = compression
        if format != "PNG":
            warnings.append(f"compression has no effect in {format}. Only PNG uses it.")
    if quality is not None:
        img.quality = quality
        if format not in ("JPEG", "WEBP"):
            warnings.append(f"quality has no effect in {format}. Only JPEG and WEBP use it.")

    return checks.with_warnings({
        "file_format": img.file_format,
        "filepath": render.filepath,
        "color_depth": img.color_depth,
        "color_mode": img.color_mode,
        "compression": img.compression,
        "quality": img.quality,
    }, warnings)


def set_render_settings(samples=None, use_denoising=None, denoiser=None,
                        film_transparent=None, use_motion_blur=None,
                        use_bloom=None, use_ambient_occlusion=None):
    """Set various render settings for the active scene.

    Handles both Cycles and EEVEE engine-specific properties gracefully.

    Returns:
        dict summarising the updated settings.
    """

    scene = bpy.context.scene
    render = scene.render
    engine = render.engine

    warnings = []
    eevee = engine in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE")
    if samples is not None:
        samples = checks.number("samples", samples, low=1, integer=True)

    # --- Denoising ---
    if denoiser is not None:        # first: this one can be refused
        if engine != "CYCLES" or not hasattr(scene.cycles, "denoiser"):
            warnings.append(f"denoiser has no effect in {engine}. Only Cycles has one.")
        else:
            try:
                scene.cycles.denoiser = checks.text("denoiser", denoiser).strip().upper()
            except TypeError as e:
                raise ValueError(f"denoiser '{denoiser}' is not available on this computer: {str(e).split('enum ')[-1]}") from None
    if use_denoising is not None:
        if engine == "CYCLES":
            scene.cycles.use_denoising = bool(use_denoising)
        elif eevee and hasattr(render, "use_eevee_denoising"):
            render.use_eevee_denoising = bool(use_denoising)
        else:
            warnings.append(f"use_denoising has no effect in {engine} in this version of Blender.")

    # --- Samples ---
    if samples is not None:
        set_samples(scene, samples, warnings)

    # --- Film transparent ---
    if film_transparent is not None:
        render.film_transparent = bool(film_transparent)

    # --- Motion blur --- (EEVEE had its own switch before Blender 4.2)
    own_blur = scene.eevee if eevee and hasattr(scene.eevee, "use_motion_blur") else render
    if use_motion_blur is not None:
        own_blur.use_motion_blur = bool(use_motion_blur)

    # --- Bloom and ambient occlusion (EEVEE before Blender 4.2) ---
    for label, name, value in (("use_bloom", "use_bloom", use_bloom), ("use_ambient_occlusion", "use_gtao", use_ambient_occlusion)):
        if value is not None:
            if hasattr(scene.eevee, name):
                setattr(scene.eevee, name, bool(value))
            else:
                warnings.append(f"{label} has no effect: this version of Blender does not have it.")

    # --- Build response ---
    result = {"engine": engine}

    if engine == "CYCLES":
        result["samples"] = scene.cycles.samples
        result["use_denoising"] = scene.cycles.use_denoising
        if hasattr(scene.cycles, "denoiser"):
            result["denoiser"] = scene.cycles.denoiser
    elif engine in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"):
        if hasattr(scene.eevee, "taa_render_samples"):
            result["samples"] = scene.eevee.taa_render_samples
        elif hasattr(scene.eevee, "samples"):
            result["samples"] = scene.eevee.samples
        if hasattr(scene.eevee, "use_bloom"):
            result["use_bloom"] = scene.eevee.use_bloom
        if hasattr(scene.eevee, "use_gtao"):
            result["use_ambient_occlusion"] = scene.eevee.use_gtao

    result["film_transparent"] = render.film_transparent
    result["use_motion_blur"] = own_blur.use_motion_blur

    return checks.with_warnings(result, warnings)


HANDLERS = {
    "get_viewport_screenshot": get_viewport_screenshot,
    "set_render_engine": set_render_engine,
    "render_image": render_image,
    "set_render_output": set_render_output,
    "set_render_settings": set_render_settings,
}
