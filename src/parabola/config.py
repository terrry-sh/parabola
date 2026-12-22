"""User settings from TOML."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .input import (
    DEFAULT_LEADER,
    KEYMAP_MODES,
    ExBinding,
    ModeKeymaps,
    parse_key_sequence,
)
from .project import LEADER_COMMANDS
from .theme import theme_name


def config_directory():
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "parabola"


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
        for name in ("diagnostics", "hover", "select-references", "code-actions", "workspace-diagnostics", "changes",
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
                   keymaps=keymaps)

    @staticmethod
    def _keymaps(tables):
        if not isinstance(tables, dict):
            raise TypeError("keys must be a TOML table")
        keymaps = {}
        for mode, entries in tables.items():
            if mode not in KEYMAP_MODES:
                raise ValueError(f"Unknown keymap mode: {mode} (expected normal, insert, or visual)")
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
