"""Project roots, ignored paths, and the shared navigation picker."""

import os
import re
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from threading import Event
from time import monotonic

import regex
from pathspec import GitIgnoreSpec

PICKER_COMMANDS = {"files": "f", "pick-buffer": "b", "project-search": "/"}
PICKER_TITLES = {"files": "Files", "pick-buffer": "Buffers", "project-search": "Project search"}
MATCH_LIMIT = 2_000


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


@dataclass(frozen=True)
class Result:
    title: str
    path: Path | None = None
    buffer: int | None = None
    row: int | None = None
    column: int = 0
    preview: tuple[str, ...] = ()
    preview_row: int = 0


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
    def __init__(self, kind, editor):
        self.kind = kind
        self.editor = editor
        self.query = ""
        self.use_regex = False
        self.hidden = False
        self.selected = 0
        self.results = []
        self.items = []
        self.error = ""
        self.deadline = None
        self.cancelled = None
        self.preview = None
        self.refresh()

    def close(self):
        if self.cancelled is not None:
            self.cancelled.set()

    def refresh(self):
        self.close()
        self.items = []
        self.error = ""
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
        elif self.kind == "files" or self.query:
            self.deadline = monotonic() + (0.15 if self.kind == "project-search" else 0)
        else:
            self.deadline = None

    def filter(self):
        if self.kind == "project-search":
            self.results = self.items
        else:
            terms = self.query.casefold().split()
            self.results = [item for item in self.items if all(term in item.title.casefold() for term in terms)]
        self.selected = 0
        self.preview = None

    def poll(self):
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

    @staticmethod
    def scan(root, hidden, overlays, query, use_regex, cancelled):
        try:
            return cancelled, (scan_project(root, hidden, overlays, query, use_regex, cancelled), "")
        except (OSError, ValueError, regex.error, TimeoutError) as error:
            return cancelled, ([], str(error) or "Search timed out")

    def feed(self, key):
        if key in {"<Up>", "<Down>", "<C-p>", "<C-n>"}:
            direction = -1 if key in {"<Up>", "<C-p>"} else 1
            self.selected = (self.selected + direction) % max(1, len(self.results))
            self.preview = None
        elif key in {"<Esc>", "<CR>"}:
            if key == "<CR>" and not self.results:
                return
            self.editor.picker = None
            self.close()
            if key == "<CR>":
                self.editor._open_result(self.results[self.selected])
        elif key == "<C-d>" and self.kind != "pick-buffer":
            self.hidden = not self.hidden
            self.refresh()
        elif key == "<C-r>" and self.kind == "project-search":
            self.use_regex = not self.use_regex
            self.refresh()
        elif key == "<BS>" or len(key) == 1:
            self.query = self.query[:-1] if key == "<BS>" else self.query + key
            if self.kind == "project-search":
                self.refresh()
            else:
                self.filter()

    def read_preview(self, result):
        if result.row is not None:
            return result.preview, result.preview_row
        for buffer in self.editor._buffers.values():
            if buffer.number == result.buffer or (result.path is not None and result.path == buffer.path_key):
                doc = buffer.document
                return [doc.line(row) for row in range(min(doc.line_count, 8))], None
        try:
            with result.path.open(encoding="utf-8") as stream:
                return [line.rstrip("\n") for line in islice(stream, 8)], None
        except (OSError, UnicodeError) as error:
            return [str(error)], None

    def view(self, height):
        count = max(1, height // 2)
        start = max(0, self.selected - count + 1)
        if self.results and self.preview is None:
            self.preview = self.read_preview(self.results[self.selected])
        preview, preview_row = self.preview or ([], None)
        pending = self.deadline is not None or (self.cancelled is not None
                   and not self.cancelled.is_set() and self.editor._picker_future is not None)
        return {
            "title": PICKER_TITLES[self.kind],
            "query": self.query,
            "labels": [item.title for item in self.results[start:start + count]],
            "selected": self.selected - start,
            "preview": list(preview),
            "preview_row": preview_row,
            "hint": self.error or ("Searching…" if pending else self.hint()),
        }

    def hint(self):
        count = f"{len(self.results)}" + ("+" if self.kind == "project-search" and len(self.results) == MATCH_LIMIT else "")
        hint = f"{count} results  ↑/↓ select  Enter open  Esc cancel"
        if self.kind == "project-search":
            hint += f"  Ctrl-R {'regex' if self.use_regex else 'literal'}"
        if self.kind != "pick-buffer":
            hint += f"  Ctrl-D {'all files' if self.hidden else 'hide dotfiles'}"
        return hint
