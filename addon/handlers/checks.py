"""Shared checks: refuse a value that cannot work before anything is changed, and
say what Blender really kept when it clamps, rounds or renames a value.

Blender limits many properties without a word (a roughness of 5 becomes 1). The
handlers use these helpers so that a reply never claims more than what happened:
- a value that has no meaning (wrong type, empty name, unknown choice) raises
  ValueError before the scene is touched;
- a value that Blender limits is applied, and the reply says what it became.
"""

import math

import bpy


def text(label, value, allow_empty=False):
    """A string; names and paths must not be empty."""
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string, got {value!r}.")
    if not allow_empty and not value.strip():
        raise ValueError(f"{label} must not be empty.")
    return value


def flag(label, value):
    if isinstance(value, bool) or value in (0, 1):
        return bool(value)
    raise ValueError(f"{label} must be true or false, got {value!r}.")


def number(label, value, low=None, high=None, above=None, integer=False):
    """A finite number; low and high are inclusive, above is exclusive."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a number, got {value!r}.")
    if integer:
        if int(value) != value:
            raise ValueError(f"{label} must be a whole number, got {value!r}.")
        value = int(value)
    if above is not None and value <= above:
        raise ValueError(f"{label} must be greater than {above}, got {value!r}.")
    if low is not None and value < low:
        raise ValueError(f"{label} must be at least {low}, got {value!r}.")
    if high is not None and value > high:
        raise ValueError(f"{label} must be at most {high}, got {value!r}.")
    return value


def vector(label, value, size=3):
    """A list of exactly *size* finite numbers."""
    if isinstance(value, (str, dict)) or not hasattr(value, "__len__") or len(value) != size:
        raise ValueError(f"{label} must be a list of {size} numbers, got {value!r}.")
    return [number(f"{label}[{i}]", v) for i, v in enumerate(value)]


def color(label, value, alpha=1.0):
    """[r, g, b] or [r, g, b, a] as four numbers. Values above 1 are allowed (HDR)."""
    if isinstance(value, (str, dict)) or not hasattr(value, "__len__") or len(value) not in (3, 4):
        raise ValueError(f"{label} must be [r, g, b] or [r, g, b, a], got {value!r}.")
    out = [number(f"{label}[{i}]", v, low=0.0) for i, v in enumerate(value)]
    return out if len(out) == 4 else out + [alpha]


def choice(label, value, allowed, aliases=None):
    """One of *allowed* (upper case); *aliases* maps other spellings to them."""
    allowed = list(allowed)
    key = value.strip().upper() if isinstance(value, str) else value
    key = (aliases or {}).get(key, key)
    if key not in allowed:
        raise ValueError(f"{label} must be one of {', '.join(map(str, allowed))}, got {value!r}.")
    return key


def find(collection, label, name):
    """The item of a bpy.data collection (or any named collection), or ValueError."""
    item = collection.get(name) if isinstance(name, str) else None
    if item is None:
        raise ValueError(f"{label} {name!r} not found.")
    return item


def find_object(name, *types):
    obj = find(bpy.data.objects, "Object", name)
    if types and obj.type not in types:
        raise ValueError(f"Object '{name}' is a {obj.type}; this needs {' or '.join(types)}.")
    return obj


def unique(label, names):
    """A non-empty list of names without repeats."""
    if isinstance(names, (str, dict)) or not hasattr(names, "__iter__"):
        raise ValueError(f"{label} must be a list, got {names!r}.")
    out = list(dict.fromkeys(names))
    if not out:
        raise ValueError(f"{label} must not be empty.")
    return out


def plain(value):
    """An RNA value as something JSON can hold."""
    if isinstance(value, bpy.types.ID):
        return value.name
    if isinstance(value, (str, bytes, bool, int, float, type(None))):
        return value
    if isinstance(value, set):
        return sorted(value)
    if hasattr(value, "__len__") and hasattr(value, "__getitem__"):
        return [plain(v) for v in value]
    return str(value)


def same(a, b):
    """Equal, with the precision of a 32-bit float."""
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-5, abs_tol=1e-6)
    return a == b


def differs(label, asked, actual):
    """None, or the sentence that says Blender kept another value than the one asked for."""
    asked, actual = plain(asked), plain(actual)
    if same(asked, actual):
        return None
    return f"{label}: asked for {asked!r}, Blender kept {actual!r}."


def assign(struct, prop, value, label=None, warnings=None):
    """Set an RNA property and return what it became; a difference goes into *warnings*."""
    setattr(struct, prop, value)
    actual = plain(getattr(struct, prop))
    note = differs(label or prop, value, actual)
    if note and warnings is not None:
        warnings.append(note)
    return actual


def with_warnings(reply, warnings):
    """Add "warnings" to a reply only when there are any (older replies had no such key)."""
    warnings = [w for w in warnings if w]
    if warnings:
        reply["warnings"] = list(reply.get("warnings", [])) + warnings
    return reply
