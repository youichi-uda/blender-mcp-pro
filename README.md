# Blender MCP Pro

Control Blender entirely from AI assistants (Claude Code, Claude Desktop, Cursor, Windsurf) via MCP.

**134 tools across 17 categories** — Scene management, materials, shader nodes, lights, modifiers, animation, geometry nodes (with scatter/array templates), camera, rendering, import/export, UV/texture, batch processing, asset integration (Poly Haven, Sketchfab), rigging, rig diagnostics, scene utilities, workflow presets, and code execution.

## Pricing

| | Subscription | One-Time Purchase |
|---|---|---|
| **Price** | $5/month (7-day free trial) | $15 |
| **Platform** | [Gumroad](https://y1uda.gumroad.com/l/bmp) | [itch.io](https://y1uda.itch.io/blender-mcp-pro) |
| **Updates** | Included while subscribed | Lifetime updates |

## Get Started

1. **Purchase on [itch.io](https://y1uda.itch.io/blender-mcp-pro)** ($15 one-time) or **subscribe on [Gumroad](https://y1uda.gumroad.com/l/bmp)** ($5/month with 7-day free trial)
2. Download the ZIP containing the MCP server and this addon
3. Follow the setup instructions below

## Requirements

- **Blender 4.2 LTS or newer** (5.2 LTS recommended). Blender 4.0 and 4.1 are not supported
- **Python 3.10+** (for the MCP server)
- MCP-compatible client (Claude Code / Claude Desktop / Cursor / Windsurf / OpenAI Codex CLI)

**Platforms:** Windows, macOS and Linux. Version 1.5.1 was tested with the official builds from blender.org. On macOS 27 (Apple Silicon), without a window, the tests of all tools passed with Blender 5.3.0, 5.2.3, 4.5.18 LTS and 4.2.23 LTS. In the window, whole jobs with undo and export passed with Blender 5.2.3, 4.5.18 LTS and 4.2.23 LTS on Ubuntu 26.04 (x86-64), and with Blender 5.2.3 on Windows 11. Not tested: this version on Windows with Blender 4.5 and 4.2, importing the exported files into Unity and Unreal, Intel Macs, other Linux distributions, Wayland sessions, and the Snap, Flatpak and Steam builds of Blender.

## Installation

After extracting the downloaded ZIP you should see:

```
blender_mcp_pro.zip   <- the Blender addon (install this in Blender)
blender-mcp-pro.mcpb  <- Claude Desktop extension (optional one-click server install)
server/               <- the MCP server (Python)
skills/               <- Agent Skills (see below)
README.md
```

### 1. Install MCP server dependencies

**Windows**

```bash
cd server
pip install -r requirements.txt
```

**macOS and Linux**

```bash
cd server
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

This makes a virtual environment in `server/.venv`. Without one, Homebrew's Python on macOS and
the Python of recent Linux distributions refuse the install with `externally-managed-environment`.
They often have no `python` command either, only `python3`.

> **On macOS and Linux, use the full path of `<path>/server/.venv/bin/python` wherever this README
> says `python`**: in the client configs of step 3 and in the commands further down.

- **macOS:** the `python3` that comes with Apple's developer tools can be older than 3.10 (check with
  `python3 --version`). If it is, install a newer Python first, for example from Homebrew or python.org.
- **Linux:** if `python3 -m venv` says `ensurepip is not available`, install your distribution's
  venv package first (`python3-venv` on Ubuntu and Debian).
  Blender keeps add-ons installed from disk in `~/.config/blender/<version>/scripts/addons/`.

> Requires the MCP Python SDK **1.x** (`mcp[cli]>=1.2.0,<2`, pinned in
> `requirements.txt`). MCP SDK 2.x is not compatible. If the server fails to
> start with `No module named 'mcp.server.fastmcp'`, run the install command above again.

### 2. Install the Blender addon

1. Open Blender → **Edit > Preferences > Add-ons**
2. Click the dropdown (▾) at the top right → **Install from Disk…**
3. Select **`blender_mcp_pro.zip`** (the inner ZIP, not the outer download)
4. Enable **"Blender MCP Pro"** in the add-ons list
5. Open the 3D Viewport sidebar (N key) → **BM Pro** tab → **Start Server**

> Tested on Blender 4.2 LTS, 4.5 LTS and 5.2 LTS. If "Blender MCP Pro" does not appear after installing,
> make sure you selected the inner `blender_mcp_pro.zip` and not the outer
> `blender-mcp-pro-vX.Y.Z.zip` you downloaded.

### 3. Configure your MCP client

Add the following to your MCP client config. Replace `<path>` with the actual path where you extracted the ZIP.

On macOS and Linux also replace `"python"` with the Python of the virtual environment from step 1. Write the full path, because `~` does not work in these files:

```json
"command": "<path>/server/.venv/bin/python"
```

> **License key**
> - **itch.io** ($15 one-time): no license key. Omit the `env` block entirely.
> - **Gumroad** ($5/month): include `BLENDER_MCP_PRO_LICENSE` with the key from your Gumroad receipt email.

#### Claude Code (`~/.claude.json`)

**itch.io (no license key):**

```json
{
  "mcpServers": {
    "blender-mcp-pro": {
      "command": "python",
      "args": ["<path>/server/server.py"]
    }
  }
}
```

**Gumroad (with license key):**

```json
{
  "mcpServers": {
    "blender-mcp-pro": {
      "command": "python",
      "args": ["<path>/server/server.py"],
      "env": {
        "BLENDER_MCP_PRO_LICENSE": "YOUR-LICENSE-KEY"
      }
    }
  }
}
```

#### Claude Desktop (`claude_desktop_config.json`)

Same shape as above — pick the itch.io or Gumroad variant depending on where you purchased.

**Or install the extension:** double-click `blender-mcp-pro.mcpb` from the download to install it in Claude Desktop. Claude Desktop installs Python and the server's dependencies itself, so you can skip step 1 and the config file. The install screen asks for anything the server needs and has an optional MCP Pro Gate field. You still install the Blender addon (step 2).

#### Cursor / Windsurf

Add `server/server.py` in your MCP settings. itch.io customers don't need any environment variables; Gumroad customers should set `BLENDER_MCP_PRO_LICENSE`.

#### OpenAI Codex CLI (`~/.codex/config.toml`)

Tested with Codex CLI 0.155.1 and Blender 5.2, over stdio and Streamable HTTP.

```toml
[mcp_servers.blender-mcp-pro]
command = "python"
args = ["<path>/server/server.py"]
default_tools_approval_mode = "approve"

[mcp_servers.blender-mcp-pro.env]
BLENDER_MCP_PRO_EAGER = "1"
# BLENDER_MCP_PRO_LICENSE = "YOUR-LICENSE-KEY"   # Gumroad only
```

For the Streamable HTTP server (see below), use `url = "http://127.0.0.1:8000/mcp/"` instead of `command` / `args`, and set `BLENDER_MCP_PRO_EAGER=1` in the environment of the `server.py` process.

Known limitations with Codex CLI:

- **Codex does not pick up tools added by `enable_tools()`.** The call succeeds, but the new tools do not appear in Codex's tool list during the session, so only the 18 core tools stay callable. Set `BLENDER_MCP_PRO_EAGER=1` (as above) so all tools are registered at startup; see [Eager mode](#eager-mode-for-clients-without-toolslist_changed-support).
- **`codex exec` refuses MCP tool calls without approval.** In non-interactive runs every call fails with `MCP tool call requires approval, but approval policy is never` unless the server has `default_tools_approval_mode = "approve"`. That setting runs every Blender MCP Pro tool without asking, including `execute_python`. Leave it out if you want to approve calls yourself.

## Updating

When a new version is released:

1. Download the latest ZIP from your Gumroad library or itch.io
2. Extract and overwrite the existing `server/` folder, then repeat the install commands of [step 1](#1-install-mcp-server-dependencies)
3. In Blender: **Edit > Preferences > Add-ons** → remove the old "Blender MCP Pro"
4. Install the new `blender_mcp_pro.zip` and enable it
5. Restart Blender

Your MCP client config does not need to change (Gumroad customers: keep the same license key).

## Usage

1. Start the addon server in Blender (N panel → **BM Pro** → **Start Server**)
2. Launch your MCP client (e.g., Claude Code)
3. Control Blender with natural language!

### Streamable HTTP Transport (optional)

By default, the MCP server uses stdio transport. For remote connections or web-based clients, you can use Streamable HTTP:

```bash
python server/server.py --transport streamable-http --port 8000
```

Then configure your MCP client to connect to `http://127.0.0.1:8000/mcp/`.

### Examples

```
"Create a Suzanne and add SubSurf and Bevel modifiers"
"Create a glass material and apply it"
"Set up three-point lighting"
"Set the camera to 85mm lens and track the object"
"Add a rotation animation"
"Render at 1920x1080 with Cycles"
```

## Architecture

```
AI Assistant (Claude / Cursor / Windsurf)
    │
    │ MCP Protocol (stdio)
    ▼
MCP Server (server.py)
    │
    │ TCP Socket (localhost:9877)
    ▼
Blender Addon (this repo)
    │
    │ bpy API (main thread)
    ▼
Blender
```

## Tool Categories

| Category | Description |
|----------|-------------|
| Scene & Objects | Create, transform, delete objects, manage collections |
| Materials | Principled BSDF material setup |
| Shader Nodes | Full node tree control, active node (bake target), Color Ramp stops |
| Lights | Point/Sun/Spot/Area, three-point lighting |
| Modifiers | 22 modifier types (SubSurf, Bevel, Boolean, Array...) |
| Animation | Keyframes, interpolation, actions, NLA |
| Geometry Nodes | Build node networks, scatter setup, array along curve |
| Camera | Lens, DOF, tracking, auto-framing |
| Render | Engine settings, render to file, viewport screenshot |
| Import/Export | FBX, OBJ, GLTF/GLB, USD, STL, DAE (up to Blender 4.5), PLY, SVG, ABC |
| UV & Texture | 7 unwrap methods, texture baking |
| Batch Processing | Multi-camera render, turntable |
| Assets | Poly Haven, Sketchfab integration |
| Rigging | Armature, bones, vertex groups, bone constraints (add/update/remove/list, IK and limit settings) |
| Rig Diagnostics | Rig health check, bone naming fix, weight normalization, bone mirroring |
| Scene Utilities | Scene cleanup, batch rename, apply transforms, mesh analysis |
| Workflows | One-command PBR material, studio render setup, export preparation |

## Lazy Loading

Only 18 core tools are loaded initially. Use `list_tool_categories()` to see all categories, then `enable_tools(category)` to activate on demand.

### Eager mode (for clients without `tools/list_changed` support)

Some MCP clients — notably **VS Code GitHub Copilot Chat** and **OpenAI Codex CLI** — ignore the `notifications/tools/list_changed` message that `enable_tools()` sends, so newly activated tools never become visible in the tool picker. If you hit this, launch the server with `BLENDER_MCP_PRO_EAGER=1` to pre-register every category at startup:

```json
{
  "mcpServers": {
    "blender-mcp-pro": {
      "command": "python",
      "args": ["<path>/server/server.py"],
      "env": {
        "BLENDER_MCP_PRO_EAGER": "1"
      }
    }
  }
}
```

(Gumroad customers: also include `"BLENDER_MCP_PRO_LICENSE": "YOUR-LICENSE-KEY"` in the `env` block.)

Claude Desktop and Claude Code handle `list_changed` correctly and do not need this flag. OpenAI Codex CLI needs it (see the Codex CLI section above).

## Screenshots and renders

`get_viewport_screenshot` and `render_image` return an image the model can see: a JSON text item with the metadata (`filepath`, size, mime type) and an MCP image item with the thumbnail. The full-size file stays at `filepath`. Since 1.4.0 the JSON text no longer contains `image_base64`; scripts that read it can use the image item, or set `BLENDER_MCP_PRO_IMAGE_JSON=1` in the server `env` block to keep `image_base64` in the JSON as well.

## MCP Pro Gate (optional safe & lean mode)

MCP Pro Gate is **off by default**: nothing changes unless you turn it on. It runs inside the MCP server (`server/mcp_pro_gate.py`, no extra packages), and you turn it on per server with the `env` block of your MCP client config:

| `MCP_PRO_GATE` | What it does |
|---|---|
| `1` | **Guard.** Checks the code sent to `execute_python` before it reaches Blender, applies your tool rules, and writes an audit log of every call. |
| `lean` | Guard, plus **lean mode**: the client sees only the core tools. `execute_python` is hidden, so the model uses the dedicated tools, and the tool list costs far fewer input tokens. Categories still work through `enable_tools(category)`. `BLENDER_MCP_PRO_EAGER` is ignored in lean mode. |

```json
"env": {
  "MCP_PRO_GATE": "1"
}
```

**What the code check blocks by default:** imports outside an allowlist (`bpy`, `bmesh`, `mathutils`, `math`, `numpy`, `json`, …), starting processes (`os.system`, `subprocess`), network access (`socket`, `urllib`, `bpy.ops.wm.url_open`), writing files (`open(..., "w")`, `os.remove`, `shutil`, `bpy.ops.wm.save_as_mainfile`, exporters), reading files (`open()`, `os.listdir`, `bpy.data.images.load`), environment variables (`os.environ`), code that stays installed (`bpy.app.handlers`, timers, add-on install, preferences), `exec`/`eval`, dunder tricks such as `().__class__.__subclasses__()`, and `getattr` with a computed name. A blocked call returns an error that names the rule and the line, and nothing reaches Blender. The dedicated tools (`save_blend_copy`, `export_scene`, `render_image`, …) are not affected.

**Rules file.** Print the built-in rules as a template, save it as `~/.mcp-pro-gate/blender.json` (or point `MCP_PRO_GATE_RULES` at another file), and edit it:

```bash
python <path>/server/mcp_pro_gate.py preset blender > ~/.mcp-pro-gate/blender.json
```

- **Using the Agent Skills with the guard on:** start from the `skills` profile and name your work folder:

  ```bash
  python <path>/server/mcp_pro_gate.py preset blender --profile skills --work-dir "D:/work" > ~/.mcp-pro-gate/blender.json
  ```

  The profile lets the recipes read and write files, but every path written in the code must be inside `paths.roots` (your work folders) or blend-relative (`//`). `exec(open(r"<SKILL_DIR>/scripts/….py").read())` runs only for scripts inside the Skills folders (`exec_dirs`: the download's `skills/`, `~/.claude/plugins`, `~/.claude/skills`), and the gate checks the script's contents with the same rules. Everything else stays blocked. You can also set `MCP_PRO_GATE_PROFILE=skills` in `env`.
- `"code": {"allow": ["file_read", "file_write"]}` lifts whole categories (`process`, `network`, `file_write`, `file_read`, `secrets`, `persistence`, `dynamic_code`, `introspection`, `dynamic_attr`, `import`).
- `"allow_imports"`, `"allow_names"` (for example `"os.listdir"`) and `"deny_names"` fine-tune it.
- `"tools"`: rules per tool, first match wins, for example `{"match": "download_*", "action": "deny"}`. `"ask"` asks you to approve the call in your MCP client (MCP elicitation). Clients without an approval prompt get a refusal instead. By default the gate asks before `open_blend` with `discard_unsaved: true` and before `save_blend_copy` with `overwrite: true`.
- `"paths": {"roots": ["D:/work"]}` keeps every file-path argument of the tools inside those folders. Blend-relative paths (`//renders/`) are allowed.
- `"lean_visible"`: the tools lean mode shows.
- `"enabled": true` in the file turns the gate on without the env variable, and `MCP_PRO_GATE=0` turns it off again.

Check a script without Blender: `python <path>/server/mcp_pro_gate.py check my_script.py`.

**Audit log:** one JSON line per call in `~/.mcp-pro-gate/audit/blender/YYYY-MM-DD.jsonl`, with the tool, the arguments, the outcome (ok / denied / error), the reasons and the time taken. Code is stored as a SHA-256 hash plus its first 500 characters. API keys, tokens and secret values from the server's environment variables are redacted.

**Limits.** This is a guard rail, not a sandbox. A static check of Python can be evaded by someone who sets out to do it, so for untrusted prompts use lean mode, which removes `execute_python` altogether. The Blender add-on's socket (localhost:9877) is not covered by the gate. Do not open that port to other machines.

## Agent Skills (included in the download)

The download has a `skills/` folder with 14 Agent Skills (SKILL.md files). Skills-aware agents such as Claude Code load only each skill's one-line description (about 40 tokens), and read the full steps only when a task needs them. Each skill names the Pro tools to enable for the job, and includes a tested bpy recipe for when the MCP server is not connected.

Skills: modifier stack, shader nodes, Geometry Nodes scatter, array along a curve, rig doctor, armature skinning and IK, UV and baking, glTF export, low-poly game assets, camera framing, three-point lighting, keyframes and NLA, exact-size modeling, and models from AI generators.

**Claude Code: as a plugin (recommended).** `skills/` is a plugin folder:

```bash
# try it for one session
claude --plugin-dir "<download>/skills"
# or install it: add the folder as a local marketplace, then install
/plugin marketplace add "<download>/skills"
/plugin install blender-mcp-pro-skills@blender-mcp-pro
```

**Claude Code: plain skills.** Copy the folders in `skills/skills/` (`blender-*`) to `~/.claude/skills/` (all projects) or `<project>/.claude/skills/`.

**Claude Desktop / claude.ai.** Zip one skill folder (the zip's top level must be the `blender-...` folder) and upload it under Skills. Code execution must be on. The recipes run inside Blender, so the agent sends the recipe's code through `execute_python`.

### Models from AI generators

Meshy, Tripo, Hunyuan3D, TRELLIS and others give you a file that still needs work: about 1 m high whatever it shows, up to two million triangles, names like `geometry_0`. With the skill `blender-ai-model-intake` you ask for the result:

> "D:/in/chair.glb is from an AI generator. Make it ready for Unity: 0.9 m high, below 20,000 triangles, name Chair, save as D:/out/Chair.fbx."

It cleans a copy (the original stays), sets size, ground and origin, reduces the triangles, names object, mesh, material and textures, exports for Unity, Unreal, Godot, a 3D print (STL in mm) or a still picture, and lists what it could not repair.

What it does not do: it does not repair the design (a sixth finger, melted text), make a quad mesh, build LODs, collision shapes or a skeleton. Models with a skeleton, shape keys, animation, instances or hair are left as they are, and the reply says why. Hollow spaces inside are made solid unless you ask to keep them. Surfaces that are thin sheets cannot be made printable; the reply says so. Glass from TRELLIS.2 may look solid in an FBX: set that material to transparent in the engine. Names have 40 letters at most. We imported the results into Godot 4.7.2 and 4.8. The import into Unity, Unreal and a slicer was not part of our tests.

## License

- **Blender Addon** (`addon/`) — MIT License
- **Agent Skills** (`skills/`) — all 14 skills are MIT. The first 13 are also published free as the Claude plugin [bpy-recipes](https://github.com/abyo-software/bpy-recipes).
- **MCP Server** — Proprietary. Distributed via [Gumroad](https://y1uda.gumroad.com/l/bmp) and [itch.io](https://y1uda.itch.io/blender-mcp-pro).

## Author

[@youichi-uda](https://github.com/youichi-uda)
