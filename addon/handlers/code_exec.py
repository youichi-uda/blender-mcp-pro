"""Blender addon handler for Python code execution."""

import ast
import io
import json
import sys
import traceback
import math
import os

import bpy
import mathutils


class _MainName(ast.NodeTransformer):
    def visit_Name(self, node):
        if node.id == "__name__" and isinstance(node.ctx, ast.Load):
            return ast.copy_location(ast.Constant("__main__"), node)
        return node


def _as_main(code):
    """The code, with __name__ as "__main__", so that what is under if __name__ == "__main__" runs.

    Only in the code itself: a file that it loads with exec(open(...).read()) shares the namespace, and its main part must not run.
    """
    if "__name__" not in code:
        return code
    tree = ast.parse(code)
    if not any(isinstance(n, ast.Name) and n.id == "__name__" and not isinstance(n.ctx, ast.Load) for n in ast.walk(tree)):
        tree = _MainName().visit(tree)
    return compile(tree, "<string>", "exec")


def execute_python(code: str) -> dict:
    """Execute arbitrary Python code in Blender's context.

    Args:
        code: Python source code to execute.

    Returns:
        dict with stdout, stderr, and optional result.
    """
    stdout_capture = io.StringIO()
    stderr_capture = io.StringIO()

    namespace = {
        "bpy": bpy,
        "mathutils": mathutils,
        "math": math,
        "os": os,
    }

    result = None

    try:
        old_stdout = sys.stdout
        old_stderr = sys.stderr
        sys.stdout = stdout_capture
        sys.stderr = stderr_capture

        try:
            exec(_as_main(code), namespace)
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr

        if "__result__" in namespace:
            result = namespace["__result__"]

        response = {
            "stdout": stdout_capture.getvalue(),
            "stderr": stderr_capture.getvalue(),
        }

        if result is not None:
            try:
                json.dumps(result, default=str)
                response["result"] = result
            except (TypeError, ValueError, RecursionError) as e:
                response["result"] = repr(result)
                response["warnings"] = [f"The code ran, but __result__ is no JSON data ({e}), so result is its repr()."]

        return response

    except (Exception, SystemExit, KeyboardInterrupt):      # exit() must not end Blender
        sys.stdout = old_stdout
        sys.stderr = old_stderr

        tb = traceback.format_exc()
        hint = _get_error_hint(tb)

        response = {
            "stdout": stdout_capture.getvalue(),
            "stderr": stderr_capture.getvalue(),
            "error": tb,
            "note": "What the code did before the error stays in the scene.",
        }

        if hint:
            response["hint"] = hint

        return response


def _get_error_hint(error_text: str) -> str:
    """Return a helpful hint based on the error type.

    Args:
        error_text: The full traceback string.

    Returns:
        A hint string, or empty string if no matching hint.
    """
    if "poll() failed" in error_text:
        return (
            "The operation requires specific context. "
            "Try selecting the object first or changing mode."
        )
    if "not found" in error_text:
        return (
            "The named item doesn't exist. "
            "Use get_scene_info() to see available objects."
        )
    if "restricted context" in error_text:
        return (
            "This operation can't run from a background thread. "
            "Use dedicated tools instead."
        )
    return ""


HANDLERS = {
    "execute_python": execute_python,
}
