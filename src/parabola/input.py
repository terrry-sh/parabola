"""Turn normalized keys into modal commands without inspecting a document."""

import re
from dataclasses import dataclass
from string import ascii_letters, ascii_lowercase

DEFAULT_LEADER = " "
VISUAL_LEADER_COMMANDS = {"hover", "code-actions", "select-references", "jumplist", "windows", "yank-active-to-clipboard"}
WINDOW_KEYS = {
    "s": "split", "v": "vsplit", "t": "transpose", "w": "next", "W": "previous",
    "f": "file-horizontal", "F": "file-vertical",
    "h": "left", "j": "down", "k": "up", "l": "right",
    "H": "swap-left", "J": "swap-down", "K": "swap-up", "L": "swap-right",
    "<Left>": "left", "<Down>": "down", "<Up>": "up", "<Right>": "right",
    "c": "close", "q": "quit", "o": "only", "<C-w>": "next",
}
SCRATCH_SPLIT_KEYS = {"s": "hsplit-new", "v": "vsplit-new"}
TEXT_REGISTERS = set(ascii_letters + '"+_')
MAX_PASTE_CHARS = 1024 * 1024
KEYMAP_TIMEOUT = 0.5
KEYMAP_MODES = ("normal", "insert", "visual")
KEY_NOTATION = re.compile(r"<[^<>\s]+>")
KEY_NAMES = {
    **{f"<{name.lower()}>": f"<{name}>" for name in (
        "Esc", "CR", "BS", "Del", "Tab", "S-Tab", "Left", "Right", "Up", "Down", "Home", "End",
    )},
    **{f"<f{number}>": f"<F{number}>" for number in range(1, 13)},
    **{f"<c-{letter}>": f"<C-{letter}>" for letter in ascii_lowercase},
    "<space>": " ", "<lt>": "<", "<c-[>": "<Esc>",
}
KEY_ALIASES = {
    "<C-c>": "<Esc>", "<C-h>": "<BS>", "<C-i>": "<Tab>", "<C-j>": "<CR>", "<C-m>": "<CR>",
}


@dataclass(frozen=True)
class Command:
    name: str
    count: int = 1
    motion: str = ""
    text: str = ""
    counted: bool = False
    register: str = ""


@dataclass(frozen=True)
class Paste:
    text: str


@dataclass(frozen=True)
class ExBinding:
    text: str


KeyAction = tuple[str, ...] | ExBinding | None
ModeKeymaps = dict[str, dict[tuple[str, ...], KeyAction]]


def parse_key_sequence(text):
    keys = []
    index = 0
    while index < len(text):
        match = KEY_NOTATION.match(text, index)
        if match is not None:
            token = match[0]
            key = KEY_NAMES.get(token.lower())
            if key is None:
                raise ValueError(f"Unknown key {token}")
            keys.append(KEY_ALIASES.get(key, key))
            index = match.end()
        else:
            key = text[index]
            if not key.isprintable():
                raise ValueError("Use key notation for control characters")
            keys.append(key)
            index += 1
    if not keys:
        raise ValueError("Expected a nonempty key sequence")
    return tuple(keys)


MOTIONS = {
    "h": "h", "j": "j", "k": "k", "l": "l",
    " ": "l",
    "<Left>": "h", "<Down>": "j", "<Up>": "k", "<Right>": "l",
    "w": "w", "b": "b", "e": "e", "W": "W", "B": "B", "E": "E",
    "0": "0", "^": "^", "$": "$", "|": "|", "G": "G",
    "<Home>": "0", "<End>": "$",
    ";": ";", ",": ",", "%": "%", "{": "{", "}": "}",
}
OPERATORS = {
    "d": "delete", "c": "change", "y": "yank", ">": "indent", "<": "unindent",
    "gc": "comment", "gC": "block_comment",
}
WORD_OBJECTS = {"iw", "aw", "iW", "aW"}
DELIMITERS = {
    "'": "''", '"': '""', "`": "``",
    **dict.fromkeys("()b", "()"), **dict.fromkeys("[]", "[]"),
    **dict.fromkeys("{}B", "{}"), **dict.fromkeys("<>", "<>"),
}
PAIR_OBJECTS = {prefix + key for prefix in "ia" for key in DELIMITERS}
SYNTAX_KINDS = {
    "f": "function", "t": "class", "a": "parameter", "c": "comment", "T": "test", "e": "entry", "x": "xml-element",
}
SYNTAX_OBJECTS = {prefix + key for prefix in "ia" for key in SYNTAX_KINDS}
SYNTAX_MOTION_KINDS = {key: kind for key, kind in SYNTAX_KINDS.items() if key != "c"} | {";": "comment"}
SYNTAX_MOTIONS = {prefix + key for prefix in "[]" for key in SYNTAX_MOTION_KINDS}
NODE_BOUNDARY_MOTIONS = {"mb", "me"}
SCREEN_MOTIONS = {"gj", "gk"}
SUBWORD_MOTIONS = {"[w", "]w", "[W", "]W"}
SYNTAX_SELECTION = {"o": "expand", "i": "shrink", "I": "children", "A": "siblings", "[": "previous", "]": "next"}
GOTO_KEYS = {
    "d": "definition", "D": "declaration", "y": "type-definition", "i": "implementation",
    "m": "last-modified-buffer",
}
NUMBER_KEYS = {"<C-a>": "+", "<C-x>": "-"}
PAGE_KEYS = {"<C-f>": "page_down", "<C-b>": "page_up", "<C-d>": "half_page_down", "<C-u>": "half_page_up"}
VIEWPORT_MOTIONS = {"H", "M", "L"}
VIEW_ALIGNMENT_KEYS = {"z": "center", "t": "top", "b": "bottom", "m": "horizontal-center"}
VIEW_SCROLL_KEYS = {"j": "down", "k": "up"}
NORMAL = {
    "i": "insert", "a": "append", "I": "insert_first", "A": "append_end",
    "o": "open_below", "O": "open_above", "x": "delete_char",
    "p": "put", "P": "put_before", "u": "undo", "<C-r>": "redo",
    "J": "join",
    "n": "next_search", "N": "previous_search",
    "*": "search_word", "#": "search_word",
    "<C-o>": "jump_older", "<C-i>": "jump_newer", "<Tab>": "jump_newer",
    "<C-s>": "save_selection",
    "v": "visual_char", "V": "visual_line", "<C-v>": "visual_block",
    ".": "repeat_change",
    "Q": "place_cursor", "<C-l>": "clear_cursors",
}
INSERT = {
    "<Esc>": "finish_insert", "<BS>": "backspace", "<Del>": "forward_delete",
    "<CR>": "newline", "<Tab>": "tab",
    "<C-d>": "insert_outdent", "<C-t>": "insert_indent",
}
VISUAL_EDITS = {
    "d": "delete", "x": "delete", "c": "change", "s": "change", "y": "yank",
    "p": "put", "P": "put_keep_register",
}


class InputEngine:
    def __init__(self, leader=DEFAULT_LEADER, bindings=None, keymaps=None):
        self.leader = leader
        self.bindings = bindings or {}
        self.keymaps = keymaps or {}
        self.mapping_prefixes = {
            mode: {keys[:length] for keys in mappings for length in range(1, len(keys))}
            for mode, mappings in self.keymaps.items()
        }
        self.reset()

    def reset(self):
        self.count = 0
        self.operator = ""
        self.operator_count = 0
        self.prefix = ""
        self.register = ""
        self.mapping_keys = ()
        self.mapping_deadline = 0.0

    def map_key(self, key, mode, now):
        if not self.keymaps or self.operator or self.prefix:
            return None
        mode = "visual" if mode.startswith("visual") else mode
        mappings = self.keymaps.get(mode)
        if not mappings:
            return None
        keys = (*self.mapping_keys, key)
        normalized = tuple(KEY_ALIASES.get(item, item) for item in keys)
        if normalized in self.mapping_prefixes[mode]:
            self.mapping_keys = keys
            self.mapping_deadline = now + KEYMAP_TIMEOUT
            return (), ()
        if self.mapping_keys or normalized in mappings:
            return self._resolve_mapping(mappings, keys, normalized)
        return None

    def flush_mapping(self, mode, now, *, force=False):
        keys = self.mapping_keys
        if not keys or (not force and now < self.mapping_deadline):
            return None
        mode = "visual" if mode.startswith("visual") else mode
        normalized = tuple(KEY_ALIASES.get(key, key) for key in keys)
        return self._resolve_mapping(self.keymaps.get(mode, {}), keys, normalized)

    def _resolve_mapping(self, mappings, keys, normalized):
        self.mapping_keys = ()
        self.mapping_deadline = 0.0
        for size in range(len(keys), 0, -1):
            match = normalized[:size]
            if match in mappings:
                return mappings[match], keys[size:]
        # Replay the first unmatched key through the stock grammar. The rest
        # must be interpreted in whatever mode or prefix that key established.
        return keys[:1], keys[1:]

    def feed(self, key, mode, *, recording=False):
        if mode == "insert":
            if self.prefix == "insert-register":
                self.reset()
                if key in TEXT_REGISTERS:
                    return Command("insert_register", register=key)
                if key != "<Esc>":
                    return None
            elif self.prefix == "insert-control-g":
                self.reset()
                if key == "u":
                    return Command("insert_undo_checkpoint")
                if key != "<Esc>":
                    return None
            if key == "<C-g>":
                self.prefix = "insert-control-g"
                return None
            if key == "<C-r>":
                self.prefix = "insert-register"
                return None
            if key in INSERT:
                return Command(INSERT[key])
            if key in MOTIONS and key.startswith("<"):
                return Command("insert_motion", motion=MOTIONS[key])
            if len(key) == 1:
                return Command("insert_text", text=key)
            return None

        visual = mode.startswith("visual")
        if key == "<Esc>":
            menu_pending = self.prefix in {"leader", "windows", "windows-new"}
            self.reset()
            return Command("visual_exit") if visual and not menu_pending else None
        if self.prefix == "leader":
            self.reset()
            command = self.bindings.get(key)
            if command and (not visual or command in VISUAL_LEADER_COMMANDS):
                return Command("leader_command", text=command)
            return None
        if self.prefix == "windows":
            self.reset()
            if key == "n":
                self.prefix = "windows-new"
            elif key in WINDOW_KEYS:
                return Command("window_command", text=WINDOW_KEYS[key])
            return None
        if self.prefix == "windows-new":
            self.reset()
            if key in SCRATCH_SPLIT_KEYS:
                return Command("window_command", text=SCRATCH_SPLIT_KEYS[key])
            return None
        if self.prefix == "register":
            if key in TEXT_REGISTERS:
                self.prefix = ""
                self.register = key
            else:
                self.reset()
            return None
        if self.prefix.startswith("surround-"):
            action, _, old = self.prefix.removeprefix("surround-").partition(":")
            if key in DELIMITERS and action == "replace" and not old:
                self.prefix += ":" + key
                return None
            self.reset()
            if key in DELIMITERS:
                return Command("surround", motion=action, text=old + key)
            return None
        if not self.operator and not self.prefix and key == self.leader:
            self.prefix = "leader"
            return None
        if not self.operator and not self.prefix and key == "<C-w>":
            self.prefix = "windows"
            return None
        if self.prefix in {"q", "@"}:
            if self.prefix == "q" and key == "=":
                count = self.count
                self.reset()
                return Command("follow_cursors", count)
            name = "macro_record" if self.prefix == "q" else "macro_play"
            count = self.count or 1
            self.reset()
            return Command(name, count, text=key)
        if self.prefix in {"block-replace", "replace-char"}:
            block = self.prefix == "block-replace"
            count = self.count or 1
            self.reset()
            text = {"<CR>": "\n", "<Tab>": "\t"}.get(key, key)
            if text in {"\n", "\t"} or (len(text) == 1 and text.isprintable()):
                return Command("visual_edit" if block else "replace_char", count, motion="replace", text=text)
            return None
        if not visual and not self.operator and not self.prefix and key in {"q", "@"}:
            if key == "q" and recording:
                self.reset()
                return Command("macro_stop")
            self.prefix = key
            return None
        if (not self.prefix.startswith("find-") and len(key) == 1
                and key in "0123456789" and (key != "0" or self.count)):
            self.count = min(self.count * 10 + int(key), 999_999)
            return None
        if not self.operator and not self.prefix and key == '"':
            self.prefix = "register"
            return None
        if not visual and not self.operator and not self.prefix and key == "r":
            self.prefix = "replace-char"
            return None
        if self.prefix == "g" and not self.operator and key in {"c", "C"}:
            self.prefix = ""
            if visual:
                self.reset()
                return Command("line_edit" if key == "c" else "block_comment", text="comment")
            self.operator = "g" + key
            self.operator_count, self.count = self.count, 0
            return None
        if not self.operator and not self.prefix and key == "m":
            self.prefix = "m"
            return None
        if not visual and self.prefix == "m" and key in {"d", "r"}:
            self.prefix = "surround-delete" if key == "d" else "surround-replace"
            return None
        if visual and not self.prefix and key == "S":
            self.prefix = "surround-add"
            return None
        if not visual and not self.operator and not self.prefix and key in OPERATORS:
            self.operator = key
            self.operator_count, self.count = self.count, 0
            return None
        if not self.prefix and key == "g":
            self.prefix = key
            return None
        if not self.operator:
            if not self.prefix and key == "z":
                self.prefix = "z"
                return None
            if not visual and self.prefix == "z" and key == "q":
                self.prefix = "zq"
                return None
        if not self.prefix and key in {"[", "]"}:
            self.prefix = key
            return None
        if not self.prefix and key in {"f", "F", "t", "T"}:
            self.prefix = "find-" + key
            return None
        if not self.prefix and key in {"i", "a"} and (self.operator or visual):
            self.prefix = key
            return None

        operator, prefix, register = self.operator, self.prefix, self.register
        counted = bool(self.count or self.operator_count)
        count = min((self.count or 1) * (self.operator_count or 1), 999_999)
        self.reset()
        operation = OPERATORS.get(operator)
        if register == "+" and operation == "yank":
            operation = "clipboard_yank"
        if prefix == "zq" and key == "n":
            return Command("mark_search_matches")
        if visual and prefix == "z" and key == "*":
            return Command("search_selection", text="word")
        if visual and not operator and prefix == "g" and key in {"<C-n>", "<C-p>"}:
            return Command("add_search_match", count, text="forward" if key == "<C-n>" else "backward")
        if prefix == "z" and key in VIEW_ALIGNMENT_KEYS:
            return Command("align_view", count, text=VIEW_ALIGNMENT_KEYS[key], counted=counted)
        if prefix == "z" and key in VIEW_SCROLL_KEYS:
            return Command("scroll_view", count, text=VIEW_SCROLL_KEYS[key])
        if prefix.startswith("find-"):
            if len(key) == 1 and key.isprintable():
                return Command(operation or "motion", count, prefix[-1], key, counted, register)
            return Command("invalid_motion")
        if prefix in {"i", "a"} and prefix + key in WORD_OBJECTS | PAIR_OBJECTS | SYNTAX_OBJECTS:
            return Command(operation or "visual_object", count, prefix + key, counted=counted, register=register)
        if prefix == "m" and key in SYNTAX_SELECTION:
            return Command("syntax_node", text=SYNTAX_SELECTION[key])
        if not visual and not operator and prefix == "g" and key == "f":
            return Command("open_file_at_cursor")
        if not visual and not operator and prefix == "g" and key in GOTO_KEYS:
            return Command("leader_command", text=GOTO_KEYS[key])
        if not operator and prefix == "g" and key == "a":
            return Command("leader_command", text="character-info")
        if not operator and prefix == "g" and key == "Q":
            return Command("mark_visual_range" if visual else "restore_cursors")
        if visual and not operator and prefix == "g" and key in {"s", "/", "K", "!"}:
            return Command("visual_regex_prompt", text={"s": "select", "/": "split", "K": "keep", "!": "remove"}[key])
        if visual and not operator and prefix == "g" and key == "S":
            return Command("split_visual_lines")
        if visual and not operator and prefix == "g" and key in {"m", "M"}:
            return Command("merge_visual_ranges", text="all" if key == "m" else "touching")
        if visual and not operator and prefix == "g" and key == ";":
            return Command("collapse_visual_ranges")
        if visual and not operator and prefix == "g" and key == ",":
            return Command("keep_primary_selection")
        if visual and not operator and prefix == "g" and key == "-":
            return Command("activate_visual_range", text="remove")
        if not visual and not operator and prefix == "g" and key in {"-", "+"}:
            return Command("step_history", count, text=key)
        if visual and not operator and prefix == "g" and key in {"O", ":"}:
            return Command("visual_swap", text="forward" if key == ":" else "all")
        if visual and not operator and prefix == "g" and key == "&":
            return Command("align_visual_ranges", text="head")
        if visual and not operator and prefix == "g" and key == " ":
            return Command("join_visual_ranges", text="spaces")
        if visual and not operator and prefix == "g" and key in {"(", ")"}:
            return Command("rotate_selection_contents", count, text="forward" if key == ")" else "backward")
        if not operator and prefix == "g" and key == "v":
            return Command("reselect")
        if not operator and prefix == "g" and key == ".":
            return Command("jump_last_modification")
        if not operator and prefix == "g" and key == "W":
            return Command("start_word_jump")
        if not operator and prefix == "g" and key == "A":
            return Command("select_all")
        if not operator and prefix == "g" and key == "X":
            return Command("adjust_line_bounds", text="extend")
        if not operator and prefix == "g" and key in {"H", "L"}:
            return Command("adjust_line_bounds", count, text="above" if key == "H" else "below")
        if not operator and prefix == "g" and key in {"{", "}"}:
            return Command("adjust_line_bounds", count, text="select-above" if key == "{" else "select-below")
        if visual and not operator and prefix == "g" and key == "<BS>":
            return Command("adjust_line_bounds", text="shrink")
        if not operator and prefix in {"[", "]"} and key == " ":
            return Command("add_blank_lines", count, text="above" if prefix == "[" else "below", counted=counted)
        if visual and not operator and prefix in {"[", "]"} and key == "Q":
            return Command("activate_visual_range", text="first" if prefix == "[" else "last")
        if visual and not operator and prefix in {"[", "]"} and key == "v":
            return Command("copy_visual_ranges", count, text="above" if prefix == "[" else "below")
        if not visual and not operator and prefix in {"[", "]"} and key == "C":
            return Command("jump_cursor", count, text=prefix)
        if not visual and not operator and prefix in {"[", "]"} and key in {"c", "G"}:
            return Command("jump_hunk", count, text=prefix + key)
        if not visual and not operator and prefix in {"[", "]"} and key in {"d", "D"}:
            return Command("jump_diagnostic", count, text=prefix + key)
        if prefix:
            sequence = prefix + key
            motion = sequence if sequence in (
                {"gg"} | SYNTAX_MOTIONS | NODE_BOUNDARY_MOTIONS | SCREEN_MOTIONS | SUBWORD_MOTIONS
            ) else ""
        else:
            motion = MOTIONS.get(key, "")
        if operator:
            if key == operator[-1] and not prefix:
                motion = "line"
            if motion:
                return Command(operation, count, motion, counted=counted, register=register)
            return Command("invalid_motion")
        if not prefix and key in NUMBER_KEYS:
            return Command("adjust_number", count, text=NUMBER_KEYS[key], counted=counted)
        if not prefix and (key == "~" or (visual and key in {"u", "U"})):
            return Command("change_case", count, text=key, counted=counted)
        if not prefix and key in PAGE_KEYS:
            return Command("motion", count, PAGE_KEYS[key], counted=counted)
        if not prefix and key in VIEWPORT_MOTIONS:
            return Command("motion", count, key, counted=counted)
        if not prefix and register == "+":
            if visual and key == "y":
                return Command("clipboard_yank")
            if key in {"p", "P"}:
                return Command("clipboard_put", count, text=key)
        if visual and not prefix:
            if key == "=":
                return Command("leader_command", text="format-selection")
            if key in {">", "<"}:
                return Command("line_edit", count, text=OPERATORS[key])
            if key in VISUAL_EDITS:
                return Command("visual_edit", count, text=VISUAL_EDITS[key], register=register)
            if key in {"o", "O"}:
                return Command("visual_swap", text=key)
            if key == "_":
                return Command("trim_visual_ranges")
            if key == "&":
                return Command("align_visual_ranges")
            if key == "J":
                return Command("join_visual_ranges")
            if key in {"(", ")"}:
                return Command("activate_visual_range", count, text="forward" if key == ")" else "backward")
            if key == "<CR>":
                motion = "next_line"
            if mode == "visual-block":
                if key in {"I", "A"}:
                    return Command("visual_edit", text="block_insert" if key == "I" else "block_append")
                if key == "r":
                    self.prefix = "block-replace"
                    return None
        if motion:
            return Command("motion", count, motion, counted=counted)
        if not prefix and not visual and key in {"D", "C"}:
            name = "delete" if key == "D" else "change"
            return Command(name, count, motion="$", counted=counted, register=register)
        visual_keys = {"v", "V", "<C-v>", "n", "N", "Q", "<C-s>", "<C-o>", "<C-i>", "<Tab>"}
        if not prefix and key in NORMAL and (not visual or key in visual_keys):
            return Command(NORMAL[key], count, text=key if key in {"*", "#"} else "",
                           counted=counted, register=register)
        if not prefix and key in {"/", "?", ":"}:
            return Command("prompt", text=key)
        return None
