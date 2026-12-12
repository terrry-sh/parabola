"""Resolve theme scopes and translate their styles to curses attributes."""

import curses
from itertools import product

from .theme import ANSI_COLORS, load_theme

ANSI_RGB = (
    (0, 0, 0), (128, 0, 0), (0, 128, 0), (128, 128, 0),
    (0, 0, 128), (128, 0, 128), (0, 128, 128), (192, 192, 192),
    (128, 128, 128), (255, 0, 0), (0, 255, 0), (255, 255, 0),
    (0, 0, 255), (255, 0, 255), (0, 255, 255), (255, 255, 255),
)
XTERM_RGB = tuple(product((0, 95, 135, 175, 215, 255), repeat=3)) + tuple(
    (gray, gray, gray) for gray in range(8, 239, 10)
)
ATTRIBUTES = {
    "bold": curses.A_BOLD,
    "dim": curses.A_DIM,
    "italic": getattr(curses, "A_ITALIC", curses.A_UNDERLINE),
    "underlined": curses.A_UNDERLINE,
    "reversed": curses.A_REVERSE,
    "blink": curses.A_BLINK,
}


def nearest_color(rgb, palette):
    return min(range(len(palette)), key=lambda index: sum(
        (value - reference) ** 2 for value, reference in zip(rgb, palette[index])
    ))


class TerminalStyles:
    def __init__(self, theme):
        self.color_count = curses.COLORS if curses.has_colors() else 0
        self.direct = self.color_count >= 1 << 24 and curses.has_extended_color_support()
        self.default_colors = False
        if self.color_count:
            try:
                curses.use_default_colors()
                self.default_colors = True
            except curses.error:
                pass
        else:
            theme = load_theme("default")
        self.styles = theme["styles"]
        self.attributes = {}
        self.pairs = {}
        background = self.scope("ui.background")
        self.background = self._pair(background.get("fg", "default"), background.get("bg", "default"))
        picker = background | self.scope("ui.picker")
        self.picker_background = self._pair(picker.get("fg", "default"), picker.get("bg", "default"))

    def scope(self, name):
        while name:
            if name in self.styles:
                return self.styles[name]
            name = name.rpartition(".")[0]
        return {}

    def attr(self, *scopes):
        if scopes not in self.attributes:
            fg = bg = "default"
            modifiers = 0
            for name in ("ui.background", "ui.text", *scopes):
                style = self.scope(name)
                fg = style.get("fg", fg)
                bg = style.get("bg", bg)
                for modifier in style.get("modifiers", ()):
                    modifiers |= ATTRIBUTES[modifier]
            self.attributes[scopes] = self._pair(fg, bg) | modifiers
        return self.attributes[scopes]

    def _color(self, color, fallback):
        if color == "default":
            return -1 if self.default_colors else min(fallback, self.color_count - 1)
        if color in ANSI_COLORS:
            index = ANSI_COLORS.index(color)
            if index < (8 if self.direct else self.color_count):
                return index
            rgb = ANSI_RGB[index]
        else:
            rgb = tuple(bytes.fromhex(color[1:]))
        if self.direct:
            # Direct-color terminfo entries can reserve indices 0–7 for ANSI colors.
            value = int.from_bytes(bytes(rgb))
            return value if value >= 8 else 0
        if self.color_count >= 256:
            # The terminal can customize the first sixteen entries.
            return 16 + nearest_color(rgb, XTERM_RGB)
        return nearest_color(rgb, ANSI_RGB[:self.color_count])

    def _pair(self, fg, bg):
        if not self.color_count:
            return 0
        key = (fg, bg)
        if key not in self.pairs:
            number = len(self.pairs) + 1
            attribute = 0
            # curses.color_pair can encode only the first 256 pairs.
            if number < min(curses.COLOR_PAIRS, 256):
                try:
                    curses.init_pair(number, self._color(fg, curses.COLOR_WHITE), self._color(bg, curses.COLOR_BLACK))
                    attribute = curses.color_pair(number)
                except curses.error:
                    pass
            self.pairs[key] = attribute
        return self.pairs[key]
