import json
import re

import pytest
from fixture_data import FIXTURES, SUITES, case_id

from parabola.config import Config
from parabola.document import Document
from parabola.editor import Editor

KEYS = re.compile(r"<(?:Esc|C-r|C-v|C-l|CR|BS|Tab|Left|Right|Up|Down|Home|End|Del)>|.", re.DOTALL)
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


def test_optional_final_newline(tmp_path):
    path = tmp_path / "sample.txt"
    path.write_bytes(b"one")
    config = tmp_path / "config.toml"
    config.write_text("[editor]\ninsert-final-newline = false\n")
    editor = Editor(Document.open(path), Config.load(config))
    editor.execute("w")
    assert path.read_bytes() == b"one"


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
