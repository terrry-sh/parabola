"""Ropey-backed text, position conversion, and reversible transactions."""

import os
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from stat import S_IMODE, S_ISREG
from tempfile import NamedTemporaryFile

import regex
from wcwidth import wcswidth

from ._rope import Rope

GRAPHEME = regex.compile(r"\X")


def utf_units(text, encoding):
    if encoding == "utf-8":
        return len(text.encode())
    if encoding == "utf-32":
        return len(text)
    return len(text.encode("utf-16-le")) // 2


def character_column(line, target, encoding):
    if target < 0:
        raise ValueError("negative LSP column")
    units = 0
    for column, char in enumerate(line):
        if units == target:
            return column
        units += utf_units(char, encoding)
        if units > target:
            raise ValueError("LSP position splits a character")
    return len(line)


def disk_signature(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def disk_state(path):
    try:
        return disk_signature(path.stat())
    except FileNotFoundError:
        return None


def cell_width(grapheme, column, tab_width=8):
    if grapheme == "\t":
        return tab_width - column % tab_width
    return max(1, wcswidth(grapheme))


@dataclass
class Change:
    start: int
    removed: str
    inserted: str


@dataclass
class Transaction:
    before_cursor: int
    after_cursor: int = 0
    changes: list[Change] = field(default_factory=list)
    revision: int = 0
    before_positions: dict[int, int] = field(default_factory=dict)
    after_positions: dict[int, int] = field(default_factory=dict)


@dataclass(eq=False)
class TrackedPosition:
    identifier: int
    offset: int
    right: bool
    undoable: bool


class Document:
    def __init__(self, text="", *, path=None, line_ending="\n", final_newline=False):
        self.rope = Rope(text)
        self.path = path
        self.disk_version = None
        self.line_ending = line_ending
        self.final_newline = final_newline
        self.final_ending = line_ending if final_newline else ""
        self.undo_stack = []
        self.redo_stack = []
        self.pending = None
        self.saved_revision = 0
        self.next_revision = 1
        self.change_count = 0
        self._grouping = False
        self._group_transaction = None
        self._defer_commit = False
        self._positions: set[TrackedPosition] = set()
        self._next_position = 0

    @classmethod
    def open(cls, path, *, must_exist=False):
        path = Path(path)
        try:
            if not S_ISREG(path.stat().st_mode):
                raise OSError(f"{path} is not a regular file")
            with path.open("rb") as stream:
                version = disk_signature(os.fstat(stream.fileno()))
                text = stream.read().decode("utf-8")
                if version != disk_signature(os.fstat(stream.fileno())):
                    raise OSError(f"{path} changed while reading")
        except FileNotFoundError:
            if must_exist:
                raise FileNotFoundError(f"{path} is missing") from None
            text = ""
            version = None
        first_newline = text.find("\n")
        ending = "\r\n" if first_newline > 0 and text[first_newline - 1] == "\r" else "\n"
        trailing = "\r\n" if text.endswith("\r\n") else "\n" if text.endswith("\n") else ""
        if trailing:
            text = text[:-len(trailing)]
        document = cls(text, path=path, line_ending=ending, final_newline=bool(trailing))
        document.final_ending = trailing
        document.disk_version = version
        return document

    @property
    def dirty(self):
        revision = self.undo_stack[-1].revision if self.undo_stack else 0
        return revision != self.saved_revision or bool(self.pending and self.pending.changes)

    @property
    def text(self):
        return str(self.rope)

    @property
    def line_count(self):
        return self.rope.line_count()

    def line(self, row):
        line = self.rope.line(row)
        return line.removesuffix("\r\n") if line.endswith("\r\n") else line.removesuffix("\n")

    def line_start(self, row):
        return self.rope.line_to_char(row)

    def line_end(self, row):
        return self.line_start(row) + len(self.line(row))

    def coordinates(self, offset):
        row = self.rope.char_to_line(offset)
        return row, min(offset - self.line_start(row), len(self.line(row)))

    def byte_coordinates(self, offset):
        row, column = self.coordinates(offset)
        start = self.line_start(row)
        return row, self.rope.char_to_byte(start + column) - self.rope.char_to_byte(start)

    def offset(self, row, column):
        return self.line_start(row) + min(column, len(self.line(row)))

    def byte_offset(self, row, column):
        start = self.rope.char_to_byte(self.line_start(row))
        return self.rope.byte_to_char(start + column)

    def begin(self, cursor):
        if self.pending is None:
            self.pending = Transaction(cursor, before_positions=self._position_snapshot())

    def track(self, offset, *, right=True, undoable=False):
        self._next_position += 1
        position = TrackedPosition(self._next_position, offset, right, undoable)
        self._positions.add(position)
        return position

    def release(self, position):
        self._positions.discard(position)

    def _position_snapshot(self):
        return {p.identifier: p.offset for p in self._positions if p.undoable}

    def _move_positions(self, start, end, inserted_length):
        delta = inserted_length - (end - start)
        for position in self._positions:
            if position.offset < start or (position.offset == start and not position.right):
                continue
            if position.offset >= end:
                position.offset += delta
            else:
                position.offset = start + (inserted_length if position.right else 0)

    def replace(self, start, end, text):
        if self.pending is None:
            raise RuntimeError("an edit requires an open transaction")
        removed = self.rope.slice(start, end)
        if removed != text:
            self.rope.replace(start, end, text)
            self._move_positions(start, end, len(text))
            self.pending.changes.append(Change(start, removed, text))
            self.change_count += 1

    def commit(self, cursor):
        if self._defer_commit:
            return
        transaction, self.pending = self.pending, None
        if transaction is not None and transaction.changes:
            transaction.after_positions = self._position_snapshot()
            if self._group_transaction is not None:
                group = self._group_transaction
                # Redo revisits the first edit, even if later edits moved it.
                for change in transaction.changes:
                    if group.after_cursor > change.start:
                        end = change.start + len(change.removed)
                        if group.after_cursor < end:
                            group.after_cursor = change.start
                        else:
                            group.after_cursor += len(change.inserted) - len(change.removed)
                group.changes.extend(transaction.changes)
                group.after_positions = transaction.after_positions
                return
            transaction.after_cursor = cursor
            transaction.revision = self.next_revision
            self.next_revision += 1
            self.undo_stack.append(transaction)
            self.redo_stack.clear()
            if self._grouping:
                self._group_transaction = transaction

    @contextmanager
    def defer_commit(self):
        """Keep a transaction open while one input is applied at several positions."""
        previous = self._defer_commit
        self._defer_commit = True
        try:
            yield
        finally:
            self._defer_commit = previous

    @contextmanager
    def group_changes(self):
        """Join commits made by one playback, until an explicit undo, redo, or save."""
        self._grouping = True
        try:
            yield
        finally:
            self._grouping = False
            self._group_transaction = None

    def undo(self):
        self._group_transaction = None
        if not self.undo_stack:
            return None
        transaction = self.undo_stack.pop()
        for change in reversed(transaction.changes):
            end = change.start + len(change.inserted)
            self.rope.replace(change.start, end, change.removed)
            self._move_positions(change.start, end, len(change.removed))
        self._restore_positions(transaction.before_positions)
        self.redo_stack.append(transaction)
        self.change_count += 1
        return transaction.before_cursor

    def redo(self):
        self._group_transaction = None
        if not self.redo_stack:
            return None
        transaction = self.redo_stack.pop()
        for change in transaction.changes:
            end = change.start + len(change.removed)
            self.rope.replace(change.start, end, change.inserted)
            self._move_positions(change.start, end, len(change.inserted))
        self._restore_positions(transaction.after_positions)
        self.undo_stack.append(transaction)
        self.change_count += 1
        return transaction.after_cursor

    def _restore_positions(self, snapshot):
        for position in self._positions:
            if position.identifier in snapshot:
                position.offset = snapshot[position.identifier]

    def check_disk(self, path):
        if disk_state(path) != self.disk_version:
            raise ValueError(f"{path} changed on disk (use :e! to reload or :w! to overwrite)")

    def save(self, *, insert_final_newline=True, path=None, force=False, text=None):
        saving_as = path is not None
        path = Path(path) if saving_as else self.path
        if path is None:
            raise ValueError("no file name")
        trailing = self.line_ending if insert_final_newline else ""
        if self.final_newline:
            trailing = self.final_ending
        destination = path.parent.resolve() / path.name if saving_as else path.resolve()
        if not saving_as and not force:
            self.check_disk(destination)
        try:
            destination_mode = (destination.lstat() if saving_as else destination.stat()).st_mode
        except FileNotFoundError:
            mode = None
        else:
            if saving_as:
                raise FileExistsError(f"{path} already exists")
            if not S_ISREG(destination_mode):
                raise OSError(f"{destination} is not a regular file")
            mode = S_IMODE(destination_mode) & 0o777
            if not mode & 0o222 or not os.access(destination, os.W_OK):
                raise PermissionError(f"{destination} is read-only")
        temporary = None
        try:
            with NamedTemporaryFile(dir=destination.parent, prefix=".parabola-", delete=False) as stream:
                temporary = Path(stream.name)
                if mode is not None:
                    os.fchmod(stream.fileno(), mode)
                stream.write(((self.text if text is None else text) + trailing).encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
                if saving_as or (not force and self.disk_version is None):
                    os.link(temporary, destination)
                    temporary.unlink()
                else:
                    if not force:
                        self.check_disk(destination)
                    temporary.replace(destination)
                version = disk_signature(os.fstat(stream.fileno()))
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        self.final_newline = bool(trailing)
        self.final_ending = trailing
        self.path = path
        self.disk_version = version
        self.mark_saved()

    def mark_saved(self):
        self.saved_revision = self.undo_stack[-1].revision if self.undo_stack else 0
        self._group_transaction = None
