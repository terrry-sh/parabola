"""Declarative color schemes shared by the editor and its frontends."""

import re
import tomllib
from pathlib import Path

BUILTINS = Path(__file__).with_name("themes")
BUILTIN_NAMES = {path.stem for path in BUILTINS.glob("*.toml")}
RESERVED_NAMES = {"default", "dark", "light"}
THEME_NAME = re.compile(r"[A-Za-z0-9_-]+")
HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
ANSI_COLORS = (
    "black", "red", "green", "yellow", "blue", "magenta", "cyan", "gray",
    "light-black", "light-red", "light-green", "light-yellow", "light-blue",
    "light-magenta", "light-cyan", "white",
)
MODIFIERS = {"bold", "dim", "italic", "underlined", "reversed", "blink"}
HIGHLIGHT_SCOPES = {
    "number": "constant.numeric",
    "literal": "constant",
    "escape": "constant.character.escape",
    "interpolation": "punctuation.special",
    "builtin": "function.builtin",
    "method": "function.method",
    "parameter": "variable.parameter",
    "member": "variable.other.member",
    "heading": "markup.heading",
    "strong": "markup.bold",
    "emphasis": "markup.italic",
    "link": "markup.link",
    "strike": "markup.strikethrough",
    "code": "markup.raw",
    "quote": "markup.quote",
}


def highlight_scope_at(spans, column):
    for start, end, name in spans:
        if start <= column < end:
            return HIGHLIGHT_SCOPES.get(name, name)
    return None


def theme_name(value):
    if not isinstance(value, str) or not THEME_NAME.fullmatch(value):
        raise ValueError("Theme names must contain only letters, digits, hyphens, and underscores")
    return value


def available_theme_names(directory=None):
    names = BUILTIN_NAMES.copy()
    if directory is not None:
        names.update(path.stem for path in directory.glob("*.toml")
                     if path.is_file() and THEME_NAME.fullmatch(path.stem))
    return sorted(names, key=lambda name: (name.casefold(), name))


def _color(value, context):
    if not isinstance(value, str) or not (
        value == "default" or value in ANSI_COLORS or HEX_COLOR.fullmatch(value)
    ):
        raise ValueError(f"{context}: expected a color name or #rrggbb")
    return value.lower()


def _style(value, palette, context):
    if isinstance(value, str):
        value = {"fg": value}
    if not isinstance(value, dict) or value.keys() - {"fg", "bg", "modifiers"}:
        raise ValueError(f"{context}: expected a color or a style with fg, bg, and modifiers")
    style = {}
    for field in ("fg", "bg"):
        if field in value:
            color = value[field]
            if isinstance(color, str):
                color = palette.get(color, color)
            style[field] = _color(color, f"{context}.{field}")
    if "modifiers" in value:
        modifiers = value["modifiers"]
        if not isinstance(modifiers, list) or any(
            not isinstance(item, str) or item not in MODIFIERS for item in modifiers
        ):
            raise ValueError(f"{context}: invalid style modifiers")
        style["modifiers"] = modifiers
    return style


def load_theme(name, directory=None):
    """Load a theme and return its resolved, MessagePack-compatible styles."""
    chain = {}
    current = theme_name(name)
    while True:
        if current in chain:
            raise ValueError(f"Theme inheritance cycle: {' -> '.join((*chain, current))}")
        root = directory
        if current in BUILTIN_NAMES and (
            current in RESERVED_NAMES
            or directory is None
            or not (directory / f"{current}.toml").is_file()
        ):
            root = BUILTINS
            # Resolve the rest of a bundled theme's inheritance within the bundle.
            directory = None
        if root is None:
            raise ValueError(f"Unknown theme: {current}")
        path = root / f"{current}.toml"
        try:
            with path.open("rb") as stream:
                data = tomllib.load(stream)
        except FileNotFoundError as error:
            raise ValueError(f"Unknown theme: {current} (looked for {path})") from error
        except ValueError as error:
            raise ValueError(f"{path}: {error}") from error
        parent = data.pop("inherits", "default" if current != "default" else None)
        palette = data.pop("palette", {})
        if not isinstance(palette, dict) or "" in palette:
            raise ValueError(f"{path}: palette must be a TOML table with nonempty names")
        chain[current] = (path, palette, data)
        if parent is None:
            break
        try:
            current = theme_name(parent)
        except ValueError as error:
            raise ValueError(f"{path}: inherits: {error}") from error

    palette, definitions = {}, {}
    for path, colors, styles in reversed(chain.values()):
        palette.update({key: _color(value, f"{path}: palette.{key}") for key, value in colors.items()})
        definitions.update({scope: (path, value) for scope, value in styles.items()})
    return {
        "name": name,
        "styles": {
            scope: _style(value, palette, f"{path}: {scope}")
            for scope, (path, value) in definitions.items()
        },
    }
