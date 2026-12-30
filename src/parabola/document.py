"""Ropey-backed text, position conversion, and reversible transactions."""

import os
from bisect import bisect_left
from codecs import lookup
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from stat import S_IMODE, S_ISREG
from tempfile import NamedTemporaryFile
from time import monotonic_ns

import regex
from wcwidth import wcswidth

from ._rope import Rope

GRAPHEME = regex.compile(r"\X")


def file_encoding(label):
    try:
        name = lookup(label).name
        "".encode(name).decode(name)  # Reject codecs that do not support text I/O.
    except (LookupError, UnicodeError) as error:
        raise ValueError(f"Unknown or unsupported file encoding: {label}") from error
    return name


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
    line_ending_edit: bool = False


@dataclass
class Transaction:
    before_cursor: int
    after_cursor: int | None = None
    changes: list[Change] = field(default_factory=list)
    revision: int = 0
    before_positions: dict[int, int] = field(default_factory=dict)
    after_positions: dict[int, int] = field(default_factory=dict)
    before_line_endings: tuple[str, str] | None = None
    after_line_endings: tuple[str, str] | None = None
    before_final_ending: str | None = None
    after_final_ending: str | None = None

    @property
    def edited(self):
        return bool(self.changes) or self.after_line_endings is not None or self.after_final_ending is not None


@dataclass
class Revision:
    transaction: Transaction | None
    parent: int
    timestamp: int
    redo_child: int = 0


@dataclass(eq=False)
class TrackedPosition:
    identifier: int
    offset: int
    right: bool
    undoable: bool


def _map_redo_cursor(cursor, start, end, inserted_length):
    if cursor <= start:
        return cursor
    if cursor < end:
        return start
    return cursor + inserted_length - (end - start)


class Document:
    def __init__(self, text="", *, path=None, line_ending="\n", final_newline=False, encoding="utf-8"):
        self.rope = Rope(text)
        self.path = path
        self.disk_version = None
        self.encoding = self.saved_encoding = file_encoding(encoding)
        self.line_ending = line_ending
        self.final_newline = final_newline
        self.final_ending = line_ending if final_newline else ""
        self._history = [Revision(None, 0, monotonic_ns())]
        self._revision = 0
        self.pending = None
        self.saved_revision = 0
        self.change_count = 0
        self._grouping = False
        self._group_transaction = None
        self._defer_commit = False
        self._positions: set[TrackedPosition] = set()
        self._next_position = 0

    @classmethod
    def open(cls, path, *, must_exist=False, encoding="utf-8"):
        path = Path(path)
        encoding = file_encoding(encoding)
        try:
            if not S_ISREG(path.stat().st_mode):
                raise OSError(f"{path} is not a regular file")
            with path.open("rb") as stream:
                version = disk_signature(os.fstat(stream.fileno()))
                text = stream.read().decode(encoding)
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
        document = cls(text, path=path, line_ending=ending, final_newline=bool(trailing), encoding=encoding)
        document.final_ending = trailing
        document.disk_version = version
        return document

    @property
    def dirty(self):
        encoding_changed = self.disk_version is not None and self.encoding != self.saved_encoding
        return (encoding_changed or self._revision != self.saved_revision
                or bool(self.pending and self.pending.edited))

    @property
    def undo_stack(self):
        transactions = []
        revision = self._revision
        while revision:
            node = self._history[revision]
            transactions.append(node.transaction)
            revision = node.parent
        return transactions[::-1]

    @property
    def redo_stack(self):
        transactions = []
        revision = self._history[self._revision].redo_child
        while revision:
            node = self._history[revision]
            transactions.append(node.transaction)
            revision = node.redo_child
        return transactions[::-1]

    @property
    def last_edit_position(self):
        transaction = self._history[self._revision].transaction
        if transaction is None:
            return None

        cursor = transaction.before_cursor
        edited_at_cursor = False
        leftmost_start = leftmost_end = None
        for change in transaction.changes:
            start = change.start
            old_end = start + len(change.removed)
            new_end = start + len(change.inserted)
            # Track the end of the edit at the original cursor, falling back
            # to the leftmost edit. Each change uses the coordinates at that step.
            if start <= cursor:
                edited_at_cursor |= cursor <= old_end
                cursor = new_end + max(0, cursor - old_end)
            if leftmost_start is None or old_end < leftmost_start:
                leftmost_start, leftmost_end = start, new_end
            elif start <= leftmost_end:
                leftmost_start = min(start, leftmost_start)
                leftmost_end = new_end + max(0, leftmost_end - old_end)
        return cursor if edited_at_cursor else leftmost_end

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

    def _move_positions(self, start, end, inserted_length, *, keep_start=False):
        delta = inserted_length - (end - start)
        for position in self._positions:
            if position.offset < start or (position.offset == start and (keep_start or not position.right)):
                continue
            if position.offset >= end:
                position.offset += delta
            else:
                position.offset = start + (inserted_length if position.right else 0)

    def replace(self, start, end, text, *, line_ending_edit=False):
        if self.pending is None:
            raise RuntimeError("an edit requires an open transaction")
        removed = self.rope.slice(start, end)
        if removed != text:
            self.rope.replace(start, end, text, update_syntax=not line_ending_edit)
            self._move_positions(start, end, len(text), keep_start=line_ending_edit)
            self.pending.changes.append(Change(start, removed, text, line_ending_edit))
            if self.pending.after_cursor is not None:
                self.pending.after_cursor = _map_redo_cursor(self.pending.after_cursor, start, end, len(text))
            self.change_count += 1

    def set_final_ending(self, ending):
        """Track an explicit EOF change, separately from automatic newlines on save."""
        if self.pending is None:
            raise RuntimeError("an edit requires an open transaction")
        if ending != self.final_ending:
            if self.pending.before_final_ending is None:
                self.pending.before_final_ending = self.final_ending
            self.pending.after_final_ending = ending
            self._restore_final_ending(ending)
            self.change_count += 1

    def _restore_final_ending(self, ending):
        if ending is not None:
            self.final_ending = ending
            self.final_newline = bool(ending)

    def set_line_ending(self, ending):
        if ending not in {"\n", "\r\n"}:
            raise ValueError("Expected LF or CRLF")
        if self.pending is None:
            raise RuntimeError("an edit requires an open transaction")
        for row in range(self.line_count - 2, -1, -1):
            old_ending = "\r\n" if self.rope.line(row).endswith("\r\n") else "\n"
            if old_ending != ending:
                end = self.line_start(row + 1)
                self.replace(end - len(old_ending), end, ending, line_ending_edit=True)
        current = self.line_ending, self.final_ending or self.line_ending
        target = ending, ending
        if current != target:
            if self.pending.before_line_endings is None:
                self.pending.before_line_endings = current
            self.pending.after_line_endings = target
            self._restore_line_endings(target)
            self.change_count += 1

    def _restore_line_endings(self, endings):
        if endings is not None:
            self.line_ending, final_style = endings
            # A save can add a final newline independently of edit history.
            if self.final_newline:
                self.final_ending = final_style

    def commit(self, cursor):
        if self._defer_commit:
            return
        transaction, self.pending = self.pending, None
        if transaction is not None and transaction.edited:
            transaction.after_positions = self._position_snapshot()
            if self._group_transaction is not None:
                group = self._group_transaction
                # Redo revisits the first edit, even if later edits moved it.
                for change in transaction.changes:
                    end = change.start + len(change.removed)
                    group.after_cursor = _map_redo_cursor(group.after_cursor, change.start, end, len(change.inserted))
                group.changes.extend(transaction.changes)
                group.after_positions = transaction.after_positions
                if transaction.after_final_ending is not None:
                    if group.before_final_ending is None:
                        group.before_final_ending = transaction.before_final_ending
                    group.after_final_ending = transaction.after_final_ending
                if transaction.after_line_endings is not None:
                    if group.before_line_endings is None:
                        group.before_line_endings = transaction.before_line_endings
                    group.after_line_endings = transaction.after_line_endings
                return
            if transaction.after_cursor is None:
                transaction.after_cursor = cursor
            transaction.revision = len(self._history)
            self._history[self._revision].redo_child = transaction.revision
            self._history.append(Revision(transaction, self._revision, monotonic_ns()))
            self._revision = transaction.revision
            if self._grouping:
                self._group_transaction = transaction

    def checkpoint(self, redo_cursor, next_cursor):
        """End the current undo block, even during grouped playback."""
        self.commit(redo_cursor)
        self._group_transaction = None
        self.begin(next_cursor)
        self.pending.after_cursor = next_cursor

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
        """Join commits made by one playback, until undo, redo, a save, or a checkpoint."""
        self._grouping = True
        try:
            yield
        finally:
            self._grouping = False
            self._group_transaction = None

    def undo(self):
        self._group_transaction = None
        if not self._revision:
            return None
        return self._undo_revision()

    def _undo_revision(self):
        node = self._history[self._revision]
        transaction = node.transaction
        assert transaction is not None
        for change in reversed(transaction.changes):
            end = change.start + len(change.inserted)
            self.rope.replace(change.start, end, change.removed, update_syntax=not change.line_ending_edit)
            self._move_positions(change.start, end, len(change.removed), keep_start=change.line_ending_edit)
        self._restore_line_endings(transaction.before_line_endings)
        self._restore_final_ending(transaction.before_final_ending)
        self._restore_positions(transaction.before_positions)
        self._history[node.parent].redo_child = self._revision
        self._revision = node.parent
        self.change_count += 1
        return transaction.before_cursor

    def redo(self):
        self._group_transaction = None
        child = self._history[self._revision].redo_child
        if not child:
            return None
        return self._redo_revision(child)

    def _redo_revision(self, revision):
        transaction = self._history[revision].transaction
        for change in transaction.changes:
            end = change.start + len(change.removed)
            self.rope.replace(change.start, end, change.inserted, update_syntax=not change.line_ending_edit)
            self._move_positions(change.start, end, len(change.inserted), keep_start=change.line_ending_edit)
        self._restore_final_ending(transaction.after_final_ending)
        self._restore_line_endings(transaction.after_line_endings)
        self._restore_positions(transaction.after_positions)
        self._history[self._revision].redo_child = revision
        self._revision = revision
        self.change_count += 1
        return transaction.after_cursor

    def travel_history(self, *, steps=0, seconds=0):
        self._group_transaction = None
        newest = len(self._history) - 1
        if seconds:
            instant = self._history[self._revision].timestamp + seconds * 1_000_000_000
            target = min(bisect_left(self._history, instant, key=lambda node: node.timestamp), newest)
            if target and instant - self._history[target - 1].timestamp < self._history[target].timestamp - instant:
                target -= 1
        else:
            target = min(max(self._revision + steps, 0), newest)

        cursor = None
        forward = []
        # Every parent predates its children. Walk back from the newer node
        # until both sides reach their shared ancestor, then replay the target branch.
        while self._revision != target:
            if self._revision > target:
                cursor = self._undo_revision()
            else:
                forward.append(target)
                target = self._history[target].parent
        for revision in reversed(forward):
            cursor = self._redo_revision(revision)
        return cursor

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
        try:
            data = ((self.text if text is None else text) + trailing).encode(self.encoding)
        except UnicodeEncodeError as error:
            raise ValueError(f"Cannot write {path} as {self.encoding}: {error}") from error
        temporary = None
        try:
            with NamedTemporaryFile(dir=destination.parent, prefix=".parabola-", delete=False) as stream:
                temporary = Path(stream.name)
                if mode is not None:
                    os.fchmod(stream.fileno(), mode)
                stream.write(data)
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
        self.saved_revision = self._revision
        self.saved_encoding = self.encoding
        self._group_transaction = None
