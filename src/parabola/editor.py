"""The editing session shared by the terminal and other clients."""

from bisect import bisect_left, bisect_right
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import chain, groupby, product, zip_longest
from os import X_OK, access
from os.path import commonprefix
from pathlib import Path
from shlex import split
from stat import S_ISREG
from string import ascii_lowercase
from time import monotonic

import regex

from .block import (
    Rectangle,
    cell_bounds,
    grapheme_cells,
    insertion_at,
    line_width,
    slice_cells,
)
from .changes import Changes, Diff, Repository, display_path
from .config import Config
from .display import (
    DisplayRow,
    display_cells,
    gutter_layout,
    gutter_width,
    screen_column,
    wrap_rows,
)
from .document import (
    GRAPHEME,
    Document,
    TrackedPosition,
    cell_width,
    disk_state,
    file_encoding,
)
from .documentation import Documentation, code_page
from .editing import (
    AUTO_PAIRS,
    PYTHON_CONTEXT_LINES,
    VISUAL_RANGE,
    clipboard_command,
    clipboard_text,
    delimiter_bounds,
    file_reference_at,
    integer_edit,
    leading_indent,
    line_brackets,
    match_bracket,
    parse_history_distance,
    parse_substitute,
    python_indent,
    reflow_edits,
)
from .input import (
    DELIMITERS,
    MAX_PASTE_CHARS,
    NODE_BOUNDARY_MOTIONS,
    PAGE_KEYS,
    PAIR_OBJECTS,
    SCREEN_MOTIONS,
    SUBWORD_MOTIONS,
    SYNTAX_KINDS,
    SYNTAX_MOTION_KINDS,
    SYNTAX_MOTIONS,
    SYNTAX_OBJECTS,
    TEXT_REGISTERS,
    VIEWPORT_MOTIONS,
    VISUAL_LEADER_COMMANDS,
    WORD_OBJECTS,
    Command,
    ExBinding,
    InputEngine,
    Paste,
)
from .languages import (
    LANGUAGES,
    Highlighting,
    SyntaxTree,
    configured_languages,
    detect,
    project_languages,
)
from .lsp import (
    GOTO_REQUESTS,
    LanguageWorkspaces,
    apply_changes,
    checked_changes,
    document_offset,
    ruff_save_text,
)
from .project import (
    LANGUAGE_PICKERS,
    LEADER_TITLES,
    PICKER_COMMANDS,
    Picker,
    Result,
    git_root,
    navigation_root,
)
from .review import Review
from .snippets import TRANSFORM_TIMEOUT, Tabstop, update_tabstops
from .syntax import PythonStructure, RustStructure, TreeStructure, format_subtree
from .theme import highlight_scope_at, load_theme
from .windows import (
    neighboring_pane,
    pane_regions,
    regions,
    replace_pane,
    replace_panes,
    transpose_split,
)

KEYWORD = regex.compile(r"\w")
SELECT_MATCHES_PROMPT = "Select regex: "
SPLIT_MATCHES_PROMPT = "Split regex: "
KEEP_MATCHES_PROMPT = "Keep regex: "
REMOVE_MATCHES_PROMPT = "Remove regex: "
VISUAL_REGEX_PROMPTS = {
    "select": SELECT_MATCHES_PROMPT, "split": SPLIT_MATCHES_PROMPT,
    "keep": KEEP_MATCHES_PROMPT, "remove": REMOVE_MATCHES_PROMPT,
}
EMOJI = regex.compile(r"[\p{Extended_Pictographic}\p{Regional_Indicator}]")
CHANGE_COMMANDS = {
    "insert", "append", "insert_first", "append_end", "open_above", "open_below",
    "change", "delete", "delete_char", "put", "put_before", "visual_edit",
    "indent", "unindent", "comment", "line_edit", "block_comment", "surround", "clipboard_put",
    "join", "join_visual_ranges", "replace_char", "paste_text", "adjust_number", "add_blank_lines", "change_case",
}
VISUAL_CHANGES = {
    "visual_edit", "line_edit", "block_comment", "surround", "clipboard_put", "paste_text", "adjust_number",
    "add_blank_lines", "change_case", "join_visual_ranges",
}
VISUAL_SELECTION_COMMANDS = {
    "visual_char", "visual_line", "visual_block", "visual_swap", "visual_object", "motion", "syntax_node", "select_all",
    "adjust_line_bounds",
}
LINE_EDITS = {"indent", "unindent", "comment", "block_comment"}
CURSOR_EDITS = {
    "insert", "append", "insert_first", "append_end", "change", "delete", "delete_char", "replace_char",
}
FIND_MOTIONS = {"f", "F", "t", "T", ";", ","}
PAGE_MOTIONS = set(PAGE_KEYS.values())
PARAGRAPH_MOTIONS = {"{", "}"}
# Vim's default paragraph and section macros, including two one-letter forms.
PARAGRAPH_MACROS = {
    "IP", "LP", "PP", "QP", "P ", "TP", "HP", "LI", "Pp", "Lp", "It", "pp", "lp", "ip", "bp",
    "SH", "NH", "H ", "HU", "nh", "sh",
}
WORD_START_TO_END = {"w": "e", "W": "E", "]w": "]W"}
WORD_END_MOTIONS = {*WORD_START_TO_END.values(), "[W"}
WORD_MOTIONS = {"w", "W", "b", "B", "e", "E"} | SUBWORD_MOTIONS
RELATIVE_MOTIONS = {"h", "j", "k", "l", "0", "^", "$", "|"} | WORD_MOTIONS | FIND_MOTIONS | SCREEN_MOTIONS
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


def word_runs(line, big, *, keywords_only=False, subwords=False):
    def classify(match):
        if subwords and match[0][0] == "_":
            return "separator"
        return word_class(match[0], big)

    for kind, matches in groupby(GRAPHEME.finditer(line), key=classify):
        if kind == "separator" or (keywords_only and kind != "word"):
            continue
        last = None
        for match in matches:
            if last is None:
                first = match
            elif subwords and kind == "word" and last[0][0].islower() and match[0][0].isupper():
                yield first.start(), last.end(), last.start(), False
                first = match
            last = match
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


@dataclass(frozen=True)
class MarkedSelection:
    anchor: TrackedPosition
    head: TrackedPosition
    mode: str
    revision: int
    bounds: tuple[int, int, int, int]


@dataclass(frozen=True)
class ScreenGoal:
    column: int
    width: int
    revision: int


@dataclass
class Caret:
    position: TrackedPosition
    register: Register = field(default_factory=Register)
    column: int | float | ScreenGoal | None = None
    insert_start: TrackedPosition | None = None
    insert_count: int = 1
    autoindent: str = ""
    selection: MarkedSelection | None = None


@dataclass
class VisualRange:
    start: int
    end: int
    first: int
    last: int
    linewise: bool
    primary: bool
    carets: list[Caret]


@dataclass(frozen=True)
class VisualExtent:
    mode: str
    rows: int
    cells: int
    to_eol: bool


@dataclass
class VisualSession:
    origin: int
    commands: list[Command] | None = field(default_factory=list)
    node_history: list[tuple[int, int | None, str, int | float | ScreenGoal | None]] = field(default_factory=list)
    active_range_slot: int = 0


@dataclass(frozen=True)
class LastSelection:
    anchor: tuple[TrackedPosition, int]
    cursor: tuple[TrackedPosition, int]
    extent: VisualExtent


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
    cursor: int | None = None


@dataclass
class SnippetSession:
    tabs: list[Tabstop]
    beginning: TrackedPosition
    ending: TrackedPosition
    repeat: CompletionEdit
    field: Tabstop | None = None
    selected: bool = False


@dataclass
class ChangeRepeat:
    command: Command
    extent: VisualExtent | None = None
    insert_commands: list[Command | CompletionEdit] = field(default_factory=list)
    visual_commands: tuple[Command, ...] = ()


@dataclass
class Substitution:
    document: Document
    revision: int
    origin: int
    edits: list[tuple[int, int, str]]
    index: int = 0
    accepted: list[tuple[int, int, str]] = field(default_factory=list)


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
    document: Document
    position: TrackedPosition | None = None
    goal_column: int | float | ScreenGoal | None = None
    extra_cursors: list[Caret] = field(default_factory=list)
    follow_cursors: bool = False
    previous_cursors: tuple[TrackedPosition, list[Caret]] | None = None
    anchor: TrackedPosition | None = None
    mode: str = "normal"
    visual_session: VisualSession | None = None
    visual_origin: TrackedPosition | None = None
    change_count: int = 0

    @property
    def cursor(self):
        return self.position.offset if self.position is not None else 0

    @cursor.setter
    def cursor(self, offset):
        self.position.offset = offset

    @property
    def visual_anchor(self):
        return self.anchor.offset if self.anchor is not None else None

    def release_marks(self):
        for mark in (self.position, self.anchor, self.visual_origin):
            if mark is not None:
                self.document.release(mark)


@dataclass
class Buffer:
    number: int
    document: Document
    path_key: Path | None
    external_notice: str = ""
    last_selection: LastSelection | None = None
    highlighting: Highlighting | None = None
    syntax: SyntaxTree | None = None
    departure_change_count: int = 0
    indent_style: int | None = None  # Language default, tabs (0), or spaces per level.


@dataclass(frozen=True)
class ViewAlignment:
    sequence: int
    placement: str | int
    position: TrackedPosition


@dataclass
class Pane:
    buffer: Buffer
    views: dict[int, BufferView] = field(default_factory=dict)
    alternate: int | None = None
    last_modified: tuple[int, ...] = ()
    alignments: dict[int, ViewAlignment] = field(default_factory=dict)


@dataclass
class JumpSelection:
    mode: str
    anchor: TrackedPosition | None
    origin: TrackedPosition | None
    carets: list[Caret]
    to_eol: bool
    follow_cursors: bool
    active_range_slot: int


@dataclass
class Jump:
    buffer: Buffer
    position: TrackedPosition
    byte_column: int | None
    selection: JumpSelection | None = None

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


@dataclass(frozen=True)
class WordJumpTarget:
    row: int
    start: int
    second: int
    last: int


@dataclass
class WordJump:
    revision: int
    targets: dict[str, WordJumpTarget]
    prefix: str = ""


class Editor:
    def __init__(self, document=None, config=None, *, enable_languages=False, root=None):
        self.config = config if config is not None else Config()
        self.theme = load_theme(self.config.theme, self.config.theme_directory)
        self.soft_wrap = self.config.soft_wrap
        self.inlay_hints = self.config.inlay_hints
        self.cwd = Path.cwd()
        self._previous_cwd: Path | None = None
        self._directory_stack: list[Path] = []
        self._buffers: dict[int, Buffer] = {}
        self._next_buffer = 1
        self._buffer = self._add_buffer(document if document is not None else Document())
        self._pane_id = self._layout = 1
        self._next_pane = 2
        self._panes = {1: Pane(self._buffer)}
        self._view_alignment_sequence = 0
        self._jumps: list[Jump] = []
        self._jump_index = 0
        self.word_jump: WordJump | None = None
        self.root = Path(root).resolve() if root is not None else navigation_root(self.document.path)
        self.languages = configured_languages(self.config.language_servers)
        self.project_languages = project_languages(self.root, self.languages)
        repository_root = git_root(self.root)
        self.git = Repository(repository_root) if repository_root is not None else None
        self.review = None
        self.changes = None
        self.picker = None
        self.last_picker = None
        self._picker_future = None
        self._picker_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="parabola-picker")
        self.input = InputEngine(
            self.config.leader, {key: name for name, key in self.config.picker_keys.items()}, self.config.keymaps,
        )
        self.mode = "normal"
        self.cursor = 0
        self.visual_anchor = None
        self.visual_session: VisualSession | None = None
        self.extra_cursors: list[Caret] = []
        self.follow_cursors = False
        self.cursor_insert = False
        self.previous_cursors: tuple[TrackedPosition, list[Caret]] | None = None
        self.block_replay = None
        self.block_insert = None
        self.register = Register()
        self.named_registers: dict[str, Register] = {}
        self.prompt = ""
        self.prompt_text = ""
        self.substitution: Substitution | None = None
        self.status = ""
        self.closed = False
        self.search_pattern = ""
        self.search_forward = True
        self.last_find = None
        self.goal_column = None
        self.viewport_size = None
        self.viewport_left = 0
        self._viewport_cursor = None
        self.insert_start = 0
        self.insert_count = 1
        self.insert_linewise = False
        self.autoindent = ""
        self.last_change = None
        self.insert_repeat = None
        self.snippet: SnippetSession | None = None
        self.macros: dict[str, tuple[str | Paste | ExBinding, ...]] = {}
        self.recording_register = ""
        self.recorded_keys: list[str | Paste | ExBinding] = []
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
        if document.path is not None:
            document.path = self.cwd / Path(document.path)
            if path_key is None:
                path_key = document.path.resolve()
        number = self._next_buffer
        self._next_buffer += 1
        buffer = Buffer(number, document, path_key)
        self._buffers[number] = buffer
        return buffer

    def languages_for(self, path):
        if path is not None and path.is_relative_to(self.root):
            return self.project_languages
        return self.languages

    def _detect_language(self, buffer):
        return detect(buffer.document.path, buffer.document.line(0), self.languages_for(buffer.path_key))

    def _setup_language(self):
        self._subtree_popup: Documentation | None = None
        self.language = self._detect_language(self._buffer)
        if self.language == "python":
            self.structure = PythonStructure(self.document)
        elif self.language == "rust":
            self.structure = RustStructure(self.document, self._buffer_syntax(self._buffer, self.language))
        elif self.language is not None:
            self.structure = TreeStructure(self.document, self._buffer_syntax(self._buffer, self.language))
        else:
            self.structure = None
        if not self.enable_languages:
            return
        self._attach_language(self._buffer)
        self.highlighting = self._buffer_highlighting(self._buffer, self.language)
        self.services = self.workspaces.documents.get(self._buffer.number)

    @staticmethod
    def _buffer_syntax(buffer, language):
        if buffer.syntax is None or buffer.syntax.name != language:
            buffer.syntax = SyntaxTree(language)
        return buffer.syntax

    def _buffer_highlighting(self, buffer, language):
        if not self.enable_languages or language is None:
            return None
        if buffer.highlighting is None or buffer.highlighting.name != language:
            syntax = None if language == "python" else self._buffer_syntax(buffer, language)
            buffer.highlighting = Highlighting(language, syntax=syntax)
        return buffer.highlighting

    def _attach_language(self, buffer):
        if not self.enable_languages or buffer.path_key is None:
            return
        language = self._detect_language(buffer)
        services = self.workspaces.documents.get(buffer.number)
        if services is not None and services.language != language:
            self.workspaces.detach(buffer.number)
            services = None
        if services is None and language is not None:
            self.workspaces.attach(buffer, language)

    def open_path(self, path, *, activate=True, must_exist=False, encoding=None):
        path = self.cwd / Path(path).expanduser()
        path_key = path.resolve()
        buffer = next((buffer for buffer in self._buffers.values() if buffer.path_key == path_key), None)
        if buffer is None:
            document = Document.open(path, must_exist=must_exist, encoding="utf-8" if encoding is None else encoding)
            buffer = self._add_buffer(document, path_key)
        elif encoding is not None:
            if buffer.document.dirty:
                raise ValueError(f"No write since last change in {path}")
            self._reload(buffer, encoding=encoding)
        if activate and buffer is not self._buffer:
            self._activate_buffer(buffer)
        else:
            self._check_external(buffer)
            self._attach_language(buffer)
        return buffer

    def _activate_buffer(self, target, *, remember_modified=True):
        if target is self._buffer:
            return
        pane = self._panes[self._pane_id]
        current = self._buffer
        self._suspend_view()
        self._check_external(target)
        if remember_modified and current.document.change_count != current.departure_change_count:
            current.departure_change_count = current.document.change_count
            if pane.last_modified[:1] != (current.number,):
                pane.last_modified = (current.number, *pane.last_modified[:1])
        pane.buffer, pane.alternate = target, current.number
        self._restore_view(pane)

    def _suspend_view(self):
        self.word_jump = None
        if self.picker is not None and self.picker.kind in LANGUAGE_PICKERS:
            self.picker.close()
            self.picker = None
        if self.mode == "insert":
            self._run(Command("finish_insert"))
        document = self.document
        anchor = document.track(self.visual_anchor, undoable=True) if self.visual_anchor is not None else None
        origin = (document.track(self.visual_session.origin, undoable=True)
                  if self.visual_session is not None else None)
        self._panes[self._pane_id].views[self._buffer.number] = BufferView(
            document, document.track(self.cursor, undoable=True), self.goal_column, self.extra_cursors,
            self.follow_cursors, self.previous_cursors, anchor, self.mode, self.visual_session, origin,
            document.change_count,
        )
        if self.services is not None:
            self.services.activation += 1
            self.services.choices = []
            self.services.completion = None
            self.services.documentation = None
    def _restore_view(self, pane):
        self._buffer = pane.buffer
        view = pane.views.pop(self._buffer.number, None)
        self.cursor = 0
        self.visual_anchor = self.visual_session = self.goal_column = self.previous_cursors = None
        self.extra_cursors = []
        self.follow_cursors = False
        self.mode = "normal"
        if view is not None:
            self.mode = view.mode
            self.cursor = self._normal_position(view.cursor) if self.mode == "normal" else view.cursor
            self.goal_column = view.goal_column
            self.extra_cursors, self.previous_cursors = view.extra_cursors, view.previous_cursors
            self.follow_cursors = view.follow_cursors
            self.visual_anchor, self.visual_session = view.visual_anchor, view.visual_session
            if self.visual_session is not None:
                self.visual_session.origin = view.visual_origin.offset
                if view.change_count != self.document.change_count:
                    self.visual_session.node_history.clear()
                    self.visual_session.commands = None
            view.release_marks()
        self.cursor_insert = False
        self.block_replay = None
        self.block_insert = None
        self.insert_repeat = None
        self.input.reset()
        self.prompt = ""
        self.substitution = None
        if self.playback is not None:
            self.playback.group(self.document)
        self._setup_language()

    def _saved_views(self, number):
        for pane in self._panes.values():
            if number in pane.views:
                yield pane.views[number]

    def _release_view(self, view):
        view.release_marks()
        self._release_buffer_carets(view.document, view.extra_cursors)
        if view.previous_cursors is not None:
            position, carets = view.previous_cursors
            view.document.release(position)
            self._release_buffer_carets(view.document, carets)

    @property
    def active_review(self):
        return self.review if self.review is not None and self.review.active else None

    @property
    def reviewing(self):
        return self.active_review is not None

    def pane_layout(self):
        return {
            "active": self._pane_id,
            "layout": self._layout,
            "panes": [(number, pane.buffer.number) for number, pane in self._panes.items()],
            "overlay": self.changes is not None or self.picker is not None or self.reviewing,
            **({"review": True} if self.reviewing else {}),
            **({"review_minimal": True} if self.active_review and self.active_review.minimal else {}),
        }

    def _pane_boxes(self):
        # With this extent every possible bisection has exact integral boundaries.
        size = 1 << len(self._panes)
        return {pane: (row, column, height, width)
                for pane, row, column, height, width in regions(self._layout, size, size)}

    def _focus_pane(self, number):
        if number == self._pane_id:
            return
        self._suspend_view()
        self.changes = None
        self._pane_id = number
        self._restore_view(self._panes[number])

    def _split_pane(self, axis, buffer):
        source = self._panes[self._pane_id]
        number = self._next_pane
        self._next_pane += 1
        self._panes[number] = Pane(buffer)
        self._layout = replace_pane(self._layout, self._pane_id, (axis, self._pane_id, number))
        self._focus_pane(number)
        if buffer is source.buffer:
            self.cursor = self._normal_position(source.views[buffer.number].cursor)

    def _file_buffer_at_cursor(self):
        doc = self.document
        row, column = doc.coordinates(self.cursor)
        reference = file_reference_at(doc.line(row), column)
        if reference is None:
            self._stop_playback("No file path under cursor")
            return None
        base = doc.path.parent if doc.path is not None else self.root
        quoted = reference.startswith(("'", '"', "`"))
        try:
            path = Path(reference[1:-1]).expanduser() if reference.startswith("`") else self._command_path(reference)
            path = base / path
            try:
                return self.open_path(path, activate=False, must_exist=True)
            except FileNotFoundError:
                # Prefer literal names, then try a bare path without trailing prose punctuation.
                name = path.name.rstrip(".:")
                if quoted or not name or name == path.name:
                    raise
                return self.open_path(path.with_name(name), activate=False, must_exist=True)
        except (OSError, RuntimeError, ValueError) as error:
            self._stop_playback(str(error))
            return None

    def _open_file_at_cursor(self, command):
        buffer = self._file_buffer_at_cursor()
        if buffer is not None and buffer is not self._buffer:
            self._record_jump(self._buffer, self.cursor)
            self._activate_buffer(buffer)

    def _drop_pane(self, number):
        pane = self._panes.pop(number)
        for view in pane.views.values():
            self._release_view(view)
        for buffer, alignment in pane.alignments.items():
            self._buffers[buffer].document.release(alignment.position)

    def _close_pane(self):
        if len(self._panes) == 1:
            raise ValueError("Cannot close the last window (use :q to quit)")
        current = self._pane_id
        order = list(self._pane_boxes())
        index = order.index(current)
        self._focus_pane(order[index - 1 if index else 1])
        self._layout = replace_pane(self._layout, current, None)
        self._drop_pane(current)

    def _only_pane(self):
        for number in tuple(self._panes):
            if number != self._pane_id:
                self._drop_pane(number)
        self._layout = self._pane_id

    def _window_command(self, command):
        action = command.text
        if action == "transpose":
            self._layout = transpose_split(self._layout, self._pane_id)
        elif action.startswith("file-"):
            buffer = self._file_buffer_at_cursor()
            if buffer is not None:
                self._split_pane(action.removeprefix("file-"), buffer)
        elif action.startswith("swap-"):
            current = self._pane_id
            neighbor = neighboring_pane(self._pane_boxes(), current, action.removeprefix("swap-"))
            if neighbor != current:
                self._layout = replace_panes(self._layout, {current: neighbor, neighbor: current})
        elif action in {"left", "down", "up", "right", "next", "previous"}:
            boxes = self._pane_boxes()
            if action in {"next", "previous"}:
                order = list(boxes)
                index = order.index(self._pane_id) + (1 if action == "next" else -1)
                target = order[index % len(order)]
            else:
                target = neighboring_pane(boxes, self._pane_id, action)
            self._focus_pane(target)
        else:
            self.execute(action)

    def _relative_buffer(self, step):
        numbers = list(self._buffers)
        index = (numbers.index(self._buffer.number) + step) % len(numbers)
        return self._buffers[numbers[index]]

    def _delete_buffer(self, force):
        buffer = self._buffer
        if not force and buffer.document.dirty:
            raise ValueError("No write since last change (use :bd! to discard this buffer)")
        target = self._add_buffer(Document()) if len(self._buffers) == 1 else self._relative_buffer(1)
        self._activate_buffer(target, remember_modified=False)
        self._drop_buffer(buffer)

    def _close_buffers(self, *, keep):
        closing = [buffer for buffer in self._buffers.values() if buffer.number not in keep]
        dirty = [str(buffer.document.path or "[No Name]") for buffer in closing if buffer.document.dirty]
        if dirty:
            raise ValueError(f"No write since last change in: {', '.join(dirty)}")
        if not closing:
            self.status = "No other buffers to close"
            return
        if not keep:
            self.changes = None
            self._activate_buffer(self._add_buffer(Document()), remember_modified=False)
        for buffer in closing:
            self._drop_buffer(buffer)
        if self.picker is not None and self.picker.kind in {"pick-buffer", "jumplist"}:
            self.picker.refresh()
        qualifier = "other " if keep else ""
        self.status = f"Closed {len(closing)} {qualifier}{'buffer' if len(closing) == 1 else 'buffers'}"

    def _drop_buffer(self, buffer):
        del self._buffers[buffer.number]
        for index in reversed(range(len(self._jumps))):
            if self._jumps[index].buffer is buffer:
                self._remove_jump(index)
        self.workspaces.detach(buffer.number)
        self._forget_selection(buffer)
        for pane in self._panes.values():
            self._clear_view_alignment(pane, buffer)
            if pane.buffer is buffer:
                pane.buffer = self._buffer
            if pane.alternate == buffer.number:
                pane.alternate = None
            pane.last_modified = tuple(number for number in pane.last_modified if number != buffer.number)
            view = pane.views.pop(buffer.number, None)
            if view is not None:
                self._release_view(view)

    @staticmethod
    def _release_buffer_carets(document, carets):
        for caret in carets:
            document.release(caret.position)
            if caret.insert_start is not None:
                document.release(caret.insert_start)
            Editor._release_marked_selection(document, caret)

    @staticmethod
    def _release_marked_selection(document, caret):
        if caret.selection is not None:
            document.release(caret.selection.anchor)
            document.release(caret.selection.head)
            caret.selection = None

    def close(self):
        self._close_snippet()
        if self.picker is not None:
            self.picker.close()
        if self.review is not None:
            self.review.close()
        self._picker_worker.shutdown(wait=False, cancel_futures=True)
        if self.git is not None:
            self.git.close()
        self.workspaces.close()

    def poll(self):
        self._flush_mapping()
        if self.closed:
            return
        if review := self.active_review:
            review.poll()
        now = monotonic()
        if now >= self._disk_poll:
            self._disk_poll = now + 0.25
            for buffer in self._buffers.values():
                self._check_external(buffer)
        if self.picker is not None:
            self.picker.poll()
        if self.git is not None and (self.changes is not None
                                     or any(self.git.name(pane.buffer.path_key) for pane in self._panes.values())
                                     or (self.picker is not None and self.picker.kind == "files")):
            self._poll_git()
        if self.changes is not None and self.changes.opening and self.picker is None and not self.prompt:
            self.changes.select(self.git.listing(False))
            if self.changes.opening:
                self._edit_change()
        self.workspaces.poll()
        if self.inlay_hints:
            for number in {pane.buffer.number for pane in self._panes.values()}:
                services = self.workspaces.documents.get(number)
                if services is not None:
                    services.poll_inlay_hints(now)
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

    def _reload(self, buffer, *, encoding=None):
        old = buffer.document
        if old.path is None:
            raise ValueError("no file name")
        document = Document.open(old.path, must_exist=True, encoding=old.encoding if encoding is None else encoding)
        active = buffer is self._buffer
        if active and self.mode == "insert":
            self._run(Command("finish_insert"))
        for pane in self._panes.values():
            self._clear_view_alignment(pane, buffer)
            view = pane.views.pop(buffer.number, None)
            if view is not None:
                row, column = old.coordinates(view.cursor)
                cursor = document.offset(min(row, document.line_count - 1), column)
                self._release_view(view)
                pane.views[buffer.number] = BufferView(document, document.track(cursor, undoable=True))
        for jump in self._jumps:
            if jump.buffer is buffer:
                self._remap_jump(jump, document)
        self._forget_selection(buffer)
        buffer.document = document
        buffer.departure_change_count = document.change_count
        buffer.external_notice = ""
        buffer.highlighting = None
        buffer.syntax = None
        if active:
            self.word_jump = None
            row, column = old.coordinates(self.cursor)
            cursor = document.offset(min(row, document.line_count - 1), column)
            self._release_buffer_carets(old, self.extra_cursors)
            if self.previous_cursors is not None:
                position, carets = self.previous_cursors
                old.release(position)
                self._release_buffer_carets(old, carets)
            self.substitution = None
            self.cursor = self._normal_position(cursor)
            self.goal_column = self.visual_anchor = self.previous_cursors = None
            self.visual_session = None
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

    def _reload_all(self):
        reloaded = 0
        failures = []
        for buffer in self._buffers.values():
            path = buffer.document.path
            if path is None:
                continue
            try:
                self._reload(buffer)
            except (OSError, ValueError) as error:
                failures.append(f"{path}: {error}")
            else:
                reloaded += 1
        if not reloaded and not failures:
            self.status = "No file-backed buffers to reload"
            return
        summary = f"Reloaded {reloaded} {'buffer' if reloaded == 1 else 'buffers'}"
        if failures:
            self._stop_playback(f"{summary}; could not reload: {'; '.join(failures)}")
        else:
            self.status = summary

    @property
    def tab_width(self):
        return self.languages_for(self._buffer.path_key)[self.language].tab_width if self.language else 8

    @staticmethod
    def _indent_for(buffer, defaults):
        if buffer.indent_style is not None:
            return buffer.indent_style
        if defaults is None:
            return 0
        return defaults.tab_width if defaults.indent_style is None else defaults.indent_style

    @property
    def indent_style(self):
        return self._indent_for(self._buffer, self.languages_for(self._buffer.path_key).get(self.language))

    def feed(self, key, *, viewport_size=None, viewport_cursor_row=None, viewport_left=0):
        if not isinstance(key, Paste):
            self.viewport_size = viewport_size
            self.viewport_left = viewport_left
            self._viewport_cursor = (
                (self._pane_id, self._buffer.number, viewport_cursor_row) if viewport_cursor_row is not None else None
            )
        self._flush_mapping(force=isinstance(key, Paste))
        self._feed_user_keys((key,))

    def paste(self, text):
        self.feed(Paste(text))

    def _feed_user_keys(self, keys):
        pending = deque(keys)
        while pending and not self.closed:
            remaining = self._feed(pending.popleft(), typed=True, remap=True)
            if remaining:
                pending.extendleft(reversed(remaining))

    def _flush_mapping(self, *, force=False):
        while self.input.mapping_keys and not self.closed:
            mapped = self.input.flush_mapping(self.mode, monotonic(), force=force)
            if mapped is None:
                return
            action, remaining = mapped
            self._apply_mapping(action)
            self._feed_user_keys(remaining)
            if not force:
                return

    def _apply_mapping(self, action):
        if isinstance(action, ExBinding):
            self._feed(action, typed=True)
        elif action is not None:
            for key in action:
                self._feed(key, typed=True)

    def _receive_paste(self, text):
        if len(text) > MAX_PASTE_CHARS:
            self._stop_playback(f"Paste exceeds the {MAX_PASTE_CHARS:,}-character limit")
            return
        if not text:
            return
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if self.picker is not None:
            self.picker.append_query(text.replace("\n", " "))
        elif self.prompt:
            self.prompt_text += text.replace("\n", " ")
        elif self.changes is None or self.changes.focus == "editor":
            self.input.reset()
            if self.services is not None:
                self.services.completion = None
                self.services.documentation = None
            doc = self.document
            isolate = (self.mode == "insert" and self.block_insert is None
                       and self.snippet is None and self.insert_count == 1)
            if (isolate and self.insert_repeat is not None
                    and self.insert_repeat.command.name in {"insert", "append", "insert_first", "append_end"}):
                doc.commit(self._normal_position(self.cursor))
                doc.begin(self.cursor)
            self._run(Command("paste_text", text=text))
            if isolate:
                doc.commit(self._normal_position(self.cursor))
                doc.begin(self.cursor)
                self.insert_start = self.cursor
                self.insert_linewise = False
                if self.cursor_insert:
                    for caret in self.extra_cursors:
                        if caret.insert_start is not None:
                            caret.insert_start.offset = caret.position.offset

    def _paste_text(self, command):
        source = Register(self._normalize_register_text(command.text))
        if self.mode == "insert":
            self._type(source.text)
        elif self.visual_anchor is not None:
            self._visual_edit(replace(command, text="put_keep_register"), source=source)
        else:
            self._paste(1, False, source)

    def _feed(self, key, *, typed, remap=False):
        if self.closed:
            return
        self.status = ""
        if review := self.active_review:
            try:
                review.feed(key)
            except (OSError, ValueError, RuntimeError) as error:
                review.message = str(error)
            return
        popup = self._active_subtree_popup()
        if typed and popup is not None and popup.scroll_key(key):
            return
        self._subtree_popup = None
        if typed and popup is not None and key == "<Esc>":
            return
        if self.word_jump is not None and not isinstance(key, ExBinding):
            if typed and self.recording_register and isinstance(key, str):
                self.recorded_keys.append(key)
            self._word_jump_key(key)
            return
        if isinstance(key, ExBinding):
            self.input.reset()
            if typed and self.recording_register:
                self.recorded_keys.append(key)
            self.execute(key.text)
            return
        if self.substitution is not None:
            if isinstance(key, Paste):
                self._show_substitution_match()
            else:
                if typed and self.recording_register:
                    self.recorded_keys.append(key)
                self._confirm_substitution(key)
            return
        if isinstance(key, Paste):
            if typed and self.recording_register and len(key.text) <= MAX_PASTE_CHARS:
                self.recorded_keys.append(key)
            self._receive_paste(key.text)
            return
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
        if remap and self.input.keymaps:
            mapped = self.input.map_key(key, self.mode, monotonic())
            if mapped is not None:
                action, remaining = mapped
                self._apply_mapping(action)
                return remaining
        if self.snippet is not None and not self.input.prefix and key in {"<Tab>", "<S-Tab>"}:
            self._snippet_tab(backward=key == "<S-Tab>")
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
        if command.name == "insert_undo_checkpoint":
            self.document.checkpoint(self._insert_redo_cursor(), self.cursor)
            return
        if command.name == "insert_register":
            try:
                source = self._read_register(command.register)
            except ValueError as error:
                self._stop_playback(str(error))
                return
            if not source.text:
                return
            command = Command("paste_text", text=source.text)
        if self.snippet is not None:
            if (command.name in {"insert_text", "paste_text", "backspace", "forward_delete", "newline"}
                    and self._edit_snippet(command)):
                return
            if command.name == "insert_motion" and self._move_within_snippet(command):
                return
            self._close_snippet()
        repeat = None
        before = self.document.change_count
        inserting = self.mode == "insert"
        if remember and not inserting and command.name in CHANGE_COMMANDS:
            extent = self._visual_extent() if self.visual_anchor is not None and command.name in VISUAL_CHANGES else None
            selection = self.visual_session.commands if extent is not None else None
            repeat = ChangeRepeat(command, extent, visual_commands=tuple(selection or ()))

        keeps_visual_column = self.visual_anchor is not None and command.name in {
            "visual_char", "visual_line", "visual_block", "visual_swap", "visual_exit", "clipboard_yank",
            "reselect", "prompt", "syntax_node", "mark_visual_range", "visual_regex_prompt", "split_visual_lines",
            "merge_visual_ranges", "collapse_visual_ranges", "keep_primary_selection", "trim_visual_ranges",
            "activate_visual_range", "align_visual_ranges", "rotate_selection_contents", "adjust_line_bounds",
            "copy_visual_ranges", "jump_older", "jump_newer", "search_selection", "add_search_match",
        } | VISUAL_CHANGES
        if (command.motion not in {"j", "k", "gg", "G", "next_line"} | SCREEN_MOTIONS | PAGE_MOTIONS
                and command.name not in {"align_view", "scroll_view", "leader_command", "window_command", "start_word_jump",
                                         "open_file_at_cursor", "save_selection"}
                and not keeps_visual_column):
            self.goal_column = None
        before_cursor = self.cursor
        if self._should_cascade(command):
            self._cascade(command)
        else:
            getattr(self, "_" + command.name)(command)

        session = self.visual_session
        if session is not None and command.name in VISUAL_SELECTION_COMMANDS - {"syntax_node"}:
            session.node_history.clear()
        if not remember:
            return
        if session is not None and session.commands is not None:
            if command.name in VISUAL_SELECTION_COMMANDS:
                if not self._blocked_visual_motion(command, before_cursor):
                    session.commands.append(command)
            elif command.name in {"prompt", "next_search", "previous_search"}:
                # Search input is handled by the prompt, outside modal command replay.
                session.commands = None
        if inserting:
            self._remember_insert(command)
        elif repeat is not None:
            if self.mode == "insert":
                self.insert_repeat = repeat
            elif before != self.document.change_count:
                self.last_change = repeat

    def _remember_insert(self, command):
        if self.insert_repeat is None:
            self.insert_repeat = ChangeRepeat(Command("insert"))
        self.insert_repeat.insert_commands.append(command)
        if command.name == "finish_insert":
            self.last_change, self.insert_repeat = self.insert_repeat, None

    def _blocked_visual_motion(self, command, before):
        return (command.name == "motion"
                and command.motion in (
                     {"h", "j", "k", "l"} | SYNTAX_MOTIONS | NODE_BOUNDARY_MOTIONS | SCREEN_MOTIONS | PARAGRAPH_MOTIONS
                    | PAGE_MOTIONS | VIEWPORT_MOTIONS
                )
                and self.cursor == before)

    def _repeat_change(self, command):
        repeat = self.last_change
        if repeat is None:
            return
        if repeat.visual_commands:
            if command.counted:
                first, *rest = repeat.visual_commands
                repeat.visual_commands = (replace(first, count=command.count, counted=True), *rest)
            for selection_command in repeat.visual_commands:
                before = self.cursor
                self._run(selection_command, remember=False)
                if self._blocked_visual_motion(selection_command, before):
                    self._visual_exit(None)
                    return
        elif repeat.extent is not None:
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
                        self._apply_insert_changes([(start, end, insert_command.text)])
                        if insert_command.cursor is not None:
                            self.cursor = start + insert_command.cursor
                elif insert_command.name == "insert_motion":
                    with self.document.defer_commit():
                        self._run(insert_command, remember=False)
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

    def _revert_hunk(self):
        if self.changes and self.changes.focus != "editor":
            raise ValueError("Enter the editable diff first")
        diff = self._buffer_diff() if self.git else None
        if not diff or not diff.editable or self.document.pending:
            raise ValueError("No editable diff available")
        if self.document.text + self.document.final_ending != "".join(diff.after):
            raise ValueError("Buffer differs from the current diff")
        row = self.document.coordinates(self.cursor)[0]
        number = diff.hunk_at(row, self.document.line_count)
        self._apply_buffer_text(self._buffer, diff.reverted(number), include_ending=True)
        self.status = f"Reverted hunk {number} in buffer · u to undo"

    def _jump_hunk(self, command):
        diff = self._buffer_diff() if self.git is not None else None
        hunks = diff.hunks(self.document.line_count) if diff is not None else []
        if not hunks:
            self.status = "No changes in this file" if diff is not None else "No diff available"
            return
        backward = command.text[0] == "["
        if command.text[1] == "G":
            index = 0 if backward else len(hunks) - 1
        else:
            row = self.document.coordinates(self.cursor)[0]
            index = (bisect_left(hunks, row) - command.count if backward
                     else bisect_right(hunks, row) + command.count - 1)
            if not 0 <= index < len(hunks):
                self.status = "No earlier hunk" if backward else "No later hunk"
                return
        target = self.document.line_start(hunks[index])
        if target != self.cursor:
            self._record_jump(self._buffer, self.cursor, precise=True)
            self.cursor = target
            self.goal_column = None

    def _jump_diagnostic(self, command):
        issues = self.services.current_diagnostics() if self.services is not None else []
        positions = sorted({self._normal_position(issue.start) for issue in issues})
        if not positions:
            self.status = "No diagnostics in this buffer"
            return
        backward = command.text[0] == "["
        if command.text[1] == "D":
            target = positions[0 if backward else -1]
        else:
            index = (bisect_left(positions, self.cursor) - command.count if backward
                     else bisect_right(positions, self.cursor) + command.count - 1)
            if not 0 <= index < len(positions):
                self.status = "No earlier diagnostic" if backward else "No later diagnostic"
                return
            target = positions[index]
        if target != self.cursor:
            self._record_jump(self._buffer, self.cursor, precise=True)
            self.cursor = target

    def _yank_diagnostic(self, argument):
        name = self._text_register_name(argument) if argument else "+"
        issues = self.services.current_diagnostics() if self.services is not None else []
        if self.mode == "visual-block":
            doc = self.document
            spans = []
            for row, item in self._block_slices(self._block_rectangle()):
                if item.start < item.end:
                    offset = doc.line_start(row)
                    spans.append((offset + item.start, offset + item.end))
        else:
            spans = [self._code_action_bounds()]
        messages = [
            issue.item["message"] for issue in issues
            if any(start == issue.start or (start < issue.end and issue.start < end) for start, end in spans)
        ]
        if not messages:
            raise ValueError("No diagnostics under the cursor or active Visual range")
        self._write_text_register(name, "\n".join(messages))
        noun = "diagnostic" if len(messages) == 1 else "diagnostics"
        self.status = f"Yanked {len(messages)} {noun} to register {name}"

    def _release_caret(self, caret):
        self._release_buffer_carets(self.document, (caret,))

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
            return self.cursor_insert and command.name not in {"insert_indent", "insert_outdent"}
        if self.mode != "normal":
            return False
        if command.name == "motion":
            return self.follow_cursors and command.motion in RELATIVE_MOTIONS
        return command.name in CURSOR_EDITS

    def _store_caret(self, caret, mode):
        caret.position.offset = self.cursor
        caret.register, caret.column = self.register, self.goal_column
        caret.insert_count = self.insert_count
        caret.autoindent = self.autoindent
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
        self.autoindent = caret.autoindent

    def _merge_carets(self, cursor, *, keep=None):
        survivors = [] if keep is None else [keep]
        seen = {cursor}
        for caret in self.extra_cursors:
            if caret is keep:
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
        if command.motion in SYNTAX_OBJECTS:
            others = self._distinct_syntax_carets(command, primary, others)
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
                if mode == "insert" and caret.insert_start is None:
                    continue
                self.mode = mode
                self._load_caret(caret)
                if command.motion not in {"j", "k"} | SCREEN_MOTIONS:
                    self.goal_column = None
                if moving_insert:
                    self.cursor = self._motion_target(command, insert=True)
                    self.insert_start, self.insert_count = self.cursor, 1
                    self.autoindent = ""
                else:
                    local = command
                    if caret is not primary and command.register.isalpha():
                        local = replace(command, register="")
                    getattr(self, "_" + command.name)(local)
                self._store_caret(caret, self.mode)
                if caret is primary:
                    primary_mode = self.mode
                    if command.name == "change" and primary_mode != "insert":
                        break

        self.mode = primary_mode
        self.cursor_insert = self.mode == "insert"
        self._load_caret(primary)
        self._merge_carets(primary.position.offset, keep=primary if marked else None)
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
        self.word_jump = None
        self._subtree_popup = None
        original = command.lstrip()
        command = command.strip()
        if not command:
            return
        if command in {VISUAL_RANGE + name for name in (
            "select-references", "save-selection", "jumplist", "search-selection", "search-word-bounded",
            "yank-active-to-clipboard", "character-info", "char", "show-clipboard-provider",
            "tree-sitter-highlight-name", "tree-sitter-scopes", "tree-sitter-layers", "tree-sitter-subtree", "ts-subtree",
            "show-directory", "pwd", "show-directory-stack",
        )}:
            command = command.removeprefix(VISUAL_RANGE)
        name, *arguments = command.split(maxsplit=1)
        try:
            if name in {
                "review", "reviews", "review-files", "review-focus", "review-checkpoint", "review-since",
                "review-scope", "review-refresh", "review-commits", "review-commit", "review-history",
                "review-list", "review-watch", "review-export", "review-preview", "review-note",
                "review-revert-hunk", "review-undo", "review-stage", "review-summary",
            }:
                self._open_review(name, arguments[0] if arguments else "")
                return
            if command == "revert-hunk":
                if self.active_review:
                    self.active_review.revert_hunk()
                else:
                    self._revert_hunk()
                return
            if review := self.active_review:
                if review.execute(command):
                    return
                if command in {"q", "quit", "close"}:
                    review.leave()
                elif command in {"qa", "qa!", "qall", "qall!"}:
                    review.leave()
                    self._quit(force=command.endswith("!"))
                elif command == "changes":
                    review.leave()
                    self._open_changes()
                else:
                    review.message = "Press q to leave Review before running editor commands"
                return
            substitute = parse_substitute(original)
            if substitute is not None:
                self._substitute(substitute)
            elif command in {"q", "q!", "quit", "quit!"}:
                self._quit_window(force=command.endswith("!"))
            elif command in {"qa", "qa!", "qall", "qall!"}:
                self._quit(force=command.endswith("!"))
            elif command in {"w", "w!", "write", "write!", "wq", "wq!", "x", "x!"}:
                self._write_buffer(self._buffer, force=command.endswith("!"))
                if command.rstrip("!") in {"wq", "x"}:
                    self._quit_window()
            elif name.removeprefix(VISUAL_RANGE) in {"write-buffer-close", "wbc"}:
                self._write_and_close_buffer(arguments[0] if arguments else "")
            elif command == "update":
                if self.document.dirty:
                    self._write_buffer(self._buffer)
                else:
                    self.status = "No changes to write"
            elif command in {"wa", "wall", "wqa"}:
                for buffer in list(self._buffers.values()):
                    if buffer.document.dirty:
                        self._write_buffer(buffer)
                if command == "wqa":
                    self._quit()
            elif name in {"sp", "split", "vs", "vsplit"}:
                buffer = self.open_path(self._command_path(arguments[0]), activate=False) if arguments else self._buffer
                self._split_pane("vertical" if name in {"vs", "vsplit"} else "horizontal", buffer)
            elif (scratch_split := name.removeprefix(VISUAL_RANGE)) in {"hsplit-new", "hnew", "vsplit-new", "vnew"}:
                if arguments:
                    raise ValueError(f"Usage: :{scratch_split}")
                axis = "vertical" if scratch_split.startswith("v") else "horizontal"
                self._split_pane(axis, self._add_buffer(Document()))
            elif command in {"clo", "close"}:
                self._close_pane()
            elif command in {"on", "only"}:
                self._only_pane()
            elif command == "windows":
                self.input.prefix = "windows"
            elif self._buffer_command(command):
                return
            elif name in {"theme", "colorscheme"}:
                theme = load_theme(arguments[0], self.config.theme_directory) if arguments else self.theme
                self._apply_theme(theme)
            elif command in {"wrap", "nowrap"}:
                self.soft_wrap = command == "wrap"
                if isinstance(self.goal_column, ScreenGoal):
                    self.goal_column = None
                self.status = "Soft wrap enabled" if self.soft_wrap else "Soft wrap disabled"
            elif command == "inlay-hints":
                self.inlay_hints = not self.inlay_hints
                if not self.inlay_hints:
                    for services in self.workspaces.documents.values():
                        services.cancel_inlay_hints()
                self.status = "Inlay hints enabled" if self.inlay_hints else "Inlay hints disabled"
            elif command in PICKER_COMMANDS or command == "themes":
                self._picker(Command("picker", text=command))
            elif command == "last-picker":
                if self.last_picker is None:
                    self.status = "No previous picker"
                else:
                    self._picker(Command("picker", text=self.last_picker.kind), state=self.last_picker)
            elif command == "changes":
                self._open_changes()
            elif command == "hover":
                if self.services is None:
                    self.status = "No language server configured for this file"
                else:
                    self.services.schedule_documentation("hover")
            elif command == "jump-back":
                self._jump_older(Command("jump_older"))
            elif command == "save-selection":
                self._save_selection(None)
            elif command == "yank-active-to-clipboard":
                self._yank_active_to_clipboard()
            elif command == "show-clipboard-provider":
                self._show_clipboard_provider()
            elif command in {"show-directory", "pwd"}:
                self.status = f"Current working directory is {self.cwd}"
            elif command == "show-directory-stack":
                directories = reversed(self._directory_stack)
                self.status = " ".join(str(path) for path in directories) or "Directory stack is empty"
            elif name.removeprefix(VISUAL_RANGE) in {"change-current-directory", "cd"}:
                self._change_current_directory(arguments[0] if arguments else "")
            elif name.removeprefix(VISUAL_RANGE) in {"push-directory", "pushd"}:
                self._push_directory(arguments[0] if arguments else "")
            elif name.removeprefix(VISUAL_RANGE) in {"pop-directory", "popd"}:
                if arguments:
                    raise ValueError("Usage: :pop-directory")
                self._pop_directory()
            elif (yank_command := name.removeprefix(VISUAL_RANGE)) in {"yank-join", "clipboard-yank-join"}:
                self._yank_join(yank_command, arguments[0] if arguments else "")
            elif name.removeprefix(VISUAL_RANGE) == "clear-register":
                self._clear_register(arguments[0] if arguments else "")
            elif name.removeprefix(VISUAL_RANGE) == "set-register":
                self._set_register(original[len(name):])
            elif name.removeprefix(VISUAL_RANGE) == "yank-diagnostic":
                self._yank_diagnostic(arguments[0] if arguments else "")
            elif name.removeprefix(VISUAL_RANGE) == "sort":
                self._sort_visual_ranges(arguments[0] if arguments else "")
            elif name.removeprefix(VISUAL_RANGE) == "reflow":
                self._reflow(arguments[0] if arguments else "")
            elif command == "search-selection":
                self._search_selection(Command("search_selection"))
            elif command == "search-word-bounded":
                self._bound_search_pattern()
            elif command in {"character-info", "char"}:
                self._character_info()
            elif command == "tree-sitter-highlight-name":
                self._tree_sitter_highlight_name()
            elif command == "tree-sitter-scopes":
                self._tree_sitter_scopes()
            elif command == "tree-sitter-layers":
                self._tree_sitter_layers()
            elif command in {"tree-sitter-subtree", "ts-subtree"}:
                self._tree_sitter_subtree()
            elif name in {"line-ending", VISUAL_RANGE + "line-ending"}:
                self._line_ending(arguments[0] if arguments else "")
            elif name in {"encoding", VISUAL_RANGE + "encoding"}:
                self._encoding(arguments[0] if arguments else "")
            elif name in {"indent-style", VISUAL_RANGE + "indent-style"}:
                self._indent_style(arguments[0] if arguments else "")
            elif name in {"ea", "ear", "earlier", "lat", "later"}:
                steps, seconds = parse_history_distance(arguments[0] if arguments else "")
                direction = 1 if name in {"lat", "later"} else -1
                self._travel_history(steps=direction * steps, seconds=direction * seconds)
            elif name == "rename":
                parts = command.split()
                if len(parts) != 2:
                    raise ValueError("Usage: :rename <new_name>")
                if self.mode != "normal":
                    raise ValueError("Finish editing before renaming")
                self._picker(Command("picker", text="rename"), query=parts[1])
            elif (command in (GOTO_REQUESTS.keys() | {
                    "complete", "format", "format-selection", VISUAL_RANGE + "format", "fix", "servers", "choices",
                    "select-references",
            }) or command.startswith("pick ")):
                if self.services is None:
                    self.status = "No language server configured for this file"
                else:
                    self.services.command("format-selection" if command == VISUAL_RANGE + "format" else command)
            else:
                self.status = f"Unknown command: {command}"
        except (OSError, ValueError, regex.error) as error:
            self._stop_playback(str(error))

    def _leader_command(self, command):
        if command.text == "review" and self.review and self.review.ready:
            self._open_review("resume", "")
        else:
            self.execute(command.text)

    def _open_review(self, name, args):
        if not self.git:
            self.status = "No Git checkout for this project"
            return
        if self.mode == "insert":
            self._run(Command("finish_insert"))
        if self.visual_anchor is not None:
            self._visual_exit(None)
        if self.picker:
            self.picker.close()
            self.picker = None
        self.changes = None
        self.input.reset()
        if not self.review:
            self.review = Review(self)
        if name == "resume":
            self.review.active = True
            self.review.message = ""
        else:
            try:
                self.review.command(name, args)
            except (ValueError, OSError) as error:
                self.review.message = str(error)

    def _apply_theme(self, theme):
        self.theme = theme
        self.status = f"Theme: {theme['name']}"

    def _picker(self, command, *, query="", state=None):
        if self.picker is not None:
            self.picker.close()
        self.picker = Picker(command.text, self, query, state=state)

    def _command_items(self):
        commands = {
            **LEADER_TITLES,
            "reviews": "Browse saved reviews",
            "revert-hunk": "Revert the current change in the buffer",
            "review-files": "Find a file in the current review",
            "review-focus": "Toggle single-file review",
            "review-scope": "Choose what to review",
            "review-checkpoint": "Record the current reviewed branch tip",
            "review-since": "Review changes since the last checkpoint",
            "review-commits": "Review a range of commits",
            "review-commit": "Review a single commit",
            "review-note": "Comment on the current line in the last review",
            "review-list": "Browse review comments",
            "review-preview": "Preview Markdown review",
            "review-export": "Export Markdown or JSON review",
            "w": "Write the current buffer",
            "write-buffer-close": "Write and close the current buffer",
            "update": "Write the current buffer only if modified",
            "wa": "Write all modified buffers",
            "q": "Close the current window or quit",
            "qa": "Quit all windows",
            "split": "Split the current window horizontally",
            "vsplit": "Split the current window vertically",
            "hsplit-new": "Open an empty scratch buffer below",
            "vsplit-new": "Open an empty scratch buffer to the right",
            "close": "Close the current window",
            "only": "Keep only the current window",
            "bd": "Close the current buffer",
            "buffer-close-others": "Close other buffers, keeping the current buffer",
            "buffer-close-all": "Close all buffers and open an empty scratch buffer",
            "reload-all": "Discard unsaved edits and reload all file-backed buffers",
            "bn": "Next buffer",
            "bp": "Previous buffer",
            "new": "Open an empty scratch buffer in the current window",
            "last-modified-buffer": "Go to the last modified buffer",
            "format": "Format the current buffer",
            "wrap": "Enable soft wrap",
            "nowrap": "Disable soft wrap",
            "inlay-hints": "Toggle language server inlay hints",
            "servers": "Show language servers",
            "jump-back": "Go to an older jump",
            "save-selection": "Save the current selection in the jump list",
            "search-selection": "Use the current Visual selection as a literal search pattern",
            "search-word-bounded": "Add word boundaries to the current search pattern",
            "yank-join": "Yank joined Visual ranges to the unnamed register",
            "clipboard-yank-join": "Copy joined Visual ranges to the clipboard",
            "show-clipboard-provider": "Show the clipboard commands selected for copy and paste",
            "clear-register": "Clear one register or all registers",
            "set-register": "Store literal text in a register",
            "yank-diagnostic": "Copy diagnostic messages under the cursor or active Visual range",
            "sort": "Sort the contents of independent Visual ranges",
            "reflow": "Hard-wrap selected lines by display width",
            "character-info": "Show Unicode code points and UTF-8 bytes under the cursor",
            "tree-sitter-highlight-name": "Show the Tree-sitter theme scope under the cursor",
            "tree-sitter-scopes": "Show the enclosing Tree-sitter nodes under the cursor",
            "tree-sitter-layers": "Show the Tree-sitter language layers under the cursor",
            "tree-sitter-subtree": "Show the smallest Tree-sitter subtree spanning the selection",
            "line-ending": "Show or convert the buffer's line endings",
            "encoding": "Show or set the buffer's file encoding",
            "indent-style": "Show or set the buffer's indentation style",
            "earlier": "Go to an earlier edit in undo history",
            "later": "Go to a later edit in undo history",
            "edit": "Open a file by path",
            "read": "Insert a file below the current line",
            "show-directory": "Show the current working directory",
            "show-directory-stack": "Show saved directories in pop order",
            "change-current-directory": "Change the current working directory",
            "push-directory": "Save the current directory and change to another",
            "pop-directory": "Restore the most recently saved directory",
            "rename": "Rename a symbol across the workspace",
            "theme": "Change the color theme",
            "themes": "Browse and preview color themes",
            **{name: f"Go to {name.replace('-', ' ')}" for name in GOTO_REQUESTS},
        }
        arguments = {"review-export": "<path>", "review-commit": "<sha>", "review-commits": "<range>",
                     "edit": "<path>", "read": "<path>", "change-current-directory": "<path>", "push-directory": "<path>",
                     "rename": "<new_name>", "theme": "<theme>",
                     "yank-join": "[separator]", "clipboard-yank-join": "[separator]",
                     "line-ending": "[lf|crlf]", "encoding": "[name]", "indent-style": "[tabs|1–16]",
                     "clear-register": "[register]", "set-register": "<register> <text>",
                     "yank-diagnostic": "[register]", "sort": "[-i] [-r]", "reflow": "[width]"}
        items = []
        for name, title in commands.items():
            if name in {"command-palette", "last-picker"}:
                continue
            usage = f":{name}"
            action = partial(self.execute, name)
            if name in arguments:
                usage += f" {arguments[name]}"
                action = partial(self._prefill_command, name)
            items.append(Result(f"{usage}  {title}", preview=(title, usage), apply=action))
        return items

    def _prefill_command(self, name):
        self.prompt, self.prompt_text = ":", name + " "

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

    def _buffer_diff(self, buffer=None):
        buffer = self._buffer if buffer is None else buffer
        name = self.git.name(buffer.path_key)
        active = buffer is self._buffer and self.changes is not None and self.changes.focus == "editor"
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
            document = target.document
            active = buffer is self._buffer
            saved = next(self._saved_views(buffer.number), None)
            cursor = self.cursor if active else saved.cursor if saved is not None else 0
            position = document.track(cursor, right=False) if active else None
            anchor = (document.track(self.visual_anchor, right=False)
                      if active and self.visual_anchor is not None else None)
            document.begin(cursor)
            for start, end, text in reversed(target.edits):
                document.replace(start, end, text)
            if position is not None:
                self.cursor = self._normal_position(position.offset)
                self.goal_column = None
                document.release(position)
            if anchor is not None:
                self.visual_anchor = anchor.offset
                document.release(anchor)
            document.commit(self.cursor if active else saved.cursor if saved is not None else 0)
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

    def _record_jump(self, buffer, offset, *, precise=False, save_selection=False):
        document = buffer.document
        column = None
        selection = None
        if save_selection:
            session = self.visual_session
            anchor = document.track(self.visual_anchor, undoable=True) if session is not None else None
            origin = document.track(session.origin, undoable=True) if session is not None else None
            selection = JumpSelection(self.mode, anchor, origin, self._copy_jump_carets(self.extra_cursors),
                                      self.goal_column == float("inf"), self.follow_cursors,
                                      session.active_range_slot if session is not None else 0)
        elif not precise:
            row, column = document.byte_coordinates(offset)
            offset = document.line_start(row)
        self._jumps.append(Jump(buffer, document.track(offset, undoable=True), column, selection))
        self._jump_index = len(self._jumps)
        if len(self._jumps) > 100:
            self._remove_jump(0)

    def _copy_jump_carets(self, carets):
        doc = self.document
        copies = []
        for caret in carets:
            selection = caret.selection
            if selection is None:
                offset = self._normal_position(caret.position.offset)
                copy = Caret(doc.track(offset, undoable=True), caret.register)
            else:
                anchor, head = self._marked_endpoints(doc, selection)
                bounds = self._marked_bounds(doc, selection)
                copy = Caret(doc.track(bounds[0], undoable=True), caret.register)
                self._store_marked_range(bounds, anchor, head, selection.mode, caret=copy)
            copies.append(copy)
        return copies

    def _remap_jump(self, jump, document):
        old = jump.buffer.document

        def remap(position):
            row, column = old.coordinates(position.offset)
            old.release(position)
            return document.track(document.offset(min(row, document.line_count - 1), column), undoable=True)

        jump.position = remap(jump.position)
        selection = jump.selection
        if selection is not None:
            if selection.anchor is not None:
                selection.anchor = remap(selection.anchor)
                selection.origin = remap(selection.origin)
            for caret in selection.carets:
                caret.position = remap(caret.position)
                if caret.selection is not None:
                    marked = caret.selection
                    caret.selection = replace(marked, anchor=remap(marked.anchor), head=remap(marked.head), revision=-1)

    def _remove_jump(self, index):
        jump = self._jumps.pop(index)
        document = jump.buffer.document
        document.release(jump.position)
        if jump.selection is not None:
            for mark in (jump.selection.anchor, jump.selection.origin):
                if mark is not None:
                    document.release(mark)
            self._release_buffer_carets(document, jump.selection.carets)
        if index < self._jump_index:
            self._jump_index -= 1

    def _save_selection(self, command):
        if self.mode == "insert":
            self._stop_playback("Finish inserting before saving a selection")
            return
        self._record_jump(self._buffer, self.cursor, save_selection=True)
        self.status = "Selection saved to jump list"

    def _jump_older(self, command):
        self._travel_jumps(-command.count)

    def _jump_newer(self, command):
        self._travel_jumps(command.count)

    def _jump_last_modification(self, command):
        position = self.document.last_edit_position
        if position is None:
            self._stop_playback("No previous modification in this buffer")
            return
        target = self._normal_position(position, allow_eol=self.visual_anchor is not None)
        if target == self.cursor:
            return
        self._record_jump(self._buffer, self.cursor, precise=True)
        self.cursor = target
        if self.visual_session is not None:
            self.visual_session.commands = None
            self.visual_session.node_history.clear()

    def _prune_jumps(self):
        # Vim keeps the most recent mark for a line. Semantic jumps can
        # distinguish two identifiers on the same line.
        lines, positions = set(), set()
        saved_positions = {(jump.buffer.number, jump.offset) for jump in self._jumps if jump.selection is not None}
        for index in reversed(range(len(self._jumps))):
            jump = self._jumps[index]
            # Explicit selections can share a cursor but have different anchors.
            if jump.selection is not None:
                continue
            line = jump.buffer.number, jump.row
            position = jump.buffer.number, jump.offset
            if position in saved_positions or position in positions or (jump.byte_column is not None and line in lines):
                self._remove_jump(index)
            lines.add(line)
            positions.add(position)
        if self._jumps and self._jump_index == len(self._jumps):
            last = self._jumps[-1]
            row = self.document.coordinates(self.cursor)[0]
            if last.selection is None and last.buffer is self._buffer and (
                last.offset == self.cursor or (last.byte_column is not None and last.row == row)
            ):
                self._remove_jump(len(self._jumps) - 1)

    def _jump_items(self):
        self._prune_jumps()
        items = []
        for jump in reversed(self._jumps):
            buffer = jump.buffer
            path = buffer.path_key
            if path is None:
                name = f"[No Name] b{buffer.number}"
            else:
                name = display_path(path.relative_to(self.root) if path.is_relative_to(self.root) else path)
            row, column = buffer.document.coordinates(jump.offset)
            label = f"{name}:{row + 1}:{column + 1}"
            if jump.selection is not None and (jump.selection.anchor is not None or jump.selection.carets):
                label += " (selection)"
            items.append(Result(label, path, buffer.number, row, column,
                                encoding="utf-32", apply=partial(self._select_jump, jump)))
        return items

    def _select_jump(self, jump):
        if jump not in self._jumps:
            self.status = "Jump is no longer in the history"
            return
        if self._jump_index == len(self._jumps):
            # Keep the selected mark when adding a departure point to a full jump list.
            if len(self._jumps) == 100 and self._jumps[0] is jump:
                self._remove_jump(1)
            self._record_jump(self._buffer, self.cursor, precise=True,
                              save_selection=jump.selection is not None or self.visual_anchor is not None)
        self._visit_jump(self._jumps.index(jump))

    def _travel_jumps(self, step):
        self._prune_jumps()
        index = self._jump_index + step
        if not 0 <= index < len(self._jumps):
            self.status = "No earlier navigation jump" if step < 0 else "No newer navigation jump"
            return
        if self._jump_index == len(self._jumps):
            # The first trip back makes the departure point reachable going forward.
            self._record_jump(self._buffer, self.cursor, precise=self._jumps[-1].byte_column is None,
                              save_selection=self._jumps[index].selection is not None or self.visual_anchor is not None)
            index = self._jump_index - 1 + step
            if index < 0:
                self._jump_index -= 1
                return
        self._visit_jump(index)

    def _visit_jump(self, index):
        self._jump_index = index
        jump = self._jumps[index]
        if jump.buffer is self._buffer and self.visual_anchor is not None:
            self._visual_exit(None)
        self._activate_buffer(jump.buffer)
        selection = jump.selection
        visual = selection is not None and selection.anchor is not None
        self.cursor = self._normal_position(jump.offset, allow_eol=visual)
        self.goal_column = None
        if selection is not None:
            self._release_buffer_carets(self.document, self.extra_cursors)
            self.extra_cursors = self._copy_jump_carets(selection.carets)
            self.mode = selection.mode
            self.follow_cursors = selection.follow_cursors
            self.goal_column = float("inf") if selection.to_eol else None
            self.block_replay = None
            self.visual_anchor = self.visual_session = None
            if selection.anchor is not None:
                self.visual_anchor = self._normal_position(selection.anchor.offset, allow_eol=True)
                self.visual_session = VisualSession(selection.origin.offset, commands=None,
                                                   active_range_slot=selection.active_range_slot)

    def _write_buffer(self, buffer, *, force=False):
        document = buffer.document
        if document.path is None:
            raise ValueError("no file name")
        if not force:
            document.check_disk(document.path)
        text = self._text_for_save(buffer, buffer.path_key)
        document.save(insert_final_newline=self.config.insert_final_newline, force=force, text=text)
        self._apply_buffer_text(buffer, text, saved=True)
        if self.git is not None:
            self.git.refresh()
        buffer.external_notice = ""
        self._written(buffer)
        services = self.workspaces.documents.get(buffer.number)
        if services is not None:
            services.save()

    def _write_and_close_buffer(self, argument):
        path = self._command_path(argument) if argument and not argument.startswith("-") else None
        if argument and (path is None or self.document.path is not None):
            raise ValueError("Usage: :write-buffer-close [new path for an unnamed buffer]")
        if self.mode == "insert":
            self._run(Command("finish_insert"))
        if path is None:
            self._write_buffer(self._buffer)
        else:
            self._write_unnamed(path)
        self._delete_buffer(force=False)

    def _text_for_save(self, buffer, path):
        if (self.config.python_fix_on_save or self.config.python_format_on_save) and detect(
            path, buffer.document.line(0), self.languages_for(path)
        ) == "python":
            return ruff_save_text(buffer.document, path, self.root, self.config)
        return None

    def _apply_buffer_text(self, buffer, text, *, saved=False, include_ending=False):
        document = buffer.document
        if text is None:
            return
        old = document.text
        ending = document.final_ending
        if include_ending:
            ending = "\r\n" if text.endswith("\r\n") else "\n" if text.endswith("\n") else ""
            text = text.removesuffix(ending)
        if text == old and ending == document.final_ending:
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
        if active and self.snippet is not None:
            self._run(Command("finish_insert"))
        views = [(view, document.coordinates(view.cursor)) for view in self._saved_views(buffer.number)]
        cursor = self.cursor if active else views[0][0].cursor if views else 0
        row, column = document.coordinates(cursor)
        document.begin(cursor)
        document.replace(start, old_end, text[start:new_end])
        document.set_final_ending(ending)
        cursor = document.offset(min(row, document.line_count - 1), column)
        if active:
            self.cursor = self._normal_position(cursor)
            cursor = self.cursor
        for view, (saved_row, saved_column) in views:
            view.cursor = document.offset(min(saved_row, document.line_count - 1), saved_column)
        document.commit(cursor)
        if saved:
            document.mark_saved()

    def _quit(self, *, force=False):
        if not force:
            dirty = next((buffer for buffer in self._buffers.values() if buffer.document.dirty), None)
            if dirty is not None:
                path = dirty.document.path or "[No Name]"
                raise ValueError(f"No write since last change in buffer {dirty.number}: {path} (use :q! to discard)")
        self.closed = True

    def _quit_window(self, *, force=False):
        if len(self._panes) > 1:
            self._close_pane()
        else:
            self._quit(force=force)

    def _buffer_command(self, command):
        parts = command.split(maxsplit=1)
        if not parts:
            return False
        name, argument = parts[0], parts[1] if len(parts) == 2 else ""
        if command in {"e!", "edit!"}:
            self._reload(self._buffer)
        elif name.removeprefix(VISUAL_RANGE) in {"reload-all", "rla"}:
            if argument:
                raise ValueError("Usage: :reload-all")
            self._reload_all()
        elif name in {"e", "edit"}:
            encoding = None
            if argument.startswith("++enc="):
                option, *paths = argument.split(maxsplit=1)
                encoding = option.removeprefix("++enc=")
                if not encoding or not paths:
                    raise ValueError("Usage: :edit [++enc=<encoding>] <path>")
                argument = paths[0]
            if not argument:
                raise ValueError("Usage: :edit <path>")
            source, origin = self._buffer, self.cursor
            self.open_path(self._command_path(argument), encoding=encoding)
            if source is not self._buffer:
                self._record_jump(source, origin)
        elif name.removeprefix(VISUAL_RANGE) == "new":
            if argument:
                raise ValueError("Usage: :new")
            self._record_jump(self._buffer, self.cursor, precise=True)
            self._activate_buffer(self._add_buffer(Document()))
            self.changes = None
        elif name.removeprefix(VISUAL_RANGE) in {"read", "r"}:
            if not argument:
                raise ValueError("Usage: :read <path>")
            self._read_file_into_buffer(self._command_path(argument))
        elif name in {"w", "write"} and argument and self.document.path is None:
            self._write_unnamed(self._command_path(argument))
        elif command in {"bn", "bnext", "bp", "bprevious"}:
            self._activate_buffer(self._relative_buffer(-1 if name in {"bp", "bprevious"} else 1))
        elif command == "last-modified-buffer":
            pane = self._panes[self._pane_id]
            number = next((number for number in pane.last_modified if number != self._buffer.number), None)
            if number is None:
                raise ValueError("No other recently modified buffer in this pane")
            self._record_jump(self._buffer, self.cursor, precise=True)
            self._activate_buffer(self._buffers[number])
        elif name in {"b", "buffer", "b#"}:
            number = self._panes[self._pane_id].alternate if command == "b#" or argument == "#" else None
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
        elif name.removeprefix(VISUAL_RANGE) in {"buffer-close-others", "bco", "bcloseother"}:
            if argument not in {"", "--skip-visible", "-s"}:
                raise ValueError("Usage: :buffer-close-others [--skip-visible]")
            keep = {pane.buffer.number for pane in self._panes.values()} if argument else {self._buffer.number}
            self._close_buffers(keep=keep)
        elif name.removeprefix(VISUAL_RANGE) in {"buffer-close-all", "bca", "bcloseall"}:
            if argument:
                raise ValueError("Usage: :buffer-close-all")
            self._close_buffers(keep=set())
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

    def _change_current_directory(self, argument):
        if argument == "-":
            if self._previous_cwd is None:
                raise ValueError("No previous working directory")
            path = self._previous_cwd
        else:
            path = self._command_path(argument) if argument else Path.home()
        self._set_current_directory(path)

    def _set_current_directory(self, path):
        directory = (self.cwd / path).resolve(strict=True)
        if not directory.is_dir():
            raise NotADirectoryError(f"{directory} is not a directory")
        if not access(directory, X_OK):
            raise PermissionError(f"Cannot enter {directory}: permission denied")
        self._previous_cwd, self.cwd = self.cwd, directory
        self.status = f"Current working directory is now {directory}"

    def _push_directory(self, argument):
        if not argument:
            raise ValueError("Usage: :push-directory <path>")
        previous = self.cwd
        self._change_current_directory(argument)
        self._directory_stack.append(previous)

    def _pop_directory(self):
        if not self._directory_stack:
            raise ValueError("Directory stack is empty")
        self._set_current_directory(self._directory_stack[-1])
        self._directory_stack.pop()

    def _read_file_into_buffer(self, path):
        path = self.cwd / path
        source = Document.open(path, must_exist=True, encoding=self.document.encoding)
        text = self._normalize_register_text(source.text + source.final_ending)
        if not text:
            self.status = f"{path} is empty"
            return
        ending = self.document.line_ending
        if not text.endswith(ending):
            text += ending
        if self.mode == "insert":
            self._run(Command("finish_insert"))
        last_row = None
        if self.visual_anchor is not None:
            last_row, _ = self.document.coordinates(max(self.cursor, self.visual_anchor))
            self._visual_exit(None)
        self.goal_column = None
        self._paste(1, False, Register(text, linewise=True), linewise_row=last_row)
        self.status = f"Read {path}"

    def _write_unnamed(self, path):
        path = self.cwd / path
        key = path.resolve()
        if any(buffer.path_key == key for buffer in self._buffers.values()):
            raise ValueError(f"{path} is already open in another buffer")
        if path.exists() or path.is_symlink():
            raise ValueError(f"{path} already exists")
        text = self._text_for_save(self._buffer, key)
        self.document.save(insert_final_newline=self.config.insert_final_newline, path=path, text=text)
        self._apply_buffer_text(self._buffer, text, saved=True)
        self._buffer.path_key = key
        if self.git is not None:
            self.git.refresh()
        self._written(self._buffer)
        self._setup_language()

    def _written(self, buffer):
        name = self.git.name(buffer.path_key) if self.changes is not None else None
        self.status = f"{name or buffer.document.path} written"

    def _encoding(self, argument):
        if argument:
            labels = split(argument)
            if len(labels) != 1:
                raise ValueError("Usage: :encoding [name]")
            self.document.encoding = file_encoding(labels[0])
        self.status = f"Encoding: {self.document.encoding}"

    def _indent_style(self, argument):
        if argument:
            values = split(argument.lower())
            value = values[0] if len(values) == 1 else ""
            if value and "tabs".startswith(value):
                value = "0"
            style = int(value) if value.isascii() and value.isdecimal() else -1
            if not 0 <= style <= 16:
                raise ValueError("Usage: :indent-style [tabs|1–16]")
            self._buffer.indent_style = style
        width = self.indent_style
        style = "tabs" if not width else f"{width} {'space' if width == 1 else 'spaces'}"
        self.status = f"Indent style: {style}"

    def _line_ending(self, argument):
        doc = self.document
        if not argument:
            self.status = "Line ending: CRLF" if doc.line_ending == "\r\n" else "Line ending: LF"
            return
        endings = {"lf": "\n", "crlf": "\r\n"}
        values = split(argument.lower())
        if len(values) != 1 or values[0] not in endings:
            raise ValueError("Usage: :line-ending [lf|crlf]")
        if self.mode == "insert":
            raise ValueError("Finish inserting before changing line endings")
        session = self.visual_session
        position = doc.coordinates(self.cursor)
        anchor = doc.coordinates(self.visual_anchor) if session is not None else None
        origin = doc.coordinates(session.origin) if session is not None else None
        before = doc.change_count
        doc.begin(self.cursor)
        doc.set_line_ending(endings[values[0]])
        self.cursor = doc.offset(*position)
        if session is not None and doc.change_count != before:
            self.visual_anchor = doc.offset(*anchor)
            session.origin = doc.offset(*origin)
            session.commands = None
            session.node_history.clear()
        doc.commit(self.cursor)
        self.status = f"Line ending: {values[0].upper()}"

    def _prompt(self, command):
        self.prompt = command.text
        self.prompt_text = VISUAL_RANGE if command.text == ":" and self.visual_anchor is not None else ""

    def _visual_regex_prompt(self, command):
        self.prompt = VISUAL_REGEX_PROMPTS[command.text]
        self.prompt_text = ""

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
            elif prompt in VISUAL_REGEX_PROMPTS.values():
                self._apply_visual_regex(self.prompt_text or self.search_pattern, prompt=prompt)
            else:
                self.search_pattern = self.prompt_text or self.search_pattern
                self.search_forward = prompt == "/"
                self._search(self.search_forward, 1)
        elif len(key) == 1:
            self.prompt_text += key

    def _substitute(self, substitute):
        if self.mode == "insert":
            raise ValueError("Finish inserting before substituting")
        doc = self.document
        origin = self.cursor
        first = last = doc.coordinates(origin)[0]
        if substitute.scope == "%":
            first, last = 0, doc.line_count - 1
        elif substitute.scope == VISUAL_RANGE:
            if self.visual_anchor is not None:
                offsets = self.visual_anchor, self.cursor
            elif (previous := self._buffer.last_selection) is not None:
                offsets = previous.anchor[0].offset, previous.cursor[0].offset
            else:
                raise ValueError("No previous Visual selection in this buffer")
            first, last = sorted(doc.coordinates(offset)[0] for offset in offsets)

        pattern = substitute.pattern or self.search_pattern
        if not pattern:
            raise ValueError("No previous search pattern")
        if "i" in substitute.flags:
            pattern = "(?i)" + pattern
        compiled = regex.compile(pattern)
        edits = []
        expires = monotonic() + 0.25
        try:
            for row in range(first, last + 1):
                remaining = expires - monotonic()
                if remaining <= 0:
                    raise TimeoutError
                line_start = doc.line_start(row)
                for match in compiled.finditer(doc.line(row), timeout=remaining):
                    text = match.expand(substitute.replacement)
                    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", doc.line_ending)
                    edits.append((line_start + match.start(), line_start + match.end(), text))
                    if "g" not in substitute.flags:
                        break
        except TimeoutError:
            raise ValueError("Substitution timed out") from None
        except IndexError as error:
            raise ValueError(str(error)) from error
        if self.visual_anchor is not None:
            self._visual_exit(None)
        self.search_pattern, self.search_forward = pattern, True
        if not edits:
            self._stop_playback(f"Pattern not found: {substitute.pattern or pattern}")
        elif "c" in substitute.flags:
            self.substitution = Substitution(doc, doc.change_count, origin, edits)
            self._show_substitution_match()
        else:
            self._apply_substitutions(edits, origin)

    def _show_substitution_match(self):
        pending = self.substitution
        start, end, text = pending.edits[pending.index]
        self.cursor = self._normal_position(start)
        before = pending.document.rope.slice(start, end)
        self.status = f"Replace {before[:32]!r} with {text[:32]!r}?  y/n/a/q/l"

    def _confirm_substitution(self, key):
        pending = self.substitution
        if pending.document is not self.document or pending.revision != self.document.change_count:
            self.substitution = None
            self._stop_playback("Buffer changed; run substitution again")
            return
        if key == "a":
            pending.accepted.extend(pending.edits[pending.index:])
        elif key in {"y", "l"}:
            pending.accepted.append(pending.edits[pending.index])
        if key in {"a", "q", "l", "<Esc>"}:
            pending.index = len(pending.edits)
        elif key in {"y", "n"}:
            pending.index += 1
        if pending.index == len(pending.edits):
            self.substitution = None
            self._apply_substitutions(pending.accepted, pending.origin)
        else:
            self._show_substitution_match()

    def _apply_substitutions(self, edits, origin):
        doc = self.document
        if edits:
            last = doc.track(edits[-1][0], right=False)
            try:
                apply_changes(doc, edits, origin)
                self.cursor = self._normal_position(last.offset)
            finally:
                doc.release(last)
            doc.commit(self.cursor)
        else:
            self.cursor = self._normal_position(origin)
        self.goal_column = None
        count = len(edits)
        self.status = f"{count} substitution{'s' if count != 1 else ''}"

    def _search_matches(self, *, spans=False):
        if not self.search_pattern:
            self.status = "No previous search pattern"
            return []
        try:
            pattern = regex.compile(self.search_pattern, regex.MULTILINE)
            found = pattern.finditer(self.document.text, timeout=0.2)
            matches = [match.span() for match in found] if spans else [match.start() for match in found]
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

    def _search_selection(self, command):
        if self.visual_anchor is None:
            self._stop_playback("Select text to use as a search pattern")
            return

        doc = self.document
        regions = self._visual_search_regions(include_marked=True)
        if self.mode == "visual-block":
            marked = ((item.start, doc.rope.slice(item.start, item.end))
                      for item in self._ordered_visual_ranges() if not item.primary)
            regions = chain(regions, marked)

        patterns = {}
        for start, text in regions:
            if not text:
                continue
            pattern = regex.escape(text)
            if command.text == "word":
                end = start + len(text)
                before = doc.rope.slice(start - 1, start) if start else ""
                after = doc.rope.slice(end, min(end + 1, len(doc.rope)))
                if KEYWORD.match(text[0]) and not KEYWORD.match(before):
                    pattern = r"\b" + pattern
                if KEYWORD.match(text[-1]) and not KEYWORD.match(after):
                    pattern += r"\b"
            patterns[pattern] = None

        if not patterns:
            self._stop_playback("No selected text to search for")
            return
        self.search_pattern = "|".join(patterns)
        self.search_forward = True
        self.status = "Search pattern set from selection"

    def _bound_search_pattern(self):
        pattern = self.search_pattern
        if not pattern:
            raise ValueError("No previous search pattern")

        regex.compile(pattern, regex.MULTILINE)
        prefix, suffix = r"\b(?:", r")\b"
        if pattern.startswith(prefix) and pattern.endswith(suffix):
            # A valid inner expression means these boundaries enclose every alternative.
            try:
                regex.compile(pattern[len(prefix):-len(suffix)], regex.MULTILINE)
            except regex.error:
                pass
            else:
                self.status = "Search pattern already has word boundaries"
                return

        bounded = prefix + pattern + suffix
        try:
            regex.compile(bounded, regex.MULTILINE)
        except regex.error:
            # A trailing verbose-mode comment otherwise consumes the closing group.
            bounded = prefix + pattern + "\n" + suffix
            regex.compile(bounded, regex.MULTILINE)
        self.search_pattern = bounded
        self.status = "Word boundaries added to search pattern"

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

    def _add_search_match(self, command):
        if self.mode == "visual-block":
            self._stop_playback("Add search matches to a characterwise or linewise Visual selection")
            return
        matches = sorted(self._search_matches(spans=True))
        if not matches:
            return

        first, last, _, _ = self._visual_bounds()
        forward = command.text == "forward"
        step = 1 if forward else -1
        index = bisect_left(matches, (last,)) if forward else bisect_left(matches, (first,)) - 1
        selected = self._visual_ranges(join_lines=False)
        session = self.visual_session
        backward = self.cursor < self.visual_anchor
        added = 0
        for offset in range(len(matches)):
            start, end = matches[(index + step * offset) % len(matches)]
            after = bisect_right(selected, start, key=lambda item: item.end)
            if after < len(selected) and selected[after].start < end:
                continue
            head = self._visual_match_head(start, end)
            if head is None:
                continue
            self._park_active_range(min(session.active_range_slot, len(self.extra_cursors)))
            self.visual_anchor, self.cursor = (head, start) if backward else (start, head)
            self.mode = "visual"
            session.active_range_slot = len(self.extra_cursors)
            added += 1
            if added == command.count:
                break

        if not added:
            self._stop_playback("No unselected search matches covering whole characters")
            return
        self.block_replay = self.goal_column = None
        session.commands = None
        session.node_history.clear()
        self.follow_cursors = False

    def _visual_search_regions(self, *, include_marked=False):
        doc = self.document
        if self.mode != "visual-block":
            if include_marked:
                for item in self._visual_ranges(join_lines=False):
                    yield item.start, doc.rope.slice(item.start, item.end)
            else:
                start, end, _, _ = self._visual_bounds()
                yield start, doc.rope.slice(start, end)
            return
        rect = self._block_rectangle()
        for row in range(rect.first, rect.last + 1):
            line = doc.line(row)
            start = end = None
            for match, left, right in grapheme_cells(line, self.tab_width):
                if left < rect.left:
                    continue
                if rect.right is not None and right > rect.right:
                    break
                if start is None:
                    start = match.start()
                end = match.end()
            if start is not None:
                yield doc.line_start(row) + start, line[start:end]

    def _visual_regex_ranges(self, pattern, *, split):
        deadline = monotonic() + 0.2
        found_delimiter = False
        for offset, text in self._visual_search_regions(include_marked=split):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            graphemes = GRAPHEME.finditer(text, timeout=remaining)
            head = boundary = fragment_start = 0
            matches = pattern.finditer(text, timeout=remaining)
            if pattern.flags & regex.REVERSE:
                matches = reversed(list(matches))
            for match in matches:
                start, end = match.span()
                if start > end or (start == end and (not split or start in (0, len(text)))):
                    continue
                # Keep both the boundary and the start of the grapheme before it,
                # so the pieces on either side of a delimiter end at whole characters.
                while boundary < start:
                    head, boundary = next(graphemes).span()
                if boundary != start:
                    continue
                before_match = head
                while boundary < end:
                    head, boundary = next(graphemes).span()
                if boundary != end:
                    continue
                if split:
                    found_delimiter = True
                    if fragment_start < start:
                        yield offset + fragment_start, offset + before_match, offset + start
                    fragment_start = end
                else:
                    yield offset + start, offset + head, offset + end
            if split and fragment_start < len(text):
                for grapheme in graphemes:
                    head = grapheme.start()
                yield offset + fragment_start, offset + head, offset + len(text)
        if split and not found_delimiter:
            raise ValueError(f"No delimiters covering whole characters: {pattern.pattern}")

    def _filter_visual_regex_ranges(self, pattern, *, keep_matches):
        doc = self.document
        session = self.visual_session
        deadline = monotonic() + 0.2

        def matches(text):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("Regex search timed out")
            return pattern.search(text, timeout=remaining) is not None

        keep_active = any(matches(text) for _, text in self._visual_search_regions()) == keep_matches
        remaining = []
        discarded = []
        retained_marks = []
        active_slot = 0
        for slot, caret in enumerate(self.extra_cursors):
            if caret.selection is not None:
                start, end, _, _ = self._marked_bounds(doc, caret.selection)
                if matches(doc.rope.slice(start, end)) != keep_matches:
                    discarded.append(caret)
                    continue
                retained_marks.append((start, end, len(remaining)))
            remaining.append(caret)
            if slot < session.active_range_slot:
                active_slot += 1

        count = len(retained_marks) + int(keep_active)
        if not count:
            reason = "No ranges match" if keep_matches else "All ranges match"
            raise ValueError(f"{reason}: {pattern.pattern}")
        if not keep_active:
            _, _, active_slot = min(retained_marks)
            self._promote_marked_range(remaining.pop(active_slot))
        self._release_buffer_carets(doc, discarded)
        self.extra_cursors = remaining
        session.active_range_slot = active_slot
        return count

    def _apply_visual_regex(self, pattern, *, prompt):
        if self.visual_anchor is None:
            self._stop_playback("Select a Visual range to search")
            return
        if not pattern:
            self._stop_playback("No previous search pattern")
            return
        try:
            compiled = regex.compile(pattern, regex.MULTILINE)
            if prompt in {KEEP_MATCHES_PROMPT, REMOVE_MATCHES_PROMPT}:
                count = self._filter_visual_regex_ranges(compiled, keep_matches=prompt == KEEP_MATCHES_PROMPT)
                self.status = f"{count} range{'s' if count != 1 else ''} kept"
            else:
                split = prompt == SPLIT_MATCHES_PROMPT
                ranges = list(self._visual_regex_ranges(compiled, split=split))
                if not ranges:
                    raise ValueError("No text between delimiters" if split
                                     else f"No nonempty matches covering whole characters: {pattern}")
                self._set_visual_ranges(ranges)
                count = len(ranges)
                self.status = f"{count} range{'s' if count != 1 else ''} selected" if split else (
                    f"{count} match{'es' if count != 1 else ''} selected"
                )
        except (regex.error, TimeoutError, ValueError) as error:
            self._stop_playback(str(error))
            return
        self.search_pattern, self.search_forward = pattern, True

    def _split_visual_lines(self, command):
        if self.mode == "visual-block":
            self._stop_playback("Split a characterwise or linewise Visual selection")
            return
        doc = self.document
        fragments = []
        for item in self._visual_ranges(join_lines=False):
            for row in range(item.first, item.last + 1):
                start = max(item.start, doc.line_start(row))
                end = min(item.end, doc.line_end(row))
                if start < end:
                    last = deque(GRAPHEME.finditer(doc.rope.slice(start, end)), maxlen=1).pop()
                    fragments.append((start, start + last.start(), end))
        if not fragments:
            self._stop_playback("No selected text on any line")
            return
        self._set_visual_ranges(fragments)

    def _set_visual_ranges(self, ranges):
        points = []
        for caret in self.extra_cursors:
            if caret.selection is not None:
                self._release_caret(caret)
            else:
                points.append(caret)
        self.extra_cursors = points
        by_position = {caret.position.offset: caret for caret in points}
        rope = self.document.rope
        for start, head, end in ranges[1:]:
            bounds = start, end, rope.char_to_line(start), rope.char_to_line(head)
            self._store_marked_range(bounds, start, head, "visual", caret=by_position.get(start))
        self.visual_anchor, self.cursor, _ = ranges[0]
        self.mode = "visual"
        self.block_replay = self.goal_column = None
        self.visual_session.commands = None
        self.visual_session.node_history.clear()
        self.follow_cursors = False

    def _select_reference_ranges(self, spans):
        doc = self.document
        ranges = []
        for start, end in sorted(spans):
            head = self._visual_match_head(start, end)
            if head is None:
                continue
            if ranges and start < ranges[-1][2]:
                if end > ranges[-1][2]:
                    ranges[-1] = (ranges[-1][0], head, end)
            else:
                ranges.append((start, head, end))
        if not ranges:
            return 0

        primary = next((index for index, (start, _, end) in enumerate(ranges) if start <= self.cursor < end), 0)
        ranges.insert(0, ranges.pop(primary))
        self._release_buffer_carets(doc, self.extra_cursors)
        self.extra_cursors = []
        self.visual_session = VisualSession(self.cursor)
        self._set_visual_ranges(ranges)
        return len(ranges)

    def _next_search(self, command):
        self._search(self.search_forward, command.count)

    def _previous_search(self, command):
        self._search(not self.search_forward, command.count)

    def _tree_sitter_scopes(self):
        scopes = self.structure.scopes_at(self.cursor) if self.structure is not None else []
        self.status = f"Tree-sitter scopes: {' > '.join(scopes)}" if scopes else "No Tree-sitter scopes under the cursor"

    def _tree_sitter_layers(self):
        layers = self.structure.layers_at(self.cursor) if self.structure is not None else ()
        self.status = f"Tree-sitter layers: {', '.join(layers)}" if layers else "No Tree-sitter layers for this buffer"

    def _subtree_context(self):
        return self.document, self.document.change_count, self.cursor, self.mode

    def _active_subtree_popup(self):
        popup = self._subtree_popup
        if popup is not None and popup.context == self._subtree_context() and self.picker is None:
            return popup
        return None

    def _tree_sitter_subtree(self):
        nodes = self.structure.subtree(*self._code_action_bounds()) if self.structure is not None else []
        if not nodes:
            self.status = "No Tree-sitter subtree under the selection"
            return
        page = code_page(format_subtree(nodes), "tsq")
        self._subtree_popup = Documentation("subtree", self._subtree_context(), None, [page])

    def _tree_sitter_highlight_name(self):
        if self.highlighting is None:
            self.status = "No Tree-sitter highlighting for this buffer"
            return
        row, column = self.document.coordinates(self.cursor)
        spans, = self.highlighting.visible(self.document, row, row + 1)
        scope = highlight_scope_at(spans, column)
        self.status = f"Tree-sitter highlight: {scope}" if scope else "No Tree-sitter highlight under the cursor"

    def _character_info(self):
        doc = self.document
        row, column = doc.coordinates(self.cursor)
        line = doc.rope.line(row)
        if row == doc.line_count - 1:
            line += doc.final_ending
        match = next((match for match in GRAPHEME.finditer(line) if match.end() > column), None)
        if match is None:
            self.status = "No character under the cursor"
            return
        grapheme = match[0]
        codepoints = " ".join(f"U+{ord(char):04X}" for char in grapheme)
        decimal = f"  Dec {ord(grapheme)}" if len(grapheme) == 1 and grapheme.isascii() else ""
        encoded = " + ".join(char.encode("utf-8").hex(" ") for char in grapheme)
        self.status = f"{grapheme!r} ({codepoints}){decimal}  UTF-8 {encoded}"

    def _normal_position(self, offset, *, document=None, allow_eol=False):
        doc = self.document if document is None else document
        row, column = doc.coordinates(offset)
        line = doc.line(row)
        if allow_eol and column == len(line):
            return doc.line_start(row) + column
        starts = [match.start() for match in GRAPHEME.finditer(line)]
        index = bisect_right(starts, column) - 1
        return doc.line_start(row) + (starts[max(index, 0)] if starts else 0)

    def _horizontal(self, row, column, shift, *, insert=False, document=None):
        doc = self.document if document is None else document
        line = doc.line(row)
        columns = [match.start() for match in GRAPHEME.finditer(line)]
        if insert or not columns:
            columns.append(len(line))
        index = bisect_right(columns, column) - 1
        return doc.line_start(row) + columns[min(max(index + shift, 0), len(columns) - 1)]

    def _vertical(self, row, column, shift, *, insert=False):
        if self.goal_column is None or isinstance(self.goal_column, ScreenGoal):
            self.goal_column = self._display_column(row, column)
            if self.mode == "visual-block" and self.document.line(row)[column:column + 1] == "\t":
                self.goal_column += cell_width("\t", self.goal_column, self.tab_width) - 1
        target = min(max(row + shift, 0), self.document.line_count - 1)
        if target == row:
            return self.cursor
        return self._at_display_column(target, self.goal_column, allow_eol=insert)

    def _uses_screen_rows(self):
        return self.soft_wrap and self.viewport_size is not None and self.changes is None

    def _active_pane_size(self):
        boxes = pane_regions(self.pane_layout(), *self.viewport_size)
        return next((height, width) for pane, _, _, height, width in boxes if pane == self._pane_id)

    def _viewport_geometry(self):
        view = self._pane_id, self._buffer.number
        if self.viewport_size is None or self._viewport_cursor is None or self._viewport_cursor[:2] != view:
            self._stop_playback("Viewport commands require viewport dimensions and the cursor's screen row")
            return None
        height, width = self._active_pane_size()
        return height, width, min(self._viewport_cursor[2], height - 1)

    def _text_width(self, width):
        display = self.config.display
        automatic_diff = "gutters" not in display and self._gutter_diff(self._buffer) is not None
        return width - gutter_width(gutter_layout(display, self.document.line_count, automatic_diff, width))

    def _wrap_line(self, row, text, width, *, cursor_at_end=False):
        hints = self._view_inlay_hints(self._buffer, row, row + 1)
        hints = hints[0] if hints else ()
        rows = list(wrap_rows(row, text, width, self.tab_width, cursor_at_end=cursor_at_end, hints=hints))
        return rows, hints

    def _screen_rows_above(self, row, column, width, limit):
        doc = self.document
        width = self._text_width(width)
        text = doc.line(row)
        rows, hints = self._wrap_line(row, text, width, cursor_at_end=column == len(text))
        cell = screen_column(text, column, self.tab_width, hints)
        count = bisect_right([fragment.left for fragment in rows], cell) - 1
        for line in range(row - 1, -1, -1):
            if count >= limit:
                break
            rows, _ = self._wrap_line(line, doc.line(line), width)
            count += len(rows)
        return count

    def _visible_wrapped_rows(self, row, column, cursor_row, height, width):
        doc = self.document
        width = self._text_width(width)
        text = doc.line(row)
        rows, hints = self._wrap_line(row, text, width, cursor_at_end=column == len(text))
        cell = screen_column(text, column, self.tab_width, hints)
        index = bisect_right([fragment.left for fragment in rows], cell) - 1
        visible = rows[max(0, index - cursor_row):index]
        for line in range(row - 1, -1, -1):
            needed = cursor_row - len(visible)
            if not needed:
                break
            preceding, _ = self._wrap_line(line, doc.line(line), width)
            visible[:0] = preceding[-needed:]
        visible.extend(rows[index:index + height - len(visible)])
        for line in range(row + 1, doc.line_count):
            needed = height - len(visible)
            if not needed:
                break
            following, _ = self._wrap_line(line, doc.line(line), width)
            visible.extend(following[:needed])
        return visible

    def _word_jump_rows(self, row, column, cursor_row, height, width):
        if self._uses_screen_rows():
            yield from self._visible_wrapped_rows(row, column, cursor_row, height, width)
            return
        width = self._text_width(width)
        top = max(0, row - cursor_row)
        for line in range(top, min(top + height, self.document.line_count)):
            text = self.document.line(line)
            hints = self._view_inlay_hints(self._buffer, line, line + 1)
            cells = display_cells(text, self.tab_width, hints[0] if hints else ())
            yield DisplayRow(line, self.viewport_left, width, list(cells))

    def _start_word_jump(self, command):
        if self.changes is not None:
            self._stop_playback("Word jumps require a document viewport")
            return
        geometry = self._viewport_geometry()
        if geometry is None:
            return
        height, width, cursor_row = geometry
        row, column = self.document.coordinates(self.cursor)
        visible_rows = self._word_jump_rows(row, column, cursor_row, height, width)
        candidates = []
        for line, fragments in groupby(visible_rows, key=lambda fragment: fragment.line):
            visible = {
                cell.offset: fragment.continuation
                for fragment in fragments
                for cell in fragment.cells
                if cell.offset is not None and fragment.left <= cell.column
                and cell.column + cell.width <= fragment.left + fragment.width
            }
            text = self.document.line(line)
            for start, _, last, _ in word_runs(text, False, keywords_only=True):
                if start == last or start not in visible:
                    continue
                second = GRAPHEME.match(text, start).end()
                if visible[start] == visible.get(second):
                    candidates.append(WordJumpTarget(line, start, second, last))
        if not candidates:
            self._stop_playback("No visible words to jump to")
            return
        pivot = bisect_left(candidates, (row, column), key=lambda target: (target.row, target.start))
        # Like Helix, alternate forward and backward targets around the cursor.
        ordered = (target for pair in zip_longest(candidates[pivot:], reversed(candidates[:pivot]))
                   for target in pair if target is not None)
        targets = {"".join(label): target for label, target in zip(product(ascii_lowercase, repeat=2), ordered)}
        self.word_jump = WordJump(self.document.change_count, targets)
        self.status = "Word jump: type a label (Esc cancels)"

    def _word_jump_key(self, key):
        jump, self.word_jump = self.word_jump, None
        if key == "<Esc>" or isinstance(key, Paste):
            return
        if jump.revision != self.document.change_count:
            self._stop_playback("Word jump canceled: document changed")
            return
        if not jump.prefix and len(key) == 1 and any(label.startswith(key) for label in jump.targets):
            jump.prefix = key
            self.word_jump = jump
            self.status = f"Word jump: {key}…"
            return
        target = jump.targets.get(jump.prefix + key) if jump.prefix else None
        if target is None:
            self._stop_playback("No such word jump label")
            return

        start = self.document.offset(target.row, target.start)
        position = start
        if self.visual_anchor is not None and start >= self.visual_anchor:
            position = self.document.offset(target.row, target.last)
        if position != self.cursor:
            self._record_jump(self._buffer, self.cursor, precise=True)
            self.cursor = position
            self.goal_column = None
            if self.visual_session is not None:
                self.visual_session.commands = None
                self.visual_session.node_history.clear()

    def _view_word_jump_labels(self, top, end):
        jump = self.word_jump
        if jump is None or jump.revision != self.document.change_count:
            return []
        rows = [[] for _ in range(end - top)]
        for label, target in jump.targets.items():
            if label.startswith(jump.prefix) and top <= target.row < end:
                rows[target.row - top].extend([[target.start, label[0]], [target.second, label[1]]])
        return rows

    def _viewport_target(self, motion, count, row, column, *, allow_eol):
        geometry = self._viewport_geometry()
        if geometry is None:
            return None
        height, width, cursor_row = geometry
        doc = self.document
        wrapped = self._uses_screen_rows()
        if wrapped:
            rows = self._visible_wrapped_rows(row, column, cursor_row, height, width)
            last = len(rows) - 1
        else:
            top = max(0, row - cursor_row)
            last = min(height, doc.line_count - top) - 1
        destination = {"H": min(count - 1, last), "M": last // 2, "L": max(0, last - count + 1)}[motion]
        if not wrapped:
            self._viewport_cursor = self._pane_id, self._buffer.number, destination
            return self._normal_position(self._first_nonblank(top + destination), allow_eol=allow_eol)
        for index in sorted(range(len(rows)), key=lambda index: abs(index - destination)):
            fragment = rows[index]
            text = doc.line(fragment.line)
            eol = len(text) if not text or (allow_eol and fragment.line == row and column == len(text)) else None
            offset = fragment.cursor_offset(0, eol=eol)
            if offset is None:
                continue
            first_nonblank = next(
                (cell.offset for cell in fragment.cells if cell.offset is not None and cell.column >= fragment.left
                 and text[cell.offset] not in " \t"), offset,
            )
            self._viewport_cursor = self._pane_id, self._buffer.number, index
            return doc.line_start(fragment.line) + first_nonblank
        return self.cursor

    def _screen_vertical(self, row, column, shift, width, *, allow_eol, count_virtual_rows=False):
        doc = self.document
        width = self._text_width(width)
        step = 1 if shift > 0 else -1
        remaining = abs(shift)
        target = self.cursor
        distance = traveled = 0
        goal = self.goal_column
        for line in range(row, doc.line_count if step > 0 else -1, step):
            text = doc.line(line)
            at_end = not text or (line == row and column == len(text))
            rows, hints = self._wrap_line(line, text, width, cursor_at_end=at_end)
            if line == row:
                cell = screen_column(text, column, self.tab_width, hints)
                index = bisect_right([fragment.left for fragment in rows], cell) - 1
                if not isinstance(goal, ScreenGoal) or (goal.width, goal.revision) != (width, doc.change_count):
                    goal = self.goal_column = ScreenGoal(cell - rows[index].left, width, doc.change_count)
                rows = rows[index + 1:] if step > 0 else rows[:index]
            eol = len(text) if allow_eol or not text else None
            start = doc.line_start(line)
            for fragment in rows[::step]:
                distance += step
                offset = fragment.cursor_offset(goal.column, eol=eol)
                if count_virtual_rows or offset is not None:
                    remaining -= 1
                if offset is None:
                    continue
                target = start + offset
                traveled = distance
                if remaining <= 0:
                    return target, traveled
        return target, traveled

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
        direction = -1 if motion in {"b", "B", "[w", "[W"} else 1
        edge = motion in WORD_END_MOTIONS
        subwords = motion in SUBWORD_MOTIONS
        big = motion in {"W", "B", "E"}
        previous_row = row
        for target in range(row, doc.line_count if direction > 0 else -1, direction):
            line = doc.line(target)
            offsets = [last if edge else start for start, _, last, blank in word_runs(line, big, subwords=subwords)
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

    def _paragraph(self, row, motion, count, *, operator):
        doc = self.document
        forward = motion == "}"
        edge = doc.line_count - 1 if forward else 0
        step = 1 if forward else -1
        seen_text = bool(doc.line(row))
        target = edge
        for candidate in range(row + step, edge + step, step):
            line = doc.line(candidate)
            boundary = not line or line.startswith("\f") or (
                line.startswith(".") and line[1:3].ljust(2) in PARAGRAPH_MACROS
            )
            if boundary and (seen_text or line):
                count -= 1
                if not count:
                    target = candidate
                    break
                seen_text = False
            seen_text = seen_text or bool(line)
        if count > 1:
            self._stop_playback("Not enough paragraph boundaries")
            return None
        if forward and target == edge:
            end = doc.line_end(target)
            # The final character is included when a forward motion reaches EOF.
            return end if operator else self._normal_position(end)
        return doc.line_start(target)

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

    def _pair_object(self, command):
        pair = DELIMITERS[command.motion[-1]]
        bounds = delimiter_bounds(self.document, self.cursor, pair, self._line_comment_token(), command.count)
        if bounds is None:
            return None
        start, end = bounds
        doc = self.document
        first, column = doc.coordinates(start)
        last, last_column = doc.coordinates(end)
        if command.motion.startswith("a"):
            end += 1
            if pair[0] == pair[1]:
                trailing = doc.line(last)[last_column + 1:]
                space = len(trailing) - len(trailing.lstrip(" \t"))
                if not space:
                    leading = doc.line(first)[:column]
                    start -= len(leading) - len(leading.rstrip(" \t"))
                end += space
            return start, end, False
        start += 1
        if first == last:
            return start, end, False
        after_opening = not doc.line(first)[column + 1:].strip(" \t")
        before_closing = not doc.line(last)[:last_column].strip(" \t")
        if after_opening:
            start = doc.line_start(first + 1)
        if after_opening and before_closing:
            return start, doc.line_start(last), True
        if before_closing:
            end = doc.line_end(last - 1)
        return start, end, False

    def _visual_object(self, command):
        if command.motion in WORD_OBJECTS:
            self._visual_word_object(command)
            return
        if self.mode == "visual-block":
            return
        if command.motion in SYNTAX_OBJECTS:
            bounds = self._syntax_object(command)
        else:
            bounds = self._pair_object(command)
        if bounds is None:
            return
        self._select_range(*bounds[:2])

    def _select_range(self, start, end, *, backward=None):
        if start >= end:
            return
        if backward is None:
            backward = self.visual_anchor is not None and self.cursor < self.visual_anchor
        if self.visual_session is None:
            self.visual_session = VisualSession(self.cursor)
        self.visual_anchor, self.cursor = self._range_endpoints(start, end, backward=backward)
        self.goal_column = None
        self.mode = "visual"

    def _inclusive_selection_end(self, end):
        doc = self.document
        row, column = doc.coordinates(end)
        return self._normal_position(end - 1) if column else doc.line_end(row - 1)

    def _visual_match_head(self, start, end):
        if start >= end or start != self._normal_position(start, allow_eol=True):
            return None
        head = self._inclusive_selection_end(end)
        if self._selection_bounds(self.document, start, head, "visual")[1] == end:
            return head
        return None

    def _syntax_object(self, command):
        if self.structure is None:
            self._stop_playback("Syntax text objects require a syntax tree")
            return None
        kind = SYNTAX_KINDS[command.motion[-1]]
        result = self.structure.text_object(self.cursor, kind, command.count, around=command.motion[0] == "a")
        if result is None:
            label = "XML element" if kind == "xml-element" else kind
            self._stop_playback(f"No matching {label} text object")
        return result

    def _distinct_syntax_carets(self, command, primary, others):
        if self.structure is None:
            return []
        kind = SYNTAX_KINDS[command.motion[-1]]
        around = command.motion[0] == "a"
        first = self.structure.text_object(primary.position.offset, kind, command.count, around=around)
        if first is None:
            return []
        ranges = [first]
        independent = []
        for caret in others:
            bounds = self.structure.text_object(caret.position.offset, kind, command.count, around=around)
            if bounds is None:
                continue
            index = bisect_left(ranges, bounds)
            if ((index and ranges[index - 1][1] > bounds[0])
                    or (index < len(ranges) and bounds[1] > ranges[index][0])):
                continue
            ranges.insert(index, bounds)
            independent.append(caret)
        return independent

    def _syntax_node(self, command):
        if self.structure is None:
            self._stop_playback("Syntax node selection requires a recognized language")
            return
        if self.mode == "visual-block":
            self._stop_playback("Syntax node selection does not support Visual block mode")
            return
        session = self.visual_session
        if command.text == "shrink":
            if session is None or not session.node_history:
                self.status = "No earlier syntax selection"
                return
            cursor, anchor, mode, goal = session.node_history.pop()
            if anchor is None:
                self._visual_exit(None)
            self.cursor, self.visual_anchor, self.mode, self.goal_column = cursor, anchor, mode, goal
            return
        start, end = self._code_action_bounds()
        if self.visual_anchor is None:
            end = start
        if command.text in {"children", "siblings"}:
            self._select_related_syntax_nodes(start, end, siblings=command.text == "siblings")
            return
        bounds = self.structure.named_selection(start, end, command.text)
        if bounds is None or bounds[0] == bounds[1]:
            self._stop_playback("No matching syntax node")
            return
        previous = self.cursor, self.visual_anchor, self.mode, self.goal_column
        backward = {"previous": True, "next": False}.get(command.text)
        self._select_range(*bounds, backward=backward)
        if command.text == "expand":
            self.visual_session.node_history.append(previous)
        else:
            self.visual_session.node_history.clear()

    def _select_related_syntax_nodes(self, start, end, *, siblings):
        doc = self.document
        related = partial(self.structure.named_children, siblings=siblings)
        active_nodes = related(start, end)
        sources = [
            (caret, related(*self._marked_bounds(doc, caret.selection)[:2]) if caret.selection is not None else [])
            for caret in self.extra_cursors
        ]
        session = self.visual_session
        slot = min(session.active_range_slot, len(sources)) if session is not None else 0
        sources.insert(slot, (None, active_nodes))
        if not any(nodes for _, nodes in sources):
            self._stop_playback("No named syntax siblings" if siblings else "No named syntax children")
            return

        # The active range's direction takes precedence when other marks select
        # the same siblings.
        seen = set(active_nodes) if siblings else set()
        self.extra_cursors = []
        for caret, nodes in sources:
            if caret is None:
                slot = len(self.extra_cursors)
                backward = self.visual_anchor is not None and self.cursor < self.visual_anchor
                if nodes:
                    left, right = nodes[0]
                    self._select_range(self._normal_position(left, allow_eol=True), right)
                    nodes = nodes[1:]
            elif not nodes:
                self.extra_cursors.append(caret)
                continue
            else:
                anchor, head = self._marked_endpoints(doc, caret.selection)
                backward = head < anchor
                self._release_caret(caret)
            for left, right in nodes:
                if siblings and caret is not None:
                    span = left, right
                    if span in seen:
                        continue
                    seen.add(span)
                first = self._normal_position(left, allow_eol=True)
                last = self._inclusive_selection_end(right)
                bounds = self._selection_bounds(doc, first, last, "visual")
                anchor, head = (last, first) if backward else (first, last)
                self._store_marked_range(bounds, anchor, head, "visual")

        if self.visual_session is not None:
            self.visual_session.active_range_slot = slot
            self.visual_session.commands = None
            self.visual_session.node_history.clear()
        self.follow_cursors = False

    def _parent_node_target(self, count, *, forward, allow_eol):
        if self.structure is None:
            self._stop_playback("Parent-node motions require a recognized language")
            return None

        target = self.cursor
        for start, end in self.structure.enclosing_nodes(*self._code_action_bounds()):
            boundary = self._normal_position(end if forward else start, allow_eol=allow_eol)
            if (forward and boundary > target) or (not forward and boundary < target):
                target = boundary
                count -= 1
                if not count:
                    break
        return target if target != self.cursor else None

    def _motion_target(self, command, *, insert=False, operator=False):
        doc = self.document
        row, column = doc.coordinates(self.cursor)
        motion, count = command.motion, command.count
        if motion in SYNTAX_MOTIONS:
            if self.structure is None:
                self._stop_playback("Syntax motions require a syntax tree")
                return None
            kind = SYNTAX_MOTION_KINDS[motion[1]]
            target = self.structure.motion(self.cursor, kind, count, forward=motion[0] == "]")
            if target is None:
                label = "XML element" if kind == "xml-element" else kind
                self._stop_playback(f"No {'next' if motion[0] == ']' else 'previous'} {label}")
            return target
        if motion in NODE_BOUNDARY_MOTIONS:
            return self._parent_node_target(count, forward=motion == "me", allow_eol=insert)
        if motion in FIND_MOTIONS:
            return self._find_target(command, row, column)
        if motion == "%":
            comment = self._line_comment_token()
            for position, char in line_brackets(doc.line(row), comment):
                if position >= column and char not in "<>":
                    return match_bracket(doc, doc.line_start(row) + position, char, comment)
            return None
        if motion in {"h", "l"}:
            return self._horizontal(row, column, count if motion == "l" else -count,
                                    insert=insert or operator)
        if motion in {"j", "k"} | SCREEN_MOTIONS:
            shift = count if motion.endswith("j") else -count
            if motion in SCREEN_MOTIONS and self._uses_screen_rows():
                _, width = self._active_pane_size()
                target, _ = self._screen_vertical(row, column, shift, width, allow_eol=insert)
                return target
            return self._vertical(row, column, shift, insert=insert)
        if motion in PAGE_MOTIONS:
            if self.viewport_size is None:
                self._stop_playback("Page motions require viewport dimensions")
                return None
            height, width = self._active_pane_size()
            rows = max(1, height // 2) if motion.startswith("half_") else height
            shift = rows * count * (1 if motion.endswith("_down") else -1)
            if self._uses_screen_rows():
                target, _ = self._screen_vertical(row, column, shift, width, allow_eol=insert, count_virtual_rows=True)
                return target
            return self._vertical(row, column, shift, insert=insert)
        if motion in VIEWPORT_MOTIONS:
            return self._viewport_target(motion, count, row, column, allow_eol=insert)
        if motion in WORD_MOTIONS:
            return self._word(motion, count, operator=operator and motion in WORD_START_TO_END)
        if motion in PARAGRAPH_MOTIONS:
            return self._paragraph(row, motion, count, operator=operator)
        if motion == "0":
            return doc.line_start(row)
        if motion == "|":
            self.goal_column = count - 1
            return self._at_display_column(row, self.goal_column, allow_eol=insert)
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

    def _align_view(self, command):
        if self.changes is not None:
            return
        if command.text == "horizontal-center":
            if not self.soft_wrap:
                self._request_view_alignment(command.text)
            return
        doc = self.document
        if command.counted:
            row, column = doc.coordinates(self.cursor)
            target = min(command.count, doc.line_count) - 1
            if target != row:
                self._record_jump(self._buffer, self.cursor)
                self.cursor = self._normal_position(doc.offset(target, column), allow_eol=self.visual_anchor is not None)
                self.goal_column = None
                if self.visual_session is not None:
                    self.visual_session.commands = None
                    self.visual_session.node_history.clear()
        self._request_view_alignment(command.text)

    def _scroll_view(self, command):
        if self.changes is not None:
            return
        geometry = self._viewport_geometry()
        if geometry is None:
            return
        height, width, previous_row = geometry
        scroll = command.count if command.text == "down" else -command.count
        screen_row = previous_row - scroll
        doc = self.document
        row, column = doc.coordinates(self.cursor)
        wrapped = self._uses_screen_rows()
        if scroll < 0:
            # Do not push the cursor upward if the viewport reaches the start of the document.
            above = self._screen_rows_above(row, column, width, screen_row) if wrapped else row
            screen_row = min(screen_row, above)
        shift = min(max(0, screen_row), height - 1) - screen_row
        if shift:
            visual = self.visual_anchor is not None
            if wrapped:
                target, traveled = self._screen_vertical(row, column, shift, width, allow_eol=visual,
                                                         count_virtual_rows=True)
            else:
                target = self._vertical(row, column, shift, insert=visual)
                traveled = doc.coordinates(target)[0] - row
            screen_row += traveled
            if target != self.cursor:
                self.cursor = target if visual else self._normal_position(target)
                if self.visual_session is not None:
                    self.visual_session.commands = None
                    self.visual_session.node_history.clear()
        screen_row = min(max(0, screen_row), height - 1)
        self._viewport_cursor = self._pane_id, self._buffer.number, screen_row
        self._request_view_alignment(screen_row)

    def _request_view_alignment(self, placement):
        pane = self._panes[self._pane_id]
        self._clear_view_alignment(pane, self._buffer)
        self._view_alignment_sequence += 1
        pane.alignments[self._buffer.number] = ViewAlignment(
            self._view_alignment_sequence, placement, self.document.track(self.cursor, right=False),
        )

    @staticmethod
    def _clear_view_alignment(pane, buffer):
        alignment = pane.alignments.pop(buffer.number, None)
        if alignment is not None:
            buffer.document.release(alignment.position)

    def _motion(self, command):
        visual = self.visual_anchor is not None
        target = self._motion_target(command, insert=visual)
        if target is None:
            return
        if (self.playback is not None and target == self.cursor
                and command.motion in {"h", "j", "k", "l"} | SCREEN_MOTIONS | PARAGRAPH_MOTIONS | PAGE_MOTIONS):
            self._stop_playback("Motion reached a document boundary")
        moved = target != self.cursor
        if command.motion in {"gg", "G", "%"} or (command.motion in PARAGRAPH_MOTIONS | VIEWPORT_MOTIONS and moved):
            self._record_jump(self._buffer, self.cursor)
        elif command.motion in SYNTAX_MOTIONS:
            self._record_jump(self._buffer, self.cursor, precise=True)
        self.cursor = target if visual else self._normal_position(target)
        if moved and command.motion in PAGE_MOTIONS and self.changes is None:
            self._request_view_alignment("keep-row")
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
        self.autoindent = ""
        self.document.commit(self.cursor)
        self.cursor = self._motion_target(command, insert=True)
        self.document.begin(self.cursor)
        self.insert_start, self.insert_count = self.cursor, 1
        self.insert_linewise = False

    def _insert(self, command):
        self.document.begin(self.cursor)
        self.insert_start, self.insert_count = self.cursor, command.count
        self.insert_linewise = False
        self.autoindent = ""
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
        row = self.document.coordinates(self.cursor)[0]
        self.cursor = self.document.line_start(row)
        indent = self._line_indent(self.document.line(row))
        self.document.replace(self.cursor, self.cursor, indent + self.document.line_ending)
        self.cursor += len(indent)
        self.autoindent = indent
        self.insert_start = self.cursor
        self.insert_linewise = True

    def _add_blank_lines(self, command):
        doc = self.document
        above = command.text == "above"
        row = doc.coordinates(self.cursor)[0]
        if self.visual_anchor is not None:
            anchor_row = doc.coordinates(self.visual_anchor)[0]
            row = min(row, anchor_row) if above else max(row, anchor_row)
        if above:
            offset = doc.line_start(row)
        elif row + 1 < doc.line_count:
            offset = doc.line_start(row + 1)
        else:
            offset = doc.line_end(row)
        text = doc.line_ending * command.count
        doc.begin(self.cursor)
        doc.replace(offset, offset, text)
        if above:
            self.cursor += len(text)
            if self.visual_anchor is not None:
                self.visual_anchor += len(text)
        session = self.visual_session
        if session is not None:
            if offset < session.origin or (above and offset == session.origin):
                session.origin += len(text)
            session.node_history.clear()
            session.commands = None
        doc.commit(self.cursor)

    def _line_indent(self, line):
        enabled = self.config.auto_indent
        if enabled is False or (enabled is None and self.language is None):
            return ""
        return leading_indent(line)

    def _python_indent(self, row, prefix):
        doc = self.document
        first = max(0, row - PYTHON_CONTEXT_LINES + 1)
        return python_indent([doc.line(index) for index in range(first, row)] + [prefix], self._indent_unit())

    def _type(self, text):
        self.document.replace(self.cursor, self.cursor, text)
        self.cursor += len(text)
        self.autoindent = ""

    def _apply_insert_changes(self, changes, *, primary=None):
        document = self.document
        insert_start = document.track(min(self.insert_start, len(document.rope)), right=False)
        try:
            self.cursor = apply_changes(document, changes, self.cursor)
            self.insert_start = insert_start.offset
            self.autoindent = ""
        finally:
            document.release(insert_start)
        if primary is not None:
            if self.insert_repeat is None:
                self.insert_repeat = ChangeRepeat(Command("insert"))
            repeat = CompletionEdit(*primary)
            self.insert_repeat.insert_commands.append(repeat)
            return repeat

    def _insert_snippet(self, changes, tabs):
        document = self.document
        checked_changes(document, changes)
        start, end, text = changes[0]
        cursor = self.cursor
        if self.mode != "insert":
            self._insert(Command("insert"))
        self.insert_count = 1
        beginning = document.track(start, right=False)
        repeat = self._apply_insert_changes(changes, primary=(start - cursor, end - cursor, text))
        ending = document.track(beginning.offset + len(text))
        for tab in tabs:
            tab.shift(beginning.offset)
        self.snippet = SnippetSession(tabs, beginning, ending, repeat)
        self._snippet_tab()

    def _snippet_tab(self, *, backward=False):
        session = self.snippet
        current = session.field.number if session.field is not None else 0
        editable = [tab for tab in session.tabs if tab.transform is None]
        if backward:
            number = max((tab.number for tab in editable if 0 < tab.number < current), default=current)
        else:
            number = min((tab.number for tab in editable if current < tab.number), default=0)
        fields = [tab for tab in editable if tab.number == number]
        field = next((tab for tab in fields if tab.preferred), fields[0] if fields else None)
        self.cursor = field.start if field is not None else session.ending.offset
        self.goal_column = None
        if not number:
            self._close_snippet()
            return
        session.field = field
        session.selected = field.start != field.end
        self.status = f"Snippet placeholder {number} · Tab / Shift-Tab"

    def _close_snippet(self):
        session, self.snippet = self.snippet, None
        if session is not None:
            start, end = session.beginning.offset, session.ending.offset
            session.repeat.text = self.document.rope.slice(start, end)
            session.repeat.cursor = min(max(self.cursor, start), end) - start
            self.document.release(session.beginning)
            self.document.release(session.ending)

    def _edit_snippet(self, command):
        session = self.snippet
        field = session.field
        document = self.document
        erase = command.name in {"backspace", "forward_delete"}
        selected = session.selected
        if not selected and ((command.name == "backspace" and self.cursor == field.start)
                             or (command.name == "forward_delete" and self.cursor == field.end)):
            return False
        previous = len(document.pending.changes)
        if selected:
            document.replace(field.start, field.end, "")
            self.cursor = field.start
            session.selected = False
        if not selected or not erase:
            getattr(self, "_" + command.name)(command)
        for change in document.pending.changes[previous:]:
            end = change.start + len(change.removed)
            if not field.start <= change.start <= end <= field.end:
                self._close_snippet()
                return True
            update_tabstops(session.tabs, field, change.start, end, len(change.inserted))
        if not field.start <= self.cursor <= field.end:
            self._close_snippet()
            return True
        column = self.cursor - field.start
        changed = deque((field, *field.ancestors()))
        deadline = monotonic() + TRANSFORM_TIMEOUT
        while changed:
            source = changed.popleft()
            if source not in session.tabs:
                continue
            text = document.rope.slice(source.start, source.end)
            for mirror in session.tabs[:]:
                if mirror is source or mirror.number != source.number:
                    continue
                value = mirror.transform.apply(text, deadline=deadline) if mirror.transform is not None else text
                if document.rope.slice(mirror.start, mirror.end) != value:
                    document.replace(mirror.start, mirror.end, value)
                    update_tabstops(session.tabs, mirror, mirror.start, mirror.end, len(value))
                    changed.extend(mirror.ancestors())
        self.cursor = field.start + column
        return True

    def _move_within_snippet(self, command):
        if command.motion not in {"j", "k"}:
            self.goal_column = None
        target = self._motion_target(command, insert=True)
        session = self.snippet
        if not session.field.start <= target <= session.field.end:
            return False
        self.cursor = target
        self.autoindent = ""
        session.selected = False
        return True

    def _insert_text(self, command):
        char = command.text
        if (char in {")", "]", "}"} and self.language == "python"
                and self.config.auto_indent is not False and self.block_insert is None):
            doc = self.document
            row, column = doc.coordinates(self.cursor)
            prefix = doc.line(row)[:column]
            if not prefix.strip(" \t"):
                _, closer = self._python_indent(row, prefix)
                if closer is not None and closer[0] == char and prefix != closer[1]:
                    self._apply_insert_changes([(doc.line_start(row), self.cursor, closer[1])])
        if (not self.config.auto_pairs or self.block_insert is not None or self.insert_count > 1
                or char not in AUTO_PAIRS and char not in AUTO_PAIRS.values()):
            self._type(char)
            return
        row, column = self.document.coordinates(self.cursor)
        line = self.document.line(row)
        following = line[column:column + 1]
        previous = line[:column]
        quote = char in "'\"`"
        if quote and (len(previous) - len(previous.rstrip("\\"))) % 2:
            self._type(char)
        elif char == following and char in AUTO_PAIRS.values():
            self.cursor += 1
        elif (char in AUTO_PAIRS and (not following or following.isspace() or following in ")]},:;")
              and not (char == "'" and (previous[-1:].isalnum() or previous.endswith("_")))):
            self._type(char + AUTO_PAIRS[char])
            self.cursor -= 1
        else:
            self._type(char)

    def _newline(self, command):
        doc = self.document
        row, column = doc.coordinates(self.cursor)
        line = doc.line(row)
        prefix = line[:column]
        indent = self._line_indent(prefix)
        closer = None
        if self.language == "python" and self.config.auto_indent is not False:
            indent, closer = self._python_indent(row, prefix)
        self._trim_autoindent()
        if (closer is not None and AUTO_PAIRS.get(prefix.rstrip(" \t")[-1:]) == closer[0]
                and line[column:].startswith(closer[0])):
            self._type(doc.line_ending + indent + doc.line_ending + closer[1])
            self.cursor -= len(doc.line_ending) + len(closer[1])
        else:
            self._type(doc.line_ending + indent)
        self.autoindent = indent

    def _trim_autoindent(self):
        if self.autoindent:
            doc = self.document
            row, column = doc.coordinates(self.cursor)
            if column == len(self.autoindent) and doc.line(row) == self.autoindent:
                start = doc.line_start(row)
                doc.replace(start, self.cursor, "")
                if self.insert_start == self.cursor:
                    self.insert_start = start
                self.cursor = start
            self.autoindent = ""

    def _tab(self, command):
        width = self.indent_style
        if not width:
            self._type("\t")
            return
        row, column = self.document.coordinates(self.cursor)
        cells = 0
        for match in GRAPHEME.finditer(self.document.line(row)[:column]):
            cells += cell_width(match[0], cells, self.tab_width)
        self._type(" " * (width - cells % width))

    def _insert_indent(self, command):
        self._shift_insert_lines(indent=True)

    def _insert_outdent(self, command):
        self._shift_insert_lines(indent=False)

    def _shift_insert_lines(self, *, indent):
        doc = self.document
        rows = {doc.coordinates(self.cursor)[0]}
        if self.cursor_insert:
            for caret in self.extra_cursors:
                if caret.insert_start is not None:
                    rows.add(doc.coordinates(caret.position.offset)[0])
                    caret.autoindent = ""
        changes = []
        for row in rows:
            start, end = doc.line_start(row), self._first_nonblank(row)
            if indent:
                changes.append((end, end, self._indent_unit()))
            elif start < end:
                changes.append(self._outdent_change(start, doc.rope.slice(start, end), 1))
        if changes:
            self._apply_insert_changes(changes)

    def _backspace(self, command):
        doc = self.document
        row, column = doc.coordinates(self.cursor)
        if column:
            start = self._horizontal(row, column, -1, insert=True)
        elif row:
            start = doc.line_end(row - 1)
        else:
            return
        end = self.cursor
        if self.config.auto_pairs and self.block_insert is None and self.insert_count == 1 and column:
            line = doc.line(row)
            opening = line[column - 1]
            if column < len(line) and AUTO_PAIRS.get(opening) == line[column]:
                end = self._horizontal(row, column, 1, insert=True)
        doc.replace(start, end, "")
        self.cursor = start
        self.autoindent = ""

    def _forward_delete(self, command):
        doc = self.document
        row, column = doc.coordinates(self.cursor)
        end = self._horizontal(row, column, 1, insert=True)
        if end == self.cursor and row + 1 < doc.line_count:
            end = doc.line_start(row + 1)
        doc.replace(self.cursor, end, "")
        self.autoindent = ""

    def _finish_insert(self, command):
        doc = self.document
        self._trim_autoindent()
        if self.insert_count > 1 and self.cursor >= self.insert_start:
            inserted = doc.rope.slice(self.insert_start, self.cursor)
            separation = ""
            if self.insert_linewise:
                row, column = doc.coordinates(self.insert_start)
                separation = doc.line_ending + self._line_indent(doc.line(row)[:column])
            self._type((separation + inserted) * (self.insert_count - 1))
        block_cursor = self._finish_block_insert() if self.block_insert is not None else None
        row, column = doc.coordinates(self.cursor)
        self.cursor = self._horizontal(row, column, -1, insert=True)
        if block_cursor is not None:
            self.cursor = self._normal_position(block_cursor)
        redo_cursor = self._insert_redo_cursor()
        if block_cursor is not None:
            redo_cursor = self.cursor
        doc.commit(redo_cursor)
        self.mode = "normal"

    def _insert_redo_cursor(self):
        doc = self.document
        start = doc.pending.before_cursor if self.insert_linewise else self.insert_start
        return min(start, len(doc.rope))

    def _line_operation(self, first, last, command, *, first_nonblank=False):
        doc = self.document
        name = command.name
        _, column = doc.coordinates(self.cursor)
        start, end = self._line_bounds(first, last)
        text = doc.rope.slice(start, end)
        if last + 1 == doc.line_count:
            text += doc.line_ending
        self._write_register(Register(text, linewise=True), command.register)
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

    def _line_bounds(self, first, last, *, document=None):
        doc = self.document if document is None else document
        end = doc.line_start(last + 1) if last + 1 < doc.line_count else doc.line_end(last)
        return doc.line_start(first), end

    def _visual_char(self, command):
        self._set_visual("visual", command)

    def _visual_line(self, command):
        self._set_visual("visual-line", command)

    def _visual_block(self, command):
        self._set_visual("visual-block", command)

    def _set_visual(self, mode, command):
        if self.mode == mode:
            self._visual_exit(None)
            return
        if self.visual_anchor is None:
            previous = self._buffer.last_selection
            if command.counted and previous is not None:
                extent = previous.extent
                count = command.count
                rows, cells = extent.rows, extent.cells
                if extent.mode != "visual" or rows:
                    rows = (rows + 1) * count - 1
                if extent.mode == "visual-block" or extent.mode == "visual" and not rows:
                    cells *= count
                self._restore_visual_extent(replace(extent, rows=rows, cells=cells))
                self.visual_session.commands = []
                if self.block_replay is not None:
                    rect, self.block_replay = self.block_replay, None
                    self.goal_column = float("inf") if rect.right is None else rect.right - 1
                    self.cursor = self._at_display_column(rect.last, self.goal_column, allow_eol=True)
                return
            self.visual_session = VisualSession(self.cursor)
            self.visual_anchor = self.cursor
            if command.count > 1:
                row, column = self.document.coordinates(self.cursor)
                if mode == "visual-line":
                    self.cursor = self._vertical(row, column, command.count - 1)
                else:
                    self.cursor = self._horizontal(row, column, command.count - 1)
        self.mode = mode

    def _visual_exit(self, command):
        if self.visual_anchor is not None:
            self._remember_visual_selection()
        self.visual_anchor = None
        self.visual_session = None
        self.block_replay = None
        self.mode = "normal"
        if command is not None:
            self.goal_column = None
        self.cursor = self._normal_position(self.cursor)

    def _collapse_visual_ranges(self, command):
        self._visual_exit(command)
        doc = self.document
        for caret in self.extra_cursors:
            selection = caret.selection
            if selection is not None:
                # Keep the tracked head so undo and redo still follow this endpoint.
                doc.release(caret.position)
                doc.release(selection.anchor)
                caret.position = selection.head
                caret.position.offset = self._normal_position(caret.position.offset)
                caret.selection = None
                caret.column = None
        self._merge_carets(self.cursor)

    def _keep_primary_selection(self, command):
        self._release_buffer_carets(self.document, self.extra_cursors)
        self.extra_cursors = []
        self.visual_session.active_range_slot = 0

    def _select_all(self, command):
        if self.visual_session is None:
            self.visual_session = VisualSession(self.cursor)
        self.visual_session.commands = []
        end = len(self.document.rope)
        self.visual_anchor = 0
        self.cursor = self._inclusive_selection_end(end) if end else 0
        self.mode = "visual"
        self.block_replay = self.goal_column = None
        self._keep_primary_selection(command)

    def _adjust_line_bounds(self, command):
        doc = self.document
        rectangular = self.mode == "visual-block"
        if command.text == "shrink" and rectangular:
            self._stop_playback("Shrink characterwise or linewise Visual ranges")
            return
        if self.visual_anchor is None:
            row = doc.rope.char_to_line(self.cursor)
            active = self._line_bound_endpoints(self.cursor, self.cursor, row, row, command, backward=False)
            self.visual_session = VisualSession(self.cursor)
        else:
            active = self._line_bound_endpoints(
                *self._visual_bounds(), command, backward=self.cursor < self.visual_anchor, rectangular=rectangular,
            )
        if active is not None:
            self.visual_anchor, self.cursor = active
            self.mode = "visual"
            self.block_replay = self.goal_column = None

        for caret in self.extra_cursors:
            selection = caret.selection
            if selection is None:
                continue
            anchor, head = self._marked_endpoints(doc, selection)
            endpoints = self._line_bound_endpoints(
                *self._marked_bounds(doc, selection), command, backward=head < anchor,
            )
            if endpoints is not None and (selection.mode != "visual" or endpoints != (anchor, head)):
                bounds = self._selection_bounds(doc, *endpoints, "visual")
                self._replace_marked_range(caret, bounds, *endpoints, "visual")

    def _line_bound_endpoints(self, start, end, first, last, command, *, backward, rectangular=False):
        if command.text == "extend":
            return self._range_endpoints(*self._line_bounds(first, last), backward=backward)
        doc = self.document
        if command.text in {"above", "below", "select-above", "select-below"}:
            if start < end and not rectangular:
                last = doc.rope.char_to_line(end - 1)
            count = command.count
            if rectangular or (start, end) != self._line_bounds(first, last):
                count -= 1
            above = command.text in {"above", "select-above"}
            # Selection motions keep the existing anchor line. Extension
            # instead anchors the far line so it always grows the range.
            starts_backward = backward if command.text.startswith("select-") else above
            anchor, head = (last, first) if starts_backward else (first, last)
            if above:
                head = max(0, head - count)
            else:
                head = min(head + count, doc.line_count - 1)
            first, last = sorted((anchor, head))
            return self._range_endpoints(
                *self._line_bounds(first, last), backward=head < anchor or (head == anchor and above),
            )
        if start >= end:
            return None

        first = doc.rope.char_to_line(start)
        last = doc.rope.char_to_line(end - 1)
        if first == last:
            return None
        left, right = self._line_bounds(first, last)
        if (start, end) == (left, right):
            return None
        if start != left:
            left = doc.line_start(first + 1)
        if end != right:
            right = doc.line_start(last)
        return self._range_endpoints(left, right, backward=backward)

    def _range_endpoints(self, start, end, *, backward):
        stop = self._inclusive_selection_end(end) if start < end else start
        return (stop, start) if backward else (start, stop)

    def _forget_selection(self, buffer):
        previous = buffer.last_selection
        if previous is not None:
            buffer.document.release(previous.anchor[0])
            buffer.document.release(previous.cursor[0])
            buffer.last_selection = None

    def _remember_visual_selection(self):
        doc = self.document
        self._forget_selection(self._buffer)
        points = []
        for offset in (self.visual_anchor, self.cursor):
            row, column = doc.coordinates(offset)
            points.append((doc.track(doc.line_start(row), undoable=True), column))
        self._buffer.last_selection = LastSelection(*points, self._visual_extent())

    def _reselect(self, command):
        previous = self._buffer.last_selection
        if previous is None:
            self._stop_playback("No previous Visual selection in this buffer")
            return
        doc = self.document
        if self.visual_anchor is not None:
            self._remember_visual_selection()
        self.mode = previous.extent.mode
        self.block_replay = None
        self.visual_session = VisualSession(self.cursor, commands=None)
        self.visual_anchor, self.cursor = (
            doc.offset(doc.coordinates(position.offset)[0], column)
            for position, column in (previous.anchor, previous.cursor)
        )
        self.goal_column = float("inf") if previous.extent.to_eol else None

    def _visual_swap(self, command):
        if self.mode == "visual-block" and command.text == "O":
            self._swap_block_corners()
            return
        ensure_forward = command.text == "forward"
        all_ranges = command.text == "all" or ensure_forward
        if all_ranges:
            for caret in self.extra_cursors:
                selection = caret.selection
                if selection is not None and (not ensure_forward or selection.head.offset < selection.anchor.offset):
                    caret.selection = replace(selection, anchor=selection.head, head=selection.anchor)
        if ensure_forward and self.cursor >= self.visual_anchor:
            return
        self.cursor, self.visual_anchor = self.visual_anchor, self.cursor
        if all_ranges and self.mode == "visual-block" and self.goal_column == float("inf"):
            return
        self.goal_column = None

    def _block_rectangle(self, *, view=None, tab_width=None):
        if view is None and self.block_replay is not None:
            return self.block_replay
        view = self if view is None else view
        tab_width = self.tab_width if tab_width is None else tab_width
        doc = view.document
        anchor_row, anchor_column = doc.coordinates(view.visual_anchor)
        row, column = doc.coordinates(view.cursor)
        start_left, start_end = cell_bounds(doc.line(anchor_row), anchor_column, tab_width)
        left, end = cell_bounds(doc.line(row), column, tab_width)
        right = None if view.goal_column == float("inf") else max(start_end, end)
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

    def _visual_bounds(self, *, view=None):
        view = self if view is None else view
        return self._selection_bounds(view.document, view.visual_anchor, view.cursor, view.mode)

    def _selection_bounds(self, doc, anchor, head, mode):
        start, last = sorted((anchor, head))
        first_row, _ = doc.coordinates(start)
        last_row, column = doc.coordinates(last)
        if mode == "visual-line":
            start, end = self._line_bounds(first_row, last_row, document=doc)
        else:
            end = self._horizontal(last_row, column, 1, insert=True, document=doc)
            if end == last and last_row + 1 < doc.line_count:
                end = doc.line_start(last_row + 1)
        return start, end, first_row, last_row

    def _mark_visual_range(self, command):
        if self.mode == "visual-block":
            self.status = "Mark a characterwise or linewise Visual range"
            return
        anchor = self._normal_position(self.visual_anchor, allow_eol=True)
        head = self._normal_position(self.cursor, allow_eol=True)
        bounds = self._selection_bounds(self.document, anchor, head, self.mode)
        start = bounds[0]
        caret = next((caret for caret in self.extra_cursors
                      if caret.position.offset == start and caret.selection is None), None)
        self._store_marked_range(bounds, anchor, head, self.mode, caret=caret)
        self._visual_exit(None)
        self.follow_cursors = False

    def _store_marked_range(self, bounds, anchor, head, mode, *, caret=None):
        doc = self.document
        if caret is None:
            caret = Caret(doc.track(bounds[0], undoable=True))
            self.extra_cursors.append(caret)
        caret.selection = MarkedSelection(doc.track(anchor, undoable=True), doc.track(head, undoable=True), mode,
                                           doc.change_count, bounds)

    def _park_active_range(self, slot):
        self._store_marked_range(self._visual_bounds(), self.visual_anchor, self.cursor, self.mode)
        self.extra_cursors.insert(slot, self.extra_cursors.pop())

    def _replace_marked_range(self, caret, bounds, anchor, head, mode):
        doc = self.document
        self._release_marked_selection(doc, caret)
        if caret.position.offset != bounds[0]:
            doc.release(caret.position)
            caret.position = doc.track(bounds[0], undoable=True)
        self._store_marked_range(bounds, anchor, head, mode, caret=caret)

    def _marked_bounds(self, document, selection):
        if selection.revision == document.change_count:
            return selection.bounds
        anchor, head = self._marked_endpoints(document, selection)
        return self._selection_bounds(document, anchor, head, selection.mode)

    def _marked_endpoints(self, document, selection):
        if selection.revision == document.change_count:
            return selection.anchor.offset, selection.head.offset
        anchor = self._normal_position(selection.anchor.offset, document=document, allow_eol=True)
        head = self._normal_position(selection.head.offset, document=document, allow_eol=True)
        return anchor, head

    def _trimmed_visual_endpoints(self, start, end, *, backward):
        text = self.document.rope.slice(start, end)
        without_leading = text.lstrip()
        if not without_leading:
            return None
        # Snap to whole graphemes, including when whitespace has a combining mark.
        first = self._normal_position(end - len(without_leading))
        last = self._inclusive_selection_end(start + len(text.rstrip()))
        return (last, first) if backward else (first, last)

    def _trim_visual_ranges(self, command):
        if self.mode == "visual-block":
            self._stop_playback("Trim characterwise or linewise Visual ranges")
            return

        doc = self.document
        active = self._trimmed_visual_endpoints(*self._visual_bounds()[:2], backward=self.cursor < self.visual_anchor)
        remaining = []
        for caret in self.extra_cursors:
            selection = caret.selection
            if selection is not None:
                anchor, head = self._marked_endpoints(doc, selection)
                bounds = self._marked_bounds(doc, selection)
                trimmed = self._trimmed_visual_endpoints(*bounds[:2], backward=head < anchor)
                if trimmed is None:
                    self._release_caret(caret)
                    continue
                if trimmed != (anchor, head) or selection.mode != "visual":
                    bounds = self._selection_bounds(doc, *trimmed, "visual")
                    self._replace_marked_range(caret, bounds, *trimmed, "visual")
            remaining.append(caret)
        self.extra_cursors = remaining

        if active is None:
            promoted = max((caret for caret in remaining if caret.selection is not None),
                           key=lambda caret: self._marked_bounds(doc, caret.selection)[:2], default=None)
            if promoted is None:
                self._visual_exit(command)
                return
            active = self._marked_endpoints(doc, promoted.selection)
            self.extra_cursors.remove(promoted)
            self._release_caret(promoted)

        self.visual_anchor, self.cursor = active
        self.mode = "visual"
        self.goal_column = None
        self.visual_session.commands = None
        self.visual_session.node_history.clear()

    def _activate_visual_range(self, command):
        remove_active = command.text == "remove"
        if not self._has_marked_ranges():
            if remove_active:
                self._stop_playback("No other Visual ranges")
            return
        if self.mode == "visual-block" and not remove_active:
            self._stop_playback("Activate characterwise or linewise Visual ranges")
            return

        doc = self.document
        session = self.visual_session
        bounds = self._visual_bounds()
        active_span = bounds[:2]
        if self.mode == "visual-block":
            rect = self._block_rectangle()
            right = rect.right if rect.right is not None else float("inf")
            active_span = (self._at_display_column(rect.first, rect.left, allow_eol=True),
                           self._at_display_column(rect.last, right, allow_eol=True))
        # Keep a slot for the active range so ranges with identical spans have
        # a stable order when they trade places.
        slots = self.extra_cursors.copy()
        active_slot = min(session.active_range_slot, len(slots))
        slots.insert(active_slot, None)
        active = (active_span, active_slot)
        ordered = [active]
        ordered.extend((self._marked_bounds(doc, caret.selection)[:2], slot)
                       for slot, caret in enumerate(slots) if caret is not None and caret.selection is not None)
        ordered.sort()
        if command.text in {"first", "last"}:
            index = 0 if command.text == "first" else -1
        elif remove_active:
            index = ordered.index(active)
            index += 1 if index < len(ordered) - 1 else -1
        else:
            step = command.count if command.text == "forward" else -command.count
            index = (ordered.index(active) + step) % len(ordered)
        _, next_slot = ordered[index]
        if next_slot == active_slot:
            return

        if remove_active:
            slots.pop(active_slot)
            if next_slot > active_slot:
                next_slot -= 1
        else:
            parked = Caret(doc.track(bounds[0], undoable=True))
            self._store_marked_range(bounds, self.visual_anchor, self.cursor, self.mode, caret=parked)
            slots[active_slot] = parked
        self._promote_marked_range(slots.pop(next_slot))
        self.extra_cursors = slots
        session.active_range_slot = next_slot

    def _promote_marked_range(self, caret):
        self.visual_anchor, self.cursor = self._marked_endpoints(self.document, caret.selection)
        self.mode = caret.selection.mode
        self._release_caret(caret)
        self.block_replay = self.goal_column = None
        self.visual_session.commands = None
        self.visual_session.node_history.clear()

    def _copy_visual_ranges(self, command):
        if self.mode == "visual-block":
            self._stop_playback("Copy characterwise or linewise Visual ranges")
            return

        doc = self.document
        session = self.visual_session
        active = self.visual_anchor, self.cursor, self.mode
        sources = [(None, *active)]
        sources.extend((caret, *self._marked_endpoints(doc, caret.selection), caret.selection.mode)
                       for caret in self.extra_cursors if caret.selection is not None)
        known = {}
        for caret, anchor, head, mode in sources:
            start, end, _, _ = self._selection_bounds(doc, anchor, head, mode)
            known.setdefault((start, end, mode), caret)

        slot = min(session.active_range_slot, len(self.extra_cursors))
        original_count = len(self.extra_cursors)
        promoted = None
        direction = -1 if command.text == "above" else 1
        for caret, anchor, head, mode in sources:
            for bounds, new_anchor, new_head in self._visual_range_copies(
                anchor, head, mode, direction, command.count,
            ):
                key = bounds[0], bounds[1], mode
                if key not in known:
                    self._store_marked_range(bounds, new_anchor, new_head, mode)
                    known[key] = self.extra_cursors[-1]
                if caret is None:
                    promoted = known[key]

        if promoted is not None:
            self._park_active_range(slot)
            next_slot = self.extra_cursors.index(promoted)
            self._promote_marked_range(self.extra_cursors.pop(next_slot))
            session.active_range_slot = next_slot
        elif len(self.extra_cursors) != original_count:
            session.commands = None
            session.node_history.clear()

    def _visual_range_copies(self, anchor, head, mode, direction, count):
        doc = self.document
        anchor_row, anchor_offset = doc.coordinates(anchor)
        head_row, head_offset = doc.coordinates(head)
        anchor_column = self._display_column(anchor_row, anchor_offset)
        head_column = self._display_column(head_row, head_offset)
        step = direction * (abs(anchor_row - head_row) + 1)
        limit = doc.line_count - max(anchor_row, head_row) if direction > 0 else -min(anchor_row, head_row) - 1

        for offset in range(step, limit, step):
            if mode == "visual-line":
                new_anchor = doc.line_start(anchor_row + offset)
                new_head = doc.line_start(head_row + offset)
            else:
                new_anchor = self._at_display_column(anchor_row + offset, anchor_column, allow_eol=True)
                new_head = self._at_display_column(head_row + offset, head_column, allow_eol=True)
                if (self._display_column(*doc.coordinates(new_anchor)) != anchor_column
                        or self._display_column(*doc.coordinates(new_head)) != head_column):
                    continue
            bounds = self._selection_bounds(doc, new_anchor, new_head, mode)
            if bounds[0] < bounds[1]:
                yield bounds, new_anchor, new_head
                count -= 1
                if not count:
                    return

    def _ordered_visual_ranges(self):
        doc = self.document
        ranges = [VisualRange(*self._visual_bounds(), self.mode == "visual-line", True, [])]
        for caret in self.extra_cursors:
            if caret.selection is not None:
                ranges.append(VisualRange(*self._marked_bounds(doc, caret.selection),
                                          caret.selection.mode == "visual-line", False, [caret]))
        return sorted(ranges, key=lambda item: (item.start, item.end))

    def _visual_ranges(self, *, join_lines, merge="overlapping"):
        merged = []
        for current in self._ordered_visual_ranges():
            previous = merged[-1] if merged else None
            if previous is not None and (
                merge == "all" or current.start < previous.end or current.start == previous.start
                or (merge == "touching" and current.start == previous.end)
                or (join_lines and current.linewise and previous.linewise and current.first <= previous.last + 1)
            ):
                previous.end = max(previous.end, current.end)
                previous.last = max(previous.last, current.last)
                previous.linewise = previous.linewise and current.linewise
                previous.primary = previous.primary or current.primary
                previous.carets.extend(current.carets)
            else:
                merged.append(current)
        return merged

    def _merge_visual_ranges(self, command):
        if self.mode == "visual-block":
            self._stop_playback("Merge characterwise or linewise Visual ranges")
            return
        doc = self.document
        retired = set()
        for item in self._visual_ranges(join_lines=False, merge=command.text):
            if len(item.carets) + item.primary < 2:
                continue
            mode = "visual-line" if item.linewise else "visual"
            if item.linewise:
                last = doc.line_start(item.last)
            else:
                last = self._inclusive_selection_end(item.end) if item.start < item.end else item.start
            if item.primary:
                backward = self.cursor < self.visual_anchor
                self.visual_anchor, self.cursor = (last, item.start) if backward else (item.start, last)
                self.mode = mode
                self.goal_column = None
                self.visual_session.commands = None
                self.visual_session.node_history.clear()
                redundant = item.carets
            else:
                caret, *redundant = item.carets
                backward = caret.selection.head.offset < caret.selection.anchor.offset
                anchor, head = (last, item.start) if backward else (item.start, last)
                bounds = self._selection_bounds(doc, anchor, head, mode)
                self._release_marked_selection(doc, caret)
                caret.position.offset = item.start
                self._store_marked_range(bounds, anchor, head, mode, caret=caret)
            for caret in redundant:
                retired.add(id(caret))
                self._release_caret(caret)
        if retired:
            self.extra_cursors = [caret for caret in self.extra_cursors if id(caret) not in retired]

    def _has_marked_ranges(self):
        return any(caret.selection is not None for caret in self.extra_cursors)

    def _visual_extent(self):
        doc = self.document
        if self.mode == "visual-block":
            rect = self._block_rectangle()
            cells = rect.right - rect.left if rect.right is not None else 0
            return VisualExtent(self.mode, rect.last - rect.first, cells, rect.right is None)
        start, end, first, last = self._visual_bounds()
        if self.mode == "visual-line":
            return VisualExtent(self.mode, last - first, 0, self.goal_column == float("inf"))
        stop_column = min(end, doc.line_end(last)) - doc.line_start(last)
        cells = self._display_column(last, stop_column)
        if end > doc.line_end(last):
            cells += 1
        if first == last:
            cells -= self._display_column(first, start - doc.line_start(first))
        return VisualExtent(self.mode, last - first, cells, self.goal_column == float("inf"))

    def _restore_visual_extent(self, extent):
        doc = self.document
        self.visual_session = VisualSession(self.cursor, commands=None)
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

    def _block_edit(self, command, source):
        doc = self.document
        rect = self._block_rectangle()
        operation = command.text
        origin = self.visual_session.origin
        self._visual_exit(None)
        self.goal_column = None
        self.cursor = self._at_display_column(rect.first, rect.left)
        if operation in {"block_insert", "block_append"}:
            doc.begin(origin)
            self._start_block_insert(rect, append=operation == "block_append", keep_cursor=True)
            return

        slices = self._block_slices(rect)
        if not command.motion and operation != "put_keep_register":
            destination = "" if operation == "put" else command.register
            self._write_register(self._block_register(rect, slices), destination)
        if operation == "yank" and not command.motion:
            return

        doc.begin(origin)
        replacing_with_newline = command.motion == "replace" and command.text == "\n"
        for row, item in reversed(slices):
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

    def _block_slices(self, rect):
        return [
            (row, slice_cells(self.document.line(row), rect.left, rect.right, self.tab_width))
            for row in range(rect.first, rect.last + 1)
        ]

    def _block_register(self, rect, slices):
        doc = self.document
        width = rect.right - rect.left if rect.right is not None else max(item.cells for _, item in slices)
        lines = []
        for row, item in slices:
            if rect.right is None and line_width(doc.line(row), self.tab_width) < rect.left:
                lines.append(" " * (width + 1))
            else:
                lines.append(item.selected)
        return Register(doc.line_ending.join(lines), block_width=max(1, width))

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

    def _visual_edit(self, command, *, source=None):
        edit = command.text
        if source is None and edit in {"put", "put_keep_register"}:
            source = self._read_register(command.register)
            if command.register and not source.text:
                self._stop_playback("Register is empty")
                return
        if self.mode == "visual-block":
            self._block_edit(command, source)
            return
        if self._has_marked_ranges():
            self._edit_marked_ranges(command, source)
            return
        doc = self.document
        origin = self.visual_session.origin
        start, end, first_row, last_row = self._visual_bounds()
        linewise = self.mode == "visual-line"
        active_row, active_column = doc.coordinates(self.cursor)
        desired_column = self.goal_column
        if desired_column is None or isinstance(desired_column, ScreenGoal):
            desired_column = self._display_column(active_row, active_column)
        final_line = last_row == doc.line_count - 1
        removed = self._visual_range_text(start, end, linewise=linewise, final_line=final_line)
        self._visual_exit(None)
        if edit != "put_keep_register" and (removed or edit == "yank"):
            self._write_register(Register(removed, linewise), "" if edit == "put" else command.register)
        self.goal_column = None
        if edit == "yank":
            # A backward linewise yank leaves the cursor on its upper endpoint.
            if not linewise or active_row != first_row or first_row == last_row:
                self.cursor = self._normal_position(start)
            return
        if edit in {"put", "put_keep_register"}:
            doc.begin(origin)
            self._visual_paste(start, end, linewise, final_line, source, command.count)
            return
        doc.begin(origin)
        if edit == "change" and linewise:
            end = doc.line_end(last_row)
        if linewise and edit == "delete" and final_line and first_row:
            start = doc.line_end(first_row - 1)
        self._replace_operator(start, end, edit)
        if edit == "delete":
            if linewise:
                row = min(first_row, doc.line_count - 1)
                self.cursor = self._at_display_column(row, desired_column)
            doc.commit(self.cursor)

    def _visual_range_text(self, start, end, *, linewise, final_line):
        text = self.document.rope.slice(start, end)
        return text + self.document.line_ending if linewise and final_line else text

    def _visual_range_fragments(self, ranges):
        doc = self.document
        for item in ranges:
            # Leave a whole-line range's final separator at its original location.
            yield doc.rope.slice(item.start, doc.line_end(item.last) if item.linewise else item.end)

    def _edit_marked_ranges(self, command, source=None, *, clipboard=False):
        edit = command.text
        if source is not None and source.block_width:
            self.status = "A block register requires a single Visual selection"
            return
        doc = self.document
        removes_lines = edit == "delete" or (source is not None and not source.text)
        ranges = self._visual_ranges(join_lines=removes_lines)
        ending = doc.line_ending
        linewise = all(item.linewise for item in ranges)
        text = ending.join(self._visual_range_fragments(ranges))
        value = Register(text + ending if linewise else text, linewise)
        if clipboard and value.text:
            try:
                clipboard_text(value.text)
            except ValueError as error:
                self._stop_playback(str(error))
                return
        elif not clipboard and edit != "put_keep_register":
            self._write_register(value, "" if edit == "put" else command.register)

        origin = self.visual_session.origin
        self._visual_exit(None)
        self.goal_column = None
        if edit == "yank":
            self._finish_marked_ranges(ranges, [item.start for item in ranges])
            return

        edits = []
        positions = []
        shift = 0
        for item in ranges:
            start, end = item.start, item.end
            final_line = item.last == doc.line_count - 1
            if source is not None:
                start, text, cursor = self._visual_paste_edit(
                    start, item.linewise, final_line, source, command.count,
                )
            else:
                text = ""
                if item.linewise and edit == "change":
                    end = doc.line_end(item.last)
                elif item.linewise and final_line and item.first:
                    start = doc.line_end(item.first - 1)
                cursor = start
            # A linewise deletion at EOF also removes the preceding line break.
            # An earlier range may already account for those characters.
            if edits and start < edits[-1][1]:
                start = edits[-1][1]
                cursor = max(cursor, start)
            edits.append((start, end, text))
            positions.append(cursor + shift)
            shift += len(text) - (end - start)

        doc.begin(origin)
        for start, end, text in reversed(edits):
            doc.replace(start, end, text)
        for index, (item, (_, _, text)) in enumerate(zip(ranges, edits, strict=True)):
            cursor = min(positions[index], len(doc.rope))
            if source is not None and (item.linewise or source.linewise) and text:
                cursor = self._first_nonblank(doc.coordinates(cursor)[0])
            positions[index] = cursor
        self._finish_marked_ranges(ranges, positions, insert=edit == "change")
        if edit != "change":
            doc.commit(self.cursor)

    def _finish_marked_ranges(self, ranges, positions, *, insert=False):
        doc = self.document
        if not insert:
            positions = [self._normal_position(offset) for offset in positions]
        self.cursor = next(offset for item, offset in zip(ranges, positions, strict=True) if item.primary)
        unselected = [caret for caret in self.extra_cursors if caret.selection is None]
        self.extra_cursors = []
        seen = {self.cursor}
        for item, offset in zip(ranges, positions, strict=True):
            for caret in item.carets:
                if item.primary or offset in seen:
                    self._release_caret(caret)
                    continue
                self._release_marked_selection(doc, caret)
                caret.position.offset = offset
                caret.column = None
                caret.register = Register()
                if insert:
                    caret.insert_start = doc.track(offset, right=False)
                    caret.insert_count = 1
                    caret.autoindent = ""
                seen.add(offset)
                self.extra_cursors.append(caret)
        self.cursor_insert = insert and bool(self.extra_cursors)
        for caret in unselected:
            if caret.position.offset in seen:
                self._release_caret(caret)
            else:
                seen.add(caret.position.offset)
                self.extra_cursors.append(caret)
        if insert:
            self._insert(Command("insert"))

    def _visual_alignment_head(self, item):
        if item.primary:
            anchor, head = self.visual_anchor, self.cursor
        else:
            anchor, head = self._marked_endpoints(self.document, item.carets[0].selection)
        return item.start if head < anchor else min(item.end, self.document.line_end(item.last))

    def _align_visual_ranges(self, command):
        if self.mode == "visual-block":
            self._stop_playback("Align independent single-line Visual ranges")
            return
        ranges = self._visual_ranges(join_lines=False)
        if any(item.first != item.last for item in ranges):
            self._stop_playback("Align independent single-line Visual ranges")
            return

        doc = self.document
        align_heads = command.text == "head"
        tab_width = self.tab_width
        groups = []
        previous = {}
        for row, items in groupby(ranges, key=lambda item: item.first):
            previous[row] = doc.line_start(row), 0
            for index, item in enumerate(items):
                if index == len(groups):
                    groups.append([])
                groups[index].append(item)

        padding = {}
        for group in groups:
            columns = []
            tab_residues = set()
            for item in group:
                offset, column = previous[item.first]
                start_column = self._display_text(doc.rope.slice(offset, item.start), column)
                head = self._visual_alignment_head(item) if align_heads else item.start
                text = doc.rope.slice(item.start, head)
                head_column = self._display_text(text, start_column)
                tab = text.find("\t")
                tab_phase = None
                if tab >= 0:
                    tab_phase = self._display_text(text[:tab], start_column) % tab_width
                    tab_residues.add(head_column % tab_width)
                columns.append((item, head, head_column, tab_phase))

            target = max(column for _, _, column, _ in columns)
            if len(tab_residues) > 1:
                self._stop_playback("Cannot align selection heads with incompatible tab stops")
                return
            if tab_residues:
                # Padding before a tab can move the head only by whole tab stops.
                target += (tab_residues.pop() - target) % tab_width
            for item, head, column, tab_phase in columns:
                spaces = target - column
                if spaces and tab_phase is not None:
                    spaces -= tab_phase
                padding[item.start] = spaces, head
                previous[item.first] = head, target

        edits = []
        positions = []
        shift = 0
        for item in ranges:
            spaces, head = padding[item.start]
            if spaces:
                edits.append((item.start, item.start, " " * spaces))
                shift += spaces
            cursor = self._inclusive_selection_end(head) if head > item.start else item.start
            positions.append(cursor + shift)
        if not edits:
            return

        origin = self.visual_session.origin
        self._visual_exit(command)
        apply_changes(doc, edits, origin)
        self._finish_marked_ranges(ranges, positions)
        doc.commit(self.cursor)

    def _rotate_selection_contents(self, command):
        if self.mode == "visual-block":
            self._stop_playback("Rotate characterwise or linewise Visual ranges")
            return
        ranges = self._visual_ranges(join_lines=False)
        if len(ranges) < 2:
            self._stop_playback("Mark at least two independent Visual ranges to rotate")
            return
        shift = command.count if command.text == "forward" else -command.count
        shift %= len(ranges)
        if not shift:
            return
        contents = list(self._visual_range_fragments(ranges))
        indices = list(range(len(ranges)))
        self._reorder_visual_contents(ranges, contents, indices[-shift:] + indices[:-shift])

    def _sort_visual_ranges(self, argument):
        options = set(split(argument))
        insensitive = {"-i", "--insensitive"}
        reverse = {"-r", "--reverse"}
        if options - insensitive - reverse:
            raise ValueError("Usage: :sort [-i|--insensitive] [-r|--reverse]")
        ranges = []
        if self.visual_anchor is not None and self.mode != "visual-block":
            ranges = self._visual_ranges(join_lines=False)
        if len(ranges) < 2:
            raise ValueError("Mark at least two independent Visual ranges to sort")
        contents = list(self._visual_range_fragments(ranges))
        keys = [text.lower() for text in contents] if options & insensitive else contents
        order = sorted(range(len(contents)), key=keys.__getitem__, reverse=bool(options & reverse))
        self._reorder_visual_contents(ranges, contents, order)

    def _reorder_visual_contents(self, ranges, contents, order):
        doc = self.document
        edits = []
        destinations = [0] * len(ranges)
        delta = 0
        for item, previous, source in zip(ranges, contents, order, strict=True):
            text = contents[source]
            # Each cursor follows its original text to its new slot.
            destinations[source] = item.start + delta
            if text != previous:
                edits.append((item.start, item.start + len(previous), text))
                delta += len(text) - len(previous)
        if not edits:
            return

        origin = self.visual_session.origin
        self._visual_exit(None)
        self.goal_column = None
        apply_changes(doc, edits, origin)
        self._finish_marked_ranges(ranges, destinations)
        doc.commit(self.cursor)

    def _visual_paste(self, start, end, linewise, final_line, source, count):
        doc = self.document
        if source.block_width:
            if linewise:
                source = Register(source.text + doc.line_ending, linewise=True)
            else:
                row, column = doc.coordinates(start)
                cell = self._display_column(row, column)
                doc.replace(start, end, "")
                self.cursor = self._put_block(source, row, cell, count)
                doc.commit(self.cursor)
                return
        start, text, cursor = self._visual_paste_edit(start, linewise, final_line, source, count)
        doc.replace(start, end, text)
        if (linewise or source.linewise) and text:
            cursor = self._first_nonblank(doc.coordinates(min(cursor, len(doc.rope)))[0])
        self.cursor = self._normal_position(min(cursor, len(doc.rope)))
        doc.commit(self.cursor)

    def _visual_paste_edit(self, start, linewise, final_line, source, count):
        doc = self.document
        ending = doc.line_ending
        text = (source.text or "") * count
        cursor = start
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
        return start, text, cursor

    def _operator(self, command):
        doc = self.document
        row, column = doc.coordinates(self.cursor)
        motion = command.motion
        if motion in WORD_OBJECTS:
            bounds = self._word_object(command, self.cursor)
            if bounds is not None:
                self._apply_operator(*bounds, command)
            return
        if motion in PAIR_OBJECTS:
            bounds = self._pair_object(command)
            if bounds is not None:
                start, end, linewise = bounds
                if linewise and start < end:
                    first = doc.coordinates(start)[0]
                    last = doc.coordinates(end)[0] - 1
                    self._operate_lines(first, last, command)
                    if command.name == "yank":
                        self.cursor = start
                else:
                    self._apply_operator(start, end, command)
            return
        if motion in SYNTAX_OBJECTS:
            bounds = self._syntax_object(command)
            if bounds is not None:
                start, end = bounds
                first, _ = doc.coordinates(start)
                last, _ = doc.coordinates(end)
                whole_definition = motion in {"af", "at", "aT"} and start == self._first_nonblank(first)
                if whole_definition and end == doc.line_end(last) and command.name in {"delete", "yank"}:
                    self._line_operation(first, last, command, first_nonblank=True)
                else:
                    self._apply_operator(start, end, command)
            return
        if motion == "line":
            self._operate_lines(row, min(row + command.count - 1, doc.line_count - 1), command)
            return
        target = self._motion_target(command, operator=True)
        if target is None:
            return
        target_row, target_column = doc.coordinates(target)
        if motion in {"j", "k", "G", "gg"} or (motion in SCREEN_MOTIONS and not self._uses_screen_rows()):
            if motion in {"G", "gg"}:
                self._record_jump(self._buffer, self.cursor)
            if target_row != row or motion in {"G", "gg"}:
                self._operate_lines(min(row, target_row), max(row, target_row), command)
                if command.name == "yank" and motion in {"G", "gg"} and target_row < row:
                    self.cursor = self._normal_position(target)
            return
        if motion in WORD_START_TO_END:
            line = doc.line(row)
            if (command.name == "change" and column < len(line) and not line[column].isspace()
                    and (motion != "]w" or line[column] != "_")):
                end_motion = WORD_START_TO_END[motion]
                target = self._word(end_motion, command.count, include_current=True)
                end_row, end_column = doc.coordinates(target)
                target = self._horizontal(end_row, end_column, 1, insert=True)
            elif target_row > row and target_column == 0:
                if column <= len(line) - len(line.lstrip(" \t")):
                    self._operate_lines(row, target_row - 1, command, first_nonblank=True)
                    return
                target = doc.line_end(target_row - 1)
        find = self._find_arguments(command) if motion in FIND_MOTIONS else None
        start, end = sorted((self.cursor, target))
        inclusive = motion in WORD_END_MOTIONS | {"%"} or (find is not None and find[0].islower())
        if inclusive and (motion != "[W" or start != end):
            end_row, end_column = doc.coordinates(end)
            end = self._horizontal(end_row, end_column, 1, insert=True)
        if (motion in SCREEN_MOTIONS | PARAGRAPH_MOTIONS
                and row != target_row and end == doc.line_start(max(row, target_row))):
            # An exclusive motion to column zero stops at the previous line's end.
            first, last = sorted((row, target_row))
            if start <= self._first_nonblank(first):
                self._operate_lines(first, last - 1, command, first_nonblank=True)
                if command.name == "yank":
                    self.cursor = start
                return
            end = doc.line_end(last - 1)
        self._apply_operator(start, end, command)

    def _apply_operator(self, start, end, command):
        doc = self.document
        if command.name in LINE_EDITS:
            last = max(start, end - 1)
            self._operate_lines(doc.coordinates(start)[0], doc.coordinates(last)[0], command)
            return
        exact_object = command.motion in PAIR_OBJECTS | SYNTAX_OBJECTS
        if start == end:
            if command.name == "yank" and command.motion in PARAGRAPH_MOTIONS | {"|"}:
                self._write_register(Register(""), command.register)
            if command.name == "change" and (
                exact_object or command.motion in {"$", "|"} | WORD_START_TO_END.keys() | FIND_MOTIONS | PARAGRAPH_MOTIONS
            ):
                if command.motion == "$":
                    self._write_register(Register(""), command.register)
                self._replace_operator(start, end, command.name)
            return
        if command.name == "delete" and not exact_object and command.motion != "%":
            first_row, first_column = doc.coordinates(start)
            last_row, last_column = doc.coordinates(end)
            first_line = doc.line(first_row)
            indent = len(first_line) - len(first_line.lstrip(" \t"))
            # Vim promotes a characterwise delete spanning complete lines.
            if first_row < last_row and first_column <= indent:
                if last_column == 0 and command.motion in WORD_OBJECTS:
                    self._line_operation(first_row, last_row - 1, command, first_nonblank=True)
                    return
                if end == doc.line_end(last_row):
                    self._line_operation(first_row, last_row, command)
                    return
        self._write_register(Register(doc.rope.slice(start, end)), command.register)
        if command.name != "yank":
            self._replace_operator(start, end, command.name)
            if command.name == "delete":
                doc.commit(self.cursor)
        elif start < self.cursor or exact_object:
            self.cursor = start

    def _delete(self, command):
        self._operator(command)

    def _change(self, command):
        self._operator(command)

    def _yank(self, command):
        self._operator(command)

    _indent = _unindent = _comment = _operator

    def _operate_lines(self, first, last, command, *, first_nonblank=False):
        name = command.name
        if name == "block_comment":
            self._toggle_block_comment(self._first_nonblank(first), self.document.line_end(last))
        elif name in LINE_EDITS:
            self._edit_rows(first, last, name)
        else:
            self._line_operation(first, last, command, first_nonblank=first_nonblank)

    def _line_edit(self, command):
        first, last = sorted(self.document.coordinates(offset)[0] for offset in (self.visual_anchor, self.cursor))
        self._visual_exit(None)
        self._edit_rows(first, last, command.text, command.count)

    def _indent_unit(self):
        width = self.indent_style
        return " " * width if width else "\t"

    def _outdent_change(self, offset, indent, count):
        width = line_width(indent, self.tab_width)
        indent_width = self.indent_style or self.tab_width
        keep = max(0, width - indent_width * count)
        boundary = insertion_at(indent, keep, self.tab_width, pad=False)
        return offset + boundary.start, offset + len(indent), boundary.before

    def _line_comment_token(self):
        return self.languages_for(self._buffer.path_key)[self.language].comment if self.language else ""

    def _line_comment_tokens(self):
        token = self._line_comment_token()
        return ("///", "//!", token) if self.language == "rust" else ((token,) if token else ())

    def _edit_rows(self, first, last, operation, count=1):
        doc = self.document
        rows = []
        for row in range(first, last + 1):
            line = doc.line(row)
            text = line.lstrip(" \t")
            if text or (line and operation == "unindent"):
                rows.append((doc.line_start(row), line[:len(line) - len(text)], text))
        if not rows:
            return
        changes = []
        if operation == "comment":
            token = self._line_comment_token()
            if not token:
                self._stop_playback("No line comment syntax for this file type")
                return
            if all(text.startswith(token) for _, _, text in rows):
                for offset, indent, text in rows:
                    start = offset + len(indent)
                    length = len(token) + text[len(token):].startswith(" ")
                    changes.append((start, start + length, ""))
            else:
                column = len(commonprefix([indent for _, indent, _ in rows]))
                changes = [(offset + column, offset + column, token + " ") for offset, _, _ in rows]
        elif operation == "indent":
            unit = self._indent_unit() * count
            changes = [(offset + len(indent), offset + len(indent), unit) for offset, indent, _ in rows]
        else:
            changes = [self._outdent_change(offset, indent, count) for offset, indent, _ in rows if indent]
        apply_changes(doc, changes, self.cursor)
        self.cursor = self._normal_position(self._first_nonblank(first))
        self.goal_column = None
        doc.commit(self.cursor)

    def _enclosure(self, start, end, opening, closing, *, remove=None):
        if remove is not None:
            left, right = remove
            changes = [(start, start + len(left), opening), (end - len(right), end, closing)]
        elif start == end:
            changes = [(start, end, opening + closing)]
        else:
            changes = [(start, start, opening), (end, end, closing)]
        self._enclosure_changes(changes)

    def _enclosure_changes(self, changes):
        doc = self.document
        self.cursor = self._normal_position(apply_changes(doc, changes, self.cursor))
        self.goal_column = None
        doc.commit(self.cursor)

    def _block_comment(self, command):
        if self.visual_anchor is None:
            self._operator(command)
            return
        if self.mode == "visual-block":
            self._stop_playback("Select characters or lines to toggle a block comment")
            return
        start, end = self._visual_enclosure_bounds()
        self._visual_exit(None)
        self._toggle_block_comment(start, end)

    def _toggle_block_comment(self, start, end):
        markers = LANGUAGES[self.language].block_comment if self.language else None
        if markers is None:
            self._stop_playback("No block comment syntax for this file type")
            return
        doc = self.document
        left, right = markers
        text = doc.rope.slice(start, end)
        if len(text) >= len(left) + len(right) and text.startswith(left) and text.endswith(right):
            inner = text[len(left):-len(right)]
            if inner.startswith(" "):
                left += " "
                inner = inner[1:]
            if inner.endswith(" "):
                right = " " + right
            self._enclosure(start, end, "", "", remove=(left, right))
        else:
            self._enclosure(start, end, left + " ", " " + right)

    def _visual_enclosure_bounds(self):
        start, end, first, last = self._visual_bounds()
        if self.mode == "visual-line":
            return self._first_nonblank(first), self.document.line_end(last)
        return start, end

    def _surround(self, command):
        doc = self.document
        if command.motion == "add":
            left, right = DELIMITERS[command.text]
            if self.mode == "visual-block":
                rect = self._block_rectangle()
                self._visual_exit(None)
                changes = []
                for row in range(rect.first, rect.last + 1):
                    part = slice_cells(doc.line(row), rect.left, rect.right, self.tab_width)
                    if part.start < part.end:
                        offset = doc.line_start(row)
                        changes.append((offset + part.start, offset + part.end,
                                        part.replacement(left + part.selected + right)))
                self._enclosure_changes(changes)
            else:
                start, end = self._visual_enclosure_bounds()
                self._visual_exit(None)
                self._enclosure(start, end, left, right)
            return
        old = DELIMITERS[command.text[0]]
        bounds = delimiter_bounds(doc, self.cursor, old, self._line_comment_token(), next_pair=False)
        if bounds is None:
            self._stop_playback("Surrounding delimiters not found")
            return
        start, end = bounds
        left, right = DELIMITERS[command.text[1]] if command.motion == "replace" else ("", "")
        self._enclosure(start, end + 1, left, right, remove=old)

    def _show_clipboard_provider(self):
        copy = clipboard_command(read=False)
        paste = clipboard_command(read=True)
        if copy is None and paste is None:
            self.status = "No system clipboard provider found"
            return
        copy_name = Path(copy[0]).name if copy is not None else "unavailable"
        paste_name = Path(paste[0]).name if paste is not None else "unavailable"
        provider = copy_name if copy_name == paste_name else f"{copy_name} (copy), {paste_name} (paste)"
        self.status = f"Clipboard provider: {provider}"

    def _clipboard_yank(self, command):
        if self.visual_anchor is not None and self.mode != "visual-block" and self._has_marked_ranges():
            self._edit_marked_ranges(replace(command, text="yank"), clipboard=True)
            return
        previous = self.register
        view = self.cursor, self.visual_anchor, self.mode, self.goal_column, self.block_replay, self.visual_session
        self.register = Register()
        try:
            if self.visual_anchor is None:
                self._yank(replace(command, name="yank"))
            else:
                self._visual_edit(replace(command, text="yank"))
            if self.register.text:
                clipboard_text(self.register.text)
        except ValueError as error:
            self.cursor, self.visual_anchor, self.mode, self.goal_column, self.block_replay, self.visual_session = view
            self._stop_playback(str(error))
        finally:
            self.register = previous

    def _yank_active_to_clipboard(self):
        if self.visual_anchor is None:
            raise ValueError("Select a Visual range to copy")
        if self.mode == "visual-block":
            rect = self._block_rectangle()
            text = self._block_register(rect, self._block_slices(rect)).text
        else:
            start, end, _, last = self._visual_bounds()
            text = self._visual_range_text(start, end, linewise=self.mode == "visual-line",
                                           final_line=last == self.document.line_count - 1)
        if not text:
            raise ValueError("The active Visual range is empty")
        clipboard_text(text)
        self.status = "Copied active Visual range to clipboard"

    def _yank_join(self, command, argument):
        if self.visual_anchor is None or self.mode == "visual-block":
            raise ValueError("Select a characterwise or linewise Visual range to copy")
        separators = split(argument)
        if len(separators) > 1:
            raise ValueError(f"Usage: :{command} [separator]")
        separator = separators[0] if separators else self.document.line_ending
        ranges = self._visual_ranges(join_lines=False)
        text = separator.join(self._visual_range_fragments(ranges))
        if command == "clipboard-yank-join":
            clipboard_text(text)
            self.status = "Copied joined Visual ranges to clipboard"
        else:
            self._write_register(Register(text), "")
            self.status = "Yanked joined Visual ranges"

    def _clipboard_put(self, command):
        try:
            text = clipboard_text()
        except ValueError as error:
            self._stop_playback(str(error))
            return
        if not text:
            return
        text = self._normalize_register_text(text)
        source = Register(text, linewise=text.endswith(self.document.line_ending))
        if self.visual_anchor is None:
            self._paste(command.count, command.text == "P", source)
        else:
            self._visual_edit(replace(command, text="put_keep_register"), source=source)

    def _normalize_register_text(self, text):
        return text.replace("\r\n", "\n").replace("\n", self.document.line_ending)

    def _clear_unnamed_register(self):
        self.register = Register()
        groups = []
        views = chain((self,), *(pane.views.values() for pane in self._panes.values()))
        for view in views:
            groups.append(view.extra_cursors)
            if view.previous_cursors is not None:
                groups.append(view.previous_cursors[1])
        groups.extend(jump.selection.carets for jump in self._jumps if jump.selection is not None)
        for caret in chain.from_iterable(groups):
            caret.register = self.register

    def _clear_register(self, argument):
        if not argument:
            self._clear_unnamed_register()
            self.named_registers.clear()
            self.macros.clear()
            self.last_macro = self.search_pattern = ""
            try:
                clipboard_text("")
            except ValueError as error:
                self.status = f"Editor registers cleared; {error}"
            else:
                self.status = "All registers cleared"
            return

        names = ['"'] if argument == '"' else split(argument)
        if len(names) != 1 or len(names[0]) != 1:
            raise ValueError("Usage: :clear-register [register]")
        name = names[0]
        if name == '"':
            self._clear_unnamed_register()
        elif name == "+":
            clipboard_text("")
        elif name == "/":
            self.search_pattern = ""
        elif name.isascii() and name.isalpha():
            key = name.lower()
            text = self.named_registers.pop(key, None)
            macro = self.macros.pop(key, None)
            if text is None and macro is None:
                raise ValueError(f"Register {name} not found")
            if key == self.last_macro:
                self.last_macro = ""
        else:
            raise ValueError(f"Invalid register {name}")
        self.status = f"Register {name} cleared"

    def _set_register(self, argument):
        parts = argument.split(maxsplit=1)
        if len(parts) != 2:
            raise ValueError("Usage: :set-register <register> <text>")
        token, text = parts
        name = self._text_register_name(token)
        self._write_text_register(name, text)
        self.status = f"Register {name} set"

    @staticmethod
    def _text_register_name(token):
        names = ['"'] if token == '"' else split(token)
        if len(names) != 1 or names[0] not in TEXT_REGISTERS | {"/"}:
            raise ValueError(f"Invalid register {token}")
        return names[0]

    def _write_text_register(self, name, text):
        if name == "+":
            clipboard_text(text)
        elif name == "/":
            self.search_pattern = text
        else:
            self._write_register(Register(self._normalize_register_text(text)), name, update_unnamed=name == '"')

    def _read_register(self, name):
        if name == "+":
            value = Register(clipboard_text())
        elif name == "_":
            return Register()
        else:
            value = self.named_registers.get(name.lower(), Register()) if name.isalpha() else self.register
        return replace(value, text=self._normalize_register_text(value.text)) if value.text is not None else value

    def _write_register(self, value, name, *, update_unnamed=True):
        if name == "_":
            return
        if name.isalpha():
            key = name.lower()
            if name.isupper() and key in self.named_registers:
                previous = self._read_register(key)
                ending = self.document.line_ending
                if previous.linewise or value.linewise:
                    text = previous.text if previous.linewise else previous.text + ending
                    text += value.text if value.linewise else value.text + ending
                    value = Register(text, linewise=True)
                elif previous.block_width and value.block_width:
                    value = Register(previous.text + ending + value.text,
                                     block_width=max(previous.block_width, value.block_width))
                else:
                    value = Register(previous.text + value.text)
            self.named_registers[key] = value
        if update_unnamed:
            self.register = value

    def _replace_operator(self, start, end, name):
        doc = self.document
        doc.begin(self.cursor)
        doc.replace(start, end, "")
        self.cursor = start
        if name == "change":
            self.insert_start, self.insert_count = start, 1
            self.insert_linewise = False
            self.autoindent = ""
            self.mode = "insert"
        else:
            self.cursor = self._normal_position(start)

    def _delete_char(self, command):
        row, column = self.document.coordinates(self.cursor)
        end = self._horizontal(row, column, command.count, insert=True)
        if end > self.cursor:
            self._write_register(Register(self.document.rope.slice(self.cursor, end)), command.register)
            self._replace_operator(self.cursor, end, "delete")
            self.document.commit(self.cursor)
        elif self.playback is not None:
            self._stop_playback("No character to delete")

    def _replace_char(self, command):
        doc = self.document
        row, column = doc.coordinates(self.cursor)
        line = doc.line(row)
        for index, match in enumerate(GRAPHEME.finditer(line, pos=column), 1):
            if index == command.count:
                break
        else:
            self._stop_playback("Not enough characters to replace")
            return
        doc.begin(self.cursor)
        ending = command.text == "\n"
        text = doc.line_ending if ending else command.text * command.count
        doc.replace(self.cursor, doc.line_start(row) + match.end(), text)
        self.cursor = self._normal_position(self.cursor + len(text) - (0 if ending else len(command.text)))
        doc.commit(self.cursor)

    def _change_case(self, command):
        transform = {"~": str.swapcase, "u": str.lower, "U": str.upper}[command.text]
        if self.visual_anchor is not None:
            self._change_visual_case(transform)
            return
        doc = self.document
        row, column = doc.coordinates(self.cursor)
        end = self._horizontal(row, column, command.count, insert=True)
        text = transform(doc.rope.slice(self.cursor, end))
        doc.begin(self.cursor)
        doc.replace(self.cursor, end, text)
        self.cursor = self._normal_position(self.cursor + len(text))
        doc.commit(self.cursor)

    def _change_visual_case(self, transform):
        doc = self.document
        if self.mode == "visual-block":
            rect = self._block_rectangle()
            start = self._at_display_column(rect.first, rect.left)
            ranges = []
            regions = self._visual_search_regions()
        else:
            ranges = self._visual_ranges(join_lines=False)
            regions = ((item.start, doc.rope.slice(item.start, item.end)) for item in ranges)
        edits = []
        positions = []
        shift = 0
        for offset, text in regions:
            replacement = transform(text)
            edits.append((offset, offset + len(text), replacement))
            positions.append(offset + shift)
            shift += len(replacement) - len(text)
        origin = self.visual_session.origin
        self._visual_exit(None)
        self.goal_column = None
        if edits:
            apply_changes(doc, edits, origin)
        if ranges:
            self._finish_marked_ranges(ranges, positions)
        else:
            self.cursor = self._normal_position(start)
        if edits:
            doc.commit(self.cursor)

    def _adjust_number(self, command):
        doc = self.document
        amount = command.count if command.text == "+" else -command.count
        if self.visual_anchor is not None:
            self._adjust_visual_numbers(amount)
            return
        row, column = doc.coordinates(self.cursor)
        edit = integer_edit(doc.line(row), amount, column=column)
        if edit is None:
            return
        start, end, text = edit
        offset = doc.line_start(row)
        doc.begin(self.cursor)
        doc.replace(offset + start, offset + end, text)
        self.cursor = offset + start + len(text) - 1
        doc.commit(self.cursor)

    def _adjust_visual_numbers(self, amount):
        doc = self.document
        ranges = []
        positions = []
        if self.mode == "visual-block":
            rect = self._block_rectangle()
            start = self._at_display_column(rect.first, rect.left, allow_eol=True)
            edits = list(self._integer_edits(self._visual_search_regions(), amount))
        else:
            ranges = self._visual_ranges(join_lines=False)
            edits = []
            shift = 0
            for item in ranges:
                positions.append(item.start + shift)
                regions = (
                    (max(item.start, doc.line_start(row)), min(item.end, doc.line_end(row)))
                    for row in range(item.first, item.last + 1)
                )
                changes = list(self._integer_edits(
                    ((left, doc.rope.slice(left, right)) for left, right in regions if left < right), amount,
                ))
                edits.extend(changes)
                shift += sum(len(text) - (end - left) for left, end, text in changes)
        if not edits:
            return
        origin = self.visual_session.origin
        self._visual_exit(None)
        apply_changes(doc, edits, origin)
        if ranges:
            self._finish_marked_ranges(ranges, positions)
        else:
            self.cursor = self._normal_position(start)
        doc.commit(self.cursor)

    @staticmethod
    def _integer_edits(regions, amount):
        for offset, text in regions:
            edit = integer_edit(text, amount)
            if edit is not None:
                start, end, replacement = edit
                yield offset + start, offset + end, replacement

    def _reflow(self, argument):
        value = argument or "80"
        width = int(value) if value.isascii() and value.isdecimal() else 0
        if width < 1:
            raise ValueError("Usage: :reflow [positive width]")
        if self.mode == "insert":
            raise ValueError("Finish inserting before reflowing text")
        doc = self.document
        if self.visual_anchor is None:
            row, _ = doc.coordinates(self.cursor)
            intervals = [(row, row)]
        else:
            intervals = []
            for item in self._ordered_visual_ranges():
                if intervals and item.first <= intervals[-1][1] + 1:
                    first, last = intervals[-1]
                    intervals[-1] = first, max(last, item.last)
                else:
                    intervals.append((item.first, item.last))

        tokens = self._line_comment_tokens()
        changes = [
            edit
            for first, last in intervals
            for edit in reflow_edits(doc, first, last, width=width, tab_width=self.tab_width, comment_tokens=tokens)
        ]
        if not changes:
            self.status = "No text needed reflowing"
            return
        origin = self.visual_session.origin if self.visual_session is not None else self.cursor
        if self.visual_anchor is not None:
            self._visual_exit(None)
        doc.begin(origin)
        self.cursor = self._normal_position(apply_changes(doc, changes, self.cursor))
        self.goal_column = None
        doc.commit(self.cursor)
        self.status = f"Reflowed to {width} columns"

    def _join(self, command):
        doc = self.document
        row = doc.coordinates(self.cursor)[0]
        last = min(row + max(command.count, 2) - 1, doc.line_count - 1)
        if last == row:
            return
        changes = list(self._join_line_edits(row, last))
        join_at = changes[-1][0] + sum(len(text) - (end - start) for start, end, text in changes[:-1])
        apply_changes(doc, changes, self.cursor)
        self.cursor = self._normal_position(join_at)
        doc.commit(self.cursor)

    def _join_line_edits(self, first, last, *, comment_tokens=()):
        def leader(text):
            return next((token for token in comment_tokens if text.startswith(token)), "")

        doc = self.document
        line = doc.line(first)
        comment = leader(line.lstrip(" \t"))
        length = len(line)
        for target in range(first + 1, last + 1):
            text = doc.line(target)
            next_text = text.lstrip(" \t")
            token = leader(next_text)
            if token:
                if token == comment:
                    next_text = next_text[len(token):].lstrip(" \t")
                comment = token
            space = " " if length and not line.endswith((" ", "\t")) and next_text and not next_text.startswith(")") else ""
            yield doc.line_end(target - 1), doc.line_start(target) + len(text) - len(next_text), space
            length += len(space) + len(next_text)
            line = next_text

    def _join_visual_ranges(self, command):
        doc = self.document
        last_line = doc.line_count - 1
        if last_line and doc.line_start(last_line) == len(doc.rope):
            last_line -= 1  # The empty row after a final line break is not a line to join.

        ranges = self._ordered_visual_ranges()
        intervals = []
        destinations = []
        for item in ranges:
            last = min(max(item.first + 1, item.last), last_line)
            destinations.append(doc.line_end(last - 1) if item.first < last else item.start)
            if item.first < last:
                if intervals and item.first <= intervals[-1][1]:
                    first, previous_last = intervals[-1]
                    intervals[-1] = first, max(previous_last, last)
                else:
                    intervals.append((item.first, last))
        if not intervals:
            return

        tokens = self._line_comment_tokens()
        changes = [edit for first, last in intervals for edit in self._join_line_edits(first, last, comment_tokens=tokens)]
        spaces = []
        if command.text == "spaces":
            shift = 0
            for start, end, space in changes:
                if space:
                    spaces.append((start + shift, start + shift, start + shift + 1))
                shift += len(space) - (end - start)

        origin = self.visual_session.origin
        cursors = [] if spaces else [doc.track(offset, right=False) for offset in destinations]
        self._visual_exit(command)
        apply_changes(doc, changes, origin)
        if spaces:
            self.visual_session = VisualSession(origin, commands=None)
            self._set_visual_ranges(spaces)
        else:
            self._finish_marked_ranges(ranges, [position.offset for position in cursors])
            for position in cursors:
                doc.release(position)
        doc.commit(self.cursor)

    def _paste(self, count, before, source, *, linewise_row=None):
        doc = self.document
        if not source.text:
            return
        row, column = doc.coordinates(self.cursor)
        if source.block_width:
            line = doc.line(row)
            left, right = cell_bounds(line, column, self.tab_width)
            target = left if before or column == len(line) else right
            doc.begin(self.cursor)
            self.cursor = self._put_block(source, row, target, count)
            doc.commit(self.cursor)
            return
        text = source.text * count
        if source.linewise:
            if linewise_row is not None:
                row = linewise_row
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
        if source.linewise:
            line = doc.line(doc.coordinates(cursor)[0])
            cursor += len(line) - len(line.lstrip(" \t"))
        self.cursor = self._normal_position(cursor)
        doc.commit(self.cursor)

    def _put(self, command):
        self._paste(command.count, False, self._read_register(command.register))

    def _put_before(self, command):
        self._paste(command.count, True, self._read_register(command.register))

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

    def _step_history(self, command):
        self._travel_history(steps=command.count if command.text == "+" else -command.count)

    def _travel_history(self, *, steps=0, seconds=0):
        if self.mode != "normal" or self.document.pending is not None:
            self._stop_playback("Return to Normal mode to navigate edit history")
            return
        if not (steps or seconds):
            return
        cursor = self.document.travel_history(steps=steps, seconds=seconds)
        if cursor is None:
            self._stop_playback("Already at oldest change" if steps < 0 or seconds < 0 else "Already at newest change")
            return
        self.cursor = self._normal_position(cursor)
        self.goal_column = None
        self.status = ""

    def _view_selection(self, top, end, *, view=None, tab_width=None):
        state = self if view is None else view
        if state.visual_anchor is None:
            if view is None and self.snippet is not None and self.snippet.selected:
                field = self.snippet.field
                doc = self.document
                first = doc.coordinates(field.start)[0]
                last = doc.coordinates(field.end - 1)[0]
                return {
                    "anchor": list(doc.coordinates(field.start)),
                    "linewise": False,
                    "spans": [self._selection_span(doc, row, field.start, field.end, False)
                              if first <= row <= last else None for row in range(top, end)],
                }
            return None
        doc = state.document
        if state.mode == "visual-block":
            rect = self._block_rectangle(view=view, tab_width=tab_width)
            return {
                "anchor": list(doc.coordinates(state.visual_anchor)),
                "linewise": False,
                "blockwise": True,
                "spans": [[rect.left, rect.right] if rect.first <= row <= rect.last else None
                          for row in range(top, end)],
            }
        start, stop, first, last = self._visual_bounds(view=view)
        linewise = state.mode == "visual-line"
        spans = []
        for row in range(top, end):
            if not first <= row <= last:
                spans.append(None)
                continue
            spans.append(self._selection_span(doc, row, start, stop, linewise))
        return {
            "anchor": list(doc.coordinates(state.visual_anchor)),
            "linewise": linewise,
            "spans": spans,
        }

    @staticmethod
    def _selection_span(document, row, start, stop, linewise):
        line_start = document.line_start(row)
        width = len(document.line(row))
        begin = 0 if linewise else max(start - line_start, 0)
        finish = width + 1 if linewise else min(stop - line_start, width + 1)
        return [begin, max(begin + 1, finish)]

    def _view_marked_ranges(self, state, top, end):
        selections = [caret.selection for caret in state.extra_cursors if caret.selection is not None]
        if not selections:
            return []
        document = state.document
        rows = [[] for _ in range(top, end)]
        for selection in selections:
            start, stop, first, last = self._marked_bounds(document, selection)
            for row in range(max(top, first), min(end, last + 1)):
                rows[row - top].append(self._selection_span(document, row, start, stop, selection.mode == "visual-line"))
        return [sorted(spans) for spans in rows]

    def _view_leader(self):
        if self.input.prefix == "windows":
            return {
                "key": "Windows",
                "bindings": [
                    ("s", "Horizontal split"), ("v", "Vertical split"), ("n", "New scratch split"),
                    ("f/F", "Open file under cursor below/right"),
                    ("t", "Transpose split"), ("w", "Next window"),
                    ("h/j/k/l", "Focus left/down/up/right"), ("H/J/K/L", "Swap left/down/up/right"),
                    ("c", "Close window"), ("o", "Only this window"),
                ],
            }
        if self.input.prefix == "windows-new":
            return {
                "key": "New scratch split",
                "bindings": [("s", "Horizontal split"), ("v", "Vertical split")],
            }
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

    @staticmethod
    def _view_diagnostics(document, cursor, issues, top, end):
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
            (issue for issue in issues if issue.start <= cursor < max(issue.start + 1, issue.end)),
            key=lambda issue: (issue.severity, issue.end - issue.start), default=None,
        )
        return spans, current.message if current is not None else ""

    def _decorate_change_rows(self, rows, issues):
        editable = (item for item in rows if "line" in item)
        for _, group in groupby(enumerate(editable), key=lambda pair: pair[1]["line"] - pair[0]):
            items = [item for _, item in group]
            start, end = items[0]["line"], items[-1]["line"] + 1
            selection = self._view_selection(start, end)
            marked = self._view_marked_ranges(self, start, end)
            highlights = self.highlighting.visible(self.document, start, end) if self.highlighting else None
            diagnostics, _ = self._view_diagnostics(self.document, self.cursor, issues, start, end)
            hints = self._view_inlay_hints(self._buffer, start, end)
            carets = {}
            for row, column in self._view_cursors(start, end):
                carets.setdefault(row, []).append(column)
            for index, item in enumerate(items):
                row = item["line"]
                item["text"] = self.document.line(row)
                item["highlights"] = highlights[index] if highlights is not None else []
                item["diagnostics"] = diagnostics[index]
                if hints:
                    item["inlay_hints"] = hints[index]
                item["carets"] = carets.get(row, [])
                if marked:
                    item["marked_selections"] = marked[index]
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

    def view(self, top, height, changes_top=0, width=None):
        review = self.active_review
        issues = self.services.current_diagnostics() if self.services else []
        changes = (self._view_changes(height, changes_top, self.document.coordinates(self.cursor)[0], issues)
                   if self.changes is not None else None)
        documentation = self.services.documentation_view() if self.services else None
        if (popup := self._active_subtree_popup()) is not None:
            documentation = popup.view()
        return {
            **self._view_document(self._panes[self._pane_id], top, height, self.language, issues),
            "buffers": [
                {
                    "number": buffer.number,
                    "path": display_path(buffer.document.path) if buffer.document.path is not None else "",
                    "dirty": buffer.document.dirty,
                }
                for buffer in self._buffers.values()
            ],
            "recording": self.recording_register,
            "status": display_path(self.status or self._buffer.external_notice),
            "prompt": self.prompt + self.prompt_text if self.prompt else "",
            "closed": self.closed,
            "completion": self.services.completion_view() if self.services else None,
            "documentation": documentation,
            "choices": [choice.title for choice in self.services.choices[:8]] if self.services else [],
            "leader": self._view_leader(),
            "picker": self.picker.view(height) if self.picker is not None else None,
            "changes": changes,
            "review": review.view(height, width or review.width) if review else None,
        }

    def view_pane(self, number, top, height):
        if number == self._pane_id:
            return self.view(top, height)
        pane = self._panes[number]
        buffer = pane.buffer
        language = self._detect_language(buffer)
        services = self.workspaces.documents.get(buffer.number)
        issues = services.current_diagnostics() if services else []
        view = pane.views.get(buffer.number)
        return self._view_document(pane, top, height, language, issues, view=view or BufferView(buffer.document))

    def _view_document(self, pane, top, height, language, issues, *, view=None):
        buffer = pane.buffer
        state = self if view is None else view
        document = buffer.document
        end = min(top + height, document.line_count)
        cursor = self._normal_position(state.cursor, document=document) if view and view.mode == "normal" else state.cursor
        diagnostic_spans, diagnostic_message = self._view_diagnostics(document, cursor, issues, top, end)
        diff = self._gutter_diff(buffer)
        highlighting = self._buffer_highlighting(buffer, language)
        defaults = self.languages_for(buffer.path_key).get(language)
        tab_width = defaults.tab_width if defaults else 8
        alignment = pane.alignments.get(buffer.number)
        return {
            "buffer": buffer.number,
            "lines": [document.line(index) for index in range(top, end)],
            "line_count": document.line_count,
            "cursor": list(document.coordinates(cursor)),
            "extra_cursors": self._view_cursors(top, end, view=view),
            "cursor_count": len(state.extra_cursors),
            "follow": state.follow_cursors,
            "selection": self._view_selection(top, end, view=view, tab_width=tab_width),
            "marked_selections": self._view_marked_ranges(state, top, end),
            "mode": state.mode,
            "dirty": document.dirty,
            "path": display_path(document.path) if document.path is not None else "",
            "tab_width": tab_width,
            "soft_wrap": self.soft_wrap,
            "display": self.config.display,
            "indent_width": self._indent_for(buffer, defaults) or tab_width,
            "encoding": document.encoding,
            "line_ending": "crlf" if document.line_ending == "\r\n" else "lf",
            "final_newline": document.final_newline,
            "viewport_alignment": (
                {"sequence": alignment.sequence, "placement": alignment.placement,
                 "cursor": list(document.coordinates(alignment.position.offset))}
                if alignment is not None else None
            ),
            "language": language,
            "theme": self.theme,
            "highlights": highlighting.visible(document, top, end) if highlighting else [],
            "diagnostics": len(issues),
            "diagnostic_spans": diagnostic_spans,
            "diagnostic_message": diagnostic_message,
            "inlay_hints": self._view_inlay_hints(buffer, top, end),
            "word_jump_labels": self._view_word_jump_labels(top, end) if view is None else [],
            "git_marks": diff.marks(top, end, document.line_count) if diff is not None else [],
        }

    def _gutter_diff(self, buffer):
        if self.git is not None and self.changes is None and self.picker is None and not self.reviewing:
            diff = self._buffer_diff(buffer)
            if diff is not None and diff.hunks():
                return diff
        return None

    def _view_inlay_hints(self, buffer, top, end):
        services = self.workspaces.documents.get(buffer.number) if self.inlay_hints else None
        return services.inlay_hint_view(top, end) if services is not None else []

    def _view_cursors(self, top, end, *, view=None):
        state = self if view is None else view
        positions = (state.document.coordinates(caret.position.offset) for caret in state.extra_cursors)
        return [[row, column] for row, column in sorted(positions) if top <= row < end]
