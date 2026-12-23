import bpy
import socket
import json
import threading
import queue
import select
import struct
import sys
import time
import traceback
import uuid

from .handlers import dispatch_command

PORT = 9877
HEADER_SIZE = 4

_server_thread = None
_server_socket = None
_stop_event = threading.Event()
_command_queue = queue.Queue()
_pending_results = {}  # {request_id: {"event": Event, "result": None}}
_results_lock = threading.Lock()
_last_error = ""
_running = False
_modal_alive_time = 0.0  # last time a timer tick ran (kept name for compat)

# Activity log — ring buffer of recent commands
_MAX_LOG_ENTRIES = 50
_activity_log = []  # list of {"time": str, "command": str, "status": str, "duration_ms": int}
_session_stats = {"total": 0, "ok": 0, "error": 0, "start_time": 0.0}


def get_server_state():
    return {
        "running": _running,
        "port": PORT,
        "last_error": _last_error,
        "activity_log": list(_activity_log),
        "stats": dict(_session_stats),
    }


def recv_all(conn):
    header = b""
    while len(header) < HEADER_SIZE:
        chunk = conn.recv(HEADER_SIZE - len(header))
        if not chunk:
            raise ConnectionError("Connection closed while reading header")
        header += chunk

    msg_len = struct.unpack(">I", header)[0]
    data = b""
    while len(data) < msg_len:
        chunk = conn.recv(min(65536, msg_len - len(data)))
        if not chunk:
            raise ConnectionError("Connection closed while reading body")
        data += chunk

    return data.decode("utf-8")


def send_all(conn, data):
    encoded = data.encode("utf-8")
    header = struct.pack(">I", len(encoded))
    if sys.platform == "darwin":        # Blender 4.2 would be ended by SIGPIPE when the client is gone
        conn.setsockopt(socket.SOL_SOCKET, 0x1022, 1)       # SO_NOSIGPIPE
    conn.sendall(header + encoded, getattr(socket, "MSG_NOSIGNAL", 0) if sys.platform == "linux" else 0)


import os as _os
_LOG_PATH = _os.path.join(_os.path.expanduser("~"), "bmpro_debug.log")


def _log(msg):
    """Debug log to file and Blender console."""
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(f"[BM Pro] {msg}")
    try:
        with open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


_STOPPED = {"status": "error", "message": "The server in Blender was stopped before the command was done.",
            "hint": "Start it again: N panel > BM Pro > Start Server."}
_READ_ONLY = ("get_", "list_", "search_", "analyze_", "diagnose_", "export_", "batch_export", "save_blend_copy", "open_blend")
_TIMER_INTERVAL = 0.05  # 50ms — same responsiveness as old modal
_RESULT_TIMEOUT = 120.0  # the MCP server waits 130 seconds
_WATCHDOG_INTERVAL = 2.0  # check every 2s that the processor is alive


def _process_queue():
    """Timer callback: pull one command from the queue and execute it."""
    global _last_error, _modal_alive_time

    if not _running:
        _log("Process-queue timer stopping (_running=False)")
        return None  # unregister

    _modal_alive_time = time.time()

    try:
        cmd = _command_queue.get_nowait()
    except queue.Empty:
        return _TIMER_INTERVAL

    request_id = cmd.pop("_request_id", None)
    cmd_name = cmd.get("command", "?")
    _log(f"Processing: {cmd_name} (id={request_id[:8] if request_id else '?'})")

    # Skip commands whose connection already timed out
    if request_id:
        with _results_lock:
            if request_id not in _pending_results:
                _log(f"Skipping stale command: {cmd_name}")
                return _TIMER_INTERVAL
            _pending_results[request_id]["started"] = True

    t0 = time.time()
    status = "ok"
    try:
        result = dispatch_command(cmd)
        response = {"status": "ok", "result": result}
        _log(f"Command OK: {cmd_name}")
        _last_error = ""
    except Exception as e:
        hint = next(
            (h for t, h in ERROR_HINTS.items() if isinstance(e, t)),
            type(e).__name__
        )
        error_msg = str(e)
        _last_error = error_msg
        status = "error"
        response = {
            "status": "error",
            "message": error_msg,
            "hint": hint,
            "traceback": traceback.format_exc(),
        }

    # Undo step with the result, so that one Ctrl+Z takes back one command. It marks the file as changed and drops the
    # redo steps, so not for commands that only read or were refused (failed Python code can have changed something).
    result = response.get("result")
    refused = status == "error" or isinstance(result, dict) and (result.get("status") == "error" or bool(result.get("error")))
    if cmd_name == "execute_python" or not refused and not cmd_name.startswith(_READ_ONLY):
        try:
            bpy.ops.ed.undo_push(message=f"BM Pro: {cmd_name}")
        except Exception:
            pass  # May fail in some contexts — non-critical

    duration_ms = int((time.time() - t0) * 1000)
    _activity_log.append({
        "time": time.strftime("%H:%M:%S"),
        "command": cmd_name,
        "status": status,
        "duration_ms": duration_ms,
    })
    if len(_activity_log) > _MAX_LOG_ENTRIES:
        _activity_log.pop(0)
    _session_stats["total"] += 1
    _session_stats["ok" if status == "ok" else "error"] += 1

    if request_id:
        with _results_lock:
            pending = _pending_results.get(request_id)
            if pending:
                pending["result"] = response
                pending["event"].set()

    return _TIMER_INTERVAL


def _watchdog():
    """Periodically ensure _process_queue timer is registered."""
    if not _running:
        return None  # unregister

    if not bpy.app.timers.is_registered(_process_queue):
        _log("Watchdog: _process_queue died — restarting")
        bpy.app.timers.register(
            _process_queue, first_interval=0.0, persistent=True,
        )

    return _WATCHDOG_INTERVAL


def _ensure_timer_alive():
    """Called from connection threads to kick-start timers if needed."""
    global _modal_alive_time
    if not _running:
        return
    elapsed = time.time() - _modal_alive_time
    if elapsed > _WATCHDOG_INTERVAL and _modal_alive_time > 0:
        _log(f"Timer appears dead (no tick for {elapsed:.1f}s), scheduling restart")

        def _restart():
            if not bpy.app.timers.is_registered(_process_queue):
                bpy.app.timers.register(
                    _process_queue, first_interval=0.0, persistent=True,
                )
            if not bpy.app.timers.is_registered(_watchdog):
                bpy.app.timers.register(
                    _watchdog, first_interval=0.0, persistent=True,
                )
            return None

        bpy.app.timers.register(_restart, first_interval=0.0)
        _modal_alive_time = time.time()


def _gone(conn):
    """True when the other side has closed the connection, or only its sending half (our server.py never does that)."""
    try:
        return bool(select.select([conn], [], [], 0)[0]) and conn.recv(1, socket.MSG_PEEK) == b""
    except OSError:
        return True


def _wait(event, conn, request_id):
    """Wait for the result. A command that did not start is taken back when nobody waits for it any more."""
    end = time.monotonic() + _RESULT_TIMEOUT
    while not event.wait(timeout=min(0.5, max(0.0, end - time.monotonic()))) and time.monotonic() < end:
        if _gone(conn):
            with _results_lock:
                if not _pending_results.get(request_id, {"started": True})["started"]:
                    del _pending_results[request_id]
                    raise ConnectionError("The client closed the connection before the command started.")


def _handle_connection(conn):
    """Handle a single client connection in its own thread."""
    request_id = None
    try:
        conn.settimeout(30.0)
        raw = recv_all(conn)
        cmd = json.loads(raw)
        _log(f"Received: {cmd.get('command')} params={cmd.get('params', {})}")

        request_id = uuid.uuid4().hex
        cmd["_request_id"] = request_id

        event = threading.Event()
        with _results_lock:
            _pending_results[request_id] = {"event": event, "result": None, "started": False}

        # Kick-start timers if they appear dead
        _ensure_timer_alive()

        _command_queue.put(cmd)
        _log(f"Enqueued {cmd.get('command')} (id={request_id[:8]}), queue size={_command_queue.qsize()}")

        _wait(event, conn, request_id)
        with _results_lock:     # from here on a command that did not start will be skipped
            pending = _pending_results.pop(request_id, None) or {"result": _STOPPED}
        result = pending["result"]
        if result is None and pending["started"]:
            result = {
                "status": "error",
                "message": f"Blender is still working on {cmd.get('command')} after {_RESULT_TIMEOUT:.0f} seconds. It was not cancelled "
                           "and can still finish.",
                "hint": "Wait, then look at the scene or the output file before you call it again.",
            }
        elif result is None:
            result = {
                "status": "error",
                "message": f"Blender did not start {cmd.get('command')} within {_RESULT_TIMEOUT:.0f} seconds, and will not run it any more.",
                "hint": "Blender may be busy with something else. Nothing was changed, so you can call it again.",
            }
        send_all(conn, json.dumps(result, default=str))
    except Exception as e:
        # Clean up pending result on error
        if request_id:
            with _results_lock:
                _pending_results.pop(request_id, None)
        try:
            send_all(conn, json.dumps({
                "status": "error",
                "message": str(e),
                "hint": "Connection or protocol error.",
            }))
        except Exception:
            pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _open_socket():
    """Listen on PORT; OSError if another program (or another Blender) has it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # On Windows SO_REUSEADDR would let two programs listen on the same port
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR if exclusive is None else exclusive, 1)
        sock.settimeout(1.0)
        sock.bind(("localhost", PORT))
        sock.listen(5)
    except OSError:
        sock.close()
        raise
    return sock


def _socket_thread(sock):
    global _last_error
    with sock:
        while not _stop_event.is_set():
            try:
                conn, addr = sock.accept()
            except socket.timeout:
                continue
            except OSError as e:
                if not _stop_event.is_set():
                    _last_error = f"The server stopped listening: {e}. Stop and start it again."
                break

            t = threading.Thread(target=_handle_connection, args=(conn,), daemon=True)
            t.start()


ERROR_HINTS = {
    AttributeError: "Object or property may not exist. Use get_scene_info() first.",
    TypeError: "Parameter type mismatch. Check the tool description.",
    KeyError: "Named item not found. Use list tools to see available options.",
    RuntimeError: "Blender operation failed. Object may be in wrong mode.",
    ValueError: "Invalid value provided. Check parameter ranges and types.",
    PermissionError: "Operation not permitted in current context.",
}


class BMPRO_OT_ModalServer(bpy.types.Operator):
    """Kept for backward-compat registration; actual work is done by timers."""
    bl_idname = "bmpro.modal_server"
    bl_label = "BM Pro Modal Server"

    def execute(self, context):
        # Legacy entry-point: just make sure timers are running
        if not bpy.app.timers.is_registered(_process_queue):
            bpy.app.timers.register(
                _process_queue, first_interval=0.0, persistent=True,
            )
        if not bpy.app.timers.is_registered(_watchdog):
            bpy.app.timers.register(
                _watchdog, first_interval=_WATCHDOG_INTERVAL, persistent=True,
            )
        return {"FINISHED"}


def start(context):
    global _running, _server_thread, _server_socket, _last_error, _modal_alive_time
    if _running:
        return
    try:
        sock = _open_socket()
    except OSError as e:
        _last_error = f"Could not open port {PORT}: {e}. If another Blender runs the server, stop it there first."
        return
    # Clear previous log
    try:
        open(_LOG_PATH, "w").close()
    except Exception:
        pass
    _log("Server starting")

    _stop_event.clear()
    _running = True
    _last_error = ""
    _modal_alive_time = time.time()
    _activity_log.clear()
    _session_stats.update({"total": 0, "ok": 0, "error": 0, "start_time": time.time()})

    # Clear queues and pending results
    while not _command_queue.empty():
        try:
            _command_queue.get_nowait()
        except queue.Empty:
            break
    with _results_lock:
        _pending_results.clear()

    _server_socket = sock
    _server_thread = threading.Thread(target=_socket_thread, args=(sock,), daemon=True)
    _server_thread.start()

    # Register timer-based command processor + watchdog (persistent survives undo/file-load)
    bpy.app.timers.register(_process_queue, first_interval=0.0, persistent=True)
    bpy.app.timers.register(_watchdog, first_interval=_WATCHDOG_INTERVAL, persistent=True)
    _log("Timer-based processor and watchdog registered")


def stop():
    global _running, _server_thread, _server_socket
    with _results_lock:
        for pending in _pending_results.values():
            pending["result"] = pending["result"] or _STOPPED
            pending["event"].set()
    _running = False  # timers will unregister themselves on next tick
    _stop_event.set()

    # Eagerly unregister timers
    for fn in (_process_queue, _watchdog):
        try:
            if bpy.app.timers.is_registered(fn):
                bpy.app.timers.unregister(fn)
        except Exception:
            pass

    if _server_socket:
        try:
            _server_socket.close()
        except Exception:
            pass
        _server_socket = None

    if _server_thread:
        _server_thread.join(timeout=3.0)
        _server_thread = None
