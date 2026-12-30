"""Project roots, ignored paths, and the shared navigation picker."""

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from threading import Event
from time import monotonic
from typing import TYPE_CHECKING

import regex
from pathspec import GitIgnoreSpec

from .document import character_column, disk_state
from .documentation import code_page
from .theme import available_theme_names, load_theme

if TYPE_CHECKING:
    from .lsp import Diagnostic

LANGUAGE_PICKERS = {
    "symbols", "workspace-symbols", "references", "rename", "diagnostics", "workspace-diagnostics", "code-actions",
}
FILE_PICKERS = {"files", "project-search"}
EXPLORER_PICKERS = {"file-explorer", "file-explorer-here"}
PICKER_COMMANDS = {
    "files": "f", "pick-buffer": "b", "project-search": "/",
    "symbols": "s", "workspace-symbols": "S", "references": "r", "diagnostics": "d",
    "code-actions": "a", "workspace-diagnostics": "D",
    "jumplist": "j", "command-palette": "?",
    "file-explorer": "e", "file-explorer-here": ".",
}
PICKER_TITLES = {
    "files": "Files", "pick-buffer": "Buffers", "project-search": "Project search",
    "symbols": "Symbols", "workspace-symbols": "Workspace symbols", "references": "References",
    "rename": "Rename", "diagnostics": "Diagnostics", "code-actions": "Code actions",
    "workspace-diagnostics": "Workspace diagnostics",
    "jumplist": "Jump list", "command-palette": "Command palette",
    "file-explorer": "File explorer", "file-explorer-here": "File explorer here",
    "themes": "Themes",
}
LEADER_COMMANDS = {
    **PICKER_COMMANDS, "hover": "k", "select-references": "h", "changes": "g", "review": "R", "last-picker": "'", "windows": "w",
    "yank-active-to-clipboard": "Y",
}
LEADER_TITLES = {
    **PICKER_TITLES, "hover": "Hover documentation", "changes": "Changes", "review": "Review branches", "last-picker": "Last picker",
    "windows": "Windows", "select-references": "Select symbol references",
    "yank-active-to-clipboard": "Copy the active Visual range",
}
MATCH_LIMIT = 2_000
THEME_SAMPLE = """# A little color goes a long way.
def greet(name: str, count: int = 3):
    for number in range(count):
        print(f"Hello, {name}!", number)
"""


def git_root(directory):
    return next((path for path in (directory, *directory.parents) if (path / ".git").exists()), None)


def navigation_root(path):
    directory = Path(path).resolve().parent if path is not None else Path.cwd()
    return git_root(directory) or directory


def ignore_spec(path):
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        lines = []
    try:
        return GitIgnoreSpec.from_lines(lines)
    except (ValueError, re.error):
        # A bad rule does not stop Git from evaluating the rest of the file.
        patterns = []
        for line in lines:
            try:
                patterns.extend(GitIgnoreSpec.from_lines([line]).patterns)
            except (ValueError, re.error):
                continue
        return GitIgnoreSpec(patterns)


class ProjectFiles:
    def __init__(self, root, hidden):
        self.root = root
        self.ignore_root = git_root(root) or root
        self.hidden = hidden
        self.rules = {}

    def ignored(self, path, *, directory=False):
        relative = path.relative_to(self.root)
        if ".git" in relative.parts or (not self.hidden and any(part.startswith(".") for part in relative.parts)):
            return True
        ignored = False
        for parent in reversed(path.parents):
            if not parent.is_relative_to(self.ignore_root):
                continue
            if parent not in self.rules:
                self.rules[parent] = ignore_spec(parent / ".gitignore")
            name = path.relative_to(parent).as_posix() + ("/" if directory else "")
            match = self.rules[parent].check_file(name).include
            if match is not None:
                ignored = match
        return ignored

    def includes(self, path):
        if not path.is_relative_to(self.root) or path == self.root:
            return False
        return not self.ignored(path) and not any(
            self.ignored(parent, directory=True) for parent in path.parents
            if parent != self.root and parent.is_relative_to(self.root)
        )

    def paths(self, overlays, cancelled):
        paths = set()
        for folder, directories, files in os.walk(self.root):
            if cancelled.is_set():
                return []
            directory = Path(folder)
            directories[:] = [
                name for name in directories if not self.ignored(directory / name, directory=True)
            ]
            for name in files:
                path = directory / name
                if not self.ignored(path) and not path.is_symlink() and path.is_file():
                    paths.add(path)
        paths.update(path for path in overlays if self.includes(path))
        return sorted(paths)


def python_file_snapshot(root, cancelled):
    snapshot = {}
    for path in ProjectFiles(root, hidden=False).paths({}, cancelled):
        if cancelled.is_set():
            break
        if path.suffix in {".py", ".pyi", ".pyw"} or path.name in {"pyproject.toml", "ty.toml"}:
            version = disk_state(path)
            if version is not None:
                snapshot[path.as_uri()] = version
    return snapshot


@dataclass(frozen=True)
class Result:
    title: str
    path: Path | None = None
    buffer: int | None = None
    row: int | None = None
    column: int = 0
    preview: tuple[str, ...] = ()
    preview_row: int = 0
    encoding: str | None = None
    symbol: str | None = None
    diagnostic: "Diagnostic | None" = None
    apply: Callable[[], None] | None = None
    directory: bool = False


@dataclass(frozen=True)
class PickerState:
    kind: str
    query: str
    hidden: bool
    use_regex: bool
    selected_title: str | None
    tree_root: Path | None = None
    expanded: tuple[Path, ...] = ()


class FileTree:
    def __init__(self, root, expanded=()):
        self.root = root
        self.expanded = set(expanded) | {root}
        self.error = ""

    def children(self, path, hidden):
        try:
            with os.scandir(path) as entries:
                children = []
                for entry in entries:
                    if not hidden and entry.name.startswith("."):
                        continue
                    directory = entry.is_dir(follow_symlinks=False)
                    if directory or entry.is_file():
                        children.append((Path(entry.path), directory))
        except OSError as error:
            self.error = str(error)
            return []
        return sorted(children, key=lambda item: (not item[1], item[0].name.casefold(), item[0].name))

    def items(self, hidden):
        self.error = ""
        pending = list(reversed(self.children(self.root, hidden)))
        results = []
        while pending:
            path, directory = pending.pop()
            expanded = directory and path in self.expanded
            depth = len(path.relative_to(self.root).parts) - 1
            marker = ("▾ " if expanded else "▸ ") if directory else "  "
            label = "  " * depth + marker + path.name + ("/" if directory else "")
            results.append(Result(label, path, directory=directory))
            if expanded:
                pending.extend(reversed(self.children(path, hidden)))
        return results


def scan_project(root, hidden, overlays, query, use_regex, cancelled):
    pattern = regex.compile(query) if use_regex and query else None
    paths = ProjectFiles(root, hidden).paths(overlays, cancelled)
    if not query:
        return [Result(path.relative_to(root).as_posix(), path) for path in paths]
    results = []
    for path in paths:
        if cancelled.is_set():
            break
        text = overlays.get(path)
        if text is None:
            try:
                text = path.read_bytes().decode("utf-8")
                if text.endswith("\n"):
                    text = text[:-1].removesuffix("\r")
            except (OSError, UnicodeError):
                continue
        if "\0" in text:
            continue
        lines = text.replace("\r\n", "\n").split("\n")
        for row, line in enumerate(lines):
            if cancelled.is_set():
                return []
            match = pattern.search(line, timeout=0.05) if pattern else None
            column = (match.start() if match else -1) if pattern else line.find(query)
            if column < 0:
                continue
            start = max(0, row - 3)
            title = f"{path.relative_to(root)}:{row + 1}:{column + 1}: {line.strip()}"
            results.append(Result(title, path, row=row, column=column,
                                  preview=tuple(lines[start:start + 8]), preview_row=row - start))
            if len(results) == MATCH_LIMIT:
                return results
    return results


class Picker:
    def __init__(self, kind, editor, query="", *, diagnostic=None, state=None):
        self.kind = kind
        self.editor = editor
        self.query = query if state is None else state.query
        self.use_regex = state.use_regex if state is not None else False
        self.hidden = state.hidden if state is not None else False
        self.restore_title = state.selected_title if state is not None else None
        self.selected = 0
        self.results = []
        self.items = []
        self.error = ""
        self.deadline = None
        self.cancelled = None
        self.preview = None
        self.preview_offset = 0
        self.labels = {}
        self.services = editor.services if kind in LANGUAGE_PICKERS else None
        self.generation = 0
        self.waiting = False
        self.confirm = None
        self.file_count = 0
        self.diagnostic = diagnostic
        self.workspace = None
        self.tree = None
        if kind == "themes":
            self.theme_sample = code_page(THEME_SAMPLE.rstrip(), "python")
            self.theme_previews = {}
        if kind in EXPLORER_PICKERS:
            root = editor.root
            if kind == "file-explorer-here" and editor.document.path is not None:
                root = editor.document.path.resolve().parent
            if state is not None and state.tree_root is not None:
                root = state.tree_root
            self.tree = FileTree(root, state.expanded if state is not None else ())
        self.refresh()

    def close(self):
        if self.cancelled is not None:
            self.cancelled.set()
        if self.workspace is not None:
            self.workspace.close()

    def refresh(self):
        self.close()
        self.items = []
        self.error = ""
        self.labels.clear()
        self.filter()
        if self.kind == "pick-buffer":
            for buffer in self.editor._buffers.values():
                path = buffer.path_key
                if path is None:
                    name = "[No Name]"
                elif path.is_relative_to(self.editor.root):
                    name = str(path.relative_to(self.editor.root))
                else:
                    name = str(path)
                marker = "+" if buffer.document.dirty else " "
                self.items.append(Result(f"{buffer.number}{marker} {name}", path, buffer.number))
            self.filter()
        elif self.kind in {"command-palette", "jumplist"}:
            self.items = self.editor._command_items() if self.kind == "command-palette" else self.editor._jump_items()
            self.filter()
        elif self.kind == "themes":
            self.theme_previews.clear()
            self.items = [Result(name) for name in available_theme_names(self.editor.config.theme_directory)]
            if self.restore_title is None and not self.query:
                self.restore_title = self.editor.theme["name"]
            self.filter()
        elif self.tree is not None:
            self._refresh_tree()
        elif self.kind == "diagnostics":
            self.deadline = None
        elif self.kind == "workspace-diagnostics":
            self.workspace = self.services.workspace_diagnostics() if self.services is not None else None
            if self.workspace is None:
                self.error = "No language server configured for this file"
        elif self.kind in LANGUAGE_PICKERS:
            self.generation += 1
            self.waiting = False
            if self.kind != "workspace-symbols" or self.query.strip():
                self.deadline = monotonic() + (0.15 if self.kind == "workspace-symbols" else 0)
            else:
                self.deadline = None
        elif self.kind == "files" or self.query:
            self.deadline = monotonic() + (0.15 if self.kind == "project-search" else 0)
        else:
            self.deadline = None

    def filter(self):
        if self.kind in {"project-search", "workspace-symbols", "rename"}:
            self.results = self.items
        else:
            terms = self.query.casefold().split()
            self.results = [item for item in self.items if all(term in item.title.casefold() for term in terms)]
        self.selected = 0
        if self.restore_title is not None and self.results:
            self.selected = next((i for i, result in enumerate(self.results) if result.title == self.restore_title), 0)
            self.restore_title = None
        self.preview = None
        self.preview_offset = 0

    def poll(self):
        if self.kind == "workspace-diagnostics":
            if self.workspace is not None:
                self.workspace.poll()
                self.update_items(self.workspace.results())
            return
        if self.kind == "diagnostics":
            if self.services is None:
                self.error = "No language server configured for this file"
            else:
                self.update_items(self.services.diagnostic_results())
            return
        if self.kind in LANGUAGE_PICKERS:
            if self.deadline is not None and monotonic() >= self.deadline:
                self.deadline = None
                self.waiting = True
                if self.services is None:
                    self.receive(self.generation, [], "No language server configured for this file")
                elif self.services is not self.editor.services:
                    self.receive(self.generation, [], "Buffer changed; reopen the picker")
                else:
                    request = {
                        "rename": self.services.request_rename,
                        "code-actions": self.services.request_code_actions,
                    }.get(self.kind, self.services.request_locations)
                    if not request(self):
                        self.deadline = monotonic() + 0.05
            return
        future = self.editor._picker_future
        if future is not None:
            if not future.done():
                return
            self.editor._picker_future = None
            cancelled, response = future.result()
            if cancelled is self.cancelled and not cancelled.is_set():
                self.items, self.error = response
                self.filter()
        if self.deadline is None or monotonic() < self.deadline:
            return
        self.deadline = None
        self.cancelled = Event()
        overlays = {
            buffer.path_key: buffer.document.text
            for buffer in self.editor._buffers.values()
            if buffer.path_key is not None and buffer.document.dirty and buffer.path_key.is_relative_to(self.editor.root)
        }
        query = self.query if self.kind == "project-search" else ""
        self.editor._picker_future = self.editor._picker_worker.submit(
            self.scan, self.editor.root, self.hidden, overlays, query, self.use_regex, self.cancelled,
        )

    def receive(self, generation, items, error=""):
        if self.editor.picker is self and self.generation == generation:
            self.items, self.error = items, error
            self.waiting = False
            self.filter()

    def update_items(self, items):
        if items != self.items:
            selected = self.results[self.selected] if self.results else None
            self.items = items
            self.filter()
            if selected in self.results:
                self.selected = self.results.index(selected)

    @staticmethod
    def scan(root, hidden, overlays, query, use_regex, cancelled):
        try:
            return cancelled, (scan_project(root, hidden, overlays, query, use_regex, cancelled), "")
        except (OSError, ValueError, regex.error, TimeoutError) as error:
            return cancelled, ([], str(error) or "Search timed out")

    def feed(self, key):
        if self.tree is not None and self._tree_key(key):
            return
        if key in {"<Up>", "<Down>", "<C-p>", "<C-n>"}:
            direction = -1 if key in {"<Up>", "<C-p>"} else 1
            self.selected = (self.selected + direction) % max(1, len(self.results))
            self.preview = None
            self.preview_offset = 0
        elif key in {"<C-u>", "<C-d>"} and self.kind == "code-actions" and self.results:
            step = -4 if key == "<C-u>" else 4
            end = max(0, len(self.results[self.selected].preview) - 1)
            self.preview_offset = min(max(0, self.preview_offset + step), end)
        elif key in {"<Esc>", "<CR>"} or (key == "<C-f>" and self.kind == "diagnostics"):
            if key != "<Esc>" and (not self.results or (self.kind == "rename" and self.confirm is None)):
                return
            if key == "<CR>" and self.kind == "themes":
                theme, _ = self._selected_theme()
                if theme is None:
                    return
            if self.kind not in {"rename", "code-actions"}:
                title = self.results[self.selected].title if self.results else None
                root = self.tree.root if self.tree is not None else None
                expanded = tuple(sorted(self.tree.expanded)) if self.tree is not None else ()
                self.editor.last_picker = PickerState(self.kind, self.query, self.hidden, self.use_regex, title,
                                                      root, expanded)
            self.editor.picker = None
            self.close()
            if key == "<C-f>":
                self.editor.picker = Picker("code-actions", self.editor, diagnostic=self.results[self.selected].diagnostic)
            elif key == "<CR>":
                item = self.results[self.selected]
                if self.kind == "themes":
                    self.editor._apply_theme(theme)
                elif self.confirm is not None:
                    self.confirm()
                elif item.apply is not None:
                    item.apply()
                else:
                    self.editor._open_result(item)
        elif key == "<C-d>" and self.kind in FILE_PICKERS:
            self.hidden = not self.hidden
            self.refresh()
        elif key == "<C-r>" and self.kind == "project-search":
            self.use_regex = not self.use_regex
            self.refresh()
        elif self.kind != "rename" and (key == "<BS>" or len(key) == 1):
            self._set_query(self.query[:-1] if key == "<BS>" else self.query + key)

    def _tree_key(self, key):
        item = self.results[self.selected] if self.results else None
        if key == "<C-d>":
            self.hidden = not self.hidden
            self._refresh_tree(item.path if item is not None else None)
            return True
        if item is None or key not in {"<Left>", "<Right>", "<CR>"}:
            return False
        path = item.path
        expanded = path in self.tree.expanded
        if key == "<Left>":
            if expanded:
                self.tree.expanded.remove(path)
                self._refresh_tree(path)
            elif path.parent != self.tree.root:
                self._refresh_tree(path.parent)
            return True
        if not item.directory:
            return key == "<Right>"
        if expanded and key == "<CR>":
            self.tree.expanded.remove(path)
        elif not expanded:
            self.tree.expanded.add(path)
        self._refresh_tree(path)
        return True

    def _refresh_tree(self, selected=None):
        self.items = self.tree.items(self.hidden)
        self.error = self.tree.error
        self.filter()
        if selected is not None:
            selected_index = next((index for index, item in enumerate(self.results) if item.path == selected), None)
            if selected_index is None and self.query and any(item.path == selected for item in self.items):
                self.query = ""
                self.filter()
                selected_index = next(index for index, item in enumerate(self.results) if item.path == selected)
            if selected_index is not None:
                self.selected = selected_index

    def append_query(self, text):
        if self.kind != "rename":
            self._set_query(self.query + text)

    def _set_query(self, text):
        self.query = text
        self.restore_title = None
        if self.kind in {"project-search", "workspace-symbols"}:
            self.refresh()
        else:
            self.filter()

    def read_preview(self, result):
        if result.directory:
            children = self.tree.children(result.path, self.hidden)
            return [path.name + ("/" if directory else "") for path, directory in children[:8]], None
        if ((result.row is not None and result.encoding is None)
                or (result.path is None and result.buffer is None)):
            return result.preview, result.preview_row
        start = max(0, (result.row or 0) - 3)
        preview_row = result.row - start if result.row is not None else None
        for buffer in self.editor._buffers.values():
            if buffer.number == result.buffer or (result.path is not None and result.path == buffer.path_key):
                doc = buffer.document
                return [doc.line(row) for row in range(start, min(doc.line_count, start + 8))], preview_row
        try:
            with result.path.open(encoding="utf-8") as stream:
                return [line.rstrip("\n") for line in islice(stream, start, start + 8)], preview_row
        except (OSError, UnicodeError) as error:
            return [str(error)], None

    def reference_label(self, result):
        if result not in self.labels:
            lines, row = self.read_preview(result)
            label = result.title
            if row is not None and row < len(lines):
                try:
                    column = character_column(lines[row], result.column, result.encoding)
                    label = f"{label}:{column + 1}"
                except ValueError:
                    pass
            self.labels[result] = label
        return self.labels[result]

    def _selected_theme(self):
        if not self.results:
            return None, ""
        name = self.results[self.selected].title
        if name not in self.theme_previews:
            try:
                self.theme_previews[name] = (load_theme(name, self.editor.config.theme_directory), "")
            except (OSError, ValueError) as error:
                self.theme_previews[name] = (None, str(error))
        return self.theme_previews[name]

    def view(self, height):
        count = max(1, height // 2)
        if self.kind == "themes":
            count = min(count, max(1, height - len(self.theme_sample.lines) - 3))
        start = max(0, self.selected - count + 1)
        if self.results and self.preview is None:
            self.preview = self.read_preview(self.results[self.selected])
        preview, preview_row = self.preview or ([], None)
        pending = self.waiting or self.deadline is not None or (self.cancelled is not None
                   and not self.cancelled.is_set() and self.editor._picker_future is not None)
        visible = self.results[start:start + count]
        labels = [self.reference_label(item) if self.kind == "references" else item.title for item in visible]
        hint = self.error or ("Searching…" if pending else self.hint())
        extra = {}
        if self.kind == "themes":
            labels = [f"{label} (active)" if label == self.editor.theme["name"] else label for label in labels]
            theme, error = self._selected_theme()
            extra["preview_theme"] = theme
            if theme is not None:
                preview = self.theme_sample.lines
                extra["preview_spans"] = self.theme_sample.spans
            elif error:
                preview = error.split(": ", 1)
                hint = "Cannot load theme  ↑/↓ select  Esc cancel"
            preview_row = None
        if self.kind == "files" and self.editor.git is not None:
            for index, item in enumerate(visible):
                badge = self.editor.git.entry(self.editor.git.name(item.path)).badge
                if badge:
                    labels[index] = f"[{badge}] {labels[index]}"
        return {
            "title": PICKER_TITLES[self.kind],
            "query": self.query,
            "labels": labels,
            "selected": self.selected - start,
            "preview": list(preview[self.preview_offset:]),
            "preview_row": preview_row,
            "hint": hint,
            **extra,
        }

    def hint(self):
        if self.kind == "rename":
            return f"{len(self.results)} edits in {self.file_count} files  ↑/↓ preview  Enter apply all  Esc cancel"
        if self.kind == "workspace-symbols" and not self.query.strip():
            return "Type a symbol name  Esc cancel"
        count = f"{len(self.results)}" + ("+" if self.kind == "project-search" and len(self.results) == MATCH_LIMIT else "")
        hint = f"{count} results  ↑/↓ select  Enter open  Esc cancel"
        if self.kind == "project-search":
            hint += f"  Ctrl-R {'regex' if self.use_regex else 'literal'}"
        if self.kind in FILE_PICKERS:
            hint += f"  Ctrl-D {'all files' if self.hidden else 'hide dotfiles'}"
        if self.kind == "diagnostics" and self.results:
            hint += "  Ctrl-F fixes"
        if self.kind == "code-actions":
            return f"{count} actions  ↑/↓ select  Ctrl-U/D scroll  Enter apply  Esc cancel"
        if self.kind == "command-palette":
            return f"{count} commands  ↑/↓ select  Enter run  Esc cancel"
        if self.kind == "themes":
            return f"{count} themes  ↑/↓ preview  Enter apply  Esc cancel"
        if self.tree is not None:
            return "↑/↓ select  ←/→ collapse/expand  Enter open  Ctrl-D dotfiles  Esc close"
        if self.workspace is not None and (note := self.workspace.hint()):
            hint += f"  ·  {note}"
        return hint
