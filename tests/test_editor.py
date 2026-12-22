import json
import re
from types import SimpleNamespace

import pytest
from fixture_data import FIXTURES, SUITES, case_id

from parabola.block import line_width
from parabola.config import Config
from parabola.document import Document
from parabola.editor import Editor

KEYS = re.compile(r"<(?:Esc|C-[diorvlt]|CR|BS|Tab|Left|Right|Up|Down|Home|End|Del)>|.", re.DOTALL)
VISUAL_MODES = {"visual-line": "V", "visual-block": "\x16"}


def editing_fixtures():
    for input_name, output_name in SUITES.values():
        cases = json.loads((FIXTURES / input_name).read_text(encoding="utf-8"))
        expected = json.loads((FIXTURES / output_name).read_text(encoding="utf-8"))
        identifiers = [case_id(case) for case in cases]
        assert len(identifiers) == len(set(identifiers)) and set(identifiers) == expected.keys(), input_name
        for identifier, case in zip(identifiers, cases, strict=True):
            test_id = f"{identifier} {case['name']}" if identifier != case["name"] else identifier
            yield pytest.param(case, expected[identifier], id=test_id)


@pytest.mark.parametrize(("case", "expected"), list(editing_fixtures()))
def test_editing_fixture(case, expected):
    editor = Editor(Document(case["text"]))
    editor.cursor = editor.document.rope.byte_to_char(case.get("cursor", 0))
    for key in KEYS.findall(case["keys"]):
        editor.feed(key)
    register = editor.register
    actual = {
        "text": editor.document.text,
        "cursor": editor.document.rope.char_to_byte(editor.cursor),
        "mode": VISUAL_MODES.get(editor.mode, editor.mode[0]),
        "register": register.text or "",
        "register_type": register.kind,
    }
    if editor.visual_anchor is not None:
        actual["anchor"] = editor.document.rope.char_to_byte(editor.visual_anchor)
    if "extra_cursors" in expected:
        actual["extra_cursors"] = sorted(
            editor.document.rope.char_to_byte(caret.position.offset) for caret in editor.extra_cursors
        )
        actual["follow"] = editor.follow_cursors
    assert actual == expected


def test_toggle_case_counts_graphemes_and_repeats_on_the_current_line():
    original = "a\u0301B5z\nunchanged"
    editor = Editor(Document(original))
    try:
        for key in "yy3~":
            editor.feed(key)
        assert editor.document.text == "A\u0301b5z\nunchanged"
        assert editor.view(0, 2)["cursor"] == [0, 4]
        assert editor.register.text == "a\u0301B5z\n"
        editor.feed(".")
        assert editor.document.text == "A\u0301b5Z\nunchanged"
        assert editor.view(0, 2)["cursor"] == [0, 4]
        editor.feed("u")
        assert editor.document.text == "A\u0301b5z\nunchanged"
        editor.feed("u")
        assert editor.document.text == original
    finally:
        editor.close()


def test_toggle_case_advances_past_a_unicode_expansion():
    editor = Editor(Document("éßz"))
    try:
        for key in "2~":
            editor.feed(key)
        assert editor.document.text == "ÉSSz"
        assert editor.view(0, 1)["cursor"] == [0, 3]
        editor.feed("u")
        assert editor.document.text == "éßz"
    finally:
        editor.close()


@pytest.mark.parametrize(("keys", "original", "expected"), [
    ("vlu", "ÁA\nB", "áa\nB"),
    ("vlU", "áa\nb", "ÁA\nb"),
    ("vjl~", "abc\nDEF", "ABC\ndeF"),
    ("VjU", "  αA\r\nÉß\r\nkeep", "  ΑA\r\nÉSS\r\nkeep"),
])
def test_visual_case_conversion_changes_only_the_selected_text(keys, original, expected):
    editor = Editor(Document(original))
    try:
        for key in keys:
            editor.feed(key)
        assert editor.document.text == expected
        assert editor.mode == "normal"
        assert editor.cursor == 0
        assert editor.register.text is None
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == original
        editor.feed("<C-r>")
        assert editor.document.text == expected
    finally:
        editor.close()


def test_visual_block_case_conversion_uses_display_columns():
    original = "\tAbC\n界000000DeF\nrest"
    editor = Editor(Document(original))
    try:
        for key in ("l", "<C-v>", "l", "j", "~"):
            editor.feed(key)
        assert editor.document.text == "\taBC\n界000000dEF\nrest"
        assert editor.view(0, 3)["cursor"] == [0, 1]
        editor.feed("u")
        assert editor.document.text == original
    finally:
        editor.close()


def test_visual_case_conversion_applies_to_independent_ranges_in_one_undo_step():
    original = "prefix Àß suffix\nlast Δλ intact"
    editor = Editor(Document(original))
    try:
        for key in (*"VjgsÀß|Δλ", "<CR>", "U"):
            editor.feed(key)
        assert editor.document.text == "prefix ÀSS suffix\nlast ΔΛ intact"
        assert editor.view(0, 2)["cursor"] == [0, 7]
        assert editor.view(0, 2)["extra_cursors"] == [[1, 5]]
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == original
    finally:
        editor.close()


@pytest.mark.parametrize(("keys", "position", "expected", "cursor"), [
    ("3[ ", (1, 1), "head\r\n\r\n\r\n\r\n\t界name\r\nlast", [4, 1]),
    ("2] ", (1, 1), "head\r\n\t界name\r\n\r\n\r\nlast", [1, 1]),
    ("] ", (2, 2), "head\r\n\t界name\r\nlast\r\n", [2, 2]),
])
def test_add_blank_lines_keeps_cursor_and_is_undoable_in_one_step(keys, position, expected, cursor):
    original = "head\r\n\t界name\r\nlast"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in "yy":
            editor.feed(key)
        register = editor.register
        editor.cursor = editor.document.offset(*position)
        for key in keys:
            editor.feed(key)
        state = editor.view(0, 8)
        assert state["mode"] == "normal"
        assert state["cursor"] == cursor
        assert editor.document.text == expected
        assert editor.register == register
        assert len(editor.document.undo_stack) == 1

        editor.feed("u")
        assert editor.document.text == original
        assert editor.document.coordinates(editor.cursor) == position
        editor.feed("<C-r>")
        assert editor.document.text == expected
        assert editor.view(0, 8)["cursor"] == cursor
    finally:
        editor.close()


def test_add_blank_lines_below_an_empty_final_line_keeps_the_cursor_on_it():
    editor = Editor(Document("head\n"))
    try:
        for key in "j2] ":
            editor.feed(key)
        assert editor.view(0, 4)["cursor"] == [1, 0]
        assert editor.document.text == "head\n\n\n"
        editor.feed("u")
        assert editor.document.text == "head\n"
        assert editor.view(0, 2)["cursor"] == [1, 0]
    finally:
        editor.close()


@pytest.mark.parametrize(("keys", "expected", "anchor", "cursor"), [
    ("2[ ", "head\n\n\n  alpha\n  bravo\nlast", [4, 2], [3, 2]),
    ("] ", "head\n  alpha\n  bravo\n\nlast", [2, 2], [1, 2]),
])
def test_add_blank_lines_uses_the_edges_of_the_visual_selection(keys, expected, anchor, cursor):
    original = "head\n  alpha\n  bravo\nlast"
    editor = Editor(Document(original))
    try:
        for key in "2j2lVk" + keys:
            editor.feed(key)
        state = editor.view(0, 6)
        assert state["mode"] == "visual-line"
        assert state["selection"]["anchor"] == anchor
        assert state["cursor"] == cursor
        assert editor.document.text == expected
        editor.feed("<Esc>")
        editor.feed("u")
        assert editor.document.text == original
        assert editor.view(0, 6)["cursor"] == [1, 2]
    finally:
        editor.close()


def test_repeat_adds_blank_lines_at_the_current_line():
    editor = Editor(Document("first\nlast"))
    try:
        for key in "2] G.":
            editor.feed(key)
        assert editor.document.text == "first\n\n\nlast\n\n"
        assert editor.view(0, 6)["cursor"] == [3, 0]
        editor.feed("u")
        assert editor.document.text == "first\n\n\nlast"
    finally:
        editor.close()


COLUMN_TEXT = "a\t界Z\nxy\n0123456789abcdef\n\nlast"


@pytest.mark.parametrize(("keys", "cursor"), [
    ("|", [0, 0]),
    ("4|", [0, 1]),  # Inside the tab.
    ("8|", [0, 1]),  # Last cell of the tab.
    ("9|", [0, 2]),  # First cell of 界.
    ("10|", [0, 2]),  # Second cell of 界.
    ("11|", [0, 3]),
    ("99|", [0, 3]),  # Past the line end.
    ("4|2j", [2, 3]),  # Keep the requested column after landing on a tab and a short line.
    ("10|2j", [2, 9]),
    ("12|2j", [2, 11]),
    ("3j10|", [3, 0]),  # An empty line.
])
def test_counted_column_motion_uses_display_cells(keys, cursor):
    editor = Editor(Document(COLUMN_TEXT))
    try:
        editor.execute("wrap")
        editor.cursor = COLUMN_TEXT.index("Z")
        for key in keys:
            editor.feed(key, viewport_size=(6, 5))
        assert editor.view(0, 5)["cursor"] == cursor
    finally:
        editor.close()


@pytest.mark.parametrize(("keys", "cursor", "span"), [
    ("v4|", [0, 1], [0, 2]),
    ("v10|", [0, 2], [0, 3]),
    ("v99|", [0, 4], [0, 5]),
    ("<C-v>10|", [0, 2], [0, 10]),
])
def test_counted_column_motion_extends_visual_selection(keys, cursor, span):
    editor = Editor(Document(COLUMN_TEXT))
    try:
        for key in KEYS.findall(keys):
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["cursor"] == cursor
        assert state["selection"]["anchor"] == [0, 0]
        assert state["selection"]["spans"] == [span]
    finally:
        editor.close()


def test_counted_column_motion_is_exclusive_with_operators():
    editor = Editor(Document(COLUMN_TEXT))
    try:
        for key in "d10|":
            editor.feed(key)
        assert editor.register.text == "a\t"
        assert editor.document.line(0) == "界Z"
        editor.feed("u")
        for key in "$d4|":
            editor.feed(key)
        assert editor.register.text == "\t界"
        assert editor.document.line(0) == "aZ"
        for key in "u0y|c|":
            editor.feed(key)
        assert editor.register.text == ""
        assert editor.register.kind == "v"
        assert editor.mode == "insert"
        assert editor.document.text == COLUMN_TEXT
    finally:
        editor.close()


@pytest.mark.parametrize(("keys", "status"), [
    ("ga", "'A' (U+0041)  Dec 65  UTF-8 41"),
    ("lga", r"'\t' (U+0009)  Dec 9  UTF-8 09"),
    ("2lga", "'e\u0301' (U+0065 U+0301)  UTF-8 65 + cc 81"),
    ("3lga", r"'👩\u200d💻' (U+1F469 U+200D U+1F4BB)  UTF-8 f0 9f 91 a9 + e2 80 8d + f0 9f 92 bb"),
    ("jga", r"'\r\n' (U+000D U+000A)  UTF-8 0d + 0a"),
    ("2jga", "No character under the cursor"),
])
def test_character_info_reports_the_entire_grapheme(keys, status):
    text = "A\te\u0301👩\u200d💻\r\n\r\n"
    editor = Editor(Document(text, line_ending="\r\n"))
    try:
        for key in keys:
            editor.feed(key)
        assert editor.status == status
        assert editor.document.text == text
        assert editor.document.undo_stack == []
    finally:
        editor.close()


@pytest.mark.parametrize("command", ["character-info", "char"])
def test_character_info_uses_the_visual_head_and_preserves_the_range(command):
    editor = Editor(Document("Ae\u0301"))
    try:
        for key in "vl":
            editor.feed(key)
        before = editor.view(0, 1)
        for key in (*f":{command}", "<CR>"):
            editor.feed(key)
        assert editor.status == "'e\u0301' (U+0065 U+0301)  UTF-8 65 + cc 81"
        after = editor.view(0, 1)
        for field in ("cursor", "selection", "mode"):
            assert after[field] == before[field]
    finally:
        editor.close()


def test_character_info_can_inspect_a_saved_final_line_ending(tmp_path):
    path = tmp_path / "crlf.txt"
    path.write_bytes(b"tail\r\n")
    editor = Editor(Document.open(path))
    try:
        for key in "v$ga":
            editor.feed(key)
        assert editor.status == r"'\r\n' (U+000D U+000A)  UTF-8 0d + 0a"
    finally:
        editor.close()


SUBWORD_TEXT = "cafe\u0301HTTP__response.xy\r\nsnowMan"


@pytest.mark.parametrize(("start", "keys", "destination"), [
    ("c", "]w", "H"),
    ("c", "2]w", "response"),
    ("c", "5]w", "snow"),
    ("c", "]W", "e\u0301"),  # Land on the whole grapheme.
    ("c", "2]W", "P"),
    ("c", "6]W", "wMan"),
    ("sponse", "[w", "response"),
    ("sponse", "2[w", "H"),
    ("sponse", "[W", "P"),
    ("sponse", "2[W", "e\u0301"),
    ("snow", "[W", "y"),
    ("c", "w", "."),  # The regular Vim word still includes underscores and mixed case.
])
def test_subword_motions_follow_identifier_boundaries(start, keys, destination):
    editor = Editor(Document(SUBWORD_TEXT, line_ending="\r\n"))
    try:
        editor.cursor = SUBWORD_TEXT.index(start)
        for key in keys:
            editor.feed(key)
        assert editor.cursor == SUBWORD_TEXT.index(destination)
    finally:
        editor.close()


def test_subword_motions_extend_visual_ranges_in_both_directions():
    editor = Editor(Document(SUBWORD_TEXT, line_ending="\r\n"))
    try:
        editor.cursor = SUBWORD_TEXT.index("H")
        for key in "v2]W":
            editor.feed(key)
        assert editor.view(0, 1)["selection"]["spans"] == [[5, 19]]
        for key in "2[W":
            editor.feed(key)
        assert editor.visual_anchor == SUBWORD_TEXT.index("H")
        assert editor.cursor == SUBWORD_TEXT.index("e\u0301")
        assert editor.view(0, 1)["selection"]["spans"] == [[3, 6]]
    finally:
        editor.close()


def test_subword_operators_use_exclusive_starts_and_inclusive_ends():
    editor = Editor(Document(SUBWORD_TEXT, line_ending="\r\n"))
    try:
        for key in "y2]w":
            editor.feed(key)
        assert editor.register.text == "cafe\u0301HTTP__"
        for key in "y]W":
            editor.feed(key)
        assert editor.register.text == "cafe\u0301"
        editor.cursor = SUBWORD_TEXT.index("H")
        for key in "y[W":
            editor.feed(key)
        assert editor.register.text == "e\u0301H"

        editor.cursor = SUBWORD_TEXT.index("H")
        for key in KEYS.findall("c]wX<Esc>"):
            editor.feed(key)
        assert editor.document.text == "cafe\u0301X__response.xy\r\nsnowMan"
        for key in "]w.":
            editor.feed(key)
        assert editor.document.text == "cafe\u0301X__X.xy\r\nsnowMan"
        editor.feed("u")
        editor.feed("u")
        assert editor.document.text == SUBWORD_TEXT
    finally:
        editor.close()


def test_last_modification_jump_follows_undo_and_redo_and_records_its_origin():
    editor = Editor(Document("alpha\r\nbravo\r\ncharlie"))
    try:
        doc = editor.document
        for key in KEYS.findall("li界X<Esc>j0lxj0lg."):
            editor.feed(key)
        assert doc.text == "a界Xlpha\r\nbavo\r\ncharlie"
        assert doc.coordinates(editor.cursor) == (1, 1)
        editor.feed("<C-o>")
        assert doc.coordinates(editor.cursor) == (2, 1)
        editor.feed("<Tab>")
        assert doc.coordinates(editor.cursor) == (1, 1)

        for key in "ug.":
            editor.feed(key)
        assert doc.coordinates(editor.cursor) == (0, 3)
        for key in ("<C-r>", "j", "g", "."):
            editor.feed(key)
        assert doc.coordinates(editor.cursor) == (1, 1)
        for key in "uujg.":
            editor.feed(key)
        assert doc.text == "alpha\r\nbravo\r\ncharlie"
        assert doc.coordinates(editor.cursor) == (1, 1)
        assert editor.status == "No previous modification in this buffer"
    finally:
        editor.close()


def test_last_modification_jump_extends_visual_selection_and_preserves_dot_repeat():
    editor = Editor(Document("alpha\nbravo\ncharlie"))
    try:
        doc = editor.document
        for key in "jllxj0lvg.":
            editor.feed(key)
        assert editor.mode == "visual"
        assert doc.coordinates(editor.visual_anchor) == (2, 1)
        assert doc.coordinates(editor.cursor) == (1, 2)
        assert editor.view(0, 3)["selection"]["spans"] == [None, [2, 5], [0, 2]]
        for key in ("<Esc>", "j", "0", "."):
            editor.feed(key)
        assert doc.text == "alpha\nbrvo\nharlie"
    finally:
        editor.close()


def test_last_modification_jump_uses_primary_edit_in_a_multicursor_transaction():
    editor = Editor(Document("alpha\nbravo\ncharlie"))
    try:
        doc = editor.document
        for key in KEYS.findall("Qjli界XY<Esc>j0g."):
            editor.feed(key)
        assert doc.text == "界XYalpha\nb界XYravo\ncharlie"
        assert doc.coordinates(editor.cursor) == (1, 4)
        assert len(doc.undo_stack) == 1
    finally:
        editor.close()


def test_earlier_and_later_traverse_divergent_edits_in_creation_order():
    original = "alpha\nbravo\ncharlie"
    editor = Editor(Document(original))
    try:
        doc = editor.document
        for key in "lxj0lxuj0x":
            editor.feed(key)
        newest = "apha\nbravo\nharlie"
        older_branch = "apha\nbavo\ncharlie"
        assert doc.text == newest
        editor.feed("<C-r>")
        assert doc.text == newest

        for key in "g-":
            editor.feed(key)
        assert doc.text == older_branch
        assert doc.coordinates(editor.cursor) == (1, 1)
        for key in "g-":
            editor.feed(key)
        assert doc.text == "apha\nbravo\ncharlie"
        editor.feed("<C-r>")
        assert doc.text == older_branch
        for key in "g+":
            editor.feed(key)
        assert doc.text == newest

        for key in "3g-":
            editor.feed(key)
        assert doc.text == original
        for key in (*":later 2", "<CR>"):
            editor.feed(key)
        assert doc.text == older_branch
        for key in "9g+g+":
            editor.feed(key)
        assert doc.text == newest
        assert editor.status == "Already at newest change"
    finally:
        editor.close()


def test_earlier_and_later_use_revision_timestamps_across_branches(monkeypatch):
    timestamps = iter(seconds * 1_000_000_000 for seconds in (0, 10, 22, 30))
    monkeypatch.setattr("parabola.document.monotonic_ns", lambda: next(timestamps))
    editor = Editor(Document("ABCD"))
    try:
        for key in "xxulx":
            editor.feed(key)
        assert editor.document.text == "BD"
        for command, expected in (
            ("earlier 9s", "CD"), ("earlier 11 seconds", "BCD"), ("later 20s", "BD"),
            ("earlier 1m 1s", "ABCD"), ("later 16s", "CD"),
        ):
            editor.execute(command)
            assert editor.document.text == expected

        editor.execute("later 2w")
        assert editor.document.text == "CD"
        assert editor.status == "Unknown history time unit: w"
    finally:
        editor.close()


def test_save_selection_restores_a_backward_visual_range_with_jump_keys():
    editor = Editor(Document("alpha bravo\nsecond row\nthird row"))
    try:
        for key in "6lv3h":
            editor.feed(key)
        saved = editor.view(0, 3)["selection"]
        assert saved["anchor"] == [0, 6]
        editor.feed("<C-s>")
        assert editor.status == "Selection saved to jump list"
        for key in ("<Esc>", "G", "<C-o>"):
            editor.feed(key)
        assert editor.mode == "visual"
        assert editor.view(0, 3)["selection"] == saved
        assert editor.view(0, 3)["cursor"] == [0, 3]
        editor.feed("<Tab>")
        assert editor.mode == "normal"
        assert editor.view(0, 3)["cursor"] == [2, 3]
        editor.feed("<C-o>")
        assert editor.view(0, 3)["selection"] == saved
    finally:
        editor.close()


@pytest.mark.parametrize(("key", "mode"), [("V", "visual-line"), ("<C-v>", "visual-block")])
def test_saved_selection_preserves_linewise_and_blockwise_modes(key, mode):
    editor = Editor(Document("ab界def\nabc\nlast row"))
    try:
        for motion in ("l", key, "j", "$"):
            editor.feed(motion)
        saved = editor.view(0, 3)["selection"]
        for motion in ("<C-s>", "<Esc>", "j", "<C-o>"):
            editor.feed(motion)
        assert editor.mode == mode
        assert editor.view(0, 3)["selection"] == saved
    finally:
        editor.close()


def test_word_jump_labels_visible_words_and_records_a_precise_jump():
    text = "offscreen\nx alpha ++ βe\u0301ta\nwide 界語\nhidden"
    editor = Editor(Document(text))
    try:
        editor.cursor = editor.document.offset(1, 0)

        def feed(keys):
            for key in keys:
                editor.feed(key, viewport_size=(2, 40), viewport_cursor_row=0)

        feed("gW")
        assert editor.view(0, 4)["word_jump_labels"] == [
            [], [[2, "a"], [3, "a"], [11, "a"], [12, "b"]], [[0, "a"], [1, "c"], [5, "a"], [6, "d"]], [],
        ]
        feed(("a", "<Esc>"))
        assert editor.view(0, 4)["word_jump_labels"] == []
        assert editor.document.coordinates(editor.cursor) == (1, 0)
        feed("gWax")
        assert editor.status == "No such word jump label"
        assert editor.document.text == text

        feed("gWad")
        assert editor.mode == "normal"
        assert editor.document.coordinates(editor.cursor) == (2, 5)
        assert editor.document.text == text
        editor.feed("<C-o>")
        assert editor.document.coordinates(editor.cursor) == (1, 0)
        editor.feed("<Tab>")
        assert editor.document.coordinates(editor.cursor) == (2, 5)
    finally:
        editor.close()


@pytest.mark.parametrize(("label", "destination", "selected"), [
    ("ac", (2, 4), "ddle words\nfinal"),
    ("ad", (0, 6), "beta\nmid"),
])
def test_word_jump_in_visual_keeps_anchor_and_includes_the_target(label, destination, selected):
    editor = Editor(Document("alpha beta\nmiddle words\nfinal home"))
    try:
        doc = editor.document
        editor.cursor = doc.offset(1, 2)
        for key in "vgW" + label:
            editor.feed(key, viewport_size=(3, 40), viewport_cursor_row=1)
        assert editor.mode == "visual"
        assert doc.coordinates(editor.visual_anchor) == (1, 2)
        assert doc.coordinates(editor.cursor) == destination
        assert editor.view(0, 3)["word_jump_labels"] == []
        editor.feed("y")
        assert editor.register.text == selected
    finally:
        editor.close()


PARAGRAPH_TEXT = "  aa\r\nbb\r\n\r\n\r\ncc\r\n \t\r\ndd\r\n\r\nee wide界"


def test_paragraph_motions_count_empty_line_runs_and_record_jumps():
    editor = Editor(Document(PARAGRAPH_TEXT))
    try:
        doc = editor.document
        editor.cursor = doc.offset(0, 3)
        for key in "2}":
            editor.feed(key)
        assert doc.coordinates(editor.cursor) == (7, 0)
        editor.feed("<C-o>")
        assert doc.coordinates(editor.cursor) == (0, 3)
        editor.feed("<Tab>")
        assert doc.coordinates(editor.cursor) == (7, 0)
        editor.feed("{")
        assert doc.coordinates(editor.cursor) == (3, 0)
        for key in "2{":
            editor.feed(key)
        assert doc.coordinates(editor.cursor) == (3, 0)  # An oversize count cancels the motion.
        editor.feed("{")
        assert doc.coordinates(editor.cursor) == (0, 0)
        for key in "3}":
            editor.feed(key)
        assert doc.coordinates(editor.cursor) == (8, 7)  # End on 界, including its full width.
    finally:
        editor.close()


def test_paragraph_motions_recognize_form_feed_and_default_roff_boundaries():
    editor = Editor(Document("one\n  .PP\n.PP\ntext\n.PZ\n\fsection\n\n.P\nlast"))
    try:
        for row in (2, 5, 6, 7):
            editor.feed("}")
            assert editor.document.coordinates(editor.cursor) == (row, 0)
        for row in (6, 5, 2, 0):
            editor.feed("{")
            assert editor.document.coordinates(editor.cursor) == (row, 0)
    finally:
        editor.close()


def test_paragraph_motions_extend_characterwise_and_linewise_visual_selections():
    editor = Editor(Document(PARAGRAPH_TEXT))
    try:
        doc = editor.document
        editor.cursor = doc.offset(0, 3)
        for key in "v2}":
            editor.feed(key)
        assert editor.mode == "visual"
        assert doc.coordinates(editor.visual_anchor) == (0, 3)
        assert doc.coordinates(editor.cursor) == (7, 0)
        editor.feed("y")
        assert editor.register.text == "a\r\nbb\r\n\r\n\r\ncc\r\n \t\r\ndd\r\n\r\n"
        assert not editor.register.linewise

        editor.cursor = doc.offset(4, 1)
        for key in "V{":
            editor.feed(key)
        assert editor.mode == "visual-line"
        assert doc.coordinates(editor.visual_anchor) == (4, 1)
        assert doc.coordinates(editor.cursor) == (3, 0)
        editor.feed("y")
        assert editor.register.text == "\r\ncc\r\n"
        assert editor.register.linewise
    finally:
        editor.close()


@pytest.mark.parametrize(("position", "keys", "text", "register", "linewise", "cursor"), [
    ((0, 2), "y}", PARAGRAPH_TEXT, "  aa\r\nbb\r\n", True, (0, 2)),
    ((0, 3), "d}", "  a\r\n\r\n\r\ncc\r\n \t\r\ndd\r\n\r\nee wide界", "a\r\nbb", False, (0, 2)),
    ((0, 2), "2d}", "\r\nee wide界", "  aa\r\nbb\r\n\r\n\r\ncc\r\n \t\r\ndd\r\n", True, (0, 0)),
    ((0, 2), "c}ok<Esc>", "ok\r\n\r\n\r\ncc\r\n \t\r\ndd\r\n\r\nee wide界", "  aa\r\nbb\r\n", True, (0, 1)),
    ((4, 0), "y{", PARAGRAPH_TEXT, "\r\n", True, (3, 0)),
    ((4, 1), "y{", PARAGRAPH_TEXT, "\r\nc", False, (3, 0)),
    ((7, 0), "d{", "  aa\r\nbb\r\n\r\n\r\nee wide界", "\r\ncc\r\n \t\r\ndd\r\n", True, (3, 0)),
    ((7, 0), "y}", PARAGRAPH_TEXT, "\r\nee wide界", False, (7, 0)),
    ((8, 7), "d}", PARAGRAPH_TEXT.removesuffix("界"), "界", False, (8, 6)),
])
def test_paragraph_motions_as_operators(position, keys, text, register, linewise, cursor):
    editor = Editor(Document(PARAGRAPH_TEXT))
    try:
        editor.cursor = editor.document.offset(*position)
        for key in KEYS.findall(keys):
            editor.feed(key)
        assert editor.document.text == text
        assert editor.register.text == register
        assert editor.register.linewise == linewise
        assert editor.document.coordinates(editor.cursor) == cursor
        if text != PARAGRAPH_TEXT:
            editor.feed("u")
            assert editor.document.text == PARAGRAPH_TEXT
    finally:
        editor.close()


def test_paragraph_operator_does_not_partially_edit_when_count_overshoots():
    editor = Editor(Document(PARAGRAPH_TEXT))
    try:
        for key in "yy2d2}":
            editor.feed(key)
        assert editor.document.text == PARAGRAPH_TEXT
        assert editor.cursor == 0
        assert editor.register.text == "  aa\r\n"
        assert not editor.document.dirty
    finally:
        editor.close()


def test_empty_paragraph_operator_ranges_at_start_of_document():
    editor = Editor(Document("first\r\n\r\nsecond"))
    try:
        for key in "yyd{c{":
            editor.feed(key)
        assert editor.mode == "insert"
        assert editor.register.text == "first\r\n"
        editor.feed("<Esc>")
        for key in "y{":
            editor.feed(key)
        assert editor.register.text == ""
        assert not editor.register.linewise
        assert editor.document.text == "first\r\n\r\nsecond"
    finally:
        editor.close()


@pytest.mark.parametrize(("literal", "key", "expected"), [
    ("0x00FF", "<C-a>", "0x0100"),
    ("0X09", "<C-a>", "0X0A"),
    ("0o0077", "<C-a>", "0o0100"),
    ("0b0_111", "<C-a>", "0b1_000"),
    ("999_999", "<C-a>", "1_000_000"),
    ("1_000_000", "<C-x>", "999_999"),
    ("000", "<C-x>", "-001"),
    ("007", "<C-a>", "008"),
    ("0x00", "<C-x>", "0x00"),
])
def test_adjust_number_preserves_integer_notation(literal, key, expected):
    editor = Editor(Document(f"界 {literal}"))
    try:
        editor.feed(key)
        assert editor.document.text == f"界 {expected}"
        if literal != expected:
            assert editor.cursor == len(editor.document.text) - 1
            editor.feed("u")
            assert editor.document.text == f"界 {literal}"
            assert editor.cursor == 0
    finally:
        editor.close()


def test_adjust_number_uses_count_and_dot_without_touching_register_or_next_line():
    editor = Editor(Document("x -002 and 09\n1️⃣ then 4\nnothing here\n5"))
    try:
        for key in ("y", "y", "3", "<C-a>", "w", "."):
            editor.feed(key)
        assert editor.document.text == "x 001 and 12\n1️⃣ then 4\nnothing here\n5"
        assert editor.register.text == "x -002 and 09\n"
        editor.feed("u")
        assert editor.document.line(0) == "x 001 and 09"
        editor.feed("<C-r>")
        assert editor.document.line(0) == "x 001 and 12"
        for key in ("j", "0", "<C-a>", "j", "<C-x>"):
            editor.feed(key)
        assert editor.document.text == "x 001 and 12\n1️⃣ then 5\nnothing here\n5"
    finally:
        editor.close()


def test_adjust_numbers_in_linewise_and_blockwise_visual_selections():
    editor = Editor(Document("\t界12 99\r\n        界34 88\r\nno number\r\n5 7"))
    try:
        for key in ("V", "3", "j", "2", "<C-a>"):
            editor.feed(key)
        assert editor.document.text == "\t界14 99\r\n        界36 88\r\nno number\r\n7 7"
        assert editor.mode == "normal"
        assert editor.cursor == 0
        editor.feed("u")
        for key in ("2", "l", "<C-v>", "j", "l", "<C-x>"):
            editor.feed(key)
        assert editor.document.text == "\t界11 99\r\n        界33 88\r\nno number\r\n5 7"
        assert editor.document.coordinates(editor.cursor) == (0, 2)
    finally:
        editor.close()


def test_adjust_numbers_across_independent_visual_ranges_as_one_change():
    original = "α 9 and 99\r\nnext 009"
    editor = Editor(Document(original))
    try:
        for key in (*"Vjgs[0-9]+", "<CR>", "3", "<C-a>"):
            editor.feed(key)
        assert editor.document.text == "α 12 and 102\r\nnext 012"
        assert editor.mode == "normal"
        assert editor.view(0, 2)["cursor"] == [0, 2]
        assert editor.view(0, 2)["extra_cursors"] == [[0, 9], [1, 5]]
        assert editor.view(0, 2)["marked_selections"] == []
        editor.feed("u")
        assert editor.document.text == original
        editor.feed("<C-r>")
        assert editor.document.text == "α 12 and 102\r\nnext 012"
    finally:
        editor.close()


def test_keymaps_override_only_the_configured_mode(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text(
        '[keybindings]\npick-buffer = "B"\n'
        '[keys.normal]\nx = "l"\nl = false\n'
        '[keys.insert]\njk = "<Esc>"\n'
        '[keys.visual]\nx = "y"\n'
    )
    editor = Editor(Document("alpha bravo"), Config.load(config), root=tmp_path)
    try:
        for key in "xl":
            editor.feed(key)
        assert editor.cursor == 1
        assert editor.document.text == "alpha bravo"
        for key in "ixjk":
            editor.feed(key)
        assert editor.mode == "normal"
        assert editor.document.text == "axlpha bravo"
        for key in "vlx":
            editor.feed(key)
        assert editor.mode == "normal"
        assert editor.register.text == "xl"
        for key in ("V", "x", "<C-v>", "x"):
            editor.feed(key)
        assert editor.document.text == "axlpha bravo"
        assert editor.register.block_width == 1
        for key in " B":
            editor.feed(key)
        assert editor.picker.kind == "pick-buffer"
        editor.feed("<Esc>")
        for key in "wdw":
            editor.feed(key)
        assert editor.document.text == "axlpha "
    finally:
        editor.close()


def test_keymap_prefixes_preserve_counts_and_unmatched_input(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text('[keys.normal]\ngh = "0"\nh = "w"\nX = "l"\nXX = "w"\n[keys.insert]\njk = "<Esc>"\n')
    now = 10.0
    monkeypatch.setattr("parabola.editor.monotonic", lambda: now)
    editor = Editor(Document("head\nabcde next"), Config.load(config), root=tmp_path)
    try:
        for key in "G$gh2X":
            editor.feed(key)
        assert editor.document.coordinates(editor.cursor) == (1, 0)
        now += 1
        editor.poll()
        assert editor.document.coordinates(editor.cursor) == (1, 2)
        for key in "dhgg":
            editor.feed(key)
        assert editor.document.text == "head\nacde next"
        assert editor.document.coordinates(editor.cursor)[0] == 0
        for key in "Aja":
            editor.feed(key)
        assert editor.document.line(0) == "headja"
        editor.feed("j")
        now += 1
        editor.poll()
        assert editor.document.line(0) == "headjaj"
        editor.feed("j")
        editor.paste("k!")
        assert editor.document.line(0) == "headjajjk!"
        assert editor.mode == "insert"
    finally:
        editor.close()


def test_macros_replay_keymap_expansions_without_remapping_them(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('[keys.normal]\nx = "l"\nl = false\n"<F5>" = ":wrap"\n')
    editor = Editor(Document("abcdef"), Config.load(config), root=tmp_path)
    try:
        for key in ("q", "a", "x", "<F5>", "q"):
            editor.feed(key)
        assert editor.cursor == 1
        assert editor.soft_wrap
        editor.execute("nowrap")
        for key in "@a":
            editor.feed(key)
        assert editor.cursor == 2
        assert editor.soft_wrap
    finally:
        editor.close()


def test_keymap_reports_the_invalid_binding_in_config(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('[keys.insert]\njk = "<Ecs>"\n')
    with pytest.raises(ValueError, match=r"keys\.insert\.jk: Unknown key <Ecs>"):
        Config.load(config)


@pytest.mark.parametrize(("keys", "swapped", "heads"), [
    ("gO", True, [[0, 4], [2, 2], [3, 8]]),
    ("gOgO", False, [[0, 5], [1, 2], [3, 8]]),
    ("o", True, [[0, 5], [1, 2], [3, 8]]),
    ("g:", True, [[0, 5], [2, 2], [3, 8]]),
    ("g:g:", True, [[0, 5], [2, 2], [3, 8]]),
    ("og:", True, [[0, 5], [2, 2], [3, 8]]),
])
def test_visual_range_direction_preserves_spans_and_undo_history(keys, swapped, heads):
    original = "one two\r\n  λine\r\nsecond\r\nx e\u0301fg --!"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in "G$xxuQgg0wvlgQ3G02lVkgQG04lv2h":
            editor.feed(key)
        doc = editor.document
        before = doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        assert doc.text == original[:-1]
        assert doc.undo_stack and doc.redo_stack
        register = editor.register
        selection = editor.view(0, 4)
        assert selection["selection"]["anchor"] == [3, 5]
        assert selection["cursor"] == [3, 2]
        assert selection["marked_selections"] == [[[4, 6]], [[0, 7]], [[0, 7]], []]

        for key in keys:
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["mode"] == "visual"
        assert state["selection"]["anchor"] == [3, 2 if swapped else 5]
        assert state["cursor"] == [3, 5 if swapped else 2]
        assert state["selection"]["spans"] == selection["selection"]["spans"]
        assert state["marked_selections"] == selection["marked_selections"]
        assert state["extra_cursors"] == selection["extra_cursors"]
        assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == before
        assert editor.register == register

        for key in "g;":
            editor.feed(key)
        assert editor.view(0, 4)["extra_cursors"] == heads
    finally:
        editor.close()


@pytest.mark.parametrize(("setup", "keys"), [("", "gO"), ("gO", "g:")], ids=["flip", "forward"])
def test_visual_range_direction_preserves_an_end_of_line_block(setup, keys):
    original = "abcd\r\nxyz\r\n123456"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in ("l", "<C-v>", "$", "2", "j", *setup):
            editor.feed(key)
        before = editor.view(0, 3)
        assert before["selection"]["spans"] == [[1, None]] * 3
        for key in keys:
            editor.feed(key)
        state = editor.view(0, 3)
        assert state["mode"] == "visual-block"
        assert state["selection"]["spans"] == before["selection"]["spans"]
        assert state["selection"]["anchor"] == before["cursor"]
        assert state["cursor"] == before["selection"]["anchor"]
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


@pytest.mark.parametrize(("selection", "expected"), [
    pytest.param("G0wvlo", "界 ", id="backward-characterwise"),
    pytest.param("G0V", "wide 界 end!\r\n", id="linewise"),
])
def test_keep_primary_selection_preserves_the_active_range_and_history(selection, expected):
    original = "one two\r\n  middle\r\nwide 界 end!!"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in f"G$xxuQgg0viwgQj0VgQ{selection}":
            editor.feed(key)
        doc = editor.document
        before = doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        assert doc.text == original[:-1]
        assert doc.undo_stack and doc.redo_stack
        register = editor.register
        visual = editor.view(0, 3)
        assert visual["marked_selections"] == [[[0, 3]], [[0, 9]], []]
        assert [2, 10] in visual["extra_cursors"]

        for key in "g,":
            editor.feed(key)
        state = editor.view(0, 3)
        assert state["mode"] == visual["mode"]
        assert state["cursor"] == visual["cursor"]
        assert state["selection"] == visual["selection"]
        assert state["marked_selections"] == []
        assert state["extra_cursors"] == []
        assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == before
        assert editor.register == register

        editor.feed("y")
        assert editor.register.text == expected
        assert doc.text == before[0]
    finally:
        editor.close()


@pytest.mark.parametrize(("ending", "terminated"), [
    pytest.param("\n", True, id="LF"),
    pytest.param("\r\n", True, id="CRLF"),
    pytest.param("\r\n", False, id="no-final-line-break"),
])
def test_select_all_keeps_exact_buffer_text_and_undo_history(ending, terminated):
    original = f"(ab)\t界{ending} e\u0301 tail!!" + (ending if terminated else "")
    editor = Editor(Document(original, line_ending=ending))
    try:
        editor.feed("%")
        assert editor.mode == "normal"
        assert editor.cursor == 3
        for key in "2G$xxu":
            editor.feed(key)
        doc = editor.document
        before = doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        assert doc.text == original.replace("!!", "!")
        assert doc.undo_stack and doc.redo_stack
        register = editor.register

        for key in "gA":
            editor.feed(key)
        assert editor.mode == "visual"
        assert editor.visual_anchor == 0
        assert editor._code_action_bounds() == (0, len(doc.rope))
        assert editor.register == register
        assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == before

        editor.feed("y")
        assert editor.register.text == before[0]
        assert not editor.register.linewise
        assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == before
    finally:
        editor.close()


def test_select_all_replaces_a_block_selection_and_secondary_ranges():
    text = "first\r\n\twide界\r\nend\r\n"
    editor = Editor(Document(text, line_ending="\r\n"))
    try:
        for key in (*"3G$Qgg0viwgQj0", "<C-v>", "j"):
            editor.feed(key)
        before = editor.view(0, 4)
        assert before["mode"] == "visual-block"
        assert before["marked_selections"] == [[[0, 5]], [], [], []]
        assert before["extra_cursors"] == [[0, 0], [2, 2]]
        for key in "gA":
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["mode"] == "visual"
        assert state["selection"]["spans"] == [[0, 6], [0, 7], [0, 4], None]
        assert state["marked_selections"] == []
        assert state["extra_cursors"] == []
        assert editor._code_action_bounds() == (0, len(text))
        assert editor.document.text == text
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_select_all_on_an_empty_buffer_creates_an_empty_visual_range():
    editor = Editor(Document(""))
    try:
        for key in "gAgA":
            editor.feed(key)
        assert editor.mode == "visual"
        assert editor._code_action_bounds() == (0, 0)
        assert editor.document.text == ""
        assert editor.document.undo_stack == []
    finally:
        editor.close()


@pytest.mark.parametrize(("ending", "terminated"), [
    pytest.param("\n", True, id="LF"),
    pytest.param("\r\n", True, id="CRLF"),
    pytest.param("\r\n", False, id="no-final-line-break"),
])
def test_extend_line_bounds_keeps_directions_and_history(ending, terminated):
    lines = ("  alpha界  ", "inside", "gap", "  first\t ", "  second!!")
    original = ending.join(lines) + (ending if terminated else "")
    editor = Editor(Document(original, line_ending=ending))
    try:
        for key in "5G$xxuQgg02lviwogQ5G02lvk":
            editor.feed(key)
        doc = editor.document
        before = doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        assert doc.text == original.replace("!!", "!")
        assert doc.undo_stack and doc.redo_stack
        register = editor.register
        unexpanded = editor.view(0, 5)
        assert unexpanded["selection"]["anchor"] == [4, 2]
        assert unexpanded["cursor"] == [3, 2]
        assert unexpanded["marked_selections"][0] == [[2, 8]]

        for key in "gXgX":
            editor.feed(key)
        state = editor.view(0, 5)
        assert state["mode"] == "visual"
        assert not state["selection"]["linewise"]
        assert state["selection"]["anchor"] == [4, 9 if terminated else 8]
        assert state["cursor"] == [3, 0]
        assert doc.rope.slice(*editor._code_action_bounds()) == before[0][doc.line_start(3):]
        assert state["marked_selections"] == [[[0, len(lines[0]) + 1]], [], [], [], []]
        assert state["extra_cursors"] == [[0, 0], [4, 8]]
        assert editor.register == register
        assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == before

        for key in "g;":
            editor.feed(key)
        assert editor.view(0, 5)["extra_cursors"] == [[0, 0], [4, 8]]
    finally:
        editor.close()


@pytest.mark.parametrize("text", ["top\r\n  end界", ""], ids=["unterminated-line", "empty"])
def test_extend_line_bounds_yanks_exact_line_text_instead_of_a_linewise_register(text):
    editor = Editor(Document(text, line_ending="\r\n"))
    try:
        for key in "G$gXy":
            editor.feed(key)
        assert editor.register.text == text.rsplit("\r\n", 1)[-1]
        assert not editor.register.linewise
        for key in "Vy":
            editor.feed(key)
        assert editor.register.text == text.rsplit("\r\n", 1)[-1] + "\r\n"
        assert editor.register.linewise
        assert editor.document.text == text
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_extend_line_bounds_uses_every_row_touched_by_a_visual_block():
    text = "outside\n  ab\nx\n  yz\nend"
    editor = Editor(Document(text))
    try:
        for key in (*"j0l", "<C-v>", *"2jgX"):
            editor.feed(key)
        state = editor.view(0, 5)
        assert state["mode"] == "visual"
        assert state["selection"]["spans"] == [None, [0, 5], [0, 2], [0, 5], None]
        assert editor.document.rope.slice(*editor._code_action_bounds()) == "  ab\nx\n  yz\n"
        assert editor.document.text == text
        assert editor.document.undo_stack == []
    finally:
        editor.close()


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["LF", "CRLF"])
@pytest.mark.parametrize("backward", [False, True], ids=["forward", "backward"])
def test_shrink_line_bounds_trims_both_partial_edges_and_preserves_direction(ending, backward):
    lines = ("outside", "  start", " middle界", "", " inside e\u0301", "  end", "outside!!")
    text = ending.join(lines)
    editor = Editor(Document(text, line_ending=ending))
    try:
        for key in "7G$xxu2G02lv4j":
            editor.feed(key)
        if backward:
            editor.feed("o")
        doc = editor.document
        before = doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        assert doc.text == text[:-1]
        assert doc.undo_stack and doc.redo_stack

        editor.feed("g")
        editor.feed("<BS>")
        state = editor.view(0, 7)
        start = [2, 0]
        stop = [4, len(lines[4])]
        assert state["mode"] == "visual"
        assert state["selection"]["anchor"] == (stop if backward else start)
        assert state["cursor"] == (start if backward else stop)
        expected = ending.join((*lines[2:5], ""))
        assert doc.rope.slice(*editor._code_action_bounds()) == expected
        assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == before
        editor.feed("y")
        assert editor.register.text == expected
        assert not editor.register.linewise
    finally:
        editor.close()


@pytest.mark.parametrize(("keys", "expected"), [
    pytest.param("lv2j$", " def\r\n  end界", id="complete-unterminated-end"),
    pytest.param("vj", "abc\r\n", id="complete-start-only"),
    pytest.param("lvj", " ", id="two-partial-lines"),
    pytest.param("lvl", "bc", id="single-line"),
])
def test_shrink_line_bounds_retains_complete_edges_and_handles_short_ranges(keys, expected):
    text = "abc\r\n def\r\n  end界"
    editor = Editor(Document(text, line_ending="\r\n"))
    try:
        for key in (*keys, "g", "<BS>"):
            editor.feed(key)
        assert editor.mode == "visual"
        assert editor.document.rope.slice(*editor._code_action_bounds()) == expected
        assert editor.document.text == text
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_shrink_line_bounds_applies_to_marked_ranges_before_editing():
    text = "head\n  first\nfoot\n---\n  start\ninside\nlast"
    editor = Editor(Document(text))
    try:
        for key in (*"lv2jgQ5G0lv2jg", "<BS>"):
            editor.feed(key)
        state = editor.view(0, 7)
        assert state["selection"]["spans"] == [None, None, None, None, None, [0, 7], None]
        assert state["marked_selections"] == [[], [[0, 8]], [], [], [], [], []]
        assert editor.document.text == text
        assert editor.document.undo_stack == []
        editor.feed("d")
        assert editor.document.text == "head\nfoot\n---\n  start\nlast"
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == text
    finally:
        editor.close()


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["LF", "CRLF"])
def test_extend_line_below_completes_the_current_line_then_adds_more(ending):
    lines = (" first", "  second", "界 third!!")
    text = ending.join(lines)
    editor = Editor(Document(text, line_ending=ending))
    try:
        for key in "3G$xxugg02l":
            editor.feed(key)
        doc = editor.document
        before = doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        assert doc.text == text[:-1]
        assert doc.undo_stack and doc.redo_stack
        register = editor.register

        for keys, expected in [
            ("gL", lines[0] + ending),
            ("gL", ending.join((*lines[:2], ""))),
            ("9gL", before[0]),
            ("gL", before[0]),
        ]:
            for key in keys:
                editor.feed(key)
            assert editor.mode == "visual"
            assert editor.visual_anchor == 0
            assert doc.rope.slice(*editor._code_action_bounds()) == expected
            assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == before
            assert editor.register == register
        editor.feed("y")
        assert editor.register.text == before[0]
        assert not editor.register.linewise
    finally:
        editor.close()


def test_extend_line_below_counts_full_and_partial_ranges_independently():
    lines = (" one", " two", "OUT", "  α", "  beta", "  gamma", "last")
    text = "\r\n".join((*lines, ""))
    editor = Editor(Document(text, line_ending="\r\n"))
    try:
        for key in "v$ogQ4G02lvjo":
            editor.feed(key)
        before = editor.view(0, 7)
        assert before["selection"]["anchor"] == [4, 2]
        assert before["cursor"] == [3, 2]
        assert before["marked_selections"][0] == [[0, 5]]

        for key in "2gL":
            editor.feed(key)
        state = editor.view(0, 7)
        assert state["mode"] == "visual"
        assert state["selection"]["anchor"] == [3, 0]
        assert state["cursor"] == [5, len(lines[5])]
        assert editor.document.rope.slice(*editor._code_action_bounds()) == "\r\n".join((*lines[3:6], ""))
        assert state["marked_selections"] == [[[0, len(line) + 1]] for line in lines[:3]] + [[]] * 4
        for key in "g;":
            editor.feed(key)
        assert editor.view(0, 7)["extra_cursors"] == [[2, 2]]
        assert editor.document.text == text
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_extend_line_below_keeps_vim_delete_keys():
    text = "abc\ndef"
    editor = Editor(Document(text))
    try:
        for keys, expected in [("x", "bc\ndef"), ("vlx", "c\ndef"), ("gLx", "def")]:
            for key in keys:
                editor.feed(key)
            assert editor.mode == "normal"
            assert editor.document.text == expected
            assert len(editor.document.undo_stack) == 1
            editor.feed("u")
            assert editor.document.text == text
    finally:
        editor.close()


def test_extend_line_below_completes_a_block_before_adding_a_line():
    text = "outside\n  ab\nx\n  yz\nend\nremain\n"
    editor = Editor(Document(text))
    try:
        for key in (*"j0l", "<C-v>", *"2jgL"):
            editor.feed(key)
        assert editor.mode == "visual"
        assert editor.document.rope.slice(*editor._code_action_bounds()) == "  ab\nx\n  yz\n"
        for key in "gL":
            editor.feed(key)
        assert editor.document.rope.slice(*editor._code_action_bounds()) == "  ab\nx\n  yz\nend\n"
        assert editor.document.text == text
        assert editor.document.undo_stack == []
    finally:
        editor.close()


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["LF", "CRLF"])
def test_extend_line_above_completes_the_current_line_and_stops_at_the_buffer_start(ending):
    lines = ("", "  second界", "last!!")
    text = ending.join(lines)
    editor = Editor(Document(text, line_ending=ending))
    try:
        for key in "3G$xxu2G02l":
            editor.feed(key)
        doc = editor.document
        before = doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        register = editor.register
        assert doc.text == text[:-1]
        assert doc.undo_stack and doc.redo_stack

        for keys, first in [("gH", 1), ("9gH", 0), ("gH", 0)]:
            for key in keys:
                editor.feed(key)
            state = editor.view(0, 3)
            assert state["mode"] == "visual"
            assert state["cursor"] == [first, 0]
            assert state["selection"]["anchor"] == [1, len(lines[1])]
            assert doc.rope.slice(*editor._code_action_bounds()) == ending.join((*lines[first:2], ""))
            assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == before
            assert editor.register == register
    finally:
        editor.close()


def test_extend_line_above_counts_full_and_partial_ranges_independently():
    lines = (" one", " two", "界 three", "gap", "  α", "  beta", "tail")
    text = "\r\n".join((*lines, ""))
    editor = Editor(Document(text, line_ending="\r\n"))
    try:
        for key in "3G0v$gQ5G02lvj":
            editor.feed(key)
        before = editor.view(0, 7)
        assert before["selection"]["anchor"] == [4, 2]
        assert before["cursor"] == [5, 2]
        assert before["marked_selections"][2] == [[0, len(lines[2]) + 1]]

        for key in "2gH":
            editor.feed(key)
        state = editor.view(0, 7)
        assert state["mode"] == "visual"
        assert state["selection"]["anchor"] == [5, len(lines[5])]
        assert state["cursor"] == [3, 0]
        assert editor.document.rope.slice(*editor._code_action_bounds()) == "\r\n".join((*lines[3:6], ""))
        assert state["marked_selections"] == [[[0, len(line) + 1]] for line in lines[:3]] + [[]] * 4
        for key in "g;":
            editor.feed(key)
        assert editor.view(0, 7)["extra_cursors"] == [[0, 0]]
        assert editor.document.text == text
        assert editor.document.undo_stack == []
    finally:
        editor.close()


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["LF", "CRLF"])
def test_select_line_above_and_below_move_the_head_across_a_fixed_anchor(ending):
    lines = ("zero", "first", "anchor界", "third", "fourth", "fifth", "last!!")
    text = ending.join(lines)
    editor = Editor(Document(text, line_ending=ending))
    try:
        for key in "7G$xxu3G0V2j":
            editor.feed(key)
        doc = editor.document
        before = doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        assert doc.text == text[:-1]
        assert doc.undo_stack and doc.redo_stack
        current_lines = doc.text.split(ending)

        for keys, head, backward in [
            ("g{", 3, False), ("g{", 2, True), ("2g{", 0, True), ("g}", 1, True),
            ("3g}", 4, False), ("99g}", 6, False), ("99g{", 0, True),
        ]:
            for key in keys:
                editor.feed(key)
            state = editor.view(0, 7)
            assert state["mode"] == "visual"
            if backward:
                assert state["selection"]["anchor"] == [2, len(lines[2])]
                assert state["cursor"] == [head, 0]
            else:
                assert state["selection"]["anchor"] == [2, 0]
                assert state["cursor"] == [head, len(current_lines[head]) - int(head == 6)]
            first, last = sorted((2, head))
            expected = ending.join(current_lines[first:last + 1]) + (ending if last < 6 else "")
            assert doc.rope.slice(*editor._code_action_bounds()) == expected
            assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == before
    finally:
        editor.close()


def test_select_line_below_counts_each_partial_or_full_range_independently():
    lines = ("outside", "  first", "  second", "  third", "  fourth", "gap", "  a", "  b", "  c", "end")
    text = "\r\n".join(lines)
    editor = Editor(Document(text, line_ending="\r\n"))
    try:
        for key in "4G0V2kgQ7G02lvj2g}":
            editor.feed(key)
        state = editor.view(0, 10)
        assert state["mode"] == "visual"
        assert state["selection"]["anchor"] == [6, 0]
        assert state["cursor"] == [8, len(lines[8])]
        assert editor.document.rope.slice(*editor._code_action_bounds()) == "\r\n".join((*lines[6:9], ""))
        assert state["marked_selections"] == [[], [], [], [[0, len(lines[3]) + 1]], [], [], [], [], [], []]
        for key in "g;":
            editor.feed(key)
        assert editor.view(0, 10)["extra_cursors"] == [[3, len(lines[3]) - 1]]
        assert editor.document.text == text
        assert editor.document.undo_stack == []
    finally:
        editor.close()


@pytest.mark.parametrize(("keys", "expected", "anchor", "head"), [
    pytest.param("2g{", "first\r\n mid界\r\n", [1, 5], [0, 0], id="above"),
    pytest.param("2g}", " mid界\r\nlast", [1, 0], [2, 3], id="below"),
])
def test_select_line_motions_count_completion_from_normal_mode(keys, expected, anchor, head):
    text = "first\r\n mid界\r\nlast"
    editor = Editor(Document(text, line_ending="\r\n"))
    try:
        for key in "j0l" + keys:
            editor.feed(key)
        state = editor.view(0, 3)
        assert state["mode"] == "visual"
        assert state["selection"]["anchor"] == anchor
        assert state["cursor"] == head
        assert editor.document.rope.slice(*editor._code_action_bounds()) == expected
        assert editor.document.text == text
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_keep_primary_selection_preserves_an_end_of_line_block():
    original = "mark\r\nabcd\r\nxyz\r\n123456"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in (*"VgQj0l", "<C-v>", *"$2j"):
            editor.feed(key)
        before = editor.view(0, 4)
        assert before["selection"]["spans"] == [None, [1, None], [1, None], [1, None]]
        assert before["marked_selections"] == [[[0, 5]], [], [], []]
        for key in "g,":
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["mode"] == "visual-block"
        assert state["cursor"] == before["cursor"]
        assert state["selection"] == before["selection"]
        assert state["marked_selections"] == []
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


@pytest.mark.parametrize(("keys", "primary_row"), [
    pytest.param("lvlo2]v", 5, id="below"),
    pytest.param("6G08lvlo2[v", 0, id="above"),
])
def test_copy_visual_ranges_uses_exact_display_columns(keys, primary_row):
    text = "\tab!\r\ntiny\r\n界\tcd!\r\n        界!\r\n\t\tbad!\r\n        ef!\r\noutside"
    editor = Editor(Document(text, line_ending="\r\n"))
    try:
        for key in keys:
            editor.feed(key)
        state = editor.view(0, 7)
        spans = [[1, 3], None, [2, 4], None, None, [8, 10], None]
        assert state["mode"] == "visual"
        assert state["cursor"] == [primary_row, spans[primary_row][0]]
        assert state["selection"]["anchor"] == [primary_row, spans[primary_row][1] - 1]
        assert state["selection"]["spans"] == [span if row == primary_row else None
                                              for row, span in enumerate(spans)]
        assert state["marked_selections"] == [[span] if span and row != primary_row else []
                                              for row, span in enumerate(spans)]
        assert editor.document.text == text
        assert editor.document.undo_stack == []

        for key in ("c", "X", "<Esc>"):
            editor.feed(key)
        assert editor.document.text == "\tX!\r\ntiny\r\n界\tX!\r\n        界!\r\n\t\tbad!\r\n        X!\r\noutside"
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == text
    finally:
        editor.close()


def test_copy_visual_ranges_copies_every_range_at_its_own_height():
    text = "mark aa!\ncopy bb!\ngap\nalpha 11\nomega 22\nalpha 33\nomega 44\noutside"
    editor = Editor(Document(text))
    try:
        for key in "5lvlgQ4G0lvj]v":
            editor.feed(key)
        state = editor.view(0, 8)
        assert state["selection"]["spans"] == [None, None, None, None, None, [1, 9], [0, 2], None]
        assert state["marked_selections"] == [[[5, 7]], [[5, 7]], [], [[1, 9]], [[0, 2]], [], [], []]
        assert editor.document.text == text
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_copy_visual_ranges_reuses_a_mark_on_the_destination():
    editor = Editor(Document("ab\ncd\nef"))
    try:
        for key in "jvlgQgg0vl]v":
            editor.feed(key)
        state = editor.view(0, 3)
        assert state["selection"]["spans"] == [None, [0, 2], None]
        assert state["marked_selections"] == [[[0, 2]], [], [[0, 2]]]
        assert editor.document.text == "ab\ncd\nef"
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_copy_visual_ranges_keeps_linewise_copies_linewise():
    text = "long first\nlong second\n\nx"
    editor = Editor(Document(text))
    try:
        for key in "Vj]v":
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["mode"] == "visual-line"
        assert state["selection"]["spans"] == [None, None, [0, 1], [0, 2]]
        assert state["marked_selections"] == [[[0, 11]], [[0, 12]], [], []]
        assert editor.document.text == text
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_collapse_visual_ranges_keeps_each_head_and_preserves_undo_and_redo():
    original = "αabc | e\u0301fg | last!"
    editor = Editor(Document(original))
    try:
        for key in "$xxuQ0v2lgQfgv2hgQflv2l":
            editor.feed(key)
        doc = editor.document
        before = doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        assert doc.text == original[:-1]
        assert doc.undo_stack and doc.redo_stack
        assert editor.view(0, 1)["marked_selections"] == [[[0, 3], [7, 11]]]
        register = editor.register
        for key in "g;":
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["mode"] == "normal"
        assert state["selection"] is None
        assert state["marked_selections"] == []
        assert state["cursor"] == [0, 16]
        assert state["extra_cursors"] == [[0, 2], [0, 7], [0, 17]]
        assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == before
        assert editor.register == register

        for key in "gv":
            editor.feed(key)
        assert editor.view(0, 1)["selection"]["spans"] == [[14, 17]]
    finally:
        editor.close()


def test_collapse_visual_ranges_deduplicates_heads_for_subsequent_edits():
    editor = Editor(Document("abcdef"))
    try:
        for key in "2lQ0v2lgQ0lvlgQ0v4lgQ0lv3lgQ0v4lg;":
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["cursor"] == [0, 4]
        assert state["extra_cursors"] == [[0, 2]]
        assert state["marked_selections"] == []
        editor.feed("x")
        assert editor.document.text == "abdf"
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == "abcdef"
    finally:
        editor.close()


def test_collapse_visual_ranges_handles_a_block_and_linewise_mark():
    original = "a1\r\nxyz\r\nlong\r\nq"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in (*"lVjgQj0l", "<C-v>", *"2ljg;"):
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["mode"] == "normal"
        assert state["cursor"] == [3, 0]
        assert state["extra_cursors"] == [[1, 1]]
        assert state["marked_selections"] == []
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_collapsed_mark_keeps_tracking_its_head_through_undo_and_redo():
    editor = Editor(Document("abc tail"))
    try:
        for key in (*"v2lgQ:s/l$/!/", "<CR>", *"0vg;"):
            editor.feed(key)
        assert editor.document.text == "abc tai!"
        assert editor.view(0, 1)["extra_cursors"] == [[0, 2]]
        editor.feed("u")
        assert editor.document.text == "abc tail"
        assert editor.view(0, 1)["extra_cursors"] == [[0, 2]]
        editor.feed("<C-r>")
        assert editor.document.text == "abc tai!"
        assert editor.view(0, 1)["extra_cursors"] == [[0, 2]]
    finally:
        editor.close()


def test_independent_visual_changes_share_insert_and_undo():
    text = "one longer tail -"
    editor = Editor(Document(text))
    try:
        for key in "$Q0viwgQwviwgQwviw":
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["marked_selections"] == [[[0, 3], [4, 10]]]
        assert state["selection"]["spans"] == [[11, 15]]
        for key in ("c", "Z", "<Esc>"):
            editor.feed(key)
        assert editor.document.text == "Z Z Z -"
        assert editor.register.text == "one\nlonger\ntail"
        assert editor.view(0, 1)["marked_selections"] == []
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == text
        editor.feed("<C-r>")
        assert editor.document.text == "Z Z Z -"
    finally:
        editor.close()


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["LF", "CRLF"])
def test_trim_visual_ranges_preserves_text_and_history(ending):
    original = ending.join(("\t\u2003e\u0301 one \t", "\t  ", " \u00a0two  ", "  α  ", " β\t ", "tail!!"))
    editor = Editor(Document(original, line_ending=ending))
    try:
        for key in "G$xxuQggVgQjVgQj0v$gQ5GVk":
            editor.feed(key)
        doc = editor.document
        before = doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        assert doc.text == original[:-1]
        assert doc.undo_stack and doc.redo_stack
        register = editor.register

        editor.feed("_")
        state = editor.view(0, 6)
        assert state["mode"] == "visual"
        assert state["selection"]["spans"] == [None, None, None, [2, 6], [0, 2], None]
        assert state["selection"]["anchor"] == [4, 1]
        assert state["cursor"] == [3, 2]
        assert state["marked_selections"] == [[[2, 8]], [], [[2, 5]], [], [], []]
        assert state["extra_cursors"] == [[0, 2], [2, 2], [5, 4]]
        assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == before
        assert editor.register == register

        editor.feed("y")
        assert editor.register.text == ending.join(("e\u0301 one", "two", "α  ", " β"))
        assert doc.text == before[0]
    finally:
        editor.close()


def test_trim_visual_ranges_promotes_the_last_surviving_mark_if_active_is_blank():
    original = " a \n ba \n\t  \ntail"
    editor = Editor(Document(original))
    try:
        for key in "j$v0gQk0VgQ2jV_":
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["mode"] == "visual"
        assert state["selection"]["spans"] == [None, [1, 3], None, None]
        assert state["selection"]["anchor"] == [1, 2]
        assert state["cursor"] == [1, 1]
        assert state["marked_selections"] == [[[1, 2]], [], [], []]
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_trim_visual_ranges_leaves_point_cursors_when_every_range_is_blank():
    original = " \t\n  \nkeep"
    editor = Editor(Document(original))
    try:
        for key in "G$Qgg0VgQjV_":
            editor.feed(key)
        state = editor.view(0, 3)
        assert state["mode"] == "normal"
        assert state["selection"] is None
        assert state["marked_selections"] == []
        assert state["cursor"] == [1, 0]
        assert state["extra_cursors"] == [[2, 3]]
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_trimmed_marks_keep_their_new_start_when_undoing_an_earlier_edit():
    editor = Editor(Document("  abc  \n edit me"))
    try:
        for key in (*"VgQj:s/me/it/", "<CR>", *"V_", "<Esc>"):
            editor.feed(key)
        for key, text in [("u", "  abc  \n edit me"), ("<C-r>", "  abc  \n edit it")]:
            editor.feed(key)
            state = editor.view(0, 2)
            assert state["marked_selections"] == [[[2, 5]], []]
            assert state["extra_cursors"] == [[0, 2]]
            assert editor.document.text == text
    finally:
        editor.close()


def test_trim_visual_ranges_keeps_whitespace_inside_a_grapheme():
    original = "  \u0301X \u0600 "
    editor = Editor(Document(original))
    try:
        for key in "V_":
            editor.feed(key)
        assert editor.view(0, 1)["selection"]["spans"] == [[1, len(original)]]
        editor.feed("y")
        assert editor.register.text == original[1:]
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


@pytest.mark.parametrize("steps", [
    pytest.param(
        [(")", "first"), ("2)", "last"), ("(", "middle"), ("3(", "middle"), ("4)", "last"), ("2(", "first")],
        id="cycle",
    ),
    pytest.param(
        [("]Q", "last"), ("[Q", "first"), ("[Q", "first"), (")", "middle"),
         ("[Q", "first"), ("]Q", "last"), ("(", "middle"), ("]Q", "last")],
        id="first-and-last",
    ),
])
def test_activate_visual_ranges_in_document_order_preserves_spans_and_history(steps):
    original = "one two\r\n  λine\r\nsecond\r\nx e\u0301fg --!"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in "G$xxuQ3G02lVkgQgg0wvlgQG04lv2h":
            editor.feed(key)
        doc = editor.document
        before = doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        assert doc.text == original[:-1]
        assert doc.undo_stack and doc.redo_stack
        register = editor.register

        selections = {
            "first": ("visual", [0, 4], [0, 5]),
            "middle": ("visual-line", [2, 2], [1, 2]),
            "last": ("visual", [3, 5], [3, 2]),
        }
        for keys, target in steps:
            mode, anchor, head = selections[target]
            for key in keys:
                editor.feed(key)
            state = editor.view(0, 4)
            assert state["mode"] == mode
            assert state["selection"]["anchor"] == anchor
            assert state["cursor"] == head
            spans = [marks + ([active] if active is not None else []) for marks, active in zip(
                state["marked_selections"], state["selection"]["spans"], strict=True,
            )]
            assert spans == [[[4, 6]], [[0, 7]], [[0, 7]], [[2, 6]]]
            assert len(state["extra_cursors"]) == 3
            assert [3, 8] in state["extra_cursors"]
            assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == before
            assert editor.register == register
    finally:
        editor.close()


def test_activate_visual_ranges_keeps_coincident_spans_in_stable_order():
    editor = Editor(Document("abc xyz"))
    try:
        for key in "v2lgQ0v2logQwv2l":
            editor.feed(key)
        for keys, head in [
            (")", 2), (")", 0), (")", 6), ("(", 0), ("(", 2), ("(", 6),
            ("[Q", 2), (")", 0), ("[Q", 2), ("]Q", 6),
        ]:
            for key in keys:
                editor.feed(key)
            state = editor.view(0, 1)
            assert state["cursor"] == [0, head]
            assert sorted([state["selection"]["spans"][0], *state["marked_selections"][0]]) == [
                [0, 3], [0, 3], [4, 7],
            ]
        assert editor.document.text == "abc xyz"
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_remove_primary_selection_promotes_in_document_order_without_editing():
    original = "one two\r\n  λine\r\nsecond\r\nx e\u0301fg --!"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in "G$xxuQ3G02lVkgQgg0wvlgQG04lv2h(":
            editor.feed(key)
        doc = editor.document
        before = doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        register = editor.register
        assert doc.text == original[:-1]
        assert doc.undo_stack and doc.redo_stack
        assert editor.view(0, 4)["mode"] == "visual-line"

        for key in "g-":
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["mode"] == "visual"
        assert state["selection"]["anchor"] == [3, 5]
        assert state["cursor"] == [3, 2]
        assert state["selection"]["spans"] == [None, None, None, [2, 6]]
        assert state["marked_selections"] == [[[4, 6]], [], [], []]
        assert state["extra_cursors"] == [[0, 4], [3, 8]]
        assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == before

        for key in "g-":
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["selection"]["spans"] == [[4, 6], None, None, None]
        assert state["selection"]["anchor"] == [0, 4]
        assert state["cursor"] == [0, 5]
        assert state["marked_selections"] == []
        assert state["extra_cursors"] == [[3, 8]]

        for key in "g-":
            editor.feed(key)
        final = editor.view(0, 4)
        assert final["selection"] == state["selection"]
        assert final["cursor"] == state["cursor"]
        assert final["extra_cursors"] == state["extra_cursors"]
        assert final["status"] == "No other Visual ranges"
        assert editor.register == register
        assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == before
    finally:
        editor.close()


def test_remove_primary_selection_preserves_coincident_ranges_until_removed():
    editor = Editor(Document("abc xyz"))
    try:
        for key in "v2lgQ0v2logQwv2l":
            editor.feed(key)
        for key in "g-":
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["selection"]["spans"] == [[0, 3]]
        assert state["cursor"] == [0, 0]
        assert state["marked_selections"] == [[[0, 3]]]

        for key in "g-":
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["selection"]["spans"] == [[0, 3]]
        assert state["cursor"] == [0, 2]
        assert state["marked_selections"] == []
        assert editor.document.text == "abc xyz"
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_remove_primary_selection_orders_an_active_block_by_its_left_edge():
    original = "012345\r\nabcdef\r\nghijkl\r\nlast"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in (*"G0viwgQgg02lvlgQ04l", "<C-v>", *"j3h"):
            editor.feed(key)
        before = editor.view(0, 4)
        assert before["mode"] == "visual-block"
        assert before["selection"]["spans"] == [[1, 5], [1, 5], None, None]
        for key in "g-":
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["mode"] == "visual"
        assert state["selection"]["spans"] == [[2, 4], None, None, None]
        assert state["marked_selections"] == [[], [], [], [[0, 4]]]
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_cycle_visual_ranges_promotes_marks_at_their_positions_after_edits():
    editor = Editor(Document("abc tail"))
    try:
        for key in (*"v2lgQ:s/^/X/", "<CR>", *"0wv2l)"):
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["selection"]["spans"] == [[1, 4]]
        assert state["selection"]["anchor"] == [0, 1]
        assert state["cursor"] == [0, 3]
        assert state["marked_selections"] == [[[5, 8]]]
        assert editor.document.text == "Xabc tail"
        assert len(editor.document.undo_stack) == 1
    finally:
        editor.close()


def test_align_visual_ranges_uses_new_tab_stops_and_wide_character_columns():
    original = "a=\tB=\r\n界界x=\tC=\r\n\tD= E=\r\n  F=\r\noutside"
    aligned = "a        =\tB=\r\n界界x    =\tC=\r\n\tD= E     =\r\n  F      =\r\noutside"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in (*"yyV3jgs=", "<CR>", *"2)&"):
            editor.feed(key)
        doc = editor.document
        state = editor.view(0, 5)
        assert doc.text == aligned
        assert state["mode"] == "normal"
        assert state["marked_selections"] == []
        assert state["cursor"] == [1, 7]
        cursors = sorted([state["cursor"], *state["extra_cursors"]])
        assert [line_width(doc.line(row)[:column], editor.tab_width) for row, column in cursors] == [
            9, 17, 9, 17, 9, 17, 9,
        ]
        assert all(doc.line(row)[column] == "=" for row, column in cursors)
        assert editor.register.text == "a=\tB=\r\n"
        assert len(doc.undo_stack) == 1
        editor.feed("u")
        assert doc.text == original
        editor.feed("<C-r>")
        assert doc.text == aligned
        assert editor.view(0, 5)["extra_cursors"] == state["extra_cursors"]
    finally:
        editor.close()


def test_align_visual_ranges_pads_before_the_start_of_each_range():
    editor = Editor(Document(" short!\n界longer!"))
    try:
        for key in (*"Vjgs", *"short|longer", "<CR>", *"gO&"):
            editor.feed(key)
        assert editor.document.text == "  short!\n界longer!"
        state = editor.view(0, 2)
        assert state["cursor"] == [0, 2]
        assert state["extra_cursors"] == [[1, 1]]
    finally:
        editor.close()


def test_align_visual_heads_respects_direction_and_unequal_widths():
    original = "x ab\r\n\tlonger\r\n界短文"
    aligned = "x           ab\r\n\tlonger\r\n界            短文"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in (*"V2jgsab|longer|短文", "<CR>", *"2)o)g&"):
            editor.feed(key)
        doc = editor.document
        assert doc.text == aligned
        state = editor.view(0, 3)
        assert state["mode"] == "normal"
        assert state["marked_selections"] == []
        assert state["cursor"] == [0, 13]
        assert state["extra_cursors"] == [[1, 6], [2, 13]]
        # The first two ranges face forward; the third faces backward.
        assert [line_width(doc.line(row)[:head], editor.tab_width) for row, head in [
            (0, 14), (1, 7), (2, 13),
        ]] == [14, 14, 14]
        assert len(doc.undo_stack) == 1
        editor.feed("u")
        assert doc.text == original
        editor.feed("<C-r>")
        assert doc.text == aligned
    finally:
        editor.close()


def test_align_visual_heads_accounts_for_tabs_inside_and_between_ranges():
    original = "xA\tB!\t=\n界界abcdeZ! ="
    aligned = "x      A\tB!\t=\n界界       abcdeZ!      ="
    editor = Editor(Document(original))
    try:
        for key in (*"Vjgs", *r"A\tB|abcdeZ|=", "<CR>", *"g&"):
            editor.feed(key)
        doc = editor.document
        assert doc.text == aligned
        for row in range(2):
            line = doc.line(row)
            assert line_width(line[:line.index("!")], editor.tab_width) == 17
            assert line_width(line, editor.tab_width) == 25
        assert len(doc.undo_stack) == 1
        editor.feed("u")
        assert doc.text == original
    finally:
        editor.close()


def test_align_visual_heads_leaves_incompatible_tab_stops_unedited():
    original = "x= a\tX\nwide= b\tYZ"
    editor = Editor(Document(original))
    try:
        for key in (*"Vjgs", *r"=|a\tX|b\tYZ", "<CR>"):
            editor.feed(key)
        before = editor.view(0, 2)
        for key in "g&":
            editor.feed(key)
        state = editor.view(0, 2)
        assert state["selection"] == before["selection"]
        assert state["marked_selections"] == before["marked_selections"]
        assert state["status"] == "Cannot align selection heads with incompatible tab stops"
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_align_visual_ranges_rejects_a_multiline_range_without_editing():
    original = "a =\r\nbbb =\r\noutside"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in "v2lgQj0vj":
            editor.feed(key)
        before = editor.view(0, 3)
        editor.feed("&")
        state = editor.view(0, 3)
        assert state["selection"] == before["selection"]
        assert state["marked_selections"] == before["marked_selections"]
        assert state["status"] == "Align independent single-line Visual ranges"
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


@pytest.mark.parametrize(("keys", "rotated", "cursor", "carets"), [
    ("g)", "α 界 - cat\r\nlonger done", [1, 0], [[0, 2], [0, 6]]),
    ("g(", "α longer - 界\r\ncat done", [0, 2], [[0, 11], [1, 0]]),
])
def test_rotate_independent_visual_contents_as_one_undo(keys, rotated, cursor, carets):
    original = "α cat - longer\r\n界 done"
    editor = Editor(Document(original))
    try:
        for key in "yy":
            editor.feed(key)
        register = editor.register
        # Mark out of order and leave the middle range primary.
        for fragment, selection in [("界", "vgQ"), ("cat", "viwgQ"), ("longer", "viw")]:
            editor.cursor = original.index(fragment)
            for key in selection:
                editor.feed(key)
        for key in keys:
            editor.feed(key)

        assert editor.document.text == rotated
        assert editor.register == register
        state = editor.view(0, 2)
        assert state["mode"] == "normal"
        assert state["cursor"] == cursor
        assert state["extra_cursors"] == carets
        assert state["marked_selections"] == []
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == original
        editor.feed("<C-r>")
        assert editor.document.text == rotated
        assert editor.view(0, 2)["extra_cursors"] == carets
    finally:
        editor.close()


def test_rotate_linewise_visual_ranges_keeps_the_separator_at_eof():
    original = "first\r\nsecond\r\nseparator\r\nlast"
    editor = Editor(Document(original))
    try:
        for key in "VjgQGVg)":
            editor.feed(key)
        assert editor.document.text == "last\r\nseparator\r\nfirst\r\nsecond"
        assert editor.view(0, 4)["cursor"] == [0, 0]
        editor.feed("u")
        assert editor.document.text == original
    finally:
        editor.close()


def test_rotate_visual_regex_matches_with_count():
    original = "alpha 1 | 22 | 333 omega"
    editor = Editor(Document(original))
    try:
        for key in (*r"Vgs\d+", "<CR>", *"3g)"):
            editor.feed(key)
        assert editor.mode == "visual"
        assert editor.document.text == original
        assert editor.document.undo_stack == []
        for key in "2g)":
            editor.feed(key)
        assert editor.document.text == "alpha 22 | 333 | 1 omega"
        editor.feed("u")
        assert editor.document.text == original
    finally:
        editor.close()


def test_rotate_overlapping_visual_ranges_does_not_edit_a_single_merged_range():
    editor = Editor(Document("one two"))
    try:
        for key in "viwgQvwg)":
            editor.feed(key)
        assert editor.mode == "visual"
        assert editor.document.text == "one two"
        assert editor.document.undo_stack == []
    finally:
        editor.close()


@pytest.mark.parametrize(("options", "expected"), [
    ("", "Alpha - BETA | Zulu / alpha"),
    (" -i", "alpha - Alpha | BETA / Zulu"),
    (" --reverse", "alpha - Zulu | BETA / Alpha"),
    (" --insensitive -r", "Zulu - BETA | alpha / Alpha"),
])
def test_sort_visual_ranges_keeps_gaps_and_is_a_single_undo_step(options, expected):
    original = "Zulu - alpha | BETA / Alpha"
    editor = Editor(Document(original))
    try:
        for key in (*"yyVgs[A-Za-z]+", "<CR>", *f":sort{options}", "<CR>"):
            editor.feed(key)
        assert editor.document.text == expected
        assert editor.register.text == original + "\n"
        assert editor.mode == "normal"
        assert editor.cursor == expected.index("Zulu")
        assert len(editor.extra_cursors) == 3
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == original
        editor.feed("<C-r>")
        assert editor.document.text == expected
    finally:
        editor.close()


def test_sort_linewise_visual_ranges_keeps_crlf_at_the_destination_and_eof():
    original = "zebra\r\nsecond\r\nseparator\r\nalpha"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in (*"VjgQGV:sort", "<CR>"):
            editor.feed(key)
        assert editor.document.text == "alpha\r\nseparator\r\nzebra\r\nsecond"
        assert editor.cursor == 0
        editor.feed("u")
        assert editor.document.text == original
    finally:
        editor.close()


def test_sort_requires_independent_visual_ranges_and_preserves_a_single_selection():
    editor = Editor(Document("two one"))
    try:
        for key in "V":
            editor.feed(key)
        before = editor.view(0, 1)["selection"]
        for key in (*":sort", "<CR>"):
            editor.feed(key)
        assert editor.status == "Mark at least two independent Visual ranges to sort"
        assert editor.view(0, 1)["selection"] == before
        assert editor.document.text == "two one"
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_merge_all_visual_ranges_selects_gaps_without_editing():
    original = "outside α ... e\u0301 tail"
    editor = Editor(Document(original))
    try:
        for key in (*"$Q0Vgs", *r"α|e\u0301", "<CR>", *"gm"):
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["mode"] == "visual"
        assert state["selection"]["spans"] == [[8, 16]]
        assert state["marked_selections"] == []
        assert state["extra_cursors"] == [[0, 20]]
        assert editor.document.text == original
        assert editor.document.undo_stack == []

        editor.feed("y")
        assert editor.register.text == "α ... e\u0301"
        assert editor.document.text == original
    finally:
        editor.close()


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["LF", "CRLF"])
def test_merge_all_visual_ranges_includes_unselected_lines(ending):
    lines = ("before", "first", "between", "last", "after")
    original = ending.join(lines)
    editor = Editor(Document(original, line_ending=ending))
    try:
        for key in "jVgQjjVgm":
            editor.feed(key)
        state = editor.view(0, 5)
        assert state["selection"]["linewise"] is True
        assert state["selection"]["spans"] == [None, [0, 6], [0, 8], [0, 5], None]
        assert state["marked_selections"] == []
        assert editor.document.text == original
        assert editor.document.undo_stack == []
        editor.feed("y")
        assert editor.register.linewise
        assert editor.register.text == ending.join((*lines[1:4], ""))
    finally:
        editor.close()


def test_merge_all_visual_ranges_preserves_backward_direction_with_mixed_modes():
    original = "outside\r\nabc\r\nbetween\r\nlast\r\nafter"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in "4GVgQ2G2lvhgm":
            editor.feed(key)
        state = editor.view(0, 5)
        assert state["selection"]["linewise"] is False
        assert state["selection"]["anchor"] == [3, 4]
        assert state["cursor"] == [1, 1]
        assert state["marked_selections"] == []
        editor.feed("y")
        assert editor.register.text == "bc\r\nbetween\r\nlast\r\n"
        assert editor.document.text == original
    finally:
        editor.close()


def test_merge_visual_ranges_joins_adjacent_matches_without_crossing_gaps():
    original = "e\u0301界z | 12 | W"
    editor = Editor(Document(original))
    try:
        for key in (*"Vgs", *r"(?=\w)\X", "<CR>", *"gM"):
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["selection"]["spans"] == [[0, 4]]
        assert state["marked_selections"] == [[[7, 9], [12, 13]]]
        assert editor.document.text == original
        assert editor.document.undo_stack == []

        for key in ("c", "X", "<Esc>"):
            editor.feed(key)
        assert editor.document.text == "X | X | X"
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == original
    finally:
        editor.close()


@pytest.mark.parametrize("marked_motion", ["l", "2l"], ids=["touching", "overlapping"])
def test_merge_visual_ranges_keeps_the_backward_active_group(marked_motion):
    editor = Editor(Document("abc|defg"))
    try:
        for key in f"vlgQ3lv{marked_motion}gQ$vhgM":
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["selection"]["spans"] == [[4, 8]]
        assert state["selection"]["anchor"] == [0, 7]
        assert state["cursor"] == [0, 4]
        assert state["marked_selections"] == [[[0, 2]]]
    finally:
        editor.close()


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["LF", "CRLF"])
def test_merge_visual_ranges_leaves_unselected_line_breaks_as_gaps(ending):
    editor = Editor(Document(ending.join(("first", "second", "outside")), line_ending=ending))
    try:
        for key in "VjgSgM":
            editor.feed(key)
        state = editor.view(0, 3)
        assert state["selection"]["spans"] == [[0, 5], None, None]
        assert state["marked_selections"] == [[], [[0, 6]], []]
        editor.feed("d")
        assert editor.document.text == ending * 2 + "outside"
    finally:
        editor.close()


@pytest.mark.parametrize(("selection", "spans", "linewise", "remaining"), [
    ("V", [[0, 5], [0, 4], None], True, "keep"),
    ("vl", [[0, 5], [0, 2], None], False, "o\r\nkeep"),
])
def test_merge_visual_ranges_joins_across_selected_line_breaks(selection, spans, linewise, remaining):
    editor = Editor(Document("μone\r\nβto\r\nkeep", line_ending="\r\n"))
    try:
        for key in f"VgQj{selection}gM":
            editor.feed(key)
        state = editor.view(0, 3)
        assert state["selection"]["spans"] == spans
        assert state["selection"]["linewise"] is linewise
        assert state["marked_selections"] == []
        editor.feed("d")
        assert editor.document.text == remaining
    finally:
        editor.close()


@pytest.mark.parametrize(("source", "start", "pattern", "next_start"), [
    ("cat scatter catapult cat", 0, r"\bcat\b", 21),
    ("wildcat cat catalog", 4, r"cat\b", 8),
])
def test_search_selection_adds_only_the_word_boundaries_present(source, start, pattern, next_start):
    editor = Editor(Document(source))
    try:
        for key in (*"?cat", "<CR>"):
            editor.feed(key)
        editor.cursor = start
        for key in "v2l":
            editor.feed(key)
        before = editor.view(0, 1)
        for key in "z*":
            editor.feed(key)
        after = editor.view(0, 1)
        assert after["selection"] == before["selection"]
        assert after["cursor"] == before["cursor"]
        assert editor.search_pattern == pattern
        assert editor.register.text is None
        assert editor.document.undo_stack == []
        editor.feed("n")
        assert editor.cursor == next_start
        assert editor.visual_anchor == start
        editor.feed("N")
        assert editor.cursor == start
        editor.feed("<Esc>")
        editor.feed("n")
        assert editor.cursor == next_start
        editor.feed("N")
        assert editor.cursor == start
    finally:
        editor.close()


def test_literal_search_selection_deduplicates_marked_text_and_reuses_the_search():
    editor = Editor(Document("a+b a.b a+b aab\na.b a+b"))
    try:
        for key in "v2lgQ08lv2lgQ04lv2l":
            editor.feed(key)
        before = editor.view(0, 2)
        for key in (*":search-selection", "<CR>"):
            editor.feed(key)
        after = editor.view(0, 2)
        assert editor.search_pattern == r"a\+b|a\.b"
        assert after["selection"] == before["selection"]
        assert after["marked_selections"] == before["marked_selections"]

        for key in ("<Esc>", "z", "q", "n"):
            editor.feed(key)
        assert editor.view(0, 2)["extra_cursors"] == [[0, 0], [0, 4], [0, 8], [1, 0], [1, 4]]
    finally:
        editor.close()


def test_search_selection_uses_block_rows_and_preserves_the_to_end_selection():
    editor = Editor(Document("aa rest\nbb\ncc more"))
    try:
        editor.cursor = editor.document.offset(2, 0)
        for key in (*"vlgQkk0", "<C-v>", "$", "j"):
            editor.feed(key)
        before = editor.view(0, 3)
        for key in "z*":
            editor.feed(key)
        after = editor.view(0, 3)
        assert before["selection"]["spans"] == [[0, None], [0, None], None]
        assert after["selection"] == before["selection"]
        assert after["marked_selections"] == before["marked_selections"]
        assert editor.search_pattern == r"\baa\ rest\b|\bbb\b|\bcc\b"
    finally:
        editor.close()


def test_search_selection_matches_literal_multiline_crlf_text():
    text = "a+\r\nb. tail\r\na+\r\nb. again"
    editor = Editor(Document(text, line_ending="\r\n"))
    try:
        for key in (*"vjl:search-selection", "<CR>", "<Esc>", "n"):
            editor.feed(key)
        assert editor.document.coordinates(editor.cursor) == (2, 0)
        editor.feed("N")
        assert editor.document.coordinates(editor.cursor) == (0, 0)
    finally:
        editor.close()


def test_empty_search_selection_keeps_the_previous_pattern_and_direction():
    editor = Editor(Document(""))
    try:
        for key in (*"?previous", "<CR>", *"vz*"):
            editor.feed(key)
        assert editor.search_pattern == "previous"
        assert not editor.search_forward
        assert editor.mode == "visual"
        assert editor.status == "No selected text to search for"
    finally:
        editor.close()


@pytest.mark.parametrize("pattern", ["cat|dog", r"\bcat|dog\b", r"\b(?:cat)|(?:dog)\b"])
def test_bound_search_pattern_restricts_all_alternatives_and_preserves_repeat_direction(pattern):
    text = "precat cat catapult dog dogma hotdog cat dog"
    editor = Editor(Document(text))
    try:
        for key in ("?", *pattern, "<CR>"):
            editor.feed(key)
        origin = editor.cursor
        assert origin == text.rindex("dog")
        for key in (*":search-word-bounded", "<CR>"):
            editor.feed(key)
        bounded = editor.search_pattern
        assert bounded == rf"\b(?:{pattern})\b"
        assert editor.cursor == origin
        assert not editor.search_forward

        editor.execute("search-word-bounded")
        assert editor.search_pattern == bounded
        editor.feed("n")
        assert editor.cursor == text.rindex("cat")
        editor.feed("n")
        assert editor.cursor == text.index(" dog ") + 1
        editor.feed("N")
        assert editor.cursor == text.rindex("cat")
        for key in "zqn":
            editor.feed(key)
        assert editor.view(0, 1)["extra_cursors"] == [
            [0, text.index(" cat ") + 1], [0, text.index(" dog ") + 1],
            [0, text.rindex("cat")], [0, text.rindex("dog")],
        ]
    finally:
        editor.close()


def test_bound_search_pattern_preserves_inline_flags_and_trailing_comments():
    text = "xCAT catapult DOG dogma Cat"
    editor = Editor(Document(text))
    try:
        for key in (*"/(?ix) cat | dog # comment", "<CR>"):
            editor.feed(key)
        assert editor.cursor == 1
        for key in (*"v:search-word-bounded", "<CR>"):
            editor.feed(key)
        assert editor.visual_anchor == editor.cursor == 1
        editor.feed("n")
        assert editor.cursor == text.index("DOG")
        editor.feed("n")
        assert editor.cursor == text.index("Cat")
    finally:
        editor.close()


def test_bound_search_pattern_leaves_missing_or_invalid_searches_unchanged():
    editor = Editor(Document("text"))
    try:
        editor.execute("search-word-bounded")
        assert editor.search_pattern == ""
        assert editor.status == "No previous search pattern"
        for key in ("?", "[", "<CR>"):
            editor.feed(key)
        editor.execute("search-word-bounded")
        assert editor.search_pattern == "["
        assert not editor.search_forward
        assert "unterminated character set" in editor.status
        assert editor.cursor == 0
    finally:
        editor.close()


def test_add_search_matches_in_both_directions_preserves_ranges_and_undo():
    text = "hit\nhit\nhit\nhit\nhit\nstay"
    editor = Editor(Document(text))
    try:
        for key in (*"/hit", "<CR>", *"viwogQjviwo"):
            editor.feed(key)
        for key in ("g", "<C-n>"):
            editor.feed(key)
        state = editor.view(0, 6)
        assert state["cursor"] == [3, 0]
        assert state["selection"]["anchor"] == [3, 2]
        assert state["marked_selections"] == [[], [[0, 3]], [[0, 3]], [], [], []]
        for key in ("g", "<C-p>"):
            editor.feed(key)
        assert editor.view(0, 6)["cursor"] == [0, 0]
        for key in ("g", "<C-p>"):
            editor.feed(key)
        state = editor.view(0, 6)
        assert state["selection"]["spans"] == [None, None, None, None, [0, 3], None]
        assert state["marked_selections"] == [[[0, 3]]] * 4 + [[], []]
        for key in ("g", "<C-n>"):
            editor.feed(key)
        assert editor.status == "No unselected search matches covering whole characters"
        assert editor.view(0, 6)["selection"] == state["selection"]
        assert editor.view(0, 6)["marked_selections"] == state["marked_selections"]

        for key in ("c", "X", "<Esc>"):
            editor.feed(key)
        assert editor.document.text == "X\nX\nX\nX\nX\nstay"
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == text
    finally:
        editor.close()


def test_counted_add_search_match_keeps_a_linewise_range_and_skips_partial_graphemes():
    text = "keep\r\ne\u0301 a\r\nx\r\ny\r\nlast a"
    editor = Editor(Document(text, line_ending="\r\n"))
    try:
        for key in (*r"?e|a|x\r\ny", "<CR>"):
            editor.feed(key)
        editor.cursor = 0
        for key in ("V", "2", "g", "<C-n>"):
            editor.feed(key)
        state = editor.view(0, 5)
        assert not editor.search_forward
        assert state["mode"] == "visual"
        assert state["cursor"] == [3, 0]
        assert state["selection"]["spans"] == [None, None, [0, 2], [0, 1], None]
        assert state["marked_selections"] == [[[0, 5]], [[3, 4]], [], [], []]
        for key in "[Q":
            editor.feed(key)
        state = editor.view(0, 5)
        assert state["mode"] == "visual-line"
        assert state["selection"]["spans"] == [[0, 5], None, None, None, None]
    finally:
        editor.close()


def test_add_search_match_ignores_overlaps_and_zero_width_matches():
    editor = Editor(Document("aaaa pair"))
    try:
        for key in (*"/aa|(?=pair)", "<CR>", *"0lvl"):
            editor.feed(key)
        before = editor.view(0, 1)
        for key in ("g", "<C-n>"):
            editor.feed(key)
        after = editor.view(0, 1)
        assert after["selection"] == before["selection"]
        assert after["cursor"] == before["cursor"]
        assert after["marked_selections"] == []
        assert editor.status == "No unselected search matches covering whole characters"
    finally:
        editor.close()


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["LF", "CRLF"])
def test_split_visual_lines_preserves_partial_ranges_and_line_endings(ending):
    original = ending.join(("prefix e\u0301", "", "界tail extra", "outside"))
    editor = Editor(Document(original, line_ending=ending))
    try:
        for key in (*"/outside", "<CR>", *"gg07lv2j0lgS"):
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["mode"] == "visual"
        assert state["selection"]["spans"] == [[7, 9], None, None, None]
        assert state["marked_selections"] == [[], [], [[0, 2]], []]
        assert state["cursor"] == [0, 7]  # Do not split the combining sequence at the end of the first line.
        assert editor.search_pattern == "outside"
        assert editor.document.text == original
        assert editor.document.undo_stack == []

        for key in ("c", "X", "<Esc>"):
            editor.feed(key)
        expected = ending.join(("prefix X", "", "Xail extra", "outside"))
        assert editor.document.text == expected
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == original
        editor.feed("<C-r>")
        assert editor.document.text == expected
    finally:
        editor.close()


def test_split_visual_lines_splits_marked_linewise_ranges_too():
    original = "first\nsecond\noutside\nthird\nfourth"
    editor = Editor(Document(original))
    try:
        for key in "VjgQ2jVjgS":
            editor.feed(key)
        state = editor.view(0, 5)
        assert state["selection"]["spans"] == [[0, 5], None, None, None, None]
        assert state["marked_selections"] == [[], [[0, 6]], [], [[0, 5]], [[0, 6]]]
        editor.feed("d")
        assert editor.document.text == "\n\noutside\n\n"
        editor.feed("u")
        assert editor.document.text == original
    finally:
        editor.close()


def test_split_visual_lines_keeps_an_all_empty_selection():
    editor = Editor(Document("\n\noutside"))
    try:
        for key in "Vj":
            editor.feed(key)
        selection = editor.view(0, 3)["selection"]
        for key in "gS":
            editor.feed(key)
        state = editor.view(0, 3)
        assert state["selection"] == selection
        assert state["marked_selections"] == []
        assert state["status"] == "No selected text on any line"
    finally:
        editor.close()


def test_keep_visual_regex_matches_preserves_full_ranges_and_undo_history():
    original = "a keep b\r\n  drop me\r\n  left KEEP right\r\nx keep tail!!"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in "G$xxuQ3G0VgQgg0v$gQj0VgQG0v$o":
            editor.feed(key)
        doc = editor.document
        history = doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        assert doc.text == original[:-1]
        assert doc.undo_stack and doc.redo_stack
        register = editor.register
        before = editor.view(0, 4)
        assert all(before["marked_selections"][:3])
        for key in "gK":
            editor.feed(key)
        assert editor.view(0, 4)["prompt"] == "Keep regex: "
        for key in (*"(?i)keep", "<CR>"):
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["mode"] == "visual"
        assert state["selection"] == before["selection"]
        assert state["cursor"] == before["cursor"]
        assert state["marked_selections"] == [
            before["marked_selections"][0], [], before["marked_selections"][2], [],
        ]
        assert state["extra_cursors"] == [[0, 0], [2, 0], [3, 11]]
        assert state["status"] == "3 ranges kept"
        assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == history
        assert editor.register == register
    finally:
        editor.close()


def test_keep_visual_regex_matches_promotes_the_first_match_without_merging_overlaps():
    original = "abcKEEPdef\r\nlater KEEP text\r\nactive KEEP"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in (*"jVgQgg08lv7hgQ0v2lgQG0viwgK", *"(?=KEEP)", "<CR>"):
            editor.feed(key)
        state = editor.view(0, 3)
        assert state["mode"] == "visual"
        assert state["selection"]["spans"] == [[1, 9], None, None]
        assert state["selection"]["anchor"] == [0, 8]
        assert state["cursor"] == [0, 1]
        assert state["marked_selections"] == [[], [[0, 16]], []]
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_keep_visual_regex_matches_keeps_an_entire_matching_block():
    original = "mark\nxok!\n界no!\nxno!"
    editor = Editor(Document(original))
    try:
        for key in (*"VgQj0l", "<C-v>", *"l2j"):
            editor.feed(key)
        before = editor.view(0, 4)
        assert before["marked_selections"] == [[[0, 5]], [], [], []]
        for key in (*"gKok", "<CR>"):
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["mode"] == "visual-block"
        assert state["selection"] == before["selection"]
        assert state["cursor"] == before["cursor"]
        assert state["marked_selections"] == []
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_keep_visual_regex_matches_leaves_selections_on_failure_and_can_reuse_search():
    original = "skip keep"
    editor = Editor(Document(original))
    try:
        for key in (*"/keep", "<CR>", *"0viwgQwviw"):
            editor.feed(key)
        before = editor.view(0, 1)
        for pattern, finish in (("[", "<CR>"), ("absent", "<CR>"), ("skip", "<Esc>")):
            for key in (*"gK", *pattern, finish):
                editor.feed(key)
            state = editor.view(0, 1)
            assert state["selection"] == before["selection"]
            assert state["marked_selections"] == before["marked_selections"]
            assert editor.search_pattern == "keep"
        for key in (*"gK", "<CR>"):
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["selection"] == before["selection"]
        assert state["marked_selections"] == []
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_remove_visual_regex_matches_preserves_remaining_ranges_and_undo_history():
    original = "a stay b\r\n  drop me\r\n  left KEEP right\r\nx drop tail!!"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in "G$xxuQ3G0VgQgg0v$ogQj0VgQG0v$o":
            editor.feed(key)
        doc = editor.document
        history = doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        assert doc.text == original[:-1]
        assert doc.undo_stack and doc.redo_stack
        register = editor.register
        before = editor.view(0, 4)
        assert all(before["marked_selections"][:3])

        for key in "g!":
            editor.feed(key)
        assert editor.view(0, 4)["prompt"] == "Remove regex: "
        for key in (*"drop", "<CR>"):
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["mode"] == "visual"
        assert state["selection"]["spans"] == [before["marked_selections"][0][0], None, None, None]
        assert state["selection"]["anchor"] == [0, 8]
        assert state["cursor"] == [0, 0]
        assert state["marked_selections"] == [[], [], before["marked_selections"][2], []]
        assert state["extra_cursors"] == [[2, 0], [3, 11]]
        assert state["status"] == "2 ranges kept"
        assert (doc.text, doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == history
        assert editor.register == register
    finally:
        editor.close()


@pytest.mark.parametrize(("pattern", "mode"), [("ok", "visual-line"), ("stay", "visual-block")])
def test_remove_visual_regex_matches_treats_the_block_as_one_range(pattern, mode):
    original = "stay\nxok!\n界no!\nxno!"
    editor = Editor(Document(original))
    try:
        for key in (*"VgQj0l", "<C-v>", *"l2j"):
            editor.feed(key)
        before = editor.view(0, 4)
        assert before["marked_selections"] == [[[0, 5]], [], [], []]
        for key in (*"g!", *pattern, "<CR>"):
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["mode"] == mode
        if mode == "visual-block":
            assert state["selection"] == before["selection"]
        else:
            assert state["selection"]["spans"] == [[0, 5], None, None, None]
        assert state["marked_selections"] == []
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_remove_visual_regex_matches_keeps_selections_on_failure_and_can_reuse_search():
    original = "skip keep"
    editor = Editor(Document(original))
    try:
        for key in (*"/skip", "<CR>", *"0viwgQwviw"):
            editor.feed(key)
        before = editor.view(0, 1)
        for pattern, finish in (("[", "<CR>"), (".", "<CR>"), ("keep", "<Esc>")):
            for key in (*"g!", *pattern, finish):
                editor.feed(key)
            state = editor.view(0, 1)
            assert state["selection"] == before["selection"]
            assert state["marked_selections"] == before["marked_selections"]
            assert editor.search_pattern == "skip"

        for key in (*"g!", "<CR>"):
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["selection"] == before["selection"]
        assert state["marked_selections"] == []
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


@pytest.mark.parametrize("pattern", ["[,;]", "(?r)[,;]"], ids=["forward", "reverse"])
def test_split_visual_regex_keeps_text_between_delimiters_without_editing(pattern):
    original = "outside ,α,,e\u0301;γ, tail"
    editor = Editor(Document(original))
    try:
        for key in "8lv7lg/":
            editor.feed(key)
        assert editor.view(0, 1)["prompt"] == "Split regex: "
        for key in (*pattern, "<CR>"):
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["selection"]["spans"] == [[9, 10]]
        assert state["marked_selections"] == [[[12, 14], [15, 16]]]
        assert editor.document.text == original
        assert editor.document.undo_stack == []

        for key in ("c", "X", "<Esc>"):
            editor.feed(key)
        assert editor.document.text == "outside ,X,,X;X, tail"
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == original
    finally:
        editor.close()


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["LF", "CRLF"])
def test_split_visual_regex_splits_marked_ranges_and_multiline_selections(ending):
    original = ending.join(("first:a", "outside:x", "b:c", "d"))
    editor = Editor(Document(original, line_ending=ending))
    try:
        for key in (*"VgQ2jVjg/", *r":|\r?\n", "<CR>"):
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["selection"]["spans"] == [[0, 5], None, None, None]
        assert state["marked_selections"] == [[[6, 7]], [], [[0, 1], [2, 3]], [[0, 1]]]
        editor.feed("y")
        assert editor.register.text == ending.join(("first", "a", "b", "c", "d"))
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_split_visual_regex_accepts_zero_width_delimiters_at_grapheme_boundaries():
    original = "e\u0301ab"
    editor = Editor(Document(original))
    try:
        for key in (*"v$g/", *r"e|(?=\u0301|b)|^|$", "<CR>"):
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["selection"]["spans"] == [[0, 3]]
        assert state["marked_selections"] == [[[3, 4]]]
        assert editor.document.text == original
    finally:
        editor.close()


def test_split_visual_regex_splits_each_block_row_separately():
    original = "x1,2!\n界3,4!\nx5,6!"
    editor = Editor(Document(original))
    try:
        for key in ("l", "<C-v>", *"2l2jg/,", "<CR>"):
            editor.feed(key)
        state = editor.view(0, 3)
        assert state["selection"]["spans"] == [[1, 2], None, None]
        assert state["marked_selections"] == [[[3, 4]], [[1, 2]], [[1, 2], [3, 4]]]
        assert editor.document.text == original
    finally:
        editor.close()


def test_split_visual_regex_keeps_selection_on_failure_or_cancel_and_can_reuse_search():
    editor = Editor(Document("a:b"))
    try:
        for key in ("/", ":", "<CR>", *"0v$"):
            editor.feed(key)
        selection = editor.view(0, 1)["selection"]
        for pattern, finish in (("[", "<CR>"), ("absent", "<CR>"), (".+", "<CR>"), (":", "<Esc>")):
            for key in (*"g/", *pattern, finish):
                editor.feed(key)
            state = editor.view(0, 1)
            assert state["selection"] == selection
            assert state["marked_selections"] == []
            assert editor.search_pattern == ":"
        for key in (*"g/", "<CR>"):
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["selection"]["spans"] == [[0, 1]]
        assert state["marked_selections"] == [[[2, 3]]]
        assert editor.document.text == "a:b"
    finally:
        editor.close()


def test_visual_regex_matches_replace_only_the_selected_lines_in_one_undo():
    text = "outside c99\r\nc12 | c345\r\nc7 | none\r\ndone c8"
    editor = Editor(Document(text, line_ending="\r\n"))
    try:
        for key in (*"v2lgQjVjgs", *r"c\d+", "<CR>"):
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["mode"] == "visual"
        assert state["selection"]["spans"] == [None, [0, 3], None, None]
        assert state["marked_selections"] == [[], [[6, 10]], [[0, 2]], []]
        for key in ("c", "X", "<Esc>"):
            editor.feed(key)
        edited = "outside c99\r\nX | X\r\nX | none\r\ndone c8"
        assert editor.document.text == edited
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == text
        editor.feed("<C-r>")
        assert editor.document.text == edited
    finally:
        editor.close()


def test_visual_regex_can_span_lines_without_splitting_graphemes():
    editor = Editor(Document("x e\u0301 head\r\ntail!\r\nhead\r\ntail!", line_ending="\r\n"))
    try:
        for key in (*"2lvj$gs", *r"e|head\r?\ntail", "<CR>"):
            editor.feed(key)
        state = editor.view(0, 4)
        assert state["selection"]["spans"] == [[5, 10], [0, 4], None, None]
        assert state["marked_selections"] == []
        editor.feed("d")
        assert editor.document.text == "x e\u0301 !\r\nhead\r\ntail!"
    finally:
        editor.close()


def test_visual_block_regex_ignores_partially_selected_wide_characters():
    text = "x1 2!\n界3 4!\nx5 6!"
    editor = Editor(Document(text))
    try:
        for key in ("l", "<C-v>", *"2jlgs界|[0-9]", "<CR>"):
            editor.feed(key)
        state = editor.view(0, 3)
        assert state["selection"]["spans"] == [[1, 2], None, None]
        assert state["marked_selections"] == [[], [[1, 2]], [[1, 2]]]
        editor.feed("d")
        assert editor.document.text == "x 2!\n界 4!\nx 6!"
        editor.feed("u")
        assert editor.document.text == text
    finally:
        editor.close()


def test_visual_regex_failure_keeps_selection_and_empty_prompt_reuses_search():
    editor = Editor(Document("one one"))
    try:
        for key in ("/", *"one", "<CR>", *"0v$"):
            editor.feed(key)
        original = editor.view(0, 1)["selection"]
        for pattern in ("^", "[", "absent"):
            for key in ("g", "s", *pattern, "<CR>"):
                editor.feed(key)
            assert editor.view(0, 1)["selection"] == original
            assert editor.view(0, 1)["marked_selections"] == []
        for key in ("g", "s", "<CR>"):
            editor.feed(key)
        assert editor.view(0, 1)["selection"]["spans"] == [[0, 3]]
        assert editor.view(0, 1)["marked_selections"] == [[[4, 7]]]
    finally:
        editor.close()


def test_overlapping_visual_ranges_are_replaced_once_by_paste():
    editor = Editor(Document("one longer tail"))
    try:
        for key in "v4lgQ0wv3l":
            editor.feed(key)
        editor.paste("X")
        assert editor.document.text == "Xer tail"
        editor.feed("u")
        assert editor.document.text == "one longer tail"
    finally:
        editor.close()


def test_linewise_visual_ranges_delete_through_eof_with_crlf():
    text = "keep\r\nfirst\r\nsecond\r\nlast"
    editor = Editor(Document(text, line_ending="\r\n"))
    try:
        for key in "jVgQjVgQjVd":
            editor.feed(key)
        assert editor.document.text == "keep"
        assert editor.register.linewise
        assert editor.register.text == "first\r\nsecond\r\nlast\r\n"
        editor.feed("u")
        assert editor.document.text == text
    finally:
        editor.close()


def test_write_and_quit(tmp_path):
    path = tmp_path / "sample.txt"
    path.write_bytes(b"one\r\ntwo")
    editor = Editor(Document.open(path))
    for key in ["o", "x", "<Esc>", ":", "q", "<CR>"]:
        editor.feed(key)
    assert not editor.closed
    assert "No write" in editor.status
    for key in [":", "w", "<CR>", ":", "q", "<CR>"]:
        editor.feed(key)
    assert editor.closed
    assert path.read_bytes() == b"one\r\nx\r\ntwo\r\n"


def test_update_leaves_clean_files_untouched_and_writes_modified_buffers(tmp_path):
    path = tmp_path / "sample.txt"
    path.write_bytes(b"one\r\ntwo")
    editor = Editor(Document.open(path))
    try:
        before = path.stat()
        for key in (*":update", "<CR>"):
            editor.feed(key)
        after = path.stat()
        assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
        assert path.read_bytes() == b"one\r\ntwo"
        assert editor.status == "No changes to write"

        for key in ("x", *":update", "<CR>"):
            editor.feed(key)
        assert path.read_bytes() == b"ne\r\ntwo\r\n"
        assert not editor.document.dirty
        assert editor.status.endswith(" written")
        assert not editor.closed
    finally:
        editor.close()


def test_update_preserves_unsaved_changes_when_the_file_has_changed_on_disk(tmp_path):
    path = tmp_path / "sample.txt"
    path.write_text("original\n")
    editor = Editor(Document.open(path))
    try:
        editor.feed("x")
        path.write_text("changed externally\n")
        editor.execute("update")
        assert "changed on disk" in editor.status
        assert path.read_text() == "changed externally\n"
        assert editor.document.text == "riginal"
        assert editor.document.dirty
    finally:
        editor.close()


@pytest.mark.parametrize(("keys", "contents", "expected", "cursor"), [
    ("0", b"  one\ntwo", "alpha\r\n  one\r\ntwo\r\nbravo", (1, 2)),
    ("G", b"  one\ntwo\n\n", "alpha\r\nbravo\r\n  one\r\ntwo\r\n", (2, 2)),
])
def test_read_inserts_whole_lines_from_a_file_and_is_undoable(tmp_path, keys, contents, expected, cursor):
    path = tmp_path / "target.txt"
    source = tmp_path / "source file.txt"
    original = "alpha\r\nbravo"
    path.write_bytes(original.encode())
    source.write_bytes(contents)
    editor = Editor(Document.open(path))
    try:
        for key in (*f'yy{keys}:read "{source}"', "<CR>"):
            editor.feed(key)
        assert editor.document.text == expected
        assert editor.document.coordinates(editor.cursor) == cursor
        assert editor.register.text == "alpha\r\n"
        assert len(editor.document.undo_stack) == 1
        assert len(editor.view(0, 5)["buffers"]) == 1
        assert path.read_bytes() == original.encode()
        assert source.read_bytes() == contents

        editor.feed("u")
        assert editor.document.text == original
        assert not editor.document.dirty
        editor.feed("<C-r>")
        assert editor.document.text == expected
    finally:
        editor.close()


def test_read_inserts_after_the_last_line_of_a_backward_visual_selection(tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("inserted\n")
    original = "first\nsecond\nthird"
    editor = Editor(Document(original))
    try:
        for key in (*f'Vjo:r "{source}"', "<CR>"):
            editor.feed(key)
        assert editor.document.text == "first\nsecond\ninserted\nthird"
        assert editor.document.coordinates(editor.cursor) == (2, 0)
        assert editor.mode == "normal"
        editor.feed("u")
        assert editor.document.text == original
        assert editor.document.coordinates(editor.cursor) == (0, 0)
    finally:
        editor.close()


def test_read_empty_or_unreadable_files_leaves_the_buffer_untouched(tmp_path):
    source = tmp_path / "source.txt"
    editor = Editor(Document("text"))
    try:
        source.touch()
        editor.execute(f'read "{source}"')
        assert editor.status.endswith("is empty")
        source.write_bytes(b"\xff")
        editor.execute(f'read "{source}"')
        assert "utf-8" in editor.status
        assert editor.document.text == "text"
        assert editor.document.undo_stack == []
        assert not editor.document.dirty
    finally:
        editor.close()


def test_reflow_wraps_selected_paragraphs_and_restores_original_with_one_undo():
    original = "keep  this\r\nthe quick brown\r\nfox jumps over the lazy dog\r\n\r\nshort\r\nlines here\r\nleave untouched"
    expected = "keep  this\r\nthe quick brown fox\r\njumps over the lazy\r\ndog\r\n\r\nshort lines here\r\nleave untouched"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in (*"yyjV4j:reflow 20", "<CR>"):
            editor.feed(key)
        assert editor.status == "Reflowed to 20 columns"
        assert editor.document.text == expected
        assert editor.register.text == "keep  this\r\n"
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == original
        assert editor.document.coordinates(editor.cursor) == (1, 0)
        editor.feed("<C-r>")
        assert editor.document.text == expected
    finally:
        editor.close()


def test_reflow_counts_tabs_and_wide_characters_and_preserves_comment_leaders():
    source = "\t/// alpha 界 beta\n\t/// enormousword\n\t///\n\tlet x = 0;"
    expected = "\t/// alpha\n\t/// 界 beta\n\t/// enormousword\n\t///\n\tlet x = 0;"
    editor = Editor(Document(source, path="example.rs"))
    try:
        for key in (*"VG:reflow 15", "<CR>"):
            editor.feed(key)
        assert editor.document.text == expected
        for key in (*"ggVG:reflow 15", "<CR>"):
            editor.feed(key)
        assert editor.status == "No text needed reflowing"
        assert len(editor.document.undo_stack) == 1
        for key in ("<Esc>", "u"):
            editor.feed(key)
        assert editor.document.text == source
    finally:
        editor.close()


def test_reflow_refills_marked_ranges_without_joining_across_unselected_lines():
    original = "one\ntwo\nleave  this  alone\nthree\nfour"
    editor = Editor(Document(original))
    try:
        for key in (*"VjgQ4G:reflow", "<CR>"):
            editor.feed(key)
        assert editor.document.text == original  # Normal mode only applies to the current line.
        for key in (*"Vj:reflow", "<CR>"):
            editor.feed(key)
        assert editor.document.text == "one two\nleave  this  alone\nthree four"
        editor.feed("u")
        assert editor.document.text == original
    finally:
        editor.close()


def test_optional_final_newline(tmp_path):
    path = tmp_path / "sample.txt"
    path.write_bytes(b"one")
    config = tmp_path / "config.toml"
    config.write_text("[editor]\ninsert-final-newline = false\n")
    editor = Editor(Document.open(path), Config.load(config))
    editor.execute("w")
    assert path.read_bytes() == b"one"


def test_line_ending_converts_mixed_breaks_and_is_undoable_after_saving(tmp_path):
    path = tmp_path / "mixed.txt"
    original = "one\n\r\né\r\nlast\n"
    converted = "one\r\n\r\né\r\nlast\r\n"
    path.write_bytes(original.encode())
    editor = Editor(Document.open(path))
    try:
        editor.execute("line-ending")
        assert editor.status == "Line ending: LF"
        for key in (*"3G0:line-ending CRLF", "<CR>"):
            editor.feed(key)
        doc = editor.document
        assert doc.text + doc.final_ending == converted
        assert doc.dirty and len(doc.undo_stack) == 1
        assert doc.coordinates(editor.cursor) == (2, 0)
        assert path.read_bytes() == original.encode()

        for key in ("o", "x", "<Esc>"):
            editor.feed(key)
        assert doc.text == "one\r\n\r\né\r\nx\r\nlast"
        editor.feed("u")
        editor.execute("w")
        assert path.read_bytes() == converted.encode()
        assert not doc.dirty
        editor.feed("u")
        assert doc.text + doc.final_ending == original
        assert doc.line_ending == "\n"
        assert doc.dirty
        editor.feed("<C-r>")
        assert doc.text + doc.final_ending == converted
        assert doc.line_ending == "\r\n"
        assert not doc.dirty
    finally:
        editor.close()


@pytest.mark.parametrize(("original", "conversion", "expected"), [
    (b"tail\r\n", "lf", b"tail\n"),
    (b"tail", "crlf", b"tail"),
])
def test_line_ending_tracks_conversion_even_without_internal_line_breaks(tmp_path, original, conversion, expected):
    path = tmp_path / "single-line.txt"
    path.write_bytes(original)
    editor = Editor(Document.open(path), Config(insert_final_newline=False))
    try:
        doc = editor.document
        before = doc.line_ending, doc.final_ending
        editor.execute("line-ending invalid")
        assert editor.status == "Usage: :line-ending [lf|crlf]"
        assert not doc.dirty
        editor.execute(f"line-ending {conversion}")
        editor.execute(f"line-ending {conversion}")
        assert doc.dirty and len(doc.undo_stack) == 1
        editor.execute("w")
        assert path.read_bytes() == expected
        editor.execute("earlier")
        assert (doc.line_ending, doc.final_ending) == before
        editor.execute("later")
        assert (doc.text + doc.final_ending).encode() == expected
        assert not doc.dirty
    finally:
        editor.close()


def test_large_rope_position_and_edits():
    original = "é\t界\r\n" * 200_000
    document = Document(original, line_ending="\r\n")
    start = document.line_start(100_000)
    assert document.byte_coordinates(start + 4) == (100_000, 7)
    assert document.byte_offset(100_000, 7) == start + 4
    document.begin(start)
    document.replace(start, start + 4, "edited")
    document.commit(start)
    assert document.line(100_000) == "edited"
    assert document.undo() == start
    assert document.text == original


def test_invalid_rope_range_leaves_text_unchanged():
    document = Document("abc")
    with pytest.raises(IndexError):
        document.rope.replace(5, 8, "x")
    assert document.text == "abc"


def test_failed_save_keeps_original_file_and_dirty_buffer(tmp_path, monkeypatch):
    path = tmp_path / "sample.txt"
    path.write_text("original\n")
    editor = Editor(Document.open(path))
    editor.feed("x")

    def failed_replace(source, target):
        raise OSError("cannot replace file")

    monkeypatch.setattr("os.replace", failed_replace)
    editor.execute("w")
    assert path.read_text() == "original\n"
    assert editor.document.dirty
    assert editor.status == "cannot replace file"
    assert list(tmp_path.iterdir()) == [path]


def test_recursive_macro_stops_and_leaves_the_editor_ready():
    editor = Editor(Document("abc"))
    for key in "qaqqa@aq@a":
        editor.feed(key)
    assert editor.status == "Macro nesting limit reached"
    assert editor.document.text == "abc"
    assert editor.view(0, 1)["recording"] == ""
    editor.feed("x")
    assert editor.document.text == "bc"


@pytest.mark.parametrize(("text", "cursor", "keys", "expected"), [
    ('call(")", old)', 4, "ci(new<Esc>", "call(new)"),
    ('call("é", value)', 7, 'di"', 'call("", value)'),
    ("outer((value))", 8, "d2i(", "outer()"),
    ("first() second()", 6, "ci(item<Esc>f(.", "first(item) second(item)"),
    ("call(\r\n    value\r\n)", 12, "di(", "call(\r\n)"),
    ('call(")", value)', 0, "%d%", "call"),
])
def test_delimiter_edits(text, cursor, keys, expected):
    editor = Editor(Document(text, path="example.py", line_ending="\r\n"))
    editor.cursor = cursor
    for key in KEYS.findall(keys):
        editor.feed(key)
    assert editor.document.text == expected


def test_delimiter_change_skips_unmatched_secondary_cursor():
    editor = Editor(Document("(old)\nplain"))
    for key in KEYS.findall("jQkci(new<Esc>"):
        editor.feed(key)
    assert editor.document.text == "(new)\nplain"
    editor.feed("u")
    assert editor.document.text == "(old)\nplain"


def test_python_auto_indent_copies_and_shifts_indent():
    editor = Editor(Document("def f():  # header", path="example.py"))
    for key in KEYS.findall('oreturn ":"<CR><C-d>f()<Esc>'):
        editor.feed(key)
    assert editor.document.text == 'def f():  # header\n    return ":"\nf()'
    editor.feed("u")
    assert editor.document.text == "def f():  # header"
    for key in KEYS.findall("o<CR><Esc>"):
        editor.feed(key)
    assert editor.document.text == "def f():  # header\n\n"


@pytest.mark.parametrize(("style", "unit", "label"), [
    ("3", "   ", "3 spaces"),
    ("t", "\t", "tabs"),
    ("0", "\t", "tabs"),
])
def test_indent_style_controls_tab_shifts_and_python_autoindent(style, unit, label):
    editor = Editor(Document("if ready:", path="example.py"))
    try:
        editor.execute("indent-style")
        assert editor.status == "Indent style: 4 spaces"
        for key in (*f":indent-style {style}", "<CR>"):
            editor.feed(key)
        assert editor.status == f"Indent style: {label}"
        assert editor.view(0, 1)["tab_width"] == 4
        assert not editor.document.dirty
        assert editor.document.undo_stack == []
        editor.execute("indent-style 17")
        assert editor.status.startswith("Usage: :indent-style")

        for key in ("A", "<CR>"):
            editor.feed(key)
        assert editor.document.line(1) == unit
        editor.feed("<Tab>")
        assert editor.document.line(1) == unit * 2
        editor.feed("<C-d>")
        assert editor.document.line(1) == unit
        editor.feed("<C-t>")
        for key in (*"pass", "<Esc>"):
            editor.feed(key)
        assert editor.document.line(1) == unit * 2 + "pass"
        for key in "<<":
            editor.feed(key)
        assert editor.document.line(1) == unit + "pass"
        for key in "V>":
            editor.feed(key)
        assert editor.document.line(1) == unit * 2 + "pass"
    finally:
        editor.close()


def test_line_comment_and_indent_are_undoable_and_preserve_yank():
    source = "    first\r\n\r\n        second"
    editor = Editor(Document(source, path="example.py", line_ending="\r\n"))
    for key in "yyVjjgc":
        editor.feed(key)
    assert editor.document.text == "    # first\r\n\r\n    #     second"
    for key in "Vjjgc":
        editor.feed(key)
    assert editor.document.text == source
    for key in "Vjj>":
        editor.feed(key)
    assert editor.document.text == "        first\r\n\r\n            second"
    editor.feed("u")
    assert editor.document.text == source
    assert editor.register.text == "    first\r\n"


def test_surround_and_block_comment():
    editor = Editor(Document("word", path="example.rs"))
    for key in "viwS)mr)]md]gCC":
        editor.feed(key)
    assert editor.document.text == "/* word */"
    for key in "gCC":
        editor.feed(key)
    assert editor.document.text == "word"
    editor.feed("u")
    assert editor.document.text == "/* word */"


def test_opt_in_auto_pairs_skip_closer_and_delete_empty_pair():
    editor = Editor(Document(), Config(auto_pairs=True))
    for key in KEYS.findall("i(]<BS>) [<BS>x<Esc>"):
        editor.feed(key)
    assert editor.document.text == "() x"
    editor.feed("u")
    assert editor.document.text == ""


@pytest.mark.parametrize(("platform", "wayland", "x11", "tools", "status"), [
    ("darwin", False, False, (), "Clipboard provider: pbcopy (copy), pbpaste (paste)"),
    ("linux", True, True, ("wl-copy", "wl-paste", "xclip"), "Clipboard provider: wl-copy (copy), wl-paste (paste)"),
    ("linux", False, True, ("xclip", "xsel"), "Clipboard provider: xclip"),
    ("linux", False, True, ("xsel",), "Clipboard provider: xsel"),
    ("linux", True, False, ("wl-copy",), "Clipboard provider: wl-copy (copy), unavailable (paste)"),
    ("linux", False, False, ("xclip",), "No system clipboard provider found"),
])
def test_show_clipboard_provider_does_not_access_the_clipboard(
    tmp_path, monkeypatch, platform, wayland, x11, tools, status,
):
    def unexpected_clipboard_access(*args, **kwargs):
        pytest.fail("Reporting the provider should not run a clipboard command")

    editor = Editor(root=tmp_path)
    try:
        monkeypatch.setattr("parabola.editing.sys", SimpleNamespace(platform=platform))
        monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0" if wayland else "")
        monkeypatch.setenv("DISPLAY", ":0" if x11 else "")
        monkeypatch.setattr("parabola.editing.which", lambda name: f"/usr/bin/{name}" if name in tools else None)
        monkeypatch.setattr("parabola.editing.subprocess.run", unexpected_clipboard_access)
        for key in (*":show-clipboard-provider", "<CR>"):
            editor.feed(key)
        assert editor.status == status
    finally:
        editor.close()


def test_show_clipboard_provider_reports_different_backends_used_for_copy_and_paste(tmp_path, monkeypatch):
    calls = []

    def run(command, *, input, **kwargs):
        calls.append((command, input))
        return SimpleNamespace(stdout=b"paste")

    editor = Editor(Document("X"), root=tmp_path)
    try:
        monkeypatch.setattr("parabola.editing.sys", SimpleNamespace(platform="linux"))
        monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.setattr("parabola.editing.which",
                            lambda name: f"/usr/bin/{name}" if name in {"wl-paste", "xclip"} else None)
        monkeypatch.setattr("parabola.editing.subprocess.run", run)

        editor.execute("show-clipboard-provider")
        assert editor.status == "Clipboard provider: xclip (copy), wl-paste (paste)"
        assert calls == []
        editor.execute("set-register + copy")
        for key in '"+p':
            editor.feed(key)
        assert calls == [
            (["/usr/bin/xclip", "-selection", "clipboard", "-in"], b"copy"),
            (["/usr/bin/wl-paste", "--no-newline"], None),
        ]
        assert editor.document.text == "Xpaste"
    finally:
        editor.close()


def test_clipboard_yank_and_put_preserve_unnamed_register(monkeypatch):
    writes = []

    def clipboard(text=None):
        if text is None:
            return "system\n"
        writes.append(text)

    monkeypatch.setattr("parabola.editor.clipboard_text", clipboard)
    editor = Editor(Document("saved\r\ncopy", line_ending="\r\n"))
    for key in 'yyj"+yy"+P':
        editor.feed(key)
    assert writes == ["copy\r\n"]
    assert editor.document.text == "saved\r\nsystem\r\ncopy"
    assert editor.register.text == "saved\r\n"


def test_clipboard_yank_active_copies_only_the_primary_range_and_keeps_all_ranges(monkeypatch):
    writes = []
    monkeypatch.setattr("parabola.editor.clipboard_text", writes.append)
    original = "saved\r\nalpha\r\nbravo\r\ncafé!"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in "yyj0viwgQj0viwgQj0viwo":
            editor.feed(key)
        before = editor.view(0, 4)
        for key in " Y":
            editor.feed(key)
        assert writes == ["café"]
        assert editor.register.text == "saved\r\n"
        assert editor.document.undo_stack == []
        after = editor.view(0, 4)
        for field in ("cursor", "selection", "marked_selections", "mode"):
            assert after[field] == before[field]

        for key in ("c", "X", "<Esc>"):
            editor.feed(key)
        assert editor.document.text == "saved\r\nX\r\nX\r\nX!"
        editor.feed("u")
        assert editor.document.text == original
    finally:
        editor.close()


@pytest.mark.parametrize(("keys", "copied"), [
    ("Vj", "ax\r\nby\r\n"),
    ("<C-v>jl", "ax\r\nby"),
])
def test_clipboard_yank_active_honors_linewise_and_blockwise_ranges(monkeypatch, keys, copied):
    writes = []
    monkeypatch.setattr("parabola.editor.clipboard_text", writes.append)
    editor = Editor(Document("marked\r\nax\r\nby", line_ending="\r\n"))
    try:
        for key in KEYS.findall("viwgQj0" + keys):
            editor.feed(key)
        before = editor.view(0, 3)
        for key in (*":yank-active-to-clipboard", "<CR>"):
            editor.feed(key)
        assert writes == [copied]
        after = editor.view(0, 3)
        assert after["selection"] == before["selection"]
        assert after["marked_selections"] == [[[0, 6]], [], []]
    finally:
        editor.close()


@pytest.mark.parametrize(("argument", "copied"), [
    (" ' | '", "alpha | bravo | café"),
    (" ''", "alphabravocafé"),
    ("", "alpha\r\nbravo\r\ncafé"),
])
def test_clipboard_yank_join_copies_visual_ranges_in_document_order(monkeypatch, argument, copied):
    writes = []
    monkeypatch.setattr("parabola.editor.clipboard_text", writes.append)
    original = "saved\r\nalpha\r\nbravo\r\ncafé!"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in "yy3j0viwgQk0viwgQk0viwo":
            editor.feed(key)
        before = editor.view(0, 4)
        for key in (*(":clipboard-yank-join" + argument), "<CR>"):
            editor.feed(key)
        assert writes == [copied]
        assert editor.register.text == "saved\r\n"
        assert editor.document.text == original
        assert editor.document.undo_stack == []
        after = editor.view(0, 4)
        for field in ("cursor", "selection", "marked_selections", "mode"):
            assert after[field] == before[field]
    finally:
        editor.close()


def test_clipboard_yank_join_keeps_internal_line_breaks_and_requires_one_separator(monkeypatch):
    writes = []
    monkeypatch.setattr("parabola.editor.clipboard_text", writes.append)
    editor = Editor(Document("one\r\ntwo\r\nskip\r\nthree!\r\nfour", line_ending="\r\n"))
    try:
        for key in "VjgQ4G0Vj":
            editor.feed(key)
        # The second linewise range spans the final two lines.
        editor.execute("clipboard-yank-join ' + '")
        assert writes == ["one\r\ntwo + three!\r\nfour"]
        editor.execute("clipboard-yank-join too many")
        assert editor.status == "Usage: :clipboard-yank-join [separator]"
        assert writes == ["one\r\ntwo + three!\r\nfour"]
    finally:
        editor.close()


def test_yank_join_writes_multiple_visual_ranges_as_one_register_fragment(monkeypatch):
    writes = []
    monkeypatch.setattr("parabola.editor.clipboard_text", writes.append)
    original = "saved\r\nalpha\r\nbeta\r\nskip\r\ngamma"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in '"ayy5G0VgQ2G0Vj':
            editor.feed(key)
        before = editor.view(0, 5)
        for key in (*":yank-join ' + '", "<CR>"):
            editor.feed(key)
        joined = "alpha\r\nbeta + gamma"
        assert editor.register.text == joined
        assert editor.register.kind == "v"
        assert editor.named_registers["a"].text == "saved\r\n"
        assert writes == []
        assert editor.document.text == original
        assert editor.document.undo_stack == []
        after = editor.view(0, 5)
        for field in ("cursor", "selection", "marked_selections", "mode"):
            assert after[field] == before[field]

        for key in ("<Esc>", "g", "g", "0", "P"):
            editor.feed(key)
        assert editor.document.text == joined + original
    finally:
        editor.close()


def test_literal_paste_has_its_own_undo_step_in_insert_mode():
    editor = Editor(Document(path="example.py", line_ending="\r\n"), Config(auto_pairs=True))
    editor.feed("i")
    editor.feed("x")
    editor.paste("\r\n\t(\x1b[Aé")
    editor.feed("z")
    editor.feed("<Esc>")
    assert editor.document.text == "x\r\n\t(\x1b[Aéz"
    editor.feed("u")
    assert editor.document.text == "x\r\n\t(\x1b[Aé"
    editor.feed("u")
    assert editor.document.text == "x"
    editor.feed(".")
    assert editor.document.text == "x\r\n\t(\x1b[Aézx"


def test_insert_checkpoint_stays_in_insert_and_undoes_each_side_separately():
    editor = Editor(Document("tail\nnext"))
    try:
        doc = editor.document
        for key in ("i", "<C-g>", "u", "a", "b", "<C-g>", "u"):
            editor.feed(key)
        assert editor.mode == "insert"
        assert doc.coordinates(editor.cursor) == (0, 2)
        assert doc.text == "abtail\nnext"
        assert len(doc.undo_stack) == 1

        for key in ("<C-g>", "u", "c", "d", "<Esc>"):
            editor.feed(key)
        assert len(doc.undo_stack) == 2
        for key in "j0.":
            editor.feed(key)
        assert doc.text == "abcdtail\nabcdnext"
        for expected in ("abcdtail\nnext", "abtail\nnext", "tail\nnext"):
            editor.feed("u")
            assert doc.text == expected
        for expected, column in (("abtail\nnext", 0), ("abcdtail\nnext", 2)):
            editor.feed("<C-r>")
            assert doc.text == expected
            assert doc.coordinates(editor.cursor) == (0, column)
    finally:
        editor.close()


@pytest.mark.parametrize(("start", "initial", "checkpoint", "finished"), [
    ("3i", "tail", "abtail", "abcdabcdabcdtail"),
    ("<C-v>jI", "alpha\nbravo", "abalpha\nbravo", "abcdalpha\nabcdbravo"),
    ("Qj0i", "alpha\nbravo", "abalpha\nabbravo", "abcdalpha\nabcdbravo"),
])
def test_insert_checkpoint_preserves_counts_and_multiple_insert_positions(start, initial, checkpoint, finished):
    editor = Editor(Document(initial))
    try:
        for key in KEYS.findall(start + "ab") + ["<C-g>", "u"]:
            editor.feed(key)
        assert editor.mode == "insert"
        assert editor.document.text == checkpoint
        for key in ("c", "d", "<Esc>"):
            editor.feed(key)
        assert editor.document.text == finished
        editor.feed("u")
        assert editor.document.text == checkpoint
        editor.feed("u")
        assert editor.document.text == initial
    finally:
        editor.close()


def test_insert_checkpoint_breaks_macro_playback_undo_group():
    editor = Editor(Document("left\nright"))
    try:
        for key in ("q", "a", "i", "a", "<C-g>", "u", "b", "<Esc>", "q", *"j0@a"):
            editor.feed(key)
        assert editor.document.text == "ableft\nabright"
        editor.feed("u")
        assert editor.document.text == "ableft\naright"
        editor.feed("u")
        assert editor.document.text == "ableft\nright"
    finally:
        editor.close()


def test_visual_paste_replaces_without_overwriting_the_register():
    editor = Editor(Document("first\nlast"))
    for key in "yyjV":
        editor.feed(key)
    editor.paste("new\nsecond")
    assert editor.document.text == "first\nnew\nsecond"
    assert editor.register.text == "first\n"
    editor.feed("u")
    assert editor.document.text == "first\nlast"


def test_visual_join_applies_to_active_and_marked_ranges_in_one_undo_step():
    original = "one\r\n  two\r\n-- keep --\r\nanother gap\r\n  three\r\n\t\r\n  four\r\nstay\r\n"
    joined = "one two\r\n-- keep --\r\nanother gap\r\n  three four\r\nstay\r\n"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in "yyVjgQ7G02lv2kJ":
            editor.feed(key)
        assert editor.document.text == joined
        state = editor.view(0, 6)
        assert state["mode"] == "normal"
        assert state["cursor"] == [3, 7]
        assert state["extra_cursors"] == [[0, 3]]
        assert state["marked_selections"] == []
        assert editor.register.text == "one\r\n"
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == original
        editor.feed("<C-r>")
        assert editor.document.text == joined
    finally:
        editor.close()


def test_visual_join_combines_overlapping_ranges_but_preserves_the_final_line_break():
    original = "a\n b\nc\n"
    editor = Editor(Document(original))
    try:
        # Mark two ranges sharing a boundary, including one that continues from
        # the last line of the active selection onto the following line.
        for key in "VjgQVgQggVjJ":
            editor.feed(key)
        assert editor.document.text == "a b c\n"
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == original
        for key in "GkVJ":
            editor.feed(key)
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_visual_join_can_select_inserted_spaces_independently():
    original = "α\r\n  beta\r\n\t\r\n  gamma\r\nleave\r\nend\r\noutside"
    joined = "α beta gamma\r\nleave end\r\noutside"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        for key in "V3jgQjVg ":
            editor.feed(key)
        assert editor.document.text == joined
        state = editor.view(0, 3)
        assert state["mode"] == "visual"
        assert state["selection"]["spans"] == [[1, 2], None, None]
        assert state["marked_selections"] == [[[6, 7]], [[5, 6]], []]
        assert len(editor.document.undo_stack) == 1
        editor.feed("<Esc>")
        editor.feed("u")
        assert editor.document.text == original
        editor.feed("<C-r>")
        assert editor.document.text == joined
    finally:
        editor.close()


def test_visual_join_strips_only_repeated_line_comment_leaders(tmp_path):
    path = tmp_path / "example.rs"
    original = "/// one\n  /// two\n   //! three\n    //! four\nkeep"
    path.write_text(original)
    editor = Editor(Document.open(path), Config(language_servers={"rust": ()}), enable_languages=True)
    try:
        for key in "V3jJ":
            editor.feed(key)
        assert editor.document.text == "/// one two //! three four\nkeep"
        editor.feed("u")
        assert editor.document.text == original
    finally:
        editor.close()


@pytest.mark.parametrize(("source", "keys", "text", "cursor"), [
    ("ábc", "2rX", "XXc", 1),
    ("abcd", "2r<CR>", "\ncd", 1),
    ("one\r\n  two\r\n   )", "3J", "one two)", 7),
    ("one two\nthree", "wD", "one \nthree", 3),
    ("one two\nthree", "wCnew<Esc>j0.", "one new\nnew", 10),
])
def test_normal_editing_commands(source, keys, text, cursor):
    editor = Editor(Document(source, line_ending="\r\n" if "\r\n" in source else "\n"))
    for key in KEYS.findall(keys):
        editor.feed(key)
    assert (editor.document.text, editor.cursor) == (text, cursor)


def test_reselect_tracks_rows_and_preserves_selection_direction():
    editor = Editor(Document("first\nsecond"))
    for key in KEYS.findall("jvlo<Esc>ggOnew<Esc>gv"):
        editor.feed(key)
    assert editor.mode == "visual"
    assert editor.document.coordinates(editor.cursor) == (2, 0)
    assert editor.document.coordinates(editor.visual_anchor) == (2, 1)


def test_named_register_append_black_hole_and_insert():
    editor = Editor(Document("alpha\r\nbeta\r\ngamma", line_ending="\r\n"))
    for key in KEYS.findall('"ayyj"Ayyj"_dd'):
        editor.feed(key)
    assert editor.register.text == "alpha\r\nbeta\r\n"
    for key in KEYS.findall('G"apGi<C-r>a<Esc>'):
        editor.feed(key)
    assert editor.document.text == "alpha\r\nbeta\r\nalpha\r\nalpha\r\nbeta\r\nbeta"


def test_clear_register_removes_named_text_and_macro_without_touching_other_registers(monkeypatch):
    writes = []
    monkeypatch.setattr("parabola.editor.clipboard_text", writes.append)
    editor = Editor(Document("alpha\nbravo"))
    try:
        for key in 'qa0qqb0q"ayyj"byy':
            editor.feed(key)
        for key in (*":clear-register 'A'", "<CR>"):
            editor.feed(key)
        assert editor.status == "Register A cleared"
        assert set(editor.named_registers) == {"b"}
        assert set(editor.macros) == {"b"}
        assert editor.register.text == editor.named_registers["b"].text == "bravo\n"
        assert writes == []
        for key in "@a":
            editor.feed(key)
        assert editor.status == "Macro @a is empty"
        editor.execute("clear-register b extra")
        assert editor.status.startswith("Usage: :clear-register")
        assert editor.named_registers["b"].text == "bravo\n"
    finally:
        editor.close()


def test_clear_register_can_clear_search_clipboard_and_all_registers(monkeypatch):
    writes = []
    monkeypatch.setattr("parabola.editor.clipboard_text", writes.append)
    editor = Editor(Document("alpha\nbravo"))
    try:
        for key in KEYS.findall('"ayyqa0q/bravo<CR>'):
            editor.feed(key)
        editor.execute("clear-register +")
        assert writes == [""]
        assert editor.register.text == "alpha\n"
        assert editor.search_pattern == "bravo"
        editor.execute("clear-register /")
        assert editor.search_pattern == ""
        for key in KEYS.findall("/alpha<CR>"):
            editor.feed(key)

        editor.execute("clear-register")
        assert editor.status == "All registers cleared"
        assert writes == ["", ""]
        assert editor.register.text is None
        assert editor.search_pattern == ""
        assert not editor.named_registers and not editor.macros
        assert editor.document.text == "alpha\nbravo"
    finally:
        editor.close()


def test_clear_register_still_clears_editor_registers_without_a_clipboard_provider(monkeypatch):
    def unavailable(text):
        assert text == ""
        raise ValueError("No system clipboard provider found")

    monkeypatch.setattr("parabola.editor.clipboard_text", unavailable)
    editor = Editor(Document("alpha"))
    try:
        for key in '"ayy':
            editor.feed(key)
        editor.execute("clear-register")
        assert editor.status == "Editor registers cleared; No system clipboard provider found"
        assert editor.register.text is None and not editor.named_registers
    finally:
        editor.close()


def test_clear_unnamed_register_clears_saved_caret_yanks_in_panes_and_jumps():
    editor = Editor(Document("alpha\nbravo"))
    try:
        for key in ("Q", "j", "x", "<C-s>", "<C-l>"):
            editor.feed(key)
        assert editor.register.text == "a\nb\n"
        editor.execute("vsplit")
        editor.execute('clear-register "')
        assert editor.register.text is None
        for key in ("<C-w>", "h", "g", "Q"):
            editor.feed(key)
        assert editor.extra_cursors
        editor.feed("<C-l>")
        assert editor.register.text is None

        editor.feed("<C-o>")
        assert editor.extra_cursors
        editor.feed("<C-l>")
        assert editor.register.text is None
        assert editor.document.text == "lpha\nravo"
    finally:
        editor.close()


def test_set_register_keeps_literal_text_and_appends_with_an_uppercase_name():
    original = "alpha\r\nbravo"
    editor = Editor(Document(original, line_ending="\r\n"))
    try:
        payload = r'--literal  "quoted" \path' + "  "
        for key in (*f"yy:set-register 'a' {payload}", "<CR>"):
            editor.feed(key)
        assert editor.status == "Register a set"
        assert editor.named_registers["a"].text == payload
        assert editor.named_registers["a"].kind == "v"
        assert editor.register.text == "alpha\r\n"
        assert editor.document.text == original
        assert editor.document.undo_stack == []

        editor.execute("set-register A end")
        for key in 'G0"aP':
            editor.feed(key)
        assert editor.document.text == f"alpha\r\n{payload}endbravo"
        assert editor.register.text == "alpha\r\n"
    finally:
        editor.close()


def test_set_register_supports_unnamed_search_and_clipboard_destinations(monkeypatch):
    writes = []
    monkeypatch.setattr("parabola.editor.clipboard_text", writes.append)
    editor = Editor(Document("alpha\r\nbravo", line_ending="\r\n"))
    try:
        editor.execute('set-register " first\nsecond')
        assert editor.register.text == "first\r\nsecond"
        assert editor.register.kind == "v"
        editor.execute(r"set-register / br\w+")
        editor.feed("n")
        assert editor.document.coordinates(editor.cursor) == (1, 0)
        editor.execute('set-register + "clipboard text"')
        assert writes == ['"clipboard text"']
        editor.execute("set-register _ ignored")
        assert editor.register.text == "first\r\nsecond"

        editor.execute("set-register a")
        assert editor.status == "Usage: :set-register <register> <text>"
        editor.execute("set-register aa ignored")
        assert editor.status == "Invalid register aa"
        assert editor.named_registers == {}
        assert editor.document.text == "alpha\r\nbravo"
    finally:
        editor.close()


@pytest.mark.parametrize(("header", "keys", "body"), [
    ("def f(", 'oarg,<CR>):  # header<CR>pass<Esc>', "def f(\n    arg,\n):  # header\n    pass"),
    ("call(arg,", "onext_arg<Esc>", "call(arg,\n     next_arg"),
    ("data = {", 'o"a": [<CR>1,<CR>]<CR>}<Esc>', 'data = {\n    "a": [\n        1,\n    ]\n}'),
    ("call()", "f(a<CR>arg<Esc>", "call(\n    arg\n)"),
])
def test_python_indentation_follows_multiline_statements(header, keys, body):
    editor = Editor(Document(header, path="example.py"))
    for key in KEYS.findall(keys):
        editor.feed(key)
    assert editor.document.text == body
    editor.feed("u")
    assert editor.document.text == header


def test_substitution_visual_range_and_captures():
    editor = Editor(Document("a/1 a/2\r\na/3\r\na/4", line_ending="\r\n"))
    for key in KEYS.findall(r"Vj:s/a\/(\d)/[\1:&]/g<CR>"):
        editor.feed(key)
    assert editor.document.text == "[1:a/1] [2:a/2]\r\n[3:a/3]\r\na/4"
    editor.feed("u")
    assert editor.document.text == "a/1 a/2\r\na/3\r\na/4"


def test_confirmed_substitutions_commit_together():
    editor = Editor(Document("one one\none one"))
    editor.execute("%s/one/two/gc")
    assert "Replace 'one' with 'two'" in editor.status
    for key in "nyl":
        editor.feed(key)
    assert editor.document.text == "one two\ntwo one"
    editor.feed("u")
    assert editor.document.text == "one one\none one"
    editor.execute(r"%s/(one)/\2/g")
    assert editor.document.text == "one one\none one"
    assert "group" in editor.status


def test_python_motions_follow_live_definitions_and_record_a_jump(tmp_path):
    path = tmp_path / "example.py"
    path.write_bytes("prefix = '界'\r\n@cached\r\ndef café():\r\n    pass\r\n".encode())
    editor = Editor(Document.open(path))
    for key in "]f":
        editor.feed(key)
    assert editor.document.coordinates(editor.cursor) == (1, 0)
    editor.feed("<C-o>")
    assert editor.cursor == 0
    for key in "Go":
        editor.feed(key)
    editor.feed("<C-d>")
    editor.paste("def test_new():\n    pass")
    editor.feed("<Esc>")
    for key in "gg]T":
        editor.feed(key)
    assert editor.document.line(editor.document.coordinates(editor.cursor)[0]) == "def test_new():"
    assert b"test_new" not in path.read_bytes()


@pytest.mark.parametrize(("filename", "before", "added", "comments"), [
    (
        "comments.py", 'value = "界 # ignored"\n# saved\n',
        '# café\n# next\nname = "界 # ignored" # inline', ("# saved", "# café", "# next", "# inline"),
    ),
    (
        "comments.rs", 'const S: &str = "界 // ignored";\n// saved\n',
        '// café\n// next\nfn live() { /* block */ }', ("// saved", "// café", "// next", "/* block */"),
    ),
    (
        "comments.html", '<main>界&lt;!-- ignored --&gt;</main>\n<!-- saved -->\n',
        '<!-- café -->\n<!-- next -->\n<section>界<!-- inline --></section>',
        ("<!-- saved -->", "<!-- café -->", "<!-- next -->", "<!-- inline -->"),
    ),
])
def test_comment_motions_visit_individual_comments_in_the_unsaved_parse(tmp_path, filename, before, added, comments):
    path = tmp_path / filename
    path.write_text(before)
    editor = Editor(Document.open(path))
    try:
        for key in "];":
            editor.feed(key)
        assert editor.cursor == before.index(comments[0])
        editor.feed("o")
        editor.paste(added)
        editor.feed("<Esc>")
        text = editor.document.text
        for key in "gg02];":
            editor.feed(key)
        assert editor.cursor == text.index(comments[1])
        for comment in comments[2:]:
            for key in "];":
                editor.feed(key)
            assert editor.cursor == text.index(comment)
        for key in "];":
            editor.feed(key)
        assert editor.cursor == text.index(comments[-1])
        assert editor.status == "No next comment"
        for key in "2[;":
            editor.feed(key)
        assert editor.cursor == text.index(comments[1])
        editor.feed("<C-o>")
        assert editor.cursor == text.index(comments[-1])

        for key in "v[;":
            editor.feed(key)
        assert editor.mode == "visual"
        assert editor.visual_anchor == text.index(comments[-1])
        assert editor.cursor == text.index(comments[2])
        assert path.read_text() == before
    finally:
        editor.close()


def test_xml_element_motions_visit_nested_and_self_closing_elements(tmp_path):
    path = tmp_path / "nested.xml"
    text = '<?xml version="1.0"?>\r\n<root>é <outer><!-- <fake/> --><![CDATA[<fake/>]]><inner/><末/></outer><tail/></root>'
    path.write_bytes(text.encode())
    editor = Editor(Document.open(path))
    try:
        for tag in ("<root>", "<outer>", "<inner/>", "<末/>", "<tail/>"):
            editor.feed("]")
            editor.feed("x")
            assert editor.cursor == text.index(tag)

        for key in "]x":
            editor.feed(key)
        assert editor.cursor == text.index("<tail/>")
        assert editor.status == "No next XML element"
        for key in "2[x":
            editor.feed(key)
        assert editor.cursor == text.index("<inner/>")
        editor.feed("<C-o>")
        assert editor.cursor == text.index("<tail/>")
    finally:
        editor.close()


def test_xml_element_motion_uses_unsaved_elements_and_extends_visual_selection(tmp_path):
    path = tmp_path / "live.xml"
    original = "<root><existing/></root>"
    path.write_text(original)
    editor = Editor(Document.open(path))
    try:
        for key in "]x":
            editor.feed(key)
        assert editor.cursor == original.index("<existing/>")
        editor.feed("i")
        editor.paste("<branch>é<leaf/></branch>")
        editor.feed("<Esc>")

        for key in "0lv2]x":
            editor.feed(key)
        assert editor.mode == "visual"
        assert editor.visual_anchor == 1
        assert editor.cursor == editor.document.text.index("<leaf/>")
        editor.feed("y")
        assert editor.register.text == "root><branch>é<"
        editor.feed("u")
        assert editor.document.text == path.read_text() == original
        for key in "0]x":
            editor.feed(key)
        assert editor.cursor == original.index("<existing/>")
    finally:
        editor.close()


def test_xml_element_motions_include_html_script_style_and_void_elements(tmp_path):
    text = '<!doctype html>\n<main><section><script>"<fake>"</script><style></style><p>text</p></section><br></main>'
    editor = Editor(Document(text, path=tmp_path / "nested.html"))
    try:
        for key in "3]x":
            editor.feed(key)
        assert editor.cursor == text.index("<script>")
        for tag in ("<style>", "<p>", "<br>"):
            for key in "]x":
                editor.feed(key)
            assert editor.cursor == text.index(tag)
        for key in "4[x":
            editor.feed(key)
        assert editor.cursor == text.index("<section>")
    finally:
        editor.close()


def test_xml_element_text_objects_select_nested_contents_and_enclosing_tags(tmp_path):
    original = "<root>pré<group>\r\n  <item>é &amp; text</item>\r\n</group><tail/></root>"
    editor = Editor(Document(original, path=tmp_path / "objects.xml", line_ending="\r\n"))
    try:
        editor.cursor = original.index("&amp;")
        for key in "yix":
            editor.feed(key)
        assert editor.register.text == "é &amp; text"
        for key in "2yax":
            editor.feed(key)
        assert editor.register.text == "<group>\r\n  <item>é &amp; text</item>\r\n</group>"
        assert not editor.register.linewise

        editor.cursor = original.index("<item>")
        for key in ("c", "i", "x", "X", "<Esc>"):
            editor.feed(key)
        assert editor.document.text == original.replace("é &amp; text", "X")
        editor.feed("u")
        assert editor.document.text == original
        editor.cursor = original.index("<tail/>")
        for key in "dax":
            editor.feed(key)
        assert editor.document.text == original.replace("<tail/>", "")
    finally:
        editor.close()


def test_html_element_text_objects_support_visual_selection_and_empty_paired_tags(tmp_path):
    original = "<main><section>lead<b>value</b>end</section><script></script><br></main>"
    editor = Editor(Document(original, path=tmp_path / "objects.html"))
    try:
        editor.cursor = original.index("value") + 2
        for key in "vix":
            editor.feed(key)
        assert editor.mode == "visual"
        assert editor.view(0, 1)["selection"]["spans"] == [[original.index("value"), original.index("</b>")]]
        editor.feed("y")
        assert editor.register.text == "value"

        editor.cursor = original.index("<script>")
        for key in ("c", "i", "x", "X", "<Esc>"):
            editor.feed(key)
        updated = original.replace("<script>", "<script>X")
        assert editor.document.text == updated
        editor.cursor = updated.index("<br>")
        for key in "dix":
            editor.feed(key)
        assert editor.status == "No matching XML element text object"
        assert editor.document.text == updated
        for key in "dax":
            editor.feed(key)
        assert editor.document.text == updated.replace("<br>", "")
    finally:
        editor.close()


def test_python_function_and_argument_text_objects(tmp_path):
    editor = Editor(Document("@cached\ndef café():\n    return run(é, key=True)\n\nend = 1",
                             path=tmp_path / "example.py"))
    editor.cursor = editor.document.text.index("key=True")
    for key in "daa":
        editor.feed(key)
    assert "run(é)" in editor.document.text
    for key in "yif":
        editor.feed(key)
    assert editor.register.text == "return run(é)"
    for key in "daf":
        editor.feed(key)
    assert editor.document.text == "\nend = 1"
    assert editor.register.linewise
    assert editor.register.text.startswith("@cached\n")
    editor.feed("u")
    assert "def café():" in editor.document.text


def test_rust_motions_and_objects_follow_unsaved_functions(tmp_path):
    path = tmp_path / "example.rs"
    original = b"// keep\r\nfn first(value: u32) { use_value(value); }\r\n"
    path.write_bytes(original)
    editor = Editor(Document.open(path))
    try:
        for key in "]f":
            editor.feed(key)
        assert editor.document.coordinates(editor.cursor) == (1, 0)
        for key in "Go":
            editor.feed(key)
        editor.paste("#[inline]\nfn café(é: u32, wide: u32) {\n    use_value(é, wide);\n}")
        editor.feed("<Esc>")
        for key in "gg02]f":
            editor.feed(key)
        assert editor.document.coordinates(editor.cursor) == (2, 0)
        for key in "]a]a[a":
            editor.feed(key)
        assert editor.cursor == editor.document.text.index("é: u32")
        for key in "]ayia":
            editor.feed(key)
        assert editor.register.text == "wide: u32"
        for key in "daa":
            editor.feed(key)
        assert editor.document.line(3) == "fn café(é: u32) {"
        editor.feed("u")
        assert editor.document.line(3) == "fn café(é: u32, wide: u32) {"
        for key in "[fyif":
            editor.feed(key)
        assert editor.register.text == "use_value(é, wide);"
        for key in "daf":
            editor.feed(key)
        assert editor.register.text.startswith("#[inline]\r\nfn café(")
        assert editor.document.text == original.decode().removesuffix("\r\n")
        assert path.read_bytes() == original
    finally:
        editor.close()


def test_rust_test_motions_and_objects_follow_unsaved_attributes(tmp_path):
    path = tmp_path / "tests.rs"
    original = b"fn test_helper() {}\r\n#[test]\r\nfn saved_test() {}\r\n"
    path.write_bytes(original)
    test_item = '#[test]\n// Panics on purpose\n#[should_panic]\nfn café() {\n    panic!("café");\n}'
    editor = Editor(Document.open(path))
    try:
        def feed(keys):
            for key in keys:
                editor.feed(key)

        feed("]T")
        assert editor.document.coordinates(editor.cursor) == (1, 0)
        feed("Go")
        editor.paste(
            "fn between() {}\n" + test_item + "\n"
            "#[test]\nfn next_test() { assert!(true); }\n"
            "#[test]\nconst NOT_A_FUNCTION: () = ();\nfn ordinary() {}"
        )
        editor.feed("<Esc>")
        feed("gg02]T")
        assert editor.document.coordinates(editor.cursor) == (4, 0)
        feed("yiT")
        assert editor.register.text == 'panic!("café");'
        feed("yaT")
        assert editor.register.text == test_item.replace("\n", "\r\n") + "\r\n"
        feed("]T")
        following = editor.cursor
        assert editor.document.coordinates(following) == (10, 0)
        feed("]T")
        assert editor.cursor == following
        assert editor.status == "No next test"
        feed("[T")
        assert editor.document.coordinates(editor.cursor) == (4, 0)
        feed("ciT")
        editor.paste("panic!();")
        editor.feed("<Esc>")
        assert 'fn café() {\r\n    panic!();\r\n}' in editor.document.text
        editor.feed("u")
        assert test_item.replace("\n", "\r\n") in editor.document.text
        assert path.read_bytes() == original
    finally:
        editor.close()


@pytest.mark.parametrize("prefix", ["//", "///"])
def test_rust_comment_objects_follow_unsaved_line_and_block_comments(tmp_path, prefix):
    path = tmp_path / "comments.rs"
    original = b"// example\r\nfn keep() {}\r\n"
    path.write_bytes(original)
    editor = Editor(Document.open(path))
    try:
        def feed(keys):
            for key in keys:
                editor.feed(key)

        feed("yic")
        assert editor.register.text == "// example"
        feed("Go")
        editor.paste(f"{prefix} café\n{prefix} second\nfn work() {{ /* outer\n    /* nested */ tail */ }}")
        editor.feed("<Esc>")
        live = editor.document.text
        editor.cursor = live.index("second")
        feed("yic")
        assert editor.register.text == f"{prefix} second"
        feed("yac")
        assert editor.register.text == f"{prefix} café\r\n{prefix} second"
        editor.cursor = live.index("second")
        feed("dic")
        assert editor.document.text == live.replace(f"{prefix} second\r\n", "\r\n")
        editor.feed("u")
        assert editor.document.text == live

        block = "/* outer\r\n    /* nested */ tail */"
        for object_keys in ("ic", "ac"):
            editor.cursor = live.index("nested")
            feed("v" + object_keys)
            assert editor.document.rope.slice(*editor._code_action_bounds()) == block
            editor.feed("<Esc>")
        editor.cursor = live.index("nested")
        feed("dac")
        assert editor.document.text == live.replace(block, "")
        editor.feed("u")
        assert editor.document.text == live
        assert path.read_bytes() == original
    finally:
        editor.close()


def test_rust_entry_motions_and_objects_follow_unsaved_array_edits(tmp_path):
    path = tmp_path / "entries.rs"
    original = b"fn sample() { let values = [10, 30]; }\r\n"
    path.write_bytes(original)
    editor = Editor(Document.open(path))
    try:
        def feed(keys):
            for key in keys:
                editor.feed(key)

        editor.cursor = editor.document.text.index("10")
        feed("yie")
        assert editor.register.text == "10"
        editor.cursor = editor.document.text.index("30")
        feed("ciw")
        editor.paste('/* not an entry */\n    amount("café"), 30')
        editor.feed("<Esc>")
        live = editor.document.text
        editor.cursor = live.index("10")
        feed("]e")
        assert editor.cursor == live.index("amount")
        feed("yie")
        assert editor.register.text == 'amount("café")'
        feed("yae")
        assert editor.register.text == 'amount("café")'
        feed("]e")
        assert editor.cursor == live.index("30")
        feed("[e")
        assert editor.cursor == live.index("amount")
        feed("cie")
        editor.paste("20")
        editor.feed("<Esc>")
        assert editor.document.text == live.replace('amount("café")', "20")
        editor.feed("u")
        assert editor.document.text == live
        assert path.read_bytes() == original
    finally:
        editor.close()


def test_rust_entry_objects_cover_unsaved_tuple_macro_and_field_captures(tmp_path):
    path = tmp_path / "shapes.rs"
    original = b"// collection entries\n"
    path.write_bytes(original)
    editor = Editor(Document.open(path))
    try:
        editor.feed("o")
        editor.paste(
            'struct Pair { pub first: u32, second: bool }\n'
            'enum Mode { Off, On(u32) }\n'
            'fn sample() {\n'
            '    let (left, right) = (one, two);\n'
            '    let _ = vec!["café", 8];\n'
            '    let _ = other![99, 100];\n'
            '    let _ = Pair { first: compute(1), second };\n'
            '}'
        )
        editor.feed("<Esc>")
        live = editor.document.text
        cases = [
            ("left", "left", "left"),
            ("one,", "one", "one"),
            ("café", '"café"', '"café"'),
            ("On(u32)", "On(u32)", "On(u32)"),
            ("first: u32", "first", "pub first: u32"),
            ("compute(1)", "compute(1)", "first: compute(1)"),
            ("second }", "second", "second"),
        ]
        for target, inner, outer in cases:
            editor.cursor = live.index(target)
            for key in "yie":
                editor.feed(key)
            assert editor.register.text == inner
            editor.cursor = live.index(target)
            for key in "yae":
                editor.feed(key)
            assert editor.register.text == outer
        editor.cursor = live.index("8];")
        for key in "]e":
            editor.feed(key)
        assert editor.cursor == live.index("first: compute")
        assert path.read_bytes() == original
    finally:
        editor.close()


def test_rust_text_objects_keep_function_braces_and_include_block_arguments(tmp_path):
    text = (
        "fn outer() { apply({ inner() }, /* keep */ last); }\n"
        "fn closure() { let f = |x, y| x + y; }\n"
        "trait Runner { fn run<T>(&self, item: T); }"
    )
    editor = Editor(Document(text, path=tmp_path / "main.rs"))
    try:
        editor.cursor = editor.document.text.index("apply(")
        for key in "]ayia":
            editor.feed(key)
        assert editor.register.text == "{ inner() }"
        for key in "]a":
            editor.feed(key)
        assert editor.cursor == editor.document.text.index("last")
        for key in (*"cif", *"changed();", "<Esc>"):
            editor.feed(key)
        assert editor.document.line(0) == "fn outer() { changed(); }"
        editor.feed("u")
        assert editor.document.text == text
        editor.cursor = editor.document.text.index("x + y")
        for key in "yif":
            editor.feed(key)
        assert editor.register.text == "x + y"
        for key in "]fyaf":
            editor.feed(key)
        assert editor.register.text == "fn run<T>(&self, item: T);"
        for key in "]ayia":
            editor.feed(key)
        assert editor.register.text == "T"
        for key in "]ayia":
            editor.feed(key)
        assert editor.register.text == "&self"
    finally:
        editor.close()


def test_rust_parameter_commands_follow_unsaved_struct_initializer_fields(tmp_path):
    path = tmp_path / "initializer.rs"
    original = b"fn build() { let _ = Pair { first: 10, old }; }\r\n"
    path.write_bytes(original)
    editor = Editor(Document.open(path))
    try:
        def feed(keys):
            for key in keys:
                editor.feed(key)

        feed("]a")
        assert editor.cursor == editor.document.text.index("first")
        feed("]aciw")
        editor.paste('/* skip */ second,\n    third: "café", ..base')
        editor.feed("<Esc>")
        live = editor.document.text

        editor.cursor = live.index("first")
        feed("]a")
        assert editor.cursor == live.index("second")
        feed("2]a")
        assert editor.cursor == live.index("..base")
        feed("[a")
        assert editor.cursor == live.index("third")
        feed("yia")
        assert editor.register.text == 'third: "café"'
        feed("yaa")
        assert editor.register.text == 'third: "café", '
        feed("daa")
        assert editor.document.text == live.replace('third: "café", ', "")
        editor.feed("u")
        assert editor.document.text == live
        assert path.read_bytes() == original
    finally:
        editor.close()


def test_rust_type_motions_and_objects_follow_unsaved_items(tmp_path):
    path = tmp_path / "types.rs"
    original = b"// declarations\r\nstruct Unit;\r\n"
    path.write_bytes(original)
    items = [
        ("#[repr(C)]\nstruct Café {\n    value: u32,\n}", "value: u32,"),
        ("enum Mode { On, Off }", "On, Off"),
        ("union Bits { raw: u32 }", "raw: u32"),
        ("trait Runner { fn run(&self); }", "fn run(&self);"),
        ("impl Runner for Café { fn run(&self) {} }", "fn run(&self) {}"),
    ]
    editor = Editor(Document.open(path))
    try:
        def feed(keys):
            for key in keys:
                editor.feed(key)

        feed("]t")
        assert editor.document.coordinates(editor.cursor) == (1, 0)
        feed("yit")
        assert editor.register.text is None
        feed("yat")
        assert editor.register.text == "struct Unit;\r\n"
        feed("Go")
        editor.paste("\n".join(declaration for declaration, _ in items))
        editor.feed("<Esc>")

        feed("gg0]t")
        for declaration, body in items:
            feed("]t")
            assert editor.document.line(editor.document.coordinates(editor.cursor)[0]) == declaration.splitlines()[0]
            feed("yit")
            assert editor.register.text == body
            feed("yat")
            assert editor.register.text == declaration.replace("\n", "\r\n") + "\r\n"
        for declaration, _ in reversed(items):
            feed("[t")
            assert editor.document.line(editor.document.coordinates(editor.cursor)[0]) == declaration.splitlines()[0]
        assert path.read_bytes() == original
    finally:
        editor.close()


@pytest.mark.parametrize(("original", "replacement", "expected"), [
    ("struct Pair(i32, bool);", "u8", "struct Pair(u8);"),
    ("struct Empty {}", "value: u8", "struct Empty {value: u8}"),
])
def test_rust_change_inner_type_preserves_delimiters(tmp_path, original, replacement, expected):
    editor = Editor(Document(original, path=tmp_path / "types.rs"))
    try:
        for key in "cit":
            editor.feed(key)
        assert editor.mode == "insert"
        editor.paste(replacement)
        editor.feed("<Esc>")
        assert editor.document.text == expected
        editor.feed("u")
        assert editor.document.text == original
    finally:
        editor.close()


def test_python_node_selection_expands_shrinks_and_selects_siblings(tmp_path):
    editor = Editor(Document("result = fn(alpha, béta)", path=tmp_path / "example.py"))
    editor.cursor = editor.document.text.index("alpha") + 1
    for key in "mo":
        editor.feed(key)
    assert editor.document.rope.slice(*editor._code_action_bounds()) == "alpha"
    for key in "mo":
        editor.feed(key)
    assert editor.document.rope.slice(*editor._code_action_bounds()) == "(alpha, béta)"
    for key in "mi":
        editor.feed(key)
    assert editor.document.rope.slice(*editor._code_action_bounds()) == "alpha"
    for key in "m]y":
        editor.feed(key)
    assert editor.register.text == "béta"


@pytest.mark.parametrize(("filename", "original"), [
    ("example.py", "result = fn(alpha, old)\r\n"),
    ("main.rs", "fn main() { call(alpha, old); }\r\n"),
])
@pytest.mark.parametrize("keys", [
    pytest.param("momI", id="children"),
    pytest.param("m]mA", id="siblings"),
])
def test_select_related_syntax_nodes_uses_live_arguments_and_edits_them_independently(
    tmp_path, filename, original, keys,
):
    editor = Editor(Document(original, path=tmp_path / filename, line_ending="\r\n"))
    try:
        editor.cursor = original.index("old")
        for key in (*"mo", "<Esc>", *"ciw"):
            editor.feed(key)
        editor.paste("béta, nested(3)")
        editor.feed("<Esc>")
        updated = original.replace("old", "béta, nested(3)")
        editor.cursor = updated.index("alpha") + 1
        for key in "momI":
            editor.feed(key)
        assert editor.document.rope.slice(*editor._code_action_bounds()) == "alpha"
        assert editor.view(0, 2)["marked_selections"] == []

        for key in keys:
            editor.feed(key)
        state = editor.view(0, 2)
        assert state["mode"] == "visual"
        assert state["selection"]["spans"] == [[updated.index("alpha"), updated.index("alpha") + 5], None]
        assert [[updated[start:end] for start, end in spans] for spans in state["marked_selections"]] == [
            ["béta", "nested(3)"], [],
        ]
        assert editor.document.text == updated
        assert len(editor.document.undo_stack) == 1

        for key in ("c", "X", "<Esc>"):
            editor.feed(key)
        assert editor.document.text == original.replace("alpha, old", "X, X, X")
        assert len(editor.document.undo_stack) == 2
        editor.feed("u")
        assert editor.document.text == updated
    finally:
        editor.close()


def test_select_syntax_siblings_combines_duplicate_groups_and_keeps_the_active_direction(tmp_path):
    original = "f(a1, b1, c1)\nf(a2, b2)"
    editor = Editor(Document(original, path=tmp_path / "example.py"))
    try:
        for key in "2lviwgQj02lviwgQ06lviwomA":
            editor.feed(key)
        state = editor.view(0, 2)
        assert state["mode"] == "visual"
        assert state["selection"]["spans"] == [None, [2, 4]]
        assert state["selection"]["anchor"] == [1, 3]
        assert state["cursor"] == [1, 2]
        assert state["marked_selections"] == [[[2, 4], [6, 8], [10, 12]], [[6, 8]]]
        for key in "g;":
            editor.feed(key)
        assert editor.view(0, 2)["extra_cursors"] == [[0, 3], [0, 7], [0, 11], [1, 6]]
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


@pytest.mark.parametrize(("original", "cursor", "spans", "marks"), [
    pytest.param("alpha\nbeta", 1, [[0, 5], None], [[], [[0, 4]]], id="single-child-wrappers"),
    pytest.param("f(only)\nf(other)", 3, [[2, 6], None], [], id="nearest-parent-with-punctuation"),
    pytest.param("f(left, right)", 6, [[2, 6]], [[[8, 13]]], id="from-delimiter"),
])
def test_select_syntax_siblings_uses_the_nearest_branching_parent(tmp_path, original, cursor, spans, marks):
    editor = Editor(Document(original, path=tmp_path / "example.py"))
    try:
        editor.cursor = cursor
        for key in "mA":
            editor.feed(key)
        state = editor.view(0, editor.document.line_count)
        assert state["mode"] == "visual"
        assert state["selection"]["spans"] == spans
        assert state["marked_selections"] == marks
        assert editor.document.text == original
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_select_syntax_siblings_keeps_the_range_when_no_parent_branches(tmp_path):
    editor = Editor(Document("only", path=tmp_path / "example.py"))
    try:
        for key in "viw":
            editor.feed(key)
        before = editor.view(0, 1)
        for key in "mA":
            editor.feed(key)
        state = editor.view(0, 1)
        assert state["mode"] == "visual"
        assert state["selection"] == before["selection"]
        assert state["cursor"] == before["cursor"]
        assert state["marked_selections"] == []
        assert state["status"] == "No named syntax siblings"
    finally:
        editor.close()


def test_select_syntax_children_transforms_marked_nodes_in_their_original_direction(tmp_path):
    original = "f(a1, b1)\nf(a2, b2)"
    editor = Editor(Document(original, path=tmp_path / "example.py"))
    try:
        for key in "2lmomoogQj02lmomomI":
            editor.feed(key)
        state = editor.view(0, 2)
        assert state["selection"]["spans"] == [None, [2, 4]]
        assert state["marked_selections"] == [[[2, 4], [6, 8]], [[6, 8]]]
        assert editor.document.text == original
        assert editor.document.undo_stack == []
        for key in "g;":
            editor.feed(key)
        state = editor.view(0, 2)
        assert state["cursor"] == [1, 3]
        assert state["extra_cursors"] == [[0, 2], [0, 6], [1, 7]]
    finally:
        editor.close()


def test_select_syntax_children_clips_the_synthetic_markdown_newline(tmp_path):
    original = "- café\r\n- tea"
    editor = Editor(Document(original, path=tmp_path / "notes.md", line_ending="\r\n"))
    try:
        for key in "VmomI":
            editor.feed(key)
        state = editor.view(0, 2)
        assert state["selection"]["spans"] == [[0, 7], None]
        assert state["marked_selections"] == [[], [[0, 5]]]
        editor.feed("y")
        assert editor.register.text == "- café\r\n\r\n- tea"
        assert editor.document.text == original
    finally:
        editor.close()


@pytest.mark.parametrize(("filename", "original"), [
    ("example.py", "result = outer(inner(old), tail)\r\n"),
    ("main.rs", "fn main() { outer(inner(old), tail); }\r\n"),
])
def test_parent_node_motions_follow_nested_unsaved_edits(tmp_path, filename, original):
    editor = Editor(Document(original, path=tmp_path / filename, line_ending="\r\n"))
    try:
        def feed(keys):
            for key in keys:
                editor.feed(key)

        editor.cursor = original.index("old")
        feed(("m", "o", "<Esc>", "c", "i", "w"))
        editor.paste("nested(éclair)")
        editor.feed("<Esc>")
        updated = original.replace("old", "nested(éclair)")
        doc = editor.document
        history = doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        first = updated.index("éclair")
        origin = first + 2
        after = first + len("éclair")

        editor.cursor = origin
        for target in (first, first - 1, updated.index("nested"), updated.index("(nested")):
            feed("mb")
            assert editor.mode == "normal"
            assert editor.cursor == target
        editor.cursor = origin
        feed("3mb")
        assert editor.cursor == updated.index("nested")

        editor.cursor = origin
        for target in (after, after + 1, after + 2):
            feed("me")
            assert editor.mode == "normal"
            assert editor.cursor == target
        editor.cursor = origin
        feed("3me")
        assert editor.cursor == after + 2

        editor.cursor = origin
        feed("vmbmb")
        assert editor.mode == "visual"
        assert editor.visual_anchor == origin
        assert editor.cursor == first - 1
        assert editor._code_action_bounds() == (first - 1, origin + 1)
        editor.feed("<Esc>")

        editor.cursor = origin
        feed("vmeme")
        assert editor.mode == "visual"
        assert editor.visual_anchor == origin
        assert editor.cursor == after + 1
        assert editor._code_action_bounds() == (origin, after + 2)
        assert doc.text == updated
        assert (doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == history
    finally:
        editor.close()


def test_parent_node_end_clips_the_synthetic_markdown_newline(tmp_path):
    text = "- café"
    editor = Editor(Document(text, path=tmp_path / "notes.md"))
    try:
        editor.cursor = 2
        for key in "meme":
            editor.feed(key)
        assert editor.mode == "normal"
        assert editor.cursor == len(text) - 1
        for key in "vme":
            editor.feed(key)
        assert editor.mode == "visual"
        assert editor.cursor == len(text)
        assert editor._code_action_bounds() == (len(text) - 1, len(text))
        assert editor.document.text == text
        assert editor.document.undo_stack == []
    finally:
        editor.close()


@pytest.mark.parametrize(("filename", "text"), [
    ("example.py", "call(éclair, middle, tail)"),
    ("main.rs", "fn main() { call(éclair, middle, tail); }"),
])
def test_direct_sibling_selection_faces_the_requested_direction(tmp_path, filename, text):
    editor = Editor(Document(text, path=tmp_path / filename))
    try:
        editor.cursor = text.index("middle") + 1
        for key in "mom[":
            editor.feed(key)
        left = text.index("éclair")
        assert editor._code_action_bounds() == (left, left + len("éclair"))
        assert editor.cursor == left
        assert editor.visual_anchor == left + len("éclair") - 1

        for key in "m]":
            editor.feed(key)
        middle = text.index("middle")
        assert editor._code_action_bounds() == (middle, middle + len("middle"))
        assert editor.cursor == middle + len("middle") - 1
        assert editor.visual_anchor == middle
        assert editor.document.text == text
        assert editor.document.undo_stack == []
    finally:
        editor.close()


@pytest.mark.parametrize(("filename", "original"), [
    ("example.py", "result = outer(left, [old], right)\r\n"),
    ("main.rs", "fn main() { outer(left, [old], right); }\r\n"),
])
def test_sibling_selection_climbs_to_the_nearest_ancestor_in_each_direction(tmp_path, filename, original):
    editor = Editor(Document(original, path=tmp_path / filename, line_ending="\r\n"))
    try:
        def feed(keys):
            for key in keys:
                editor.feed(key)

        editor.cursor = original.index("old")
        feed(("m", "o", "<Esc>", "c", "i", "w"))
        editor.paste("[[éclair], sibling]")
        editor.feed("<Esc>")
        updated = original.replace("old", "[[éclair], sibling]")
        doc = editor.document
        history = doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)
        origin = updated.index("éclair") + 2

        editor.cursor = origin
        feed("m[")
        assert editor.mode == "visual"
        assert doc.rope.slice(*editor._code_action_bounds()) == "left"
        assert editor.cursor == updated.index("left")
        assert editor.visual_anchor == updated.index("left") + len("left") - 1
        editor.feed("<Esc>")

        editor.cursor = origin
        feed("moom]")
        assert doc.rope.slice(*editor._code_action_bounds()) == "sibling"
        assert editor.cursor == updated.index("sibling") + len("sibling") - 1
        assert editor.visual_anchor == updated.index("sibling")
        feed("m]")
        assert doc.rope.slice(*editor._code_action_bounds()) == "right"
        assert editor.cursor == updated.index("right") + len("right") - 1
        assert editor.visual_anchor == updated.index("right")
        assert doc.text == updated
        assert (doc.change_count, tuple(doc.undo_stack), tuple(doc.redo_stack)) == history
    finally:
        editor.close()


@pytest.mark.parametrize(("filename", "text", "cursor"), [
    ("example.py", "only", 1),
    ("data.json", '["only"]', 3),
])
def test_sibling_selection_preserves_the_range_when_no_ancestor_has_a_sibling(tmp_path, filename, text, cursor):
    editor = Editor(Document(text, path=tmp_path / filename))
    try:
        editor.cursor = cursor
        for key in "mo":
            editor.feed(key)
        before = editor.view(0, 1)
        for direction in "[]":
            editor.feed("m")
            editor.feed(direction)
            state = editor.view(0, 1)
            assert state["selection"] == before["selection"]
            assert state["cursor"] == before["cursor"]
            assert state["status"] == "No matching syntax node"
        assert editor.document.text == text
        assert editor.document.undo_stack == []
    finally:
        editor.close()


def test_rust_node_selection_follows_unsaved_unicode_and_nested_calls(tmp_path):
    path = tmp_path / "main.rs"
    original = b"fn main() {\r\n    call(alpha, beta);\r\n}\r\n"
    path.write_bytes(original)
    editor = Editor(Document.open(path), Config(language_servers={"rust": ()}), enable_languages=True)
    try:
        editor.view(0, 3)
        syntax = editor.highlighting.syntax
        saved_tree = syntax.tree
        editor.cursor = editor.document.text.index("beta")
        for key in "ciw":
            editor.feed(key)
        editor.paste("nested(éclair, wide)")
        editor.feed("<Esc>")
        origin = editor.document.text.index("éclair") + 2
        editor.cursor = origin

        def command(keys):
            for key in keys:
                editor.feed(key)
            return editor.document.rope.slice(*editor._code_action_bounds())

        assert command("mo") == "éclair"
        live_tree = syntax.tree
        assert live_tree is not saved_tree
        assert command("mo") == "(éclair, wide)"
        assert command("mo") == "nested(éclair, wide)"
        assert command("mi") == "(éclair, wide)"
        assert command("mi") == "éclair"
        command("mi")
        assert editor.mode == "normal"
        assert editor.cursor == origin
        assert command("mo") == "éclair"
        assert command("m]") == "wide"
        assert command("m[") == "éclair"
        editor.view(0, 3)
        assert syntax.tree is live_tree
        assert path.read_bytes() == original
    finally:
        editor.close()


def test_markdown_node_selection_follows_unsaved_list_items_at_eof(tmp_path):
    path = tmp_path / "notes.md"
    original = "# Drinks\r\n\r\n- café\r\n- tea\r\n".encode()
    path.write_bytes(original)
    editor = Editor(Document.open(path), Config(language_servers={"markdown": ()}), enable_languages=True)
    try:
        editor.view(0, 4)
        syntax = editor.highlighting.syntax
        saved_tree = syntax.tree
        editor.cursor = editor.document.text.index("tea")
        for key in "ciw":
            editor.feed(key)
        editor.paste("lait 🍵")
        editor.feed("<Esc>")
        origin = editor.document.text.index("🍵")
        editor.cursor = origin

        def select(keys):
            for key in keys:
                editor.feed(key)
            return editor.document.rope.slice(*editor._code_action_bounds())

        assert select("mo") == "lait 🍵"
        live_tree = syntax.tree
        assert live_tree is not saved_tree
        assert select("mo") == "- lait 🍵"
        assert select("mi") == "lait 🍵"
        select("mi")
        assert editor.mode == "normal"
        assert editor.cursor == origin

        assert select("momo") == "- lait 🍵"
        assert select("m[") == "- café\r\n"
        assert select("m]") == "- lait 🍵"
        assert select("mo") == "- café\r\n- lait 🍵"
        assert select("mo") == editor.document.text
        assert select("mo") == editor.document.text
        assert select("mi") == "- café\r\n- lait 🍵"
        editor.view(0, 4)
        assert syntax.tree is live_tree
        assert path.read_bytes() == original
    finally:
        editor.close()


def test_json_node_selection_follows_unsaved_nested_values(tmp_path):
    path = tmp_path / "data.json"
    original = b'{\r\n  "items": [10, 40]\r\n}\r\n'
    path.write_bytes(original)
    editor = Editor(Document.open(path), Config(language_servers={"json": ()}), enable_languages=True)
    try:
        editor.view(0, 3)
        syntax = editor.highlighting.syntax
        saved_tree = syntax.tree
        editor.cursor = editor.document.text.index("40")
        for key in "ciw":
            editor.feed(key)
        editor.paste('{"label": "café"}, 30')
        editor.feed("<Esc>")
        origin = editor.document.text.index("café") + 3
        editor.cursor = origin

        def select(keys):
            for key in keys:
                editor.feed(key)
            return editor.document.rope.slice(*editor._code_action_bounds())

        assert select("mo") == "café"
        live_tree = syntax.tree
        assert live_tree is not saved_tree
        assert select("mo") == '"café"'
        assert select("mi") == "café"
        select("mi")
        assert editor.mode == "normal"
        assert editor.cursor == origin

        assert select("momomomo") == '{"label": "café"}'
        assert select("m]") == "30"
        assert select("m[") == '{"label": "café"}'
        assert select("m[") == "10"
        editor.view(0, 3)
        assert syntax.tree is live_tree
        assert path.read_bytes() == original
    finally:
        editor.close()


def test_yaml_node_selection_follows_unsaved_sequence_items(tmp_path):
    path = tmp_path / "drinks.yaml"
    original = "drinks:\r\n  - name: café\r\n  - name: tea\r\n".encode()
    path.write_bytes(original)
    editor = Editor(Document.open(path), Config(language_servers={"yaml": ()}), enable_languages=True)
    try:
        editor.view(0, 3)
        syntax = editor.highlighting.syntax
        saved_tree = syntax.tree
        editor.cursor = editor.document.text.index("tea")
        for key in "ciw":
            editor.feed(key)
        editor.paste('"lait 🍵"')
        editor.feed("<Esc>")
        origin = editor.document.text.index("🍵")
        editor.cursor = origin

        def select(keys):
            for key in keys:
                editor.feed(key)
            return editor.document.rope.slice(*editor._code_action_bounds())

        assert select("mo") == '"lait 🍵"'
        live_tree = syntax.tree
        assert live_tree is not saved_tree
        assert select("mo") == 'name: "lait 🍵"'
        assert select("mi") == '"lait 🍵"'
        select("mi")
        assert editor.mode == "normal"
        assert editor.cursor == origin

        assert select("momomo") == '- name: "lait 🍵"'
        assert select("m[") == "- name: café"
        assert select("m]") == '- name: "lait 🍵"'
        editor.view(0, 3)
        assert syntax.tree is live_tree
        assert path.read_bytes() == original
    finally:
        editor.close()


def test_toml_node_selection_follows_unsaved_inline_tables(tmp_path):
    path = tmp_path / "settings.toml"
    original = b"[server]\r\nvalues = [10, 20]\r\n"
    path.write_bytes(original)
    editor = Editor(Document.open(path), Config(language_servers={"toml": ()}), enable_languages=True)
    try:
        editor.view(0, 2)
        syntax = editor.highlighting.syntax
        saved_tree = syntax.tree
        editor.cursor = editor.document.text.index("20")
        for key in "ciw":
            editor.feed(key)
        editor.paste('{ label = "café" }, 30')
        editor.feed("<Esc>")
        origin = editor.document.text.index("é")
        editor.cursor = origin

        def select(keys):
            for key in keys:
                editor.feed(key)
            return editor.document.rope.slice(*editor._code_action_bounds())

        assert select("mo") == '"café"'
        live_tree = syntax.tree
        assert live_tree is not saved_tree
        assert select("mo") == 'label = "café"'
        assert select("mi") == '"café"'
        select("mi")
        assert editor.mode == "normal"
        assert editor.cursor == origin

        assert select("momomo") == '{ label = "café" }'
        assert select("m]") == "30"
        assert select("m[") == '{ label = "café" }'
        assert select("m[") == "10"
        editor.view(0, 2)
        assert syntax.tree is live_tree
        assert path.read_bytes() == original
    finally:
        editor.close()


def test_two_cursors_in_one_definition_delete_only_that_definition(tmp_path):
    editor = Editor(Document("def first():\n    one()\n    two()\ndef second():\n    keep()",
                             path=tmp_path / "example.py"))
    for key in "jQjQdaf":
        editor.feed(key)
    assert editor.document.text == "def second():\n    keep()"
