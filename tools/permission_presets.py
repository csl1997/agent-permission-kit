"""Reusable, immutable command presets for agent-permission.toml.

A preset is a name mapped to a tuple of argv tuples (command prefixes). The data is
pure and adapter-neutral; an adapter decides how to translate the prefixes. Standard
library only (Python 3.11 or newer). Error messages never echo raw input values.
"""

from types import MappingProxyType

PRESETS = MappingProxyType({
    "readonly_git": (
        ("git", "status"), ("git", "diff"), ("git", "log"), ("git", "show"),
        ("ls",), ("cat",), ("rg",),
    ),
    "common_build": (
        ("pytest",), ("python3", "-m", "unittest"), ("npm", "test"), ("make", "test"),
    ),
})


def validate_presets(value):
    """Tuple of unique preset names in first-seen order; ValueError for a non-list, a non-string or an
    unknown name. A missing value (None) means no presets."""
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)) or not all(isinstance(name, str) for name in value):
        raise ValueError("presets: must be a list of preset names")
    if any(name not in PRESETS for name in value):
        raise ValueError("presets: unknown preset name")
    return tuple(dict.fromkeys(value))


def preset_argvs(names):
    """Unique argv tuples of the named presets, in order. Names are validated first (ValueError)."""
    names = validate_presets(names)
    return tuple(dict.fromkeys(argv for name in names for argv in PRESETS[name]))
