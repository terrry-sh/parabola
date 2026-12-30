"""User settings from TOML."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from wcwidth import wcwidth

from .input import (
    DEFAULT_LEADER,
    KEYMAP_MODES,
    ExBinding,
    ModeKeymaps,
    parse_key_sequence,
)
from .project import LEADER_COMMANDS
from .review_store import TYPES, valid_type
from .theme import theme_name


def config_directory():
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "parabola"


GUTTERS = {"line-numbers", "diagnostics", "diff", "spacer"}
STATUS_FIELDS = {
    "mode", "recording", "selections", "buffer", "file-name", "file-base-name", "file-modification-indicator",
    "position", "diagnostics", "file-type", "file-encoding", "file-line-ending", "total-line-numbers",
    "position-percentage", "separator",
}
WHITESPACE = {"space": "·", "tab": "→", "tabpad": " ", "newline": "↵", "nbsp": "⍽"}


def _layout(items, choices, name):
    if not isinstance(items, list) or any(not isinstance(item, str) or item not in choices for item in items):
        raise ValueError(f"{name} must be a list of {', '.join(sorted(choices))}")
    return items


def _display_options(options):
    result = {}
    numbering = options.get("line-number", "absolute")
    if numbering not in ("absolute", "relative"):
        raise ValueError("editor.line-number must be absolute or relative")
    result["line-number"] = numbering
    if "gutters" in options:
        gutters = options["gutters"]
        if isinstance(gutters, dict):
            gutters = gutters.get("layout")
        result["gutters"] = _layout(gutters, GUTTERS, "editor.gutters")
    elif "line-number" in options:
        result["gutters"] = ["line-numbers", "spacer", "diff"]

    guides = options.get("indent-guides", {})
    if isinstance(guides, bool):
        guides = {"render": guides}
    if not isinstance(guides, dict) or not isinstance(guides.get("render", False), bool):
        raise TypeError("editor.indent-guides.render must be true or false")
    if guides.keys() - {"render", "skip-levels", "character"}:
        raise ValueError("Unknown editor.indent-guides setting")
    skip = guides.get("skip-levels", 0)
    if type(skip) is not int or skip < 0:
        raise ValueError("editor.indent-guides.skip-levels must be a nonnegative integer")
    guide = guides.get("character", "│")
    if guides.get("render"):
        result["guide"] = guide
        result["skip-levels"] = skip

    whitespace = options.get("whitespace", {})
    if isinstance(whitespace, str):
        whitespace = {"render": whitespace}
    if not isinstance(whitespace, dict):
        raise TypeError("editor.whitespace must be a table or a render mode")
    if whitespace.keys() - {"render", "characters"}:
        raise ValueError("Unknown editor.whitespace setting")
    render = whitespace.get("render", "none")
    kinds = WHITESPACE.keys() - {"tabpad"}
    if isinstance(render, str):
        render = dict.fromkeys(kinds, render)
    if (not isinstance(render, dict) or render.keys() - kinds
            or any(mode not in ("all", "none", "trailing") for mode in render.values())):
        raise ValueError("editor.whitespace.render expects all, none, or trailing per whitespace type")
    chars = whitespace.get("characters", {})
    if not isinstance(chars, dict) or chars.keys() - WHITESPACE.keys():
        raise ValueError("Unknown editor.whitespace.characters setting")
    for char in [guide, *chars.values()]:
        if not isinstance(char, str) or len(char) != 1 or not char.isprintable() or wcwidth(char) != 1:
            raise ValueError("Whitespace and indent guide characters must occupy one display cell")
    if any(mode != "none" for mode in render.values()):
        result["whitespace"] = render
        result["characters"] = WHITESPACE | chars

    if "statusline" in options:
        sections = options["statusline"]
        if not isinstance(sections, dict) or sections.keys() - {"left", "center", "right"}:
            raise ValueError("editor.statusline expects left, center and right sections")
        result["statusline"] = {
            side: _layout(items, STATUS_FIELDS, f"editor.statusline.{side}") for side, items in sections.items()
        }
    return result


@dataclass(frozen=True)
class ReviewOptions:
    wrap: bool = False
    word_diff: bool = True
    relative_line_numbers: bool = False
    single_file: bool = False
    collapse_generated: bool = True
    show_reviewed: bool = True
    show_comments: bool = True
    show_commits: bool = False
    vim_comments: bool = True
    minimal: bool = False
    include_untracked: bool = True
    use_ignore_file: bool = True
    comment_types: tuple[str, ...] = TYPES

    @classmethod
    def parse(cls, table):
        if not isinstance(table, dict):
            raise TypeError("review must be a TOML table")
        options = {}
        labels = None
        for key, value in table.items():
            name = key.replace("-", "_")
            if (
                name not in cls.__dataclass_fields__
                or name in options
                or name == "comment_types" and labels is not None
            ):
                raise ValueError(f"Unknown or duplicate review option: {key}")
            if name == "comment_types":
                if (not isinstance(value, list) or not value or not all(map(valid_type, value))
                        or len(set(value)) != len(value)):
                    raise ValueError(f"review.{key} must list unique, nonempty labels of up to 40 characters")
                labels = tuple(value)
                continue
            if not isinstance(value, bool):
                raise TypeError(f"review.{key} must be true or false")
            options[name] = value
        return cls(comment_types=labels or TYPES, **options)


@dataclass(frozen=True)
class Config:
    insert_final_newline: bool = True
    language_servers: dict[str, tuple[str, ...]] = field(default_factory=dict)
    server_commands: dict[str, tuple[str, ...]] = field(default_factory=dict)
    leader: str = DEFAULT_LEADER
    picker_keys: dict[str, str] = field(default_factory=lambda: LEADER_COMMANDS.copy())
    python_format_on_save: bool = False
    python_fix_on_save: bool = False
    theme: str = "default"
    theme_directory: Path = field(default_factory=lambda: config_directory() / "themes")
    auto_indent: bool | None = None
    auto_pairs: bool = False
    soft_wrap: bool = False
    inlay_hints: bool = False
    keymaps: ModeKeymaps = field(default_factory=dict)
    display: dict = field(default_factory=dict)
    review: ReviewOptions = field(default_factory=ReviewOptions)

    @classmethod
    def load(cls, path=None):
        if path is None:
            path = config_directory() / "config.toml"
            if not path.exists():
                return cls()
        path = Path(path).expanduser().absolute()
        with path.open("rb") as stream:
            data = tomllib.load(stream)
        options = data.get("editor", {})
        if not isinstance(options, dict):
            raise TypeError("editor settings must be a TOML table")
        value = options.get("insert-final-newline", True)
        if not isinstance(value, bool):
            raise TypeError("editor.insert-final-newline must be true or false")
        auto_indent = options.get("auto-indent")
        auto_pairs = options.get("auto-pairs", False)
        soft_wrap = options.get("soft-wrap", False)
        inlay_hints = options.get("inlay-hints", False)
        if auto_indent is not None and not isinstance(auto_indent, bool):
            raise TypeError("editor.auto-indent must be true or false")
        if not isinstance(auto_pairs, bool):
            raise TypeError("editor.auto-pairs must be true or false")
        if not isinstance(soft_wrap, bool):
            raise TypeError("editor.soft-wrap must be true or false")
        if not isinstance(inlay_hints, bool):
            raise TypeError("editor.inlay-hints must be true or false")
        languages = cls._lists(data, "language", "servers", allow_empty=True)
        commands = cls._lists(data, "language-server", "command", allow_empty=False)
        leader = options.get("leader", DEFAULT_LEADER)
        bindings = data.get("keybindings", {})
        if not isinstance(bindings, dict):
            raise TypeError("keybindings must be a TOML table")
        keys = {name: bindings.get(name, key) for name, key in LEADER_COMMANDS.items()}
        for name in ("diagnostics", "hover", "select-references", "code-actions", "workspace-diagnostics", "changes", "review",
                     "jumplist", "command-palette", "last-picker", "file-explorer", "file-explorer-here", "windows",
                     "yank-active-to-clipboard"):
            if name not in bindings and keys[name] in (key for other, key in keys.items() if other != name):
                del keys[name]
        for name, key in {"editor.leader": leader, **keys}.items():
            if not isinstance(key, str) or len(key) != 1 or not key.isprintable():
                raise ValueError(f"{name} must be one printable key")
        if len(set(keys.values())) != len(keys):
            raise ValueError("Picker keybindings must be distinct")
        python = data.get("language", {}).get("python", {})
        format_on_save = python.get("format-on-save", False)
        fix_on_save = python.get("fix-on-save", False)
        if not isinstance(format_on_save, bool) or not isinstance(fix_on_save, bool):
            raise TypeError("Python format-on-save and fix-on-save must be true or false")
        theme = theme_name(data.get("theme", "default"))
        keymaps = cls._keymaps(data.get("keys", {}))
        return cls(value, languages, commands, leader, keys, format_on_save, fix_on_save,
                   theme=theme, theme_directory=path.parent / "themes",
                   auto_indent=auto_indent, auto_pairs=auto_pairs, soft_wrap=soft_wrap, inlay_hints=inlay_hints,
                   keymaps=keymaps, display=_display_options(options), review=ReviewOptions.parse(data.get("review", {})))

    @staticmethod
    def _keymaps(tables):
        if not isinstance(tables, dict):
            raise TypeError("keys must be a TOML table")
        keymaps = {}
        for mode, entries in tables.items():
            if mode not in (*KEYMAP_MODES, "review"):
                raise ValueError(f"Unknown keymap mode: {mode} (expected normal, insert, visual, or review)")
            if not isinstance(entries, dict):
                raise TypeError(f"keys.{mode} must be a TOML table")
            mappings = {}
            for source, target in entries.items():
                try:
                    keys = parse_key_sequence(source)
                    if keys in mappings:
                        raise ValueError("Duplicate key sequence")
                    if target is False:
                        binding = None
                    elif not isinstance(target, str):
                        raise ValueError("Expected a key sequence, an Ex command, or false")
                    elif target.startswith(":") and target[1:].strip():
                        binding = ExBinding(target[1:])
                    else:
                        binding = parse_key_sequence(target)
                    mappings[keys] = binding
                except ValueError as error:
                    raise ValueError(f"keys.{mode}.{source}: {error}") from error
            keymaps[mode] = mappings
        return keymaps

    @staticmethod
    def _lists(data, table, key, *, allow_empty):
        entries = data.get(table, {})
        if not isinstance(entries, dict):
            raise TypeError(f"{table} must be a TOML table")
        result = {}
        for name, settings in entries.items():
            if not isinstance(settings, dict):
                raise TypeError(f"{table}.{name} must be a TOML table")
            if key not in settings:
                continue
            values = settings[key]
            if (not isinstance(values, list) or (not values and not allow_empty)
                    or any(not isinstance(item, str) or not item for item in values)):
                raise ValueError(f"{table}.{name}.{key} must be an array of strings")
            result[name] = tuple(values)
        return result
