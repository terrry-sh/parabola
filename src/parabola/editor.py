"""The editing session shared by the terminal and other clients."""

from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from itertools import groupby
from pathlib import Path
from shlex import split
from stat import S_ISREG
from time import monotonic

import regex

from .block import Rectangle, cell_bounds, insertion_at, line_width, slice_cells
from .changes import Changes, Diff, Repository, display_path
from .config import Config
from .document import GRAPHEME, Document, TrackedPosition, cell_width, disk_state
from .input import VISUAL_LEADER_COMMANDS, Command, InputEngine
from .languages import LANGUAGES, Highlighting, detect
from .lsp import LanguageWorkspaces, apply_changes, document_offset, ruff_save_text
from .project import (
    LANGUAGE_PICKERS,
    LEADER_TITLES,
    PICKER_COMMANDS,
    Picker,
    git_root,
    navigation_root,
)
from .theme import load_theme

KEYWORD = regex.compile(r"\w")
EMOJI = regex.compile(r"[\p{Extended_Pictographic}\p{Regional_Indicator}]")
CHANGE_COMMANDS = {
    "insert", "append", "insert_first", "append_end", "open_above", "open_below",
    "change", "delete", "delete_char", "put", "put_before", "visual_edit",
}
CURSOR_EDITS = {
    "insert", "append", "insert_first", "append_end", "change", "delete", "delete_char",
}
FIND_MOTIONS = {"f", "F", "t", "T", ";", ","}
RELATIVE_MOTIONS = {"h", "j", "k", "l", "w", "W", "b", "B", "e", "E", "0", "^", "$"} | FIND_MOTIONS
WORD_OBJECTS = {"iw", "aw", "iW", "aW"}
MACRO_KEYS = 100_000
MACRO_DEPTH = 20


def word_class(grapheme, big):
    if grapheme[0].isspace():
        return "blank"
    if big:
        return "word"
    if EMOJI.match(grapheme):
        return "emoji"
    return "word" if KEYWORD.match(grapheme) else "punctuation"


def word_runs(line, big):
    for kind, matches in groupby(GRAPHEME.finditer(line), key=lambda match: word_class(match[0], big)):
        for index, last in enumerate(matches):
            if index == 0:
                first = last
        yield first.start(), last.end(), last.start(), kind == "blank"


@dataclass(frozen=True)
class Register:
    text: str | None = None
    linewise: bool = False
    block_width: int = 0

    @property
    def kind(self):
        if self.text is None:
            return ""
        if self.block_width:
            return f"\x16{self.block_width}"
        return "V" if self.linewise else "v"


@dataclass
class Caret:
    position: TrackedPosition
    register: Register = field(default_factory=Register)
    column: int | float | None = None
    insert_start: TrackedPosition | None = None
    insert_count: int = 1


@dataclass(frozen=True)
class VisualExtent:
    mode: str
    rows: int
    cells: int
    to_eol: bool


@dataclass(frozen=True)
class BlockInsert:
    rectangle: Rectangle
    append: bool
    keep_cursor: bool
    cursor: int
    suffix: int


@dataclass
class CompletionEdit:
    start: int
    end: int
    text: str


@dataclass
class ChangeRepeat:
    command: Command
    extent: VisualExtent | None = None
    insert_commands: list[Command | CompletionEdit] = field(default_factory=list)


@dataclass
class MacroPlayback:
    groups: ExitStack
    documents: set[Document] = field(default_factory=set)
    keys_left: int = MACRO_KEYS
    depth: int = 0
    stopped: bool = False

    def group(self, document):
        if document not in self.documents:
            self.groups.enter_context(document.group_changes())
            self.documents.add(document)


@dataclass
class BufferView:
    cursor: int = 0
    goal_column: int | float | None = None
    extra_cursors: list[Caret] = field(default_factory=list)
    follow_cursors: bool = False
    previous_cursors: tuple[TrackedPosition, list[Caret]] | None = None
    visual_anchor: int | None = None
    mode: str = "normal"


@dataclass
class Buffer:
    number: int
    document: Document
    path_key: Path | None
    view: BufferView = field(default_factory=BufferView)
    external_notice: str = ""


@dataclass
class Jump:
    buffer: Buffer
    position: TrackedPosition
    byte_column: int | None

    @property
    def row(self):
        return self.buffer.document.rope.char_to_line(self.position.offset)

    @property
    def offset(self):
        if self.byte_column is None:
            return self.position.offset
        document = self.buffer.document
        row = self.row
        return document.byte_offset(row, min(self.byte_column, len(document.line(row).encode())))


class Editor:
    def __init__(self, document=None, config=None, *, enable_languages=False, root=None):
        self.config = config if config is not None else Config()
        self.theme = load_theme(self.config.theme, self.config.theme_directory)
        self._buffers: dict[int, Buffer] = {}
        self._next_buffer = 1
        self._buffer = self._add_buffer(document if document is not None else Document())
        self._alternate_buffer = None
        self._jumps: list[Jump] = []
        self._jump_index = 0
        self.root = Path(root).resolve() if root is not None else navigation_root(self.document.path)
        repository_root = git_root(self.root)
        self.git = Repository(repository_root) if repository_root is not None else None
        self.changes = None
        self.picker = None
        self._picker_future = None
        self._picker_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="parabola-picker")
        self.input = InputEngine(self.config.leader, {key: name for name, key in self.config.picker_keys.items()})
        self.mode = "normal"
        self.cursor = 0
        self.visual_anchor = None
        self.extra_cursors: list[Caret] = []
        self.follow_cursors = False
        self.cursor_insert = False
        self.previous_cursors: tuple[TrackedPosition, list[Caret]] | None = None
        self.block_replay = None
        self.block_insert = None
        self.register = Register()
        self.prompt = ""
        self.prompt_text = ""
        self.status = ""
        self.closed = False
        self.search_pattern = ""
        self.search_forward = True
        self.last_find = None
        self.goal_column = None
        self.insert_start = 0
        self.insert_count = 1
        self.insert_linewise = False
        self.insert_redo_row = None
        self.last_change = None
        self.insert_repeat = None
        self.macros: dict[str, tuple[str, ...]] = {}
        self.recording_register = ""
        self.recorded_keys: list[str] = []
        self.last_macro = ""
        self.playback = None
        self.enable_languages = enable_languages
        self.workspaces = LanguageWorkspaces(self)
        self._disk_poll = 0.0
        self.language = None
        self.highlighting = None
        self.services = None
        self._setup_language()

    @property
    def document(self):
        return self._buffer.document

    def _add_buffer(self, document, path_key=None):
        if path_key is None and document.path is not None:
            path_key = Path(document.path).resolve()
        number = self._next_buffer
        self._next_buffer += 1
        buffer = Buffer(number, document, path_key)
        self._buffers[number] = buffer
        return buffer

    def _setup_language(self):
        if not self.enable_languages:
            return
        self._attach_language(self._buffer)
        self.language = detect(self.document.path, self.document.line(0))
        self.highlighting = Highlighting(self.language) if self.language else None
        self.services = self.workspaces.documents.get(self._buffer.number)

    def _attach_language(self, buffer):
        if not self.enable_languages or buffer.path_key is None:
            return
        language = detect(buffer.document.path, buffer.document.line(0))
        services = self.workspaces.documents.get(buffer.number)
        if services is not None and services.language != language:
            self.workspaces.detach(buffer.number)
            services = None
        if services is None and language is not None:
            self.workspaces.attach(buffer, language)

    def open_path(self, path, *, activate=True, must_exist=False):
        path = Path(path).expanduser()
        path_key = path.resolve()
        buffer = next((buffer for buffer in self._buffers.values() if buffer.path_key == path_key), None)
        if buffer is None:
            buffer = self._add_buffer(Document.open(path, must_exist=must_exist), path_key)
        if activate and buffer is not self._buffer:
            self._activate_buffer(buffer)
        else:
            self._check_external(buffer)
            self._attach_language(buffer)
        return buffer

    def _activate_buffer(self, target):
        if target is self._buffer:
            return
        if self.picker is not None and self.picker.kind in LANGUAGE_PICKERS:
            self.picker.close()
            self.picker = None
        if self.mode == "insert":
            self._run(Command("finish_insert"))
        current = self._buffer
        current.view = BufferView(self.cursor, self.goal_column, self.extra_cursors, self.follow_cursors,
                                  self.previous_cursors, self.visual_anchor, self.mode)
        if self.services is not None:
            self.services.activation += 1
            self.services.choices = []
            self.services.completion = None
            self.services.documentation = None
        self._check_external(target)
        self._buffer = target
        self._alternate_buffer = current.number
        view = target.view
        self.cursor = self._normal_position(view.cursor)
        self.goal_column = view.goal_column
        self.extra_cursors, self.previous_cursors = view.extra_cursors, view.previous_cursors
        self.follow_cursors = view.follow_cursors
        self.cursor_insert = False
        self.visual_anchor = view.visual_anchor
        self.block_replay = None
        self.block_insert = None
        self.mode = view.mode
        self.insert_repeat = None
        self.input.reset()
        self.prompt = ""
        if self.playback is not None:
            self.playback.group(self.document)
        self._setup_language()

    def _cycle_buffers(self, step):
        numbers = list(self._buffers)
        index = (numbers.index(self._buffer.number) + step) % len(numbers)
        self._activate_buffer(self._buffers[numbers[index]])

    def _delete_buffer(self, force):
        buffer = self._buffer
        if not force and buffer.document.dirty:
            raise ValueError("No write since last change (use :bd! to discard this buffer)")
        if len(self._buffers) == 1:
            self._activate_buffer(self._add_buffer(Document()))
        else:
            self._cycle_buffers(1)
        del self._buffers[buffer.number]
        for index in reversed(range(len(self._jumps))):
            if self._jumps[index].buffer is buffer:
                self._remove_jump(index)
        self.workspaces.detach(buffer.number)
        if self._alternate_buffer == buffer.number:
            self._alternate_buffer = None
        document = buffer.document
        self._release_buffer_carets(document, buffer.view.extra_cursors)
        if buffer.view.previous_cursors is not None:
            position, carets = buffer.view.previous_cursors
            document.release(position)
            self._release_buffer_carets(document, carets)

    @staticmethod
    def _release_buffer_carets(document, carets):
        for caret in carets:
            document.release(caret.position)
            if caret.insert_start is not None:
                document.release(caret.insert_start)

    def close(self):
        if self.picker is not None:
            self.picker.close()
        self._picker_worker.shutdown(wait=False, cancel_futures=True)
        if self.git is not None:
            self.git.close()
        self.workspaces.close()

    def poll(self):
        now = monotonic()
        if now >= self._disk_poll:
            self._disk_poll = now + 0.25
            for buffer in self._buffers.values():
                self._check_external(buffer)
        if self.picker is not None:
            self.picker.poll()
        if self.git is not None and (self.changes is not None or self.git.name(self._buffer.path_key) is not None
                                     or (self.picker is not None and self.picker.kind == "files")):
            self._poll_git()
        if self.changes is not None and self.changes.opening and self.picker is None and not self.prompt:
            self.changes.select(self.git.listing(False))
            if self.changes.opening:
                self._edit_change()
        self.workspaces.poll()
        if self.services is not None:
            self.services.poll_completion()
            self.services.poll_documentation()

    def _check_external(self, buffer):
        document = buffer.document
        if document.path is None:
            return
        try:
            version = disk_state(document.path)
            if version == document.disk_version:
                buffer.external_notice = ""
                return
            if version is None:
                buffer.external_notice = f"{document.path} is missing (use :w! to recreate)"
            elif document.dirty:
                buffer.external_notice = f"{document.path} changed on disk (use :e! or :w!)"
            elif buffer is not self._buffer or self.mode != "insert":
                self._reload(buffer)
        except (OSError, ValueError) as error:
            buffer.external_notice = str(error)

    def _reload(self, buffer):
        old = buffer.document
        if old.path is None:
            raise ValueError("no file name")
        document = Document.open(old.path, must_exist=True)
        active = buffer is self._buffer
        if active and self.mode == "insert":
            self._run(Command("finish_insert"))
        row, column = old.coordinates(self.cursor if active else buffer.view.cursor)
        cursor = document.offset(min(row, document.line_count - 1), column)
        for jump in self._jumps:
            if jump.buffer is buffer:
                jump_row, jump_column = old.coordinates(jump.position.offset)
                old.release(jump.position)
                jump.position = document.track(document.offset(min(jump_row, document.line_count - 1), jump_column),
                                               undoable=True)
        buffer.document = document
        buffer.external_notice = ""
        buffer.view = BufferView(cursor=cursor)
        if active:
            self.cursor = self._normal_position(cursor)
            self.goal_column = self.visual_anchor = self.previous_cursors = None
            self.extra_cursors = []
            self.follow_cursors = self.cursor_insert = False
            self.block_insert = self.block_replay = None
            self.mode = "normal"
            self.input.reset()
            self._setup_language()
            self.status = f"{document.path} reloaded"
        else:
            self._attach_language(buffer)
        if self.picker is not None:
            if self.picker.kind == "rename":
                if active:
                    self.picker.deadline = None
                    self.picker.confirm = None
                    self.picker.generation += 1
                    self.picker.receive(self.picker.generation, [], "Document reloaded; run :rename again")
            elif self.picker.kind in LANGUAGE_PICKERS or self.picker.kind == "project-search":
                self.picker.refresh()
            else:
                self.picker.preview = None

    @property
    def tab_width(self):
        return LANGUAGES[self.language].tab_width if self.language else 8

    def feed(self, key):
        self._feed(key, typed=True)

    def _feed(self, key, *, typed):
        if self.closed:
            return
        self.status = ""
        if self.picker is not None:
            self.picker.feed(key)
            return
        if self.prompt:
            if typed and self.recording_register:
                self.recorded_keys.append(key)
            self._prompt_key(key)
            return
        if self.changes is not None and self._changes_key(key):
            return
        services = self.services if typed else None
        before_mode = self.mode
        if services is not None:
            if services.documentation_key(key):
                return
            if before_mode == "insert" and services.completion_key(key):
                return
        command = self.input.feed(key, self.mode, recording=bool(self.recording_register))
        if typed and self.recording_register and (command is None or command.name != "macro_stop"):
            self.recorded_keys.append(key)
        if command is None:
            return
        self._run(command)
        if services is not None and services is self.services:
            services.update_signature_help(before_mode, command)
            if before_mode == "insert" and command.name in {"insert_text", "backspace"}:
                services.schedule_completion()

    def _run(self, command, *, remember=True):
        repeat = None
        before = self.document.change_count
        inserting = self.mode == "insert"
        if remember and not inserting and command.name in CHANGE_COMMANDS:
            extent = self._visual_extent() if command.name == "visual_edit" else None
            repeat = ChangeRepeat(command, extent)

        keeps_visual_column = self.visual_anchor is not None and command.name in {
            "visual_char", "visual_line", "visual_block", "visual_edit", "visual_swap",
        }
        if (command.motion not in {"j", "k", "gg", "G", "next_line"}
                and command.name != "leader_command" and not keeps_visual_column):
            self.goal_column = None
        if self._should_cascade(command):
            self._cascade(command)
        else:
            getattr(self, "_" + command.name)(command)

        if not remember:
            return
        if inserting:
            self._remember_insert(command)
        elif repeat is not None:
            if self.mode == "insert":
                self.insert_repeat = repeat
            elif before != self.document.change_count:
                if repeat.extent is not None and command.text in {"put", "put_keep_register"}:
                    # Vim records the selection deletion performed by Visual put.
                    operation = "delete" if command.text == "put" else "delete_keep_register"
                    repeat.command = replace(command, text=operation)
                self.last_change = repeat

    def _remember_insert(self, command):
        if command.name in {"finish_insert", "insert_motion"}:
            if command.name == "insert_motion" and self.block_insert is not None:
                self.insert_repeat.insert_commands.append(command)
                return
            if self.insert_repeat is not None:
                self.insert_repeat.insert_commands.append(Command("finish_insert"))
                self.last_change = self.insert_repeat
                self.insert_repeat = None
            return
        if self.insert_repeat is None:
            self.insert_repeat = ChangeRepeat(Command("insert"))
        self.insert_repeat.insert_commands.append(command)

    def _repeat_change(self, command):
        repeat = self.last_change
        if repeat is None:
            return
        if repeat.extent is not None:
            self._restore_visual_extent(repeat.extent)
        elif command.counted:
            repeat.command = replace(repeat.command, count=command.count, counted=True)
        self._run(repeat.command, remember=False)
        if self.mode == "insert":
            for insert_command in repeat.insert_commands:
                if isinstance(insert_command, CompletionEdit):
                    start, end = self.cursor + insert_command.start, self.cursor + insert_command.end
                    row, _ = self.document.coordinates(self.cursor)
                    if self.document.line_start(row) <= start <= end <= self.document.line_end(row):
                        self._apply_insert_completion([(start, end, insert_command.text)])
                else:
                    self._run(insert_command, remember=False)

    def _place_cursor(self, command):
        doc = self.document
        if self.visual_anchor is not None:
            first, last = sorted((doc.coordinates(self.visual_anchor)[0], doc.coordinates(self.cursor)[0]))
            self._visual_exit(None)
            row, column = doc.coordinates(self.cursor)
            cell = self._display_column(row, column)
            for target in range(first, last + 1):
                self._toggle_caret(self._at_display_column(target, cell), 1)
            self.follow_cursors = True
        else:
            self.follow_cursors = False
            self._toggle_caret(self.cursor, command.count if command.counted else 0)

    def _toggle_caret(self, offset, count):
        for caret in self.extra_cursors:
            if caret.position.offset == offset:
                if count != 1:
                    self.extra_cursors.remove(caret)
                    self._release_caret(caret)
                return
        if count != 2:
            self.extra_cursors.append(Caret(self.document.track(offset, undoable=True)))

    def _follow_cursors(self, command):
        self.follow_cursors = command.count == 1 if command.count else not self.follow_cursors

    def _jump_cursor(self, command):
        carets = self.extra_cursors
        if not carets and self.previous_cursors is not None:
            carets = self.previous_cursors[1]
        positions = sorted({caret.position.offset for caret in carets})
        if positions:
            if command.text == "[":
                index = bisect_left(positions, self.cursor) - command.count
            else:
                index = bisect_right(positions, self.cursor) + command.count - 1
            self.cursor = positions[index % len(positions)]

    def _jump_hunk(self, command):
        diff = self._buffer_diff() if self.git is not None else None
        hunks = diff.hunks(self.document.line_count) if diff is not None else []
        if not hunks:
            self.status = "No changes in this file" if diff is not None else "No diff available"
            return
        row = self.document.coordinates(self.cursor)[0]
        if command.text == "[":
            index = bisect_left(hunks, row) - command.count
        else:
            index = bisect_right(hunks, row) + command.count - 1
        if not 0 <= index < len(hunks):
            self.status = "No earlier hunk" if command.text == "[" else "No later hunk"
            return
        self._record_jump(self._buffer, self.cursor, precise=True)
        self.cursor = self.document.line_start(hunks[index])
        self.goal_column = None

    def _release_caret(self, caret):
        self.document.release(caret.position)
        if caret.insert_start is not None:
            self.document.release(caret.insert_start)

    def _release_previous_cursors(self):
        if self.previous_cursors is not None:
            position, carets = self.previous_cursors
            self.document.release(position)
            for caret in carets:
                self._release_caret(caret)
            self.previous_cursors = None

    def _clear_cursors(self, command):
        if not self.extra_cursors:
            return
        self._release_previous_cursors()
        doc = self.document
        self.previous_cursors = doc.track(self.cursor, undoable=True), self.extra_cursors
        registers = {caret.position.offset: caret.register for caret in self.extra_cursors}
        registers[self.cursor] = self.register
        pieces = [register.text.removesuffix(doc.line_ending)
                  for _, register in sorted(registers.items()) if register.text]
        if pieces:
            self.register = Register(doc.line_ending.join(pieces) + doc.line_ending, linewise=True)
        self.extra_cursors = []

    def _restore_cursors(self, command):
        if self.extra_cursors or self.previous_cursors is None:
            return
        position, self.extra_cursors = self.previous_cursors
        self.cursor = self._normal_position(position.offset)
        self.document.release(position)
        self.previous_cursors = None

    def _should_cascade(self, command):
        if not self.extra_cursors:
            return False
        if self.mode == "insert":
            return self.cursor_insert
        if self.mode != "normal":
            return False
        if command.name == "motion":
            return self.follow_cursors and command.motion in RELATIVE_MOTIONS
        return command.name in CURSOR_EDITS

    def _store_caret(self, caret, mode):
        caret.position.offset = self.cursor
        caret.register, caret.column = self.register, self.goal_column
        caret.insert_count = self.insert_count
        if mode == "insert":
            if caret.insert_start is None:
                caret.insert_start = self.document.track(self.insert_start, right=False)
            else:
                caret.insert_start.offset = self.insert_start
        elif caret.insert_start is not None:
            self.document.release(caret.insert_start)
            caret.insert_start = None

    def _load_caret(self, caret):
        self.cursor = caret.position.offset
        self.register, self.goal_column = caret.register, caret.column
        self.insert_start = caret.insert_start.offset if caret.insert_start is not None else self.cursor
        self.insert_count = caret.insert_count

    def _merge_carets(self, primary, marked):
        survivors = [primary] if marked else []
        seen = {primary.position.offset}
        for caret in self.extra_cursors:
            if caret is primary:
                continue
            if caret.position.offset in seen:
                self._release_caret(caret)
            else:
                seen.add(caret.position.offset)
                survivors.append(caret)
        self.extra_cursors = survivors

    def _cascade(self, command):
        doc = self.document
        mode = self.mode
        primary = next((c for c in self.extra_cursors if c.position.offset == self.cursor), None)
        marked = primary is not None
        if primary is None:
            primary = Caret(doc.track(self.cursor))
        self._store_caret(primary, mode)
        others = sorted((c for c in self.extra_cursors if c is not primary), key=lambda c: c.position.offset)
        moving_insert = command.name == "insert_motion"
        normal_motion = command.name == "motion"
        moves_only = normal_motion or moving_insert
        undo_cursor = self.cursor
        if moving_insert and doc.pending is not None:
            if doc.pending.changes:
                doc.commit(self._normal_position(self.cursor))
                undo_cursor = None
            else:
                undo_cursor = doc.pending.before_cursor
                doc.commit(self.cursor)
        elif not moves_only:
            doc.begin(undo_cursor)
            undo_cursor = doc.pending.before_cursor

        primary_mode = mode
        with doc.defer_commit():
            for caret in [primary, *others]:
                if marked and caret is not primary and not moves_only and caret.position.offset == primary.position.offset:
                    continue
                self.mode = mode
                self._load_caret(caret)
                if command.motion not in {"j", "k"}:
                    self.goal_column = None
                if moving_insert:
                    self.cursor = self._motion_target(command, insert=True)
                    self.insert_start, self.insert_count = self.cursor, 1
                else:
                    getattr(self, "_" + command.name)(command)
                self._store_caret(caret, self.mode)
                if caret is primary:
                    primary_mode = self.mode
                    if command.name == "change" and primary_mode != "insert":
                        break

        self.mode = primary_mode
        self.cursor_insert = self.mode == "insert"
        self._load_caret(primary)
        self._merge_carets(primary, marked)
        if not marked:
            self._release_caret(primary)
        if moving_insert:
            doc.begin(self.cursor if undo_cursor is None else undo_cursor)
        elif not normal_motion:
            doc.pending.before_cursor = undo_cursor
            if self.mode == "normal":
                doc.commit(self.cursor)

    def _macro_record(self, command):
        register = command.text
        if len(register) != 1 or not register.isascii() or not register.isalpha():
            self._stop_playback("Choose a macro register from a to z")
            return
        previous = self.macros.get(register.lower(), ()) if register.isupper() else ()
        self.recording_register = register.lower()
        self.recorded_keys = list(previous)

    def _macro_stop(self, command):
        self.macros[self.recording_register] = tuple(self.recorded_keys)
        self.recording_register = ""
        self.recorded_keys = []

    def _macro_play(self, command):
        register = self.last_macro if command.text == "@" else command.text.lower()
        keys = self.macros.get(register)
        if keys is None:
            message = f"Macro @{register} is empty" if register else "No previous macro"
            self._stop_playback(message)
            return
        self.last_macro = register
        if not keys:
            return
        if self.playback is not None:
            self._play_keys(keys, command.count)
            return
        with ExitStack() as groups:
            self.playback = MacroPlayback(groups)
            self.playback.group(self.document)
            try:
                self._play_keys(keys, command.count)
            finally:
                if self.playback.stopped:
                    self.input.reset()
                self.playback = None

    def _play_keys(self, keys, count):
        playback = self.playback
        if playback.depth >= MACRO_DEPTH:
            self._stop_playback("Macro nesting limit reached")
            return
        playback.depth += 1
        try:
            for _ in range(count):
                for key in keys:
                    if playback.stopped or self.closed:
                        return
                    if playback.keys_left == 0:
                        self._stop_playback("Macro input limit reached")
                        return
                    playback.keys_left -= 1
                    self._feed(key, typed=False)
        finally:
            playback.depth -= 1

    def _stop_playback(self, status):
        self.status = status
        if self.playback is not None:
            self.playback.stopped = True

    def _invalid_motion(self, command):
        if self.playback is not None:
            self._stop_playback("Invalid operator motion")

    def execute(self, command):
        command = command.strip()
        if not command:
            return
        name, *arguments = command.split(maxsplit=1)
        try:
            if command in {"q", "q!", "quit", "quit!"}:
                self._quit(force=command.endswith("!"))
            elif command in {"w", "w!", "write", "write!", "wq", "wq!", "x", "x!"}:
                self._write_buffer(self._buffer, force=command.endswith("!"))
                if command.rstrip("!") in {"wq", "x"}:
                    self._quit()
            elif command in {"wa", "wall", "wqa"}:
                for buffer in list(self._buffers.values()):
                    if buffer.document.dirty:
                        self._write_buffer(buffer)
                if command == "wqa":
                    self._quit()
            elif self._buffer_command(command):
                return
            elif name in {"theme", "colorscheme"}:
                if arguments:
                    self.theme = load_theme(arguments[0], self.config.theme_directory)
                self.status = f"Theme: {self.theme['name']}"
            elif command in PICKER_COMMANDS:
                self._picker(Command("picker", text=command))
            elif command == "changes":
                self._open_changes()
            elif command == "hover":
                if self.services is None:
                    self.status = "No language server configured for this file"
                else:
                    self.services.schedule_documentation("hover")
            elif command == "jump-back":
                self._jump_older(Command("jump_older"))
            elif name == "rename":
                parts = command.split()
                if len(parts) != 2:
                    raise ValueError("Usage: :rename <new_name>")
                if self.mode != "normal":
                    raise ValueError("Finish editing before renaming")
                self._picker(Command("picker", text="rename"), query=parts[1])
            elif command in {"complete", "definition", "format", "fix", "servers", "choices"} or command.startswith("pick "):
                if self.services is None:
                    self.status = "No language server configured for this file"
                else:
                    self.services.command(command)
            else:
                self.status = f"Unknown command: {command}"
        except (OSError, ValueError) as error:
            self._stop_playback(str(error))

    def _leader_command(self, command):
        self.execute(command.text)

    def _picker(self, command, *, query=""):
        if self.picker is not None:
            self.picker.close()
        self.picker = Picker(command.text, self, query)

    def _poll_git(self):
        dirty = {name for buffer in self._buffers.values() if buffer.document.dirty
                 if (name := self.git.name(buffer.path_key)) is not None}
        self.git.poll(dirty)

    def _open_changes(self):
        if self.git is None:
            self.status = "No Git checkout for this project"
            return
        if self.mode == "insert":
            self._run(Command("finish_insert"))
        if self.visual_anchor is not None:
            self._visual_exit(None)
        if self.picker is not None:
            self.picker.close()
            self.picker = None
        if self.changes is None:
            self.changes = Changes(self.git.name(self._buffer.path_key))
            self.git.refresh()
        else:
            self._focus_changes_list()
        self._poll_git()

    def _focus_changes_list(self):
        changes = self.changes
        name = self.git.name(self._buffer.path_key)
        if changes.focus == "editor" and name in self.git.listing(False):
            changes.path = name
        changes.focus = "list"
        changes.offset = 0
        changes.opening = False
        self.input.reset()

    def _changes_key(self, key):
        changes = self.changes
        if changes.focus == "editor":
            if self.mode != "normal" or self.input.operator or self.input.prefix or self.input.count:
                return False
            if key not in {"<F3>", "<F4>"}:
                return False
            self._focus_changes_list()
            if key == "<F3>":
                return True
        paths = self.git.listing(changes.staged)
        if key in {"<Esc>", "q"}:
            self.changes = None
        elif key in {"<F4>", "<Tab>"}:
            changes.staged = not changes.staged
            changes.offset = 0
            changes.opening = False
            changes.select(self.git.listing(changes.staged))
        elif key in {"j", "k", "<Down>", "<Up>", "<C-n>", "<C-p>"}:
            changes.select(paths, -1 if key in {"k", "<Up>", "<C-p>"} else 1)
        elif key in {"<C-u>", "<C-d>"}:
            changes.offset = max(0, changes.offset + (-8 if key == "<C-u>" else 8))
        elif key in {"<CR>", "<F3>"}:
            changes.select(paths)
            self._edit_change()
        elif key == ":":
            self._prompt(Command("prompt", text=key))
        return True

    def _change_diff(self, name, *, staged=False, active=False):
        document = None
        if name is not None and not staged:
            path = self.git.root / name
            document = next((buffer.document for buffer in self._buffers.values() if buffer.path_key == path), None)
        return self.git.comparison(name, staged=staged, document=document, keep_buffer=active)

    def _buffer_diff(self):
        name = self.git.name(self._buffer.path_key)
        active = self.changes is not None and self.changes.focus == "editor"
        if active or self.git.entry(name).badge:
            return self._change_diff(name, active=active)
        return None

    def _edit_change(self):
        changes = self.changes
        if changes.staged:
            self.status = "Staged diff is read-only"
            return
        if changes.path is None:
            return
        diff = self._change_diff(changes.path)
        changes.opening = diff is None
        if diff is None:
            return
        if not diff.editable:
            self.status = diff.note or "No working file to edit"
            return
        path = self.git.root / changes.path
        try:
            if path.resolve() != path:
                raise ValueError("The working path is no longer a regular file")
            if path.exists() and not S_ISREG(path.lstat().st_mode):
                raise ValueError("The working path is no longer a regular file")
            source, origin = self._buffer, self.cursor
            buffer = self.open_path(path, must_exist=True)
            if self.visual_anchor is not None:
                self._visual_exit(None)
            if changes.path not in changes.visited:
                hunks = diff.hunks(self.document.line_count)
                if hunks:
                    self.cursor = self.document.line_start(hunks[0])
                    self.goal_column = None
                changes.visited.add(changes.path)
            if buffer is not source or self.cursor != origin:
                self._record_jump(source, origin, precise=True)
            changes.focus = "editor"
        except (OSError, ValueError, RuntimeError) as error:
            self.status = str(error)

    def _validate_rename_file(self, target):
        current = next((buffer for buffer in self._buffers.values() if buffer.path_key == target.path), None)
        if current is not None and (current.document is not target.document or current.document.pending is not None):
            raise ValueError(f"{target.path} changed since the rename request; run :rename again")
        if target.document.path.resolve() != target.path:
            raise ValueError(f"{target.path} no longer matches the buffer path; run :rename again")
        target.validate(current.number if current is not None else None)
        return current

    def _apply_rename(self, origin, files):
        try:
            self._validate_rename_file(origin)
            buffers = [self._validate_rename_file(target) for target in files]
        except (OSError, ValueError, RuntimeError) as error:
            self.status = str(error)
            return
        # All paths, versions and ranges are checked before the first transaction.
        new_buffers = []
        for target, buffer in zip(files, buffers, strict=True):
            if buffer is None:
                buffer = self._add_buffer(target.document, target.path)
                new_buffers.append(buffer)
            view = self if buffer is self._buffer else buffer.view
            document = target.document
            position = document.track(view.cursor, right=False)
            anchor = None if view.visual_anchor is None else document.track(view.visual_anchor, right=False)
            document.begin(view.cursor)
            for start, end, text in reversed(target.edits):
                document.replace(start, end, text)
            view.cursor = self._normal_position(position.offset) if view is self else position.offset
            view.goal_column = None
            document.release(position)
            if anchor is not None:
                view.visual_anchor = anchor.offset
                document.release(anchor)
            document.commit(view.cursor)
        for buffer in new_buffers:
            self._attach_language(buffer)
        self.status = f"Renamed in {len(files)} files; use :wa to save"

    def _open_result(self, result):
        try:
            if result.encoding is not None:
                self._jump_location(result.path, {"line": result.row, "character": result.column},
                                    result.encoding, remember=True, symbol=result.symbol)
                return
            if result.buffer is not None:
                self._activate_buffer(self._buffers[result.buffer])
            else:
                source, origin = self._buffer, self.cursor
                self.open_path(result.path, must_exist=True)
                if result.row is not None:
                    row = min(result.row, self.document.line_count - 1)
                    self.cursor = self._normal_position(self.document.offset(row, result.column))
                    self.goal_column = None
                if source is not self._buffer or self.cursor != origin:
                    self._record_jump(source, origin, precise=result.row is not None)
        except (OSError, ValueError, IndexError) as error:
            self.status = str(error)

    def _jump_location(self, path, position, encoding, *, remember, symbol=None):
        source = self._buffer
        target = self.open_path(path, activate=False, must_exist=True)
        offset = document_offset(target.document, position, encoding)
        if symbol and symbol.isidentifier():
            target_row, start = target.document.coordinates(offset)
            identifier = regex.compile(rf"(?<!\w){regex.escape(symbol)}(?!\w)")
            match = identifier.search(target.document.line(target_row), pos=start)
            if match is not None:
                offset = target.document.offset(target_row, match.start())
        if remember and (source is not target or offset != self.cursor):
            self._record_jump(source, self.cursor, precise=True)
        self._activate_buffer(target)
        self.cursor = self._normal_position(offset)
        self.goal_column = None

    def _record_jump(self, buffer, offset, *, precise=False):
        document = buffer.document
        column = None
        if not precise:
            row, column = document.byte_coordinates(offset)
            offset = document.line_start(row)
        self._jumps.append(Jump(buffer, document.track(offset, undoable=True), column))
        self._jump_index = len(self._jumps)
        if len(self._jumps) > 100:
            self._remove_jump(0)

    def _remove_jump(self, index):
        jump = self._jumps.pop(index)
        jump.buffer.document.release(jump.position)
        if index < self._jump_index:
            self._jump_index -= 1

    def _jump_older(self, command):
        self._travel_jumps(-command.count)

    def _jump_newer(self, command):
        self._travel_jumps(command.count)

    def _travel_jumps(self, step):
        # Vim keeps the most recent mark for a line. Semantic jumps can
        # distinguish two identifiers on the same line.
        lines, positions = set(), set()
        for index in reversed(range(len(self._jumps))):
            jump = self._jumps[index]
            line = jump.buffer.number, jump.row
            position = jump.buffer.number, jump.offset
            if position in positions or (jump.byte_column is not None and line in lines):
                self._remove_jump(index)
            lines.add(line)
            positions.add(position)
        if self._jumps and self._jump_index == len(self._jumps):
            last = self._jumps[-1]
            row = self.document.coordinates(self.cursor)[0]
            if last.buffer is self._buffer and (
                last.offset == self.cursor or (last.byte_column is not None and last.row == row)
            ):
                self._remove_jump(len(self._jumps) - 1)

        index = self._jump_index + step
        if not 0 <= index < len(self._jumps):
            self.status = "No earlier navigation jump" if step < 0 else "No newer navigation jump"
            return
        if self._jump_index == len(self._jumps):
            # The first trip back makes the departure point reachable going forward.
            self._record_jump(self._buffer, self.cursor, precise=self._jumps[-1].byte_column is None)
            index = self._jump_index - 1 + step
            if index < 0:
                self._jump_index -= 1
                return
        self._jump_index = index
        jump = self._jumps[index]
        self._activate_buffer(jump.buffer)
        self.cursor = self._normal_position(jump.offset)
        self.goal_column = None

    def _write_buffer(self, buffer, *, force=False):
        document = buffer.document
        if document.path is None:
            raise ValueError("no file name")
        if not force:
            document.check_disk(document.path)
        text = self._text_for_save(buffer, buffer.path_key)
        document.save(insert_final_newline=self.config.insert_final_newline, force=force, text=text)
        self._apply_saved_text(buffer, text)
        if self.git is not None:
            self.git.refresh()
        buffer.external_notice = ""
        self._written(buffer)
        services = self.workspaces.documents.get(buffer.number)
        if services is not None:
            services.save()

    def _text_for_save(self, buffer, path):
        if (self.config.python_fix_on_save or self.config.python_format_on_save) and detect(
            path, buffer.document.line(0)
        ) == "python":
            return ruff_save_text(buffer.document, path, self.root, self.config)
        return None

    def _apply_saved_text(self, buffer, text):
        document = buffer.document
        if text is None:
            return
        old = document.text
        if text == old:
            return
        start = 0
        for before, after in zip(old, text):
            if before != after:
                break
            start += 1
        old_end, new_end = len(old), len(text)
        while old_end > start and new_end > start and old[old_end - 1] == text[new_end - 1]:
            old_end -= 1
            new_end -= 1
        active = buffer is self._buffer
        cursor = self.cursor if active else buffer.view.cursor
        row, column = document.coordinates(cursor)
        document.begin(cursor)
        document.replace(start, old_end, text[start:new_end])
        cursor = document.offset(min(row, document.line_count - 1), column)
        if active:
            self.cursor = self._normal_position(cursor)
            cursor = self.cursor
        else:
            buffer.view.cursor = cursor
        document.commit(cursor)
        document.mark_saved()

    def _quit(self, *, force=False):
        if not force:
            dirty = next((buffer for buffer in self._buffers.values() if buffer.document.dirty), None)
            if dirty is not None:
                path = dirty.document.path or "[No Name]"
                raise ValueError(f"No write since last change in buffer {dirty.number}: {path} (use :q! to discard)")
        self.closed = True

    def _buffer_command(self, command):
        parts = command.split(maxsplit=1)
        if not parts:
            return False
        name, argument = parts[0], parts[1] if len(parts) == 2 else ""
        if command in {"e!", "edit!"}:
            self._reload(self._buffer)
        elif name in {"e", "edit"}:
            if not argument:
                raise ValueError("Usage: :edit <path>")
            source, origin = self._buffer, self.cursor
            self.open_path(self._command_path(argument))
            if source is not self._buffer:
                self._record_jump(source, origin)
        elif name in {"w", "write"} and argument and self.document.path is None:
            self._write_unnamed(self._command_path(argument))
        elif command in {"bn", "bnext", "bp", "bprevious"}:
            self._cycle_buffers(-1 if name in {"bp", "bprevious"} else 1)
        elif name in {"b", "buffer", "b#"}:
            number = self._alternate_buffer if command == "b#" or argument == "#" else None
            if argument.isascii() and argument.isdecimal():
                number = int(argument)
            if number not in self._buffers:
                raise ValueError("No such buffer (use :ls to list buffers)")
            self._activate_buffer(self._buffers[number])
        elif command in {"ls", "buffers"}:
            self.status = "  ".join(
                f"{buffer.number}{'%' if buffer is self._buffer else ''}"
                f"{'+' if buffer.document.dirty else ''} "
                f"{buffer.document.path.name if buffer.document.path is not None else '[No Name]'}"
                for buffer in self._buffers.values()
            )
        elif command in {"bd", "bdelete", "bd!", "bdelete!"}:
            self._delete_buffer(name.endswith("!"))
        else:
            return False
        return True

    @staticmethod
    def _command_path(argument):
        if argument.startswith(("'", '"')) or "\\ " in argument:
            paths = split(argument)
            if len(paths) != 1:
                raise ValueError("Expected one file path")
            argument = paths[0]
        return Path(argument).expanduser()

    def _write_unnamed(self, path):
        key = path.resolve()
        if any(buffer.path_key == key for buffer in self._buffers.values()):
            raise ValueError(f"{path} is already open in another buffer")
        if path.exists() or path.is_symlink():
            raise ValueError(f"{path} already exists")
        text = self._text_for_save(self._buffer, key)
        self.document.save(insert_final_newline=self.config.insert_final_newline, path=path, text=text)
        self._apply_saved_text(self._buffer, text)
        self._buffer.path_key = key
        if self.git is not None:
            self.git.refresh()
        self._written(self._buffer)
        self._setup_language()

    def _written(self, buffer):
        name = self.git.name(buffer.path_key) if self.changes is not None else None
        self.status = f"{name or buffer.document.path} written"

    def _prompt(self, command):
        self.prompt, self.prompt_text = command.text, ""

    def _prompt_key(self, key):
        if key == "<Esc>":
            self.prompt = ""
        elif key == "<BS>":
            if self.prompt_text:
                self.prompt_text = self.prompt_text[:-1]
            else:
                self.prompt = ""
        elif key == "<CR>":
            prompt, self.prompt = self.prompt, ""
            if prompt == ":":
                self.execute(self.prompt_text)
            else:
                self.search_pattern = self.prompt_text or self.search_pattern
                self.search_forward = prompt == "/"
                self._search(self.search_forward, 1)
        elif len(key) == 1:
            self.prompt_text += key

    def _search_matches(self):
        if not self.search_pattern:
            self.status = "No previous search pattern"
            return []
        try:
            pattern = regex.compile(self.search_pattern, regex.MULTILINE)
            matches = [match.start() for match in pattern.finditer(self.document.text, timeout=0.2)]
        except (regex.error, TimeoutError) as error:
            self.status = str(error)
            return []
        if not matches:
            self.status = f"Pattern not found: {self.search_pattern}"
        return matches

    def _search(self, forward, count, *, origin=None):
        matches = self._search_matches()
        if not matches:
            return
        origin = self.cursor if origin is None else origin
        if forward:
            index = bisect_right(matches, self.cursor) + count - 1
        else:
            index = bisect_left(matches, self.cursor) - count
        self.cursor = self._normal_position(matches[index % len(matches)])
        self._record_jump(self._buffer, origin)

    def _search_word(self, command):
        row, column = self.document.coordinates(self.cursor)
        line = self.document.line(row)
        fallback = None
        for start, end, _, blank in word_runs(line, False):
            if blank or end <= column:
                continue
            word = line[start:end]
            if KEYWORD.match(word):
                self.search_pattern = r"(?<!\w)" + regex.escape(word) + r"(?!\w)"
                break
            if fallback is None:
                fallback = start, word
        else:
            if fallback is None:
                self.status = "No word under cursor"
                return
            start, word = fallback
            self.search_pattern = regex.escape(word)
        self.search_forward = command.text == "*"
        origin = self.cursor
        self.cursor = self.document.offset(row, start)
        self._search(self.search_forward, command.count, origin=origin)

    def _mark_search_matches(self, command):
        doc = self.document
        marked = {caret.position.offset for caret in self.extra_cursors}
        previous_row = -1
        for offset in self._search_matches():
            row = doc.rope.char_to_line(offset)
            if row != previous_row:
                previous_row = row
                line_start = doc.line_start(row)
                columns = [match.start() for match in GRAPHEME.finditer(doc.line(row))] or [0]
            column = columns[max(0, bisect_right(columns, offset - line_start) - 1)]
            position = line_start + column
            if position not in marked:
                marked.add(position)
                self.extra_cursors.append(Caret(doc.track(position, undoable=True)))

    def _next_search(self, command):
        self._search(self.search_forward, command.count)

    def _previous_search(self, command):
        self._search(not self.search_forward, command.count)

    def _normal_position(self, offset):
        row, column = self.document.coordinates(offset)
        starts = [match.start() for match in GRAPHEME.finditer(self.document.line(row))]
        index = bisect_right(starts, column) - 1
        return self.document.line_start(row) + (starts[max(index, 0)] if starts else 0)

    def _horizontal(self, row, column, shift, *, insert=False):
        line = self.document.line(row)
        columns = [match.start() for match in GRAPHEME.finditer(line)]
        if insert or not columns:
            columns.append(len(line))
        index = bisect_right(columns, column) - 1
        return self.document.line_start(row) + columns[min(max(index + shift, 0), len(columns) - 1)]

    def _vertical(self, row, column, shift, *, insert=False):
        if self.goal_column is None:
            self.goal_column = self._display_column(row, column)
            if self.mode == "visual-block" and self.document.line(row)[column:column + 1] == "\t":
                self.goal_column += cell_width("\t", self.goal_column, self.tab_width) - 1
        target = min(max(row + shift, 0), self.document.line_count - 1)
        if target == row:
            return self.cursor
        return self._at_display_column(target, self.goal_column, allow_eol=insert)

    def _display_column(self, row, column):
        return self._display_text(self.document.line(row)[:column], 0)

    def _display_text(self, text, cells):
        for match in GRAPHEME.finditer(text):
            cells += cell_width(match[0], cells, self.tab_width)
        return cells

    def _at_display_column(self, row, column, *, allow_eol=False):
        doc = self.document
        start = position = doc.line_start(row)
        cells = 0
        for match in GRAPHEME.finditer(doc.line(row)):
            position = start + match.start()
            cells += cell_width(match[0], cells, self.tab_width)
            if cells > column:
                return position
        return doc.line_end(row) if allow_eol else position

    def _word(self, motion, count, *, operator=False, include_current=False):
        doc = self.document
        row, column = doc.coordinates(self.cursor)
        direction = -1 if motion.lower() == "b" else 1
        edge = motion.lower() == "e"
        previous_row = row
        for target in range(row, doc.line_count if direction > 0 else -1, direction):
            line = doc.line(target)
            offsets = [last if edge else start for start, _, last, blank in word_runs(line, motion.isupper())
                       if not blank]
            if not line and not edge:
                offsets.append(0)
            for offset in offsets[::direction]:
                if target == row:
                    relative = (offset - column) * direction
                    if relative < 0 or (relative == 0 and not include_current):
                        continue
                count -= 1
                if not count:
                    if operator and target > previous_row:
                        if doc.line(previous_row):
                            return doc.line_end(previous_row)
                        return doc.line_start(previous_row + 1)
                    return doc.line_start(target) + offset
                previous_row = target
        if direction < 0:
            return 0
        return doc.line_end(doc.line_count - 1)

    def _find_arguments(self, command):
        if command.motion == "," and self.last_find is not None:
            motion, character = self.last_find
            return motion.swapcase(), character
        if command.motion in {";", ","}:
            return self.last_find
        return command.motion, command.text

    def _find_target(self, command, row, column):
        arguments = self._find_arguments(command)
        if arguments is None:
            return None
        motion, character = arguments
        if command.motion not in {";", ","}:
            self.last_find = arguments
        direction = 1 if motion.islower() else -1
        till = motion.lower() == "t"
        graphemes = list(GRAPHEME.finditer(self.document.line(row)))
        matches = 0
        indices = range(len(graphemes)) if direction > 0 else range(len(graphemes) - 1, -1, -1)
        for index in indices:
            match = graphemes[index]
            if (match.start() - column) * direction <= 0 or not match[0].startswith(character):
                continue
            target = graphemes[index - direction].start() if till else match.start()
            if target == column and command.motion in {";", ","}:
                continue
            matches += 1
            if matches == command.count:
                return self.document.line_start(row) + target
        if self.playback is not None:
            self._stop_playback("Character not found on this line")
        return None

    def _row_objects(self, row, big):
        doc = self.document
        start = doc.line_start(row)
        runs = [(start + first, start + end, blank)
                for first, end, _, blank in word_runs(doc.line(row), big)]
        if not runs and row + 1 < doc.line_count:
            runs.append((start, doc.line_start(row + 1), True))
        return runs

    def _word_object(self, command, offset, *, backward=False):
        doc = self.document
        row, _ = doc.coordinates(offset)
        big, around = command.motion[-1].isupper(), command.motion.startswith("a")
        runs = self._row_objects(row, big)
        if not runs:
            return None
        index = next((i for i, (_, end, _) in enumerate(runs) if end > offset), len(runs) - 1)
        start, end, blank = runs[index]
        count = command.count - (not around or not blank)
        direction = -1 if backward else 1
        for target in range(row, -1 if backward else doc.line_count, direction):
            candidates = runs[:index][::-1] if backward else runs[index + 1:]
            if target != row:
                candidates = self._row_objects(target, big)[::direction]
            for first, last, is_blank in candidates:
                if not count:
                    break
                start, end = min(start, first), max(end, last)
                if not around or not is_blank:
                    count -= 1
            if not count:
                break
        if count:
            return None
        if around:
            end_row, end_column = doc.coordinates(end)
            suffix = doc.line(end_row)[end_column:] if end < doc.line_end(end_row) else ""
            trailing = len(suffix) - len(suffix.lstrip(" \t"))
            if trailing and not blank:
                end += trailing
            elif not blank:
                start_row, _ = doc.coordinates(start)
                prefix = doc.rope.slice(doc.line_start(start_row), start)
                previous = prefix.rstrip(" \t")
                if previous:
                    start -= len(prefix) - len(previous)
        return start, end

    def _visual_word_object(self, command):
        if self.mode == "visual-block":
            return
        doc = self.document
        extending = self.cursor != self.visual_anchor
        backward = extending and self.cursor < self.visual_anchor
        row, column = doc.coordinates(self.cursor)
        offset = self.cursor
        if extending:
            offset = self._horizontal(row, column, -1 if backward else 1, insert=True)
            if backward and offset == self.cursor and row:
                offset = self._normal_position(doc.line_end(row - 1))
        bounds = self._word_object(command, offset, backward=backward)
        if bounds is None:
            return
        start, end = bounds
        if not extending:
            self.visual_anchor = start
        if backward:
            self.cursor = start
        else:
            self.cursor = self._normal_position(max(start, end - 1))
        self.mode = "visual"

    def _motion_target(self, command, *, insert=False, operator=False):
        doc = self.document
        row, column = doc.coordinates(self.cursor)
        motion, count = command.motion, command.count
        if motion in FIND_MOTIONS:
            return self._find_target(command, row, column)
        if motion in {"h", "l"}:
            return self._horizontal(row, column, count if motion == "l" else -count,
                                    insert=insert or operator)
        if motion in {"j", "k"}:
            return self._vertical(row, column, count if motion == "j" else -count, insert=insert)
        if motion in {"w", "W", "b", "B", "e", "E"}:
            return self._word(motion, count, operator=operator and motion in {"w", "W"})
        if motion == "0":
            return doc.line_start(row)
        if motion == "$":
            return doc.line_end(min(row + count - 1, doc.line_count - 1))
        if motion == "next_line":
            target = min(row + count, doc.line_count - 1)
            if target == row:
                return self.cursor
            self.goal_column = None
            return self._normal_position(self._first_nonblank(target))
        if motion in {"gg", "G"}:
            target = min(count - 1, doc.line_count - 1) if command.counted or motion == "gg" else doc.line_count - 1
            return self._vertical(row, column, target - row, insert=insert)
        return self._normal_position(self._first_nonblank(row))

    def _first_nonblank(self, row):
        line = self.document.line(row)
        return self.document.line_start(row) + len(line) - len(line.lstrip(" \t"))

    def _motion(self, command):
        visual = self.visual_anchor is not None
        target = self._motion_target(command, insert=visual)
        if target is None:
            return
        if self.playback is not None and target == self.cursor and command.motion in {"h", "j", "k", "l"}:
            self._stop_playback("Motion reached a document boundary")
        if command.motion in {"gg", "G"}:
            self._record_jump(self._buffer, self.cursor)
        self.cursor = target if visual else self._normal_position(target)
        if command.motion == "$":
            self.goal_column = float("inf")

    def _insert_motion(self, command):
        if self.block_insert is not None:
            target = self._motion_target(command, insert=True)
            end = self.document.line_end(self.block_insert.rectangle.first) - self.block_insert.suffix
            if self.insert_start <= target <= end:
                self.cursor = target
                return
        self.block_insert = None
        self.document.commit(self.cursor)
        self.cursor = self._motion_target(command, insert=True)
        self.document.begin(self.cursor)
        self.insert_start, self.insert_count = self.cursor, 1
        self.insert_linewise = False
        self.insert_redo_row = None

    def _insert(self, command):
        self.document.begin(self.cursor)
        self.insert_start, self.insert_count = self.cursor, command.count
        self.insert_linewise = False
        self.insert_redo_row = None
        self.mode = "insert"

    def _append(self, command):
        self._insert(command)
        row, column = self.document.coordinates(self.cursor)
        self.cursor = self._horizontal(row, column, 1, insert=True)
        self.insert_start = self.cursor
        self.document.pending.before_cursor = self.cursor

    def _insert_first(self, command):
        self._insert(command)
        row, _ = self.document.coordinates(self.cursor)
        self.cursor = self._first_nonblank(row)
        self.insert_start = self.cursor
        self.document.pending.before_cursor = self.cursor

    def _append_end(self, command):
        self._insert(command)
        self.cursor = self.document.line_end(self.document.coordinates(self.cursor)[0])
        self.insert_start = self.cursor
        self.document.pending.before_cursor = self.cursor

    def _open_below(self, command):
        original = self.cursor
        self._append_end(command)
        self.document.pending.before_cursor = original
        self._newline(command)
        self.insert_start = self.cursor
        self.insert_linewise = True

    def _open_above(self, command):
        self._insert(command)
        self.cursor = self.document.line_start(self.document.coordinates(self.cursor)[0])
        self.document.replace(self.cursor, self.cursor, self.document.line_ending)
        self.insert_start = self.cursor
        self.insert_linewise = True

    def _type(self, text):
        self.document.replace(self.cursor, self.cursor, text)
        self.cursor += len(text)

    def _apply_insert_completion(self, changes, *, primary=None):
        document = self.document
        insert_start = document.track(min(self.insert_start, len(document.rope)), right=False)
        try:
            self.cursor = apply_changes(document, changes, self.cursor)
            self.insert_start = insert_start.offset
        finally:
            document.release(insert_start)
        if primary is not None:
            if self.insert_repeat is None:
                self.insert_repeat = ChangeRepeat(Command("insert"))
            self.insert_repeat.insert_commands.append(CompletionEdit(*primary))

    def _insert_text(self, command):
        self._type(command.text)

    def _newline(self, command):
        self._type(self.document.line_ending)

    def _tab(self, command):
        if not self.language:
            self._type("\t")
            return
        row, column = self.document.coordinates(self.cursor)
        cells = 0
        for match in GRAPHEME.finditer(self.document.line(row)[:column]):
            cells += cell_width(match[0], cells, self.tab_width)
        self._type(" " * (self.tab_width - cells % self.tab_width))

    def _backspace(self, command):
        doc = self.document
        row, column = doc.coordinates(self.cursor)
        if column:
            start = self._horizontal(row, column, -1, insert=True)
        elif row:
            start = doc.line_end(row - 1)
        else:
            return
        doc.replace(start, self.cursor, "")
        self.cursor = start

    def _forward_delete(self, command):
        doc = self.document
        row, column = doc.coordinates(self.cursor)
        end = self._horizontal(row, column, 1, insert=True)
        if end == self.cursor and row + 1 < doc.line_count:
            end = doc.line_start(row + 1)
        doc.replace(self.cursor, end, "")

    def _finish_insert(self, command):
        doc = self.document
        if self.insert_count > 1 and self.cursor >= self.insert_start:
            inserted = doc.rope.slice(self.insert_start, self.cursor)
            separation = doc.line_ending if self.insert_linewise else ""
            self._type((separation + inserted) * (self.insert_count - 1))
        block_cursor = self._finish_block_insert() if self.block_insert is not None else None
        row, column = doc.coordinates(self.cursor)
        self.cursor = self._horizontal(row, column, -1, insert=True)
        if block_cursor is not None:
            self.cursor = self._normal_position(block_cursor)
        redo_cursor = doc.pending.before_cursor if self.insert_linewise else self.insert_start
        if self.insert_redo_row is not None:
            redo_cursor = doc.line_start(min(self.insert_redo_row, doc.line_count - 1))
        doc.commit(min(redo_cursor, len(doc.rope)))
        self.mode = "normal"

    def _line_operation(self, first, last, name, *, first_nonblank=False):
        doc = self.document
        _, column = doc.coordinates(self.cursor)
        start, end = self._line_bounds(first, last)
        text = doc.rope.slice(start, end)
        if last + 1 == doc.line_count:
            text += doc.line_ending
        self.register = Register(text, linewise=True)
        if name == "yank":
            return
        if name == "change":
            end = doc.line_end(last)
        elif first and last + 1 == doc.line_count:
            start = doc.line_end(first - 1)
        self._replace_operator(start, end, name)
        if name == "delete":
            row = min(first, doc.line_count - 1)
            if first_nonblank:
                column = self._first_nonblank(row) - doc.line_start(row)
            self.cursor = self._normal_position(doc.offset(row, column))
            doc.commit(self.cursor)

    def _line_bounds(self, first, last):
        doc = self.document
        end = doc.line_start(last + 1) if last + 1 < doc.line_count else doc.line_end(last)
        return doc.line_start(first), end

    def _visual_char(self, command):
        self._set_visual("visual", command.count)

    def _visual_line(self, command):
        self._set_visual("visual-line", command.count)

    def _visual_block(self, command):
        self._set_visual("visual-block", command.count)

    def _set_visual(self, mode, count):
        if self.mode == mode:
            self._visual_exit(None)
            return
        if self.visual_anchor is None:
            self.visual_anchor = self.cursor
            if count > 1:
                row, column = self.document.coordinates(self.cursor)
                if mode == "visual-line":
                    self.cursor = self._vertical(row, column, count - 1)
                else:
                    self.cursor = self._horizontal(row, column, count - 1)
        self.mode = mode

    def _visual_exit(self, command):
        self.visual_anchor = None
        self.block_replay = None
        self.mode = "normal"
        self.cursor = self._normal_position(self.cursor)

    def _visual_swap(self, command):
        if self.mode == "visual-block" and command.text == "O":
            self._swap_block_corners()
            return
        self.cursor, self.visual_anchor = self.visual_anchor, self.cursor
        self.goal_column = None

    def _block_rectangle(self):
        if self.block_replay is not None:
            return self.block_replay
        doc = self.document
        anchor_row, anchor_column = doc.coordinates(self.visual_anchor)
        row, column = doc.coordinates(self.cursor)
        start_left, start_end = cell_bounds(doc.line(anchor_row), anchor_column, self.tab_width)
        left, end = cell_bounds(doc.line(row), column, self.tab_width)
        right = None if self.goal_column == float("inf") else max(start_end, end)
        return Rectangle(min(row, anchor_row), max(row, anchor_row), min(start_left, left), right)

    def _swap_block_corners(self):
        rect = self._block_rectangle()
        doc = self.document
        row = doc.coordinates(self.cursor)[0]
        anchor_row = doc.coordinates(self.visual_anchor)[0]
        right = rect.right - 1 if rect.right is not None else float("inf")
        destination = self._at_display_column(row, right, allow_eol=True)
        if destination == self.cursor:
            self.visual_anchor = self._at_display_column(anchor_row, right, allow_eol=True)
            self.cursor = self._at_display_column(row, rect.left, allow_eol=True)
            self.goal_column = rect.left
        else:
            self.visual_anchor = self._at_display_column(anchor_row, rect.left, allow_eol=True)
            self.cursor = destination
            self.goal_column = right

    def _visual_bounds(self):
        doc = self.document
        start, last = sorted((self.visual_anchor, self.cursor))
        first_row, _ = doc.coordinates(start)
        last_row, column = doc.coordinates(last)
        if self.mode == "visual-line":
            start, end = self._line_bounds(first_row, last_row)
        else:
            end = self._horizontal(last_row, column, 1, insert=True)
            if end == last and last_row + 1 < doc.line_count:
                end = doc.line_start(last_row + 1)
        return start, end, first_row, last_row

    def _visual_extent(self):
        doc = self.document
        if self.mode == "visual-block":
            rect = self._block_rectangle()
            cells = rect.right - rect.left if rect.right is not None else 0
            return VisualExtent(self.mode, rect.last - rect.first, cells, rect.right is None)
        start, end, first, last = self._visual_bounds()
        if self.mode == "visual-line":
            return VisualExtent(self.mode, last - first, 0, False)
        stop_column = min(end, doc.line_end(last)) - doc.line_start(last)
        cells = self._display_column(last, stop_column)
        if end > doc.line_end(last):
            cells += 1
        if first == last:
            cells -= self._display_column(first, start - doc.line_start(first))
        return VisualExtent(self.mode, last - first, cells, self.goal_column == float("inf"))

    def _restore_visual_extent(self, extent):
        doc = self.document
        self.mode = extent.mode
        self.visual_anchor = self.cursor
        row, column = doc.coordinates(self.cursor)
        last_row = min(row + extent.rows, doc.line_count - 1)
        start_cell = self._display_column(row, column)
        if extent.mode == "visual-block":
            right = None if extent.to_eol else start_cell + extent.cells
            self.block_replay = Rectangle(row, last_row, start_cell, right)
            self.cursor = self._at_display_column(last_row, start_cell, allow_eol=True)
        elif extent.mode == "visual-line":
            self.goal_column = start_cell
            self.cursor = self._at_display_column(last_row, start_cell, allow_eol=True)
        elif extent.to_eol:
            self.goal_column = float("inf")
            self.cursor = doc.line_end(last_row)
        else:
            if extent.rows == 0 and doc.line(row)[column:column + 1] == "\t":
                # A Normal-mode cursor occupies the last display cell of a tab.
                start_cell += cell_width("\t", start_cell, self.tab_width) - 1
            cell = extent.cells - 1 + (start_cell if extent.rows == 0 else 0)
            self.cursor = self._at_display_column(last_row, max(0, cell), allow_eol=True)

    def _block_edit(self, command):
        doc = self.document
        rect = self._block_rectangle()
        operation = command.text
        source = self.register
        self._visual_exit(None)
        self.goal_column = None
        self.cursor = self._at_display_column(rect.first, rect.left)
        if operation in {"block_insert", "block_append"}:
            self._start_block_insert(rect, append=operation == "block_append", keep_cursor=True)
            return

        rows = range(rect.first, rect.last + 1)
        slices = [slice_cells(doc.line(row), rect.left, rect.right, self.tab_width) for row in rows]
        if not command.motion and operation not in {"put_keep_register", "delete_keep_register"}:
            width = rect.right - rect.left if rect.right is not None else max(item.cells for item in slices)
            lines = []
            for row, item in zip(rows, slices, strict=True):
                if rect.right is None and line_width(doc.line(row), self.tab_width) < rect.left:
                    lines.append(" " * (width + 1))
                else:
                    lines.append(item.selected)
            self.register = Register(doc.line_ending.join(lines), block_width=max(1, width))
        if operation == "yank" and not command.motion:
            return

        doc.begin(self.cursor)
        replacing_with_newline = command.motion == "replace" and command.text == "\n"
        for row, item in zip(reversed(rows), reversed(slices), strict=True):
            if not item.cells:
                continue
            text = ""
            if replacing_with_newline:
                text = doc.line_ending
            elif command.motion == "replace":
                width = cell_width(command.text, rect.left, self.tab_width)
                repeats, remaining = divmod(item.cells, width)
                text = command.text * repeats + " " * remaining
            start = doc.line_start(row)
            doc.replace(start + item.start, start + item.end, item.replacement(text))
        if not command.motion and operation == "change":
            self._start_block_insert(rect, append=False, keep_cursor=False)
            return
        if not command.motion and operation in {"put", "put_keep_register"} and source.text:
            self._replace_block_with(rect, source, command.count, before=operation == "put_keep_register")
        elif replacing_with_newline:
            self.cursor = doc.line_start(rect.first)
        else:
            self.cursor = self._at_display_column(rect.first, rect.left)
        doc.commit(self.cursor)

    def _insert_at_cell(self, row, column, text, *, pad):
        doc = self.document
        item = insertion_at(doc.line(row), column, self.tab_width, pad=pad)
        if item is None:
            return None
        start = doc.line_start(row)
        doc.replace(start + item.start, start + item.end, item.replacement(text))
        return start + item.start + len(item.before)

    def _block_insert_column(self, rect, row, append):
        if not append:
            return rect.left
        if rect.right is None:
            return line_width(self.document.line(row), self.tab_width)
        return rect.right

    def _start_block_insert(self, rect, *, append, keep_cursor):
        doc = self.document
        doc.begin(self.cursor)
        column = self._block_insert_column(rect, rect.first, append)
        line = doc.line(rect.first)
        item = insertion_at(line, column, self.tab_width, pad=append)
        start = doc.line_start(rect.first)
        if item is None:
            at = doc.line_end(rect.first)
        else:
            at = start + item.start
            if keep_cursor and not append and item.before and item.start < len(line):
                # On the first line Vim starts before a glyph that straddles
                # the left edge. Such an insert doesn't fan out to the block.
                self._insert(Command("insert"))
                self.cursor = self.insert_start = at
                return
            doc.replace(at, start + item.end, item.replacement())
            at += len(item.before)
        self.block_insert = BlockInsert(rect, append, keep_cursor, self.cursor, doc.line_end(rect.first) - at)
        self.cursor = self.insert_start = at
        self.insert_count = 1
        self.insert_linewise = False
        self.insert_redo_row = None
        self.mode = "insert"

    def _finish_block_insert(self):
        block, self.block_insert = self.block_insert, None
        doc = self.document
        rect = block.rectangle
        end = doc.line_end(rect.first) - block.suffix
        if doc.coordinates(self.cursor)[0] != rect.first or not self.insert_start <= self.cursor <= end:
            return None
        text = doc.rope.slice(self.insert_start, end)
        if text:
            for row in range(rect.first + 1, rect.last + 1):
                column = self._block_insert_column(rect, row, block.append)
                self._insert_at_cell(row, column, text, pad=block.append)
        if block.keep_cursor:
            return block.cursor
        return None

    def _put_block(self, source, row, column, count):
        doc = self.document
        lines = source.text.split(doc.line_ending)
        missing = row + len(lines) - doc.line_count
        if missing > 0:
            end = len(doc.rope)
            doc.replace(end, end, doc.line_ending * missing)
        cursor = doc.line_start(row)
        for index, line in enumerate(lines):
            text = line
            if count > 1:
                width = line_width(line, self.tab_width)
                separator = " " * max(source.block_width - width, 0)
                text = (line + separator) * (count - 1) + line
            at = self._insert_at_cell(row + index, column, text, pad=True)
            if index == 0:
                cursor = at
        return self._normal_position(cursor)

    def _replace_block_with(self, rect, source, count, *, before):
        doc = self.document
        if source.block_width:
            self.cursor = self._put_block(source, rect.first, rect.left, count)
        elif source.linewise:
            row = rect.first if before else rect.last + 1
            text = source.text * count
            if row == doc.line_count:
                start = len(doc.rope)
                doc.replace(start, start, doc.line_ending + text.removesuffix(doc.line_ending))
            else:
                start = doc.line_start(row)
                doc.replace(start, start, text)
            self.cursor = self._normal_position(self._first_nonblank(row))
        elif "\n" in source.text:
            start = self._insert_at_cell(rect.first, rect.left, source.text * count, pad=True)
            self.cursor = self._normal_position(start)
        else:
            for row in range(rect.first, rect.last + 1):
                self._insert_at_cell(row, rect.left, source.text * count, pad=False)
            self.cursor = self._at_display_column(rect.first, rect.left)

    def _visual_edit(self, command):
        if self.mode == "visual-block":
            self._block_edit(command)
            return
        doc = self.document
        start, end, first_row, last_row = self._visual_bounds()
        linewise = self.mode == "visual-line"
        active_row, active_column = doc.coordinates(self.cursor)
        desired_column = self.goal_column
        if desired_column is None:
            desired_column = self._display_column(active_row, active_column)
        removed = doc.rope.slice(start, end)
        final_line = last_row == doc.line_count - 1
        if linewise and final_line:
            removed += doc.line_ending
        previous = self.register
        self._visual_exit(None)
        edit = command.text
        if edit not in {"put_keep_register", "delete_keep_register"} and (removed or edit == "yank"):
            self.register = Register(removed, linewise)
        if edit == "delete_keep_register":
            edit = "delete"
        self.goal_column = None
        if edit == "yank":
            # A backward linewise yank leaves the cursor on its upper endpoint.
            if not linewise or active_row != first_row or first_row == last_row:
                self.cursor = self._normal_position(start)
            return
        if edit in {"put", "put_keep_register"}:
            self._visual_paste(start, end, linewise, final_line, previous, command.count)
            return
        if edit == "change" and linewise:
            # Undo returns to the last original line; redo uses that row in the changed document.
            doc.begin(doc.line_start(last_row))
            end = doc.line_end(last_row)
        else:
            doc.begin(start)
        if linewise and edit == "delete" and final_line and first_row:
            start = doc.line_end(first_row - 1)
        self._replace_operator(start, end, edit)
        if edit == "change" and linewise:
            self.insert_redo_row = last_row
        if edit == "delete":
            if linewise:
                row = min(first_row, doc.line_count - 1)
                self.cursor = self._at_display_column(row, desired_column)
                doc.commit(doc.line_start(row))
            else:
                doc.commit(self.cursor)

    def _visual_paste(self, start, end, linewise, final_line, source, count):
        doc = self.document
        if source.block_width:
            if linewise:
                source = Register(source.text + doc.line_ending, linewise=True)
            else:
                row, column = doc.coordinates(start)
                cell = self._display_column(row, column)
                doc.begin(start)
                doc.replace(start, end, "")
                self.cursor = self._put_block(source, row, cell, count)
                doc.commit(self.cursor)
                return
        ending = doc.line_ending
        text = (source.text or "") * count
        cursor = start
        original_start = start
        if linewise:
            if text and not source.linewise:
                text += ending
            if final_line:
                if not text and start:
                    start = doc.line_end(doc.coordinates(start)[0] - 1)
                text = text.removesuffix(ending)
        elif source.linewise:
            text = ending + text
            cursor += len(ending)
        elif text and "\n" not in text:
            cursor += len(text) - 1
        doc.begin(original_start)
        doc.replace(start, end, text)
        if (linewise or source.linewise) and text:
            cursor = self._first_nonblank(doc.coordinates(min(cursor, len(doc.rope)))[0])
        self.cursor = self._normal_position(min(cursor, len(doc.rope)))
        doc.commit(self.cursor)

    def _operator(self, command):
        doc = self.document
        row, column = doc.coordinates(self.cursor)
        motion = command.motion
        if motion in WORD_OBJECTS:
            bounds = self._word_object(command, self.cursor)
            if bounds is not None:
                self._apply_operator(*bounds, command)
            return
        if motion == "line":
            self._line_operation(row, min(row + command.count - 1, doc.line_count - 1), command.name)
            return
        target = self._motion_target(command, operator=True)
        if target is None:
            return
        target_row, target_column = doc.coordinates(target)
        if motion in {"j", "k", "G", "gg"}:
            if motion in {"G", "gg"}:
                self._record_jump(self._buffer, self.cursor)
            if target_row != row or motion in {"G", "gg"}:
                self._line_operation(min(row, target_row), max(row, target_row), command.name)
                if command.name == "yank" and motion in {"G", "gg"} and target_row < row:
                    self.cursor = self._normal_position(target)
            return
        if motion in {"w", "W"}:
            line = doc.line(row)
            if command.name == "change" and line[column:] and not line[column].isspace():
                end_motion = "E" if motion.isupper() else "e"
                target = self._word(end_motion, command.count, include_current=True)
                end_row, end_column = doc.coordinates(target)
                target = self._horizontal(end_row, end_column, 1, insert=True)
            elif target_row > row and target_column == 0:
                if column <= len(line) - len(line.lstrip(" \t")):
                    self._line_operation(row, target_row - 1, command.name, first_nonblank=True)
                    return
                target = doc.line_end(target_row - 1)
        find = self._find_arguments(command) if motion in FIND_MOTIONS else None
        if motion in {"e", "E"} or (find is not None and find[0].islower()):
            target = self._horizontal(target_row, target_column, 1, insert=True)
        start, end = sorted((self.cursor, target))
        self._apply_operator(start, end, command)

    def _apply_operator(self, start, end, command):
        doc = self.document
        if start == end:
            if command.name == "change" and command.motion in {"$", "w", "W", *FIND_MOTIONS}:
                if command.motion == "$":
                    self.register = Register("")
                self._replace_operator(start, end, command.name)
            return
        if command.name != "yank" and command.motion in WORD_OBJECTS:
            doc.begin(start)
        if command.name == "delete":
            first_row, first_column = doc.coordinates(start)
            last_row, last_column = doc.coordinates(end)
            first_line = doc.line(first_row)
            indent = len(first_line) - len(first_line.lstrip(" \t"))
            # Vim promotes a characterwise delete spanning complete lines.
            if first_row < last_row and first_column <= indent:
                if last_column == 0 and command.motion in WORD_OBJECTS:
                    self._line_operation(first_row, last_row - 1, command.name, first_nonblank=True)
                    return
                if end == doc.line_end(last_row):
                    self._line_operation(first_row, last_row, command.name)
                    return
        self.register = Register(doc.rope.slice(start, end))
        if command.name != "yank":
            self._replace_operator(start, end, command.name)
            if command.name == "delete":
                doc.commit(self.cursor)
        elif start < self.cursor:
            self.cursor = start

    def _delete(self, command):
        self._operator(command)

    def _change(self, command):
        self._operator(command)

    def _yank(self, command):
        self._operator(command)

    def _replace_operator(self, start, end, name):
        doc = self.document
        doc.begin(self.cursor)
        doc.replace(start, end, "")
        self.cursor = start
        if name == "change":
            self.insert_start, self.insert_count = start, 1
            self.insert_linewise = False
            self.insert_redo_row = None
            self.mode = "insert"
        else:
            self.cursor = self._normal_position(start)

    def _delete_char(self, command):
        row, column = self.document.coordinates(self.cursor)
        end = self._horizontal(row, column, command.count, insert=True)
        if end > self.cursor:
            self.register = Register(self.document.rope.slice(self.cursor, end))
            self._replace_operator(self.cursor, end, "delete")
            self.document.commit(self.cursor)
        elif self.playback is not None:
            self._stop_playback("No character to delete")

    def _paste(self, count, before):
        doc = self.document
        if not self.register.text:
            return
        row, column = doc.coordinates(self.cursor)
        if self.register.block_width:
            line = doc.line(row)
            left, right = cell_bounds(line, column, self.tab_width)
            target = left if before or column == len(line) else right
            doc.begin(self.cursor)
            self.cursor = self._put_block(self.register, row, target, count)
            doc.commit(self.cursor)
            return
        text = self.register.text * count
        if self.register.linewise:
            if before:
                start = cursor = doc.line_start(row)
            elif row + 1 < doc.line_count:
                start = cursor = doc.line_start(row + 1)
            else:
                start = doc.line_end(row)
                cursor = start + len(doc.line_ending)
                text = doc.line_ending + text.removesuffix(doc.line_ending)
        else:
            start = self.cursor if before else self._horizontal(row, column, 1, insert=True)
            cursor = start if "\n" in text else start + len(text) - 1
        doc.begin(self.cursor)
        doc.replace(start, start, text)
        if self.register.linewise:
            line = doc.line(doc.coordinates(cursor)[0])
            cursor += len(line) - len(line.lstrip(" \t"))
        self.cursor = self._normal_position(cursor)
        doc.commit(self.cursor)

    def _put(self, command):
        self._paste(command.count, False)

    def _put_before(self, command):
        self._paste(command.count, True)

    def _undo(self, command):
        for _ in range(command.count):
            cursor = self.document.undo()
            if cursor is None:
                break
            self.cursor = self._normal_position(cursor)

    def _redo(self, command):
        for _ in range(command.count):
            cursor = self.document.redo()
            if cursor is None:
                break
            self.cursor = self._normal_position(cursor)

    def _view_selection(self, top, end):
        if self.visual_anchor is None:
            return None
        doc = self.document
        if self.mode == "visual-block":
            rect = self._block_rectangle()
            return {
                "anchor": list(doc.coordinates(self.visual_anchor)),
                "linewise": False,
                "blockwise": True,
                "spans": [[rect.left, rect.right] if rect.first <= row <= rect.last else None
                          for row in range(top, end)],
            }
        start, stop, first, last = self._visual_bounds()
        linewise = self.mode == "visual-line"
        spans = []
        for row in range(top, end):
            if not first <= row <= last:
                spans.append(None)
                continue
            line_start = doc.line_start(row)
            width = len(doc.line(row))
            begin = 0 if linewise else max(start - line_start, 0)
            finish = width + 1 if linewise else min(stop - line_start, width + 1)
            spans.append([begin, max(begin + 1, finish)])
        return {
            "anchor": list(doc.coordinates(self.visual_anchor)),
            "linewise": linewise,
            "spans": spans,
        }

    def _view_leader(self):
        if self.input.prefix != "leader":
            return None
        return {
            "key": self.input.leader,
            "bindings": [(key, LEADER_TITLES[name]) for key, name in self.input.bindings.items()
                         if not self.mode.startswith("visual") or name in VISUAL_LEADER_COMMANDS],
        }

    def _code_action_bounds(self):
        if self.visual_anchor is not None:
            start, end, _, _ = self._visual_bounds()
            return start, end
        row, column = self.document.coordinates(self.cursor)
        return self.cursor, self._horizontal(row, column, 1, insert=True)

    def _view_diagnostics(self, issues, top, end):
        document = self.document
        spans = [[] for _ in range(top, end)]
        for issue in issues:
            first, start = document.coordinates(issue.start)
            last, stop = document.coordinates(issue.end)
            for row in range(max(top, first), min(end, last + 1)):
                left = start if row == first else 0
                right = stop if row == last else document.line_end(row) - document.line_start(row)
                if left < right or (first == last and issue.start == issue.end):
                    spans[row - top].append([left, max(left + 1, right)])
        current = min(
            (issue for issue in issues if issue.start <= self.cursor < max(issue.start + 1, issue.end)),
            key=lambda issue: (issue.severity, issue.end - issue.start), default=None,
        )
        return spans, current.message if current is not None else ""

    def _decorate_change_rows(self, rows, issues):
        editable = (item for item in rows if "line" in item)
        for _, group in groupby(enumerate(editable), key=lambda pair: pair[1]["line"] - pair[0]):
            items = [item for _, item in group]
            start, end = items[0]["line"], items[-1]["line"] + 1
            selection = self._view_selection(start, end)
            highlights = self.highlighting.visible(self.document, start, end) if self.highlighting else None
            diagnostics, _ = self._view_diagnostics(issues, start, end)
            carets = {}
            for row, column in self._view_cursors(start, end):
                carets.setdefault(row, []).append(column)
            for index, item in enumerate(items):
                row = item["line"]
                item["text"] = self.document.line(row)
                item["highlights"] = highlights[index] if highlights is not None else []
                item["diagnostics"] = diagnostics[index]
                item["carets"] = carets.get(row, [])
                if selection is not None:
                    key = "block" if selection["blockwise"] else "selection"
                    item[key] = selection["spans"][index]

    def _view_changes(self, height, top, row, issues):
        changes = self.changes
        active = changes.focus == "editor"
        paths = self.git.listing(changes.staged)
        name = self.git.name(self._buffer.path_key) if active else changes.path
        if active and name in paths:
            changes.path = name
        if self.git.status is not None:
            changes.select(paths)
        name = name if active else changes.path
        labels, selected = changes.labels(self.git, paths, max(1, height - 1))
        diff = self._change_diff(name, staged=changes.staged, active=active)
        if diff is None:
            if name or self.git.status is None:
                placeholder = "Loading diff…"
            else:
                placeholder = "Nothing staged" if changes.staged else "No changes"
            diff = Diff([], [], False, self.git.error or placeholder)
        anchor = self.document.coordinates(self.visual_anchor)[0] if active and self.visual_anchor is not None else None
        preview = diff.view(
            height, top if active else changes.offset, line_count=self.document.line_count if active else None,
            cursor=row if active else None, anchor=anchor,
        )
        if active:
            self._decorate_change_rows(preview["rows"], issues)
        elif diff.hunks():
            changes.offset = preview["top"]
        note = diff.note or ("No text changes" if not diff.hunks() else "")
        return {
            **preview,
            "focus": changes.focus,
            "staged": changes.staged,
            "path": display_path(name) if name else "",
            "labels": labels,
            "selected": selected if paths and (not active or name in paths) else None,
            "note": note,
        }

    def view(self, top, height, changes_top=0):
        end = min(top + height, self.document.line_count)
        row, column = self.document.coordinates(self.cursor)
        issues = self.services.current_diagnostics() if self.services else []
        diagnostic_spans, diagnostic_message = self._view_diagnostics(issues, top, end)
        changes = self._view_changes(height, changes_top, row, issues) if self.changes is not None else None
        diff = self._buffer_diff() if changes is None and self.git is not None and self.picker is None else None
        return {
            "buffer": self._buffer.number,
            "buffers": [
                {
                    "number": buffer.number,
                    "path": display_path(buffer.document.path) if buffer.document.path is not None else "",
                    "dirty": buffer.document.dirty,
                }
                for buffer in self._buffers.values()
            ],
            "lines": [self.document.line(index) for index in range(top, end)],
            "line_count": self.document.line_count,
            "cursor": [row, column],
            "extra_cursors": self._view_cursors(top, end),
            "cursor_count": len(self.extra_cursors),
            "follow": self.follow_cursors,
            "selection": self._view_selection(top, end),
            "mode": self.mode,
            "recording": self.recording_register,
            "dirty": self.document.dirty,
            "path": display_path(self.document.path) if self.document.path is not None else "",
            "status": display_path(self.status or self._buffer.external_notice),
            "prompt": self.prompt + self.prompt_text if self.prompt else "",
            "closed": self.closed,
            "tab_width": self.tab_width,
            "language": self.language,
            "theme": self.theme,
            "highlights": self.highlighting.visible(self.document, top, end) if self.highlighting else [],
            "diagnostics": len(issues),
            "diagnostic_spans": diagnostic_spans,
            "diagnostic_message": diagnostic_message,
            "completion": self.services.completion_view() if self.services else None,
            "documentation": self.services.documentation_view() if self.services else None,
            "choices": [choice.title for choice in self.services.choices[:8]] if self.services else [],
            "leader": self._view_leader(),
            "picker": self.picker.view(height) if self.picker is not None else None,
            "changes": changes,
            "git_marks": diff.marks(top, end, self.document.line_count) if diff is not None and diff.hunks() else [],
        }

    def _view_cursors(self, top, end):
        positions = (self.document.coordinates(caret.position.offset) for caret in self.extra_cursors)
        return [[row, column] for row, column in sorted(positions) if top <= row < end]
