"""User settings from TOML."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Config:
    insert_final_newline: bool = True
    language_servers: dict[str, tuple[str, ...]] = field(default_factory=dict)
    server_commands: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @classmethod
    def load(cls, path=None):
        if path is None:
            root = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
            path = root / "parabola" / "config.toml"
            if not path.exists():
                return cls()
        with Path(path).open("rb") as stream:
            data = tomllib.load(stream)
        options = data.get("editor", {})
        if not isinstance(options, dict):
            raise TypeError("editor settings must be a TOML table")
        value = options.get("insert-final-newline", True)
        if not isinstance(value, bool):
            raise TypeError("editor.insert-final-newline must be true or false")
        languages = cls._lists(data, "language", "servers", allow_empty=True)
        commands = cls._lists(data, "language-server", "command", allow_empty=False)
        return cls(value, languages, commands)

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
