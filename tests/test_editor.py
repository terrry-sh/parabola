import json
import re

import pytest
from fixture_data import FIXTURES, SUITES, case_id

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


def test_visual_paste_replaces_without_overwriting_the_register():
    editor = Editor(Document("first\nlast"))
    for key in "yyjV":
        editor.feed(key)
    editor.paste("new\nsecond")
    assert editor.document.text == "first\nnew\nsecond"
    assert editor.register.text == "first\n"
    editor.feed("u")
    assert editor.document.text == "first\nlast"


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
