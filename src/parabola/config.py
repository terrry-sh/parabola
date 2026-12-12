"""User settings from TOML."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .input import DEFAULT_LEADER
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
        languages = cls._lists(data, "language", "servers", allow_empty=True)
        commands = cls._lists(data, "language-server", "command", allow_empty=False)
        leader = options.get("leader", DEFAULT_LEADER)
        bindings = data.get("keybindings", {})
        if not isinstance(bindings, dict):
            raise TypeError("keybindings must be a TOML table")
        keys = {name: bindings.get(name, key) for name, key in LEADER_COMMANDS.items()}
        for name in ("diagnostics", "hover", "code-actions", "workspace-diagnostics", "changes"):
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
        return cls(value, languages, commands, leader, keys, format_on_save, fix_on_save,
                   theme=theme, theme_directory=path.parent / "themes")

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
