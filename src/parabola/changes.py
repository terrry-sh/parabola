"""Read-only Git comparisons and the Changes view's display rows."""

import os
import subprocess
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from stat import S_ISREG
from time import monotonic

from .document import disk_signature

CONTEXT = 3
MAX_BYTES = 1024 * 1024
MAX_LINES = 20_000
LARGE_FILE = "File is too large for an inline diff"
NON_TEXT = "Binary or non-UTF-8 file"
NON_REGULAR = "Symlink, submodule, or other non-regular file"
BUFFER_CONTENT = "buffer"


def display_path(path):
    return str(path).encode("utf-8", "backslashreplace").decode()


@dataclass(frozen=True)
class Status:
    index: str = "."
    worktree: str = "."
    untracked: bool = False
    conflict: bool = False
    source: str | None = None
    index_blob: str = ""
    index_mode: str = ""
    unsaved: bool = False

    @property
    def badge(self):
        return "".join((
            "!" if self.conflict else "S" if self.index != "." else "",
            "W" if not self.conflict and self.worktree != "." else "",
            "?" if self.untracked else "",
            "*" if self.unsaved else "",
        ))


@dataclass
class Snapshot:
    head: str = ""
    files: dict[str, Status] = field(default_factory=dict)
    allowed: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class Content:
    text: str | None = None
    note: str = ""

    @classmethod
    def from_bytes(cls, data):
        if len(data) > MAX_BYTES or data.count(b"\n") > MAX_LINES:
            return cls(note=LARGE_FILE)
        try:
            if b"\0" not in data:
                return cls(data.decode())
        except UnicodeError:
            pass
        return cls(note=NON_TEXT)


def git(root, *args, input=None, environment=None):
    return subprocess.run(
        ["git", "-c", "core.fsmonitor=false", *args], cwd=root,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1", **(environment or {})},
        input=input, capture_output=True, check=False, timeout=3,
    )


def snapshot(root, dirty):
    result = git(root, "status", "--porcelain=v2", "-z", "--branch", "--untracked-files=all", "--renames")
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or "Could not read Git status")
    state = Snapshot()
    records = iter(result.stdout.split(b"\0"))
    for record in records:
        match record[:1]:
            case b"#":
                if record.startswith(b"# branch.oid ") and record != b"# branch.oid (initial)":
                    state.head = record.split()[-1].decode()
            case b"1" | b"2":
                fields = record.split(b" ", 9 if record.startswith(b"2") else 8)
                index, worktree = fields[1].decode()
                name = os.fsdecode(fields[-1])
                source = os.fsdecode(next(records)) if fields[0] == b"2" else None
                state.files[name] = Status(index, worktree, source=source,
                                           index_blob=fields[7].decode(), index_mode=fields[4].decode())
            case b"u":
                state.files[os.fsdecode(record.split(b" ", 10)[-1])] = Status("U", "U", conflict=True)
            case b"?":
                name = os.fsdecode(record[2:])
                state.files[name] = replace(state.files.get(name, Status()), untracked=True)
    candidates = set(dirty) - state.files.keys()
    if candidates:
        result = git(root, "check-ignore", "-z", "--stdin",
                     input=b"".join(b"./" + os.fsencode(name) + b"\0" for name in sorted(candidates)))
        if result.returncode in {0, 1}:
            state.allowed = candidates - {os.fsdecode(name.removeprefix(b"./")) for name in result.stdout.split(b"\0")}
    return state


def read_blob(root, spec, *, environment=None):
    size = git(root, "cat-file", "-s", spec, environment=environment)
    if size.returncode:
        return Content()
    if int(size.stdout) > MAX_BYTES:
        return Content(note=LARGE_FILE)
    blob = git(root, "cat-file", "blob", spec, environment=environment)
    return Content.from_bytes(blob.stdout) if blob.returncode == 0 else Content(note=NON_REGULAR)


def read_worktree(path):
    try:
        # A path replaced with a link or pipe while the comparison is loading
        # must not redirect or block the worker.
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            if not S_ISREG(os.fstat(stream.fileno()).st_mode):
                return Content(note=NON_REGULAR)
            return Content.from_bytes(stream.read(MAX_BYTES + 1))
    except FileNotFoundError:
        return Content()


def read_comparison(root, name, head, source, index, worktree):
    try:
        before = read_blob(root, f"{head}:{source or name}") if head else Content()
        if index is not None:
            mode, blob = index
            if mode.startswith("100"):
                after = read_blob(root, blob)
            else:
                after = Content(note=NON_REGULAR) if mode != "000000" else Content()
        elif worktree == NON_REGULAR:
            after = Content(note=NON_REGULAR)
        elif worktree == BUFFER_CONTENT:
            after = Content()
        else:
            after = read_worktree(root / name)
        return before, after
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return Content(note=str(error)), Content()


def file_lines(text):
    """Split on LF, like the document, retaining line endings for comparisons."""
    parts = (text or "").split("\n")
    lines = [part + "\n" for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def line_text(line):
    return line.removesuffix("\r\n") if line.endswith("\r\n") else line.removesuffix("\n")


def line_diff(before, after):
    # Trim matching ends so typing in one hunk of a long file only diffs
    # the part that actually changed. Bound work on repetitive inputs.
    prefix = 0
    for old, new in zip(before, after):
        if old != new:
            break
        prefix += 1
    old_end, new_end = len(before), len(after)
    while min(old_end, new_end) > prefix and before[old_end - 1] == after[new_end - 1]:
        old_end -= 1
        new_end -= 1
    if prefix:
        yield "equal", 0, prefix, 0, prefix
    matcher = SequenceMatcher(None, before[prefix:old_end], after[prefix:new_end],
                              autojunk=(old_end - prefix) * (new_end - prefix) > 250_000)
    ops = matcher.get_opcodes()
    # SequenceMatcher breaks ties at the earliest occurrence of repeated
    # lines. Prefer aligned replacements when that preserves as many lines,
    # so reverting one hunk cannot move a duplicate into a distant hunk.
    if (old_end == new_end and any(a != c for _, a, _, c, _ in ops)
            and sum(before[i] == after[i] for i in range(prefix, old_end))
            >= sum(b - a for tag, a, b, _, _ in ops if tag == "equal")):
        start = prefix
        while start < old_end:
            end = start + 1
            equal = before[start] == after[start]
            while end < old_end and (before[end] == after[end]) == equal:
                end += 1
            yield "equal" if equal else "replace", start, end, start, end
            start = end
    else:
        for tag, a, b, c, d in ops:
            yield tag, a + prefix, b + prefix, c + prefix, d + prefix
    if old_end < len(before):
        yield "equal", old_end, len(before), new_end, len(after)


@dataclass
class Diff:
    before: list[str]
    after: list[str]
    editable: bool
    note: str = ""
    ops: list[tuple[str, int, int, int, int]] = field(init=False)

    def __post_init__(self):
        # Git may store LF in the index while checking out CRLF. Keep the
        # newline distinction at EOF without marking every content line.
        before = [line.replace("\r\n", "\n") for line in self.before]
        after = [line.replace("\r\n", "\n") for line in self.after]
        self.ops = list(line_diff(before, after))
        if before == after and self.before != self.after:
            self.note = "Only line endings differ"

    @classmethod
    def compare(cls, before, after):
        note = before.note or after.note
        if note:
            return cls([], [], False, note)
        if before.text is None and after.text == "":
            note = "Empty file added"
        elif before.text == "" and after.text is None:
            note = "Empty file deleted"
        return cls(file_lines(before.text), file_lines(after.text), after.text is not None, note)

    def numbered_ops(self):
        # A review hunk has stable boundaries regardless of folded context.
        number = 0
        last = -2 * CONTEXT - 1
        for op in self.ops:
            tag, _, _, first, end = op
            if tag != "equal":
                if first - last > 2 * CONTEXT:
                    number += 1
                last = end
            yield number, op

    def hunks(self, line_count=None):
        starts = []
        for number, (_, _, _, first, _) in self.numbered_ops():
            if number > len(starts):
                starts.append(first if line_count is None else min(first, line_count - 1))
        return starts

    def hunk_at(self, row, line_count):
        for number, (tag, _, _, first, end) in self.numbered_ops():
            if tag != "equal" and min(first, line_count - 1) <= row < max(first + 1, end):
                return number
        raise ValueError("Move to a change with [c or ]c first")

    def reverted(self, number, *, preserve_eol=True):
        """Replace only the changed lines, keeping context and other hunks byte-for-byte."""
        ending = next(("\r\n" if line.endswith("\r\n") else "\n"
                       for line in self.after if line.endswith("\n")), None)
        output = []
        found = False
        for current, (tag, a, b, c, d) in self.numbered_ops():
            if tag != "equal" and current == number:
                found = True
                for line in self.before[a:b]:
                    if preserve_eol and ending and line.endswith("\n"):
                        line = line_text(line) + ending
                    output.append(line)
            else:
                output.extend(self.after[c:d])
        if not found:
            raise ValueError("Move to a change with [c or ]c first")
        return "".join(output)

    def marks(self, start, end, line_count):
        marks = [""] * max(0, end - start)
        for tag, _, _, first, stop in self.ops:
            if tag == "delete":
                first = min(first, line_count - 1)
                stop = first + 1
            if tag != "equal":
                for row in range(max(start, first), min(end, stop)):
                    marks[row - start] = tag
        return marks

    def projection(self, line_count=None, cursor=None, anchor=None):
        if not self.hunks():
            return [("context", 0, line_count)] if line_count else []
        segments = []
        for tag, old, old_end, new, new_end in self.ops:
            if tag == "equal":
                segments.extend(fold_context(new, new_end, cursor, anchor))
            else:
                if old < old_end:
                    segments.append(("delete", old, old_end))
                if new < new_end:
                    segments.append(("insert", new, new_end))
        if line_count is not None and len(self.after) < line_count:
            segments.append(("context", len(self.after), line_count))
        return segments

    def view(self, height, top, *, line_count=None, cursor=None, anchor=None):
        segments = self.projection(line_count, cursor, anchor)
        positioned = []
        display_row = 0
        caret_row = None
        for kind, start, end in segments:
            if kind in {"context", "insert"} and cursor is not None and start <= cursor < end:
                caret_row = display_row + cursor - start
            length = 1 if kind == "fold" else end - start
            positioned.append((display_row, display_row + length, kind, start, end))
            display_row += length
        top = min(top, max(0, display_row - height))
        if caret_row is not None:
            top = min(max(top, caret_row - height + 1), caret_row)
        rows = []
        for first, stop, kind, start, end in positioned:
            if stop <= top or first >= top + height:
                continue
            if kind == "fold":
                rows.append({"kind": kind, "text": f"··· {end - start} unchanged lines ···"})
                continue
            for row in range(start + max(0, top - first), start + min(stop, top + height) - first):
                lines = self.before if kind == "delete" else self.after
                text = line_text(lines[row]) if row < len(lines) else ""
                item = {"kind": kind, "text": text}
                if line_count is not None and kind != "delete":
                    item["line"] = row
                if kind != "context" and not lines[row].endswith("\n"):
                    item["no_newline"] = True
                rows.append(item)
        return {
            "top": top, "row_count": display_row, "rows": rows,
            "cursor_row": None if caret_row is None else caret_row - top,
        }


def fold_context(start, end, cursor, anchor):
    regions = [(start, min(end, start + CONTEXT)), (max(start, end - CONTEXT), end)]
    if cursor is not None:
        anchor = cursor if anchor is None else anchor
        regions.append((max(start, min(cursor, anchor) - CONTEXT), min(end, max(cursor, anchor) + CONTEXT + 1)))
    position = start
    for first, stop in sorted(regions):
        first = max(first, position)
        if stop <= first:
            continue
        if first - position == 1:
            first = position
        if first > position:
            yield "fold", position, first
        yield "context", first, stop
        position = stop


class Repository:
    def __init__(self, root):
        self.root = root
        self.status = None
        self.error = ""
        self.dirty = set()
        self._requested_dirty = set()
        self._status_future = None
        self._status_deadline = 0
        self._file_future = None
        self._file_request = None
        self._files = OrderedDict()
        self._diff = None
        self._diff_key = None
        self._worker = ThreadPoolExecutor(max_workers=2, thread_name_prefix="parabola-git")

    def close(self):
        self._worker.shutdown(wait=False, cancel_futures=True)

    def name(self, path):
        if path is not None and path.is_relative_to(self.root):
            relative = path.relative_to(self.root)
            if relative.parts and ".git" not in relative.parts:
                return relative.as_posix()
        return None

    def refresh(self):
        self._status_deadline = 0

    def poll(self, dirty):
        self.dirty = dirty
        now = monotonic()
        if self._status_future is not None and self._status_future.done():
            try:
                self.status = self._status_future.result()
                self.error = ""
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                self.error = str(error)
            self._status_future = None
        if self._status_future is None and (now >= self._status_deadline or dirty != self._requested_dirty):
            self._status_deadline = now + 0.5
            self._requested_dirty = dirty
            self._status_future = self._worker.submit(snapshot, self.root, dirty)

    def entry(self, name):
        if self.status is None:
            return Status()
        entry = self.status.files.get(name, Status())
        if name in self.dirty and (name in self.status.files or name in self.status.allowed):
            return replace(entry, unsaved=True)
        return entry

    def listing(self, staged):
        if self.status is None:
            return []
        if staged:
            return sorted(name for name, entry in self.status.files.items() if entry.index != ".")
        return sorted(self.status.files.keys() | (self.dirty & self.status.allowed))

    def comparison(self, name, *, staged=False, document=None, keep_buffer=False):
        if name is None or self.status is None:
            return None
        entry = self.entry(name)
        if staged and entry.conflict:
            return Diff([], [], False, "Unmerged path: no staged version")
        path = self.root / name
        worktree = None
        if not staged:
            try:
                info = path.lstat()
                worktree = disk_signature(info) if S_ISREG(info.st_mode) else NON_REGULAR
            except FileNotFoundError:
                pass
            except OSError as error:
                return Diff([], [], False, str(error))
            try:
                if path.parent.resolve() != path.parent:
                    worktree = NON_REGULAR
            except (OSError, RuntimeError) as error:
                return Diff([], [], False, str(error))
        use_buffer = not staged and document is not None and worktree != NON_REGULAR and (
            keep_buffer or document.dirty or (worktree is not None and document.disk_version == worktree)
        )
        index = (entry.index_mode, entry.index_blob) if staged else None
        key = name, self.status.head, entry.source, index, BUFFER_CONTENT if use_buffer else worktree
        if self._file_future is not None and self._file_future.done():
            self._files[self._file_request] = self._file_future.result()
            self._file_future = None
        if use_buffer and key not in self._files:
            # The file was just previewed from disk. Its HEAD blob also
            # serves the live buffer once the user starts editing.
            before = next((pair[0] for previous, pair in reversed(self._files.items())
                           if previous[:-1] == key[:-1]), None)
            if before is not None:
                self._files[key] = before, Content()
        if key in self._files:
            self._files.move_to_end(key)
        while len(self._files) > 8:
            self._files.popitem(last=False)
        contents = self._files.get(key)
        if contents is None:
            if self._file_future is None:
                self._file_request = key
                self._file_future = self._worker.submit(read_comparison, self.root, *key)
            return None
        before, after = contents
        if use_buffer:
            key = key, document, document.change_count, document.final_ending
        if key != self._diff_key:
            if use_buffer:
                if len(document.rope) > MAX_BYTES or document.line_count > MAX_LINES:
                    after = Content(note=LARGE_FILE)
                else:
                    after = Content.from_bytes((document.text + document.final_ending).encode())
            self._diff = Diff.compare(before, after)
            self._diff_key = key
        return self._diff


@dataclass
class Changes:
    path: str | None
    focus: str = "list"
    staged: bool = False
    selected: int = 0
    offset: int = 0
    visited: set[str] = field(default_factory=set)
    opening: bool = False

    def select(self, paths, step=0):
        previous = self.path
        if self.path in paths:
            self.selected = paths.index(self.path)
        self.selected = min(max(0, len(paths) - 1), self.selected)
        if paths:
            self.selected = (self.selected + step) % len(paths)
        self.path = paths[self.selected] if paths else None
        if self.path != previous:
            self.offset = 0
            self.opening = False

    def labels(self, repository, paths, height):
        start = max(0, self.selected - height + 1)
        items = []
        for path in paths[start:start + height]:
            entry = repository.entry(path)
            name = display_path(path)
            if entry.source is not None:
                name = f"{name} ← {display_path(entry.source)}"
            items.append(f"[{entry.badge}] {name}")
        return items, self.selected - start
