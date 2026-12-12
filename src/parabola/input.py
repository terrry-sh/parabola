"""Turn normalized keys into modal commands without inspecting a document."""

from dataclasses import dataclass

DEFAULT_LEADER = " "
VISUAL_LEADER_COMMANDS = {"hover", "code-actions"}


@dataclass(frozen=True)
class Command:
    name: str
    count: int = 1
    motion: str = ""
    text: str = ""
    counted: bool = False


MOTIONS = {
    "h": "h", "j": "j", "k": "k", "l": "l",
    " ": "l",
    "<Left>": "h", "<Down>": "j", "<Up>": "k", "<Right>": "l",
    "w": "w", "b": "b", "e": "e", "W": "W", "B": "B", "E": "E",
    "0": "0", "^": "^", "$": "$", "G": "G",
    "<Home>": "0", "<End>": "$",
    ";": ";", ",": ",",
}
OPERATORS = {"d": "delete", "c": "change", "y": "yank"}
NORMAL = {
    "i": "insert", "a": "append", "I": "insert_first", "A": "append_end",
    "o": "open_below", "O": "open_above", "x": "delete_char",
    "p": "put", "P": "put_before", "u": "undo", "<C-r>": "redo",
    "n": "next_search", "N": "previous_search",
    "*": "search_word", "#": "search_word",
    "<C-o>": "jump_older", "<C-i>": "jump_newer", "<Tab>": "jump_newer",
    "v": "visual_char", "V": "visual_line", "<C-v>": "visual_block",
    ".": "repeat_change",
    "Q": "place_cursor", "<C-l>": "clear_cursors",
}
INSERT = {
    "<Esc>": "finish_insert", "<BS>": "backspace", "<Del>": "forward_delete",
    "<CR>": "newline", "<Tab>": "tab",
}
VISUAL_EDITS = {
    "d": "delete", "x": "delete", "c": "change", "s": "change", "y": "yank",
    "p": "put", "P": "put_keep_register",
}


class InputEngine:
    def __init__(self, leader=DEFAULT_LEADER, bindings=None):
        self.leader = leader
        self.bindings = bindings or {}
        self.reset()

    def reset(self):
        self.count = 0
        self.operator = ""
        self.operator_count = 0
        self.prefix = ""

    def feed(self, key, mode, *, recording=False):
        if mode == "insert":
            if key in INSERT:
                return Command(INSERT[key])
            if key in MOTIONS and key.startswith("<"):
                return Command("insert_motion", motion=MOTIONS[key])
            if len(key) == 1:
                return Command("insert_text", text=key)
            return None

        visual = mode.startswith("visual")
        if key == "<Esc>":
            leader_pending = self.prefix == "leader"
            self.reset()
            return Command("visual_exit") if visual and not leader_pending else None
        if self.prefix == "leader":
            self.reset()
            command = self.bindings.get(key)
            if command and (not visual or command in VISUAL_LEADER_COMMANDS):
                return Command("leader_command", text=command)
            return None
        if not self.operator and not self.prefix and key == self.leader:
            self.prefix = "leader"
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
        if self.prefix == "block-replace":
            self.reset()
            if key == "<CR>":
                return Command("visual_edit", motion="replace", text="\n")
            if len(key) == 1 and key.isprintable():
                return Command("visual_edit", motion="replace", text=key)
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
        if not visual and not self.operator and not self.prefix and key in OPERATORS:
            self.operator = key
            self.operator_count, self.count = self.count, 0
            return None
        if not self.prefix and key == "g":
            self.prefix = key
            return None
        if not visual and not self.operator:
            if not self.prefix and key == "z":
                self.prefix = "z"
                return None
            if self.prefix == "z" and key == "q":
                self.prefix = "zq"
                return None
        if not visual and not self.operator and not self.prefix and key in {"[", "]"}:
            self.prefix = key
            return None
        if not self.prefix and key in {"f", "F", "t", "T"}:
            self.prefix = "find-" + key
            return None
        if not self.prefix and key in {"i", "a"} and (self.operator or visual):
            self.prefix = key
            return None

        operator, prefix = self.operator, self.prefix
        counted = bool(self.count or self.operator_count)
        count = min((self.count or 1) * (self.operator_count or 1), 999_999)
        self.reset()
        if prefix == "zq" and key == "n":
            return Command("mark_search_matches")
        if prefix.startswith("find-"):
            if len(key) == 1 and key.isprintable():
                name = OPERATORS[operator] if operator else "motion"
                return Command(name, count, prefix[-1], key, counted)
            return Command("invalid_motion")
        if prefix in {"i", "a"} and key in {"w", "W"}:
            name = OPERATORS[operator] if operator else "visual_word_object"
            return Command(name, count, prefix + key, counted=counted)
        if not operator and prefix == "g" and key == "Q":
            return Command("restore_cursors")
        if prefix in {"[", "]"} and key == "C":
            return Command("jump_cursor", count, text=prefix)
        if prefix in {"[", "]"} and key == "c":
            return Command("jump_hunk", count, text=prefix)
        if prefix:
            motion = "gg" if key == "g" else ""
        else:
            motion = MOTIONS.get(key, "")
        if operator:
            if key == operator and not prefix:
                motion = "line"
            if motion:
                return Command(OPERATORS[operator], count, motion, counted=counted)
            return Command("invalid_motion")
        if visual and not prefix:
            if key in VISUAL_EDITS:
                return Command("visual_edit", count, text=VISUAL_EDITS[key])
            if key in {"o", "O"}:
                return Command("visual_swap", text=key)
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
        if not prefix and key in NORMAL and (not visual or key in {"v", "V", "<C-v>", "n", "N", "Q"}):
            return Command(NORMAL[key], count, text=key if key in {"*", "#"} else "", counted=counted)
        if not prefix and (key in {"/", "?"} or (key == ":" and not visual)):
            return Command("prompt", text=key)
        return None
