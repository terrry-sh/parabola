import pytest

from parabola.document import Document
from parabola.editor import Editor


def make_editor(tmp_path):
    first, second = tmp_path / "first.txt", tmp_path / "second file.txt"
    first.write_text("alpha\nbravo\n")
    second.write_text("charlie\n")
    return Editor(Document.open(first)), first, second


def test_edit_and_switch_preserve_per_buffer_state(tmp_path):
    editor, first, second = make_editor(tmp_path)
    for key in ["Q", "j", "l", "x"]:
        editor.feed(key)
    editor.execute(f'edit "{second}"')
    assert editor.view(0, 2)["extra_cursors"] == []
    editor.feed("x")
    editor.execute("b#")
    state = editor.view(0, 2)
    assert state["buffer"] == 1
    assert state["lines"] == ["lpha", "bavo"]
    assert state["cursor"] == [1, 1]
    assert state["extra_cursors"] == [[0, 0]]
    assert state["buffers"] == [
        {"number": 1, "path": str(first), "dirty": True},
        {"number": 2, "path": str(second), "dirty": True},
    ]
    editor.feed("u")
    assert editor.document.text == "alpha\nbravo"
    editor.execute("bnext")
    assert editor.document.text == "harlie"
    editor.feed("u")
    assert editor.document.text == "charlie"
    editor.execute("bnext")
    assert editor.document.path == first


def test_existing_path_alias_reuses_the_same_buffer(tmp_path):
    editor, first, second = make_editor(tmp_path)
    alias = tmp_path / "alias.txt"
    alias.symlink_to(first)
    editor.feed("x")
    editor.open_path(second)
    editor.open_path(alias)
    assert editor.document.path == first
    assert editor.document.text == "lpha\nbravo"
    editor.execute("ls")
    assert editor.status == "1%+ first.txt  2 second file.txt"


def test_indent_style_is_shared_by_split_views_and_local_to_the_buffer(tmp_path):
    editor, first, second = make_editor(tmp_path)
    try:
        for key in (*"V:indent-style 2", "<CR>", "<Esc>", "<C-w>", "v"):
            editor.feed(key)
        editor.execute("indent-style")
        assert editor.status == "Indent style: 2 spaces"
        editor.open_path(second)
        editor.execute("indent-style")
        assert editor.status == "Indent style: tabs"
        editor.execute("indent-style 1")
        assert editor.status == "Indent style: 1 space"
        for key in ("<C-w>", "h"):
            editor.feed(key)
        editor.execute("e!")
        editor.execute("indent-style")
        assert editor.status == "Indent style: 2 spaces"
        for key in ("I", "<Tab>", "<Esc>"):
            editor.feed(key)
        assert editor.document.line(0) == "  alpha"
        assert first.read_bytes() == b"alpha\nbravo\n"
    finally:
        editor.close()


def test_encoding_is_buffer_local_and_update_writes_an_encoding_only_change(tmp_path):
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    first.write_bytes("café\r\n".encode())
    second.write_text("élan\n")
    editor = Editor(Document.open(first))
    try:
        editor.execute("encoding")
        assert editor.status == "Encoding: utf-8"
        for key in (*":encoding windows-1252", "<CR>"):
            editor.feed(key)
        assert editor.status == "Encoding: cp1252"
        assert editor.document.text == "café"
        assert editor.document.dirty and editor.document.undo_stack == []
        assert first.read_bytes() == "café\r\n".encode()

        editor.open_path(second)
        editor.execute("encoding")
        assert editor.status == "Encoding: utf-8"
        assert not editor.document.dirty
        editor.execute("b#")
        assert editor.document.encoding == "cp1252"
        editor.execute("update")
        assert first.read_bytes() == b"caf\xe9\r\n"
        assert second.read_bytes() == "élan\n".encode()
        assert not editor.document.dirty

        first.write_bytes(b"prix \x80\r\n")
        editor.poll()
        assert editor.document.text == "prix €"
        assert editor.document.encoding == "cp1252"
        assert not editor.document.dirty
    finally:
        editor.close()


def test_edit_can_open_a_legacy_encoding_and_reload_in_the_selected_encoding(tmp_path):
    path = tmp_path / "legacy text.txt"
    source = tmp_path / "insert.txt"
    path.write_bytes(b"prix \x80\n")
    source.write_bytes(b"d\xe9tail\n")
    editor = Editor(root=tmp_path)
    try:
        editor.execute(f'edit ++enc=windows-1252 "{path}"')
        assert editor.document.text == "prix €"
        assert editor.document.encoding == "cp1252"
        editor.execute(f'read "{source}"')
        assert editor.document.text == "prix €\ndétail"
        editor.execute(f'edit ++enc=latin-1 "{path}"')
        assert "No write since last change" in editor.status
        assert editor.document.text == "prix €\ndétail"

        editor.execute("encoding latin-1")
        assert editor.document.text == "prix €\ndétail"
        editor.execute("e!")
        assert editor.document.text == "prix \x80"
        assert editor.document.encoding == "iso8859-1"
        assert not editor.document.dirty
        assert path.read_bytes() == b"prix \x80\n"
    finally:
        editor.close()


def test_encoding_save_failure_preserves_file_and_buffer_when_text_is_unrepresentable(tmp_path):
    path = tmp_path / "example.txt"
    original = "hi 🙂\n".encode()
    path.write_bytes(original)
    editor = Editor(Document.open(path))
    try:
        editor.execute("encoding ascii")
        editor.execute("encoding base64")
        assert "unsupported file encoding" in editor.status
        assert editor.document.encoding == "ascii"
        editor.execute("update")
        assert "Cannot write" in editor.status and "ascii" in editor.status
        assert editor.document.text == "hi 🙂" and editor.document.dirty
        assert path.read_bytes() == original
        assert list(tmp_path.iterdir()) == [path]

        editor.execute("encoding utf-8")
        assert not editor.document.dirty
    finally:
        editor.close()


def test_edit_and_write_utf16_with_a_byte_order_mark(tmp_path):
    path = tmp_path / "utf16.txt"
    path.write_bytes("世界\r\n".encode("utf-16"))
    editor = Editor(root=tmp_path)
    try:
        editor.execute(f'edit ++enc=utf-16 "{path}"')
        assert editor.document.text == "世界"
        assert editor.document.line_ending == "\r\n"
        editor.feed("x")
        editor.execute("w")
        assert path.read_bytes() == "界\r\n".encode("utf-16")
        editor.execute("reload-all")
        assert editor.document.text == "界"
        assert editor.document.encoding == "utf-16"
        assert not editor.document.dirty
    finally:
        editor.close()


def test_last_modification_jump_uses_the_current_buffers_history(tmp_path):
    editor, _, second = make_editor(tmp_path)
    try:
        for key in "jlx":
            editor.feed(key)
        editor.open_path(second)
        for key in "lg.":
            editor.feed(key)
        assert editor.document.coordinates(editor.cursor) == (0, 1)
        assert editor.status == "No previous modification in this buffer"
        for key in "lx0g.":
            editor.feed(key)
        assert editor.document.coordinates(editor.cursor) == (0, 2)

        editor.execute("b#")
        for key in "kg.":
            editor.feed(key)
        assert editor.document.coordinates(editor.cursor) == (1, 1)
    finally:
        editor.close()


def test_last_modified_buffer_skips_visits_and_remembers_saved_edits(tmp_path):
    editor, first, second = make_editor(tmp_path)
    third = tmp_path / "third.txt"
    third.write_text("untouched\n")
    try:
        for key in "jlx":
            editor.feed(key)
        editor.execute("w")
        assert not editor.document.dirty
        editor.open_path(second)
        editor.open_path(third)
        editor.feed("l")

        editor.execute("b#")
        assert editor.document.path == second
        editor.execute("b#")
        assert editor.document.path == third

        for key in "gm":
            editor.feed(key)
        assert editor.document.path == first
        assert editor.view(0, 2)["cursor"] == [1, 1]
        editor.feed("<C-o>")
        assert editor.document.path == third
        assert editor.view(0, 1)["cursor"] == [0, 1]
        editor.feed("<Tab>")
        assert editor.document.path == first

        for key in "gm":
            editor.feed(key)
        assert editor.document.path == first
        assert editor.status == "No other recently modified buffer in this pane"
    finally:
        editor.close()


def test_last_modified_buffer_toggles_and_skips_deleted_buffers(tmp_path):
    editor, first, second = make_editor(tmp_path)
    third, fourth = tmp_path / "third.txt", tmp_path / "fourth.txt"
    third.write_text("third\n")
    try:
        editor.feed("x")
        editor.open_path(second)
        editor.feed("x")
        editor.open_path(third)
        for expected in (second, first, second):
            for key in "gm":
                editor.feed(key)
            assert editor.document.path == expected

        editor.open_path(third)
        editor.feed("x")
        editor.execute("bd!")
        assert editor.document.path == first
        for expected in (second, first, second):
            editor.execute("last-modified-buffer")
            assert editor.document.path == expected

        editor.open_path(fourth, activate=False)
        editor.execute("bd!")
        assert editor.document.path == fourth
        editor.execute("last-modified-buffer")
        assert editor.document.path == first
    finally:
        editor.close()


def test_last_modified_buffer_history_is_per_pane(tmp_path):
    editor, first, second = make_editor(tmp_path)
    try:
        editor.feed("x")
        editor.open_path(second)
        editor.execute("vsplit")
        for key in "gm":
            editor.feed(key)
        assert editor.document.path == second
        assert editor.status == "No other recently modified buffer in this pane"

        for key in "xu":
            editor.feed(key)
        assert not editor.document.dirty
        editor.open_path(tmp_path / "third.txt")
        for key in "gm":
            editor.feed(key)
        assert editor.document.path == second

        for key in ("<C-w>", "h", "g", "m"):
            editor.feed(key)
        assert editor.document.path == first
        assert editor.pane_layout()["panes"] == [(1, 1), (2, 2)]
    finally:
        editor.close()


def test_saved_selection_survives_a_buffer_switch_and_reload(tmp_path):
    editor, first, second = make_editor(tmp_path)
    try:
        for key in "vllgQj0vll":
            editor.feed(key)
        editor.execute("'<,'>save-selection")
        editor.feed("<Esc>")
        editor.open_path(second)
        first.write_text("alpine\nbright\n")

        editor.feed("<C-o>")
        state = editor.view(0, 2)
        assert editor.document.path == first
        assert state["lines"] == ["alpine", "bright"]
        assert state["selection"]["spans"] == [None, [0, 3]]
        assert state["marked_selections"] == [[[0, 3]], []]
        editor.feed("<Tab>")
        assert editor.document.path == second
        assert editor.mode == "normal"
        assert editor.view(0, 2)["marked_selections"] == []
    finally:
        editor.close()


def test_edit_history_restores_saved_revision_and_tracked_split_cursor(tmp_path):
    editor, first, _ = make_editor(tmp_path)
    try:
        for key in ("j", "l", "<C-w>", "v", "k", "0", "i", "!", "<CR>", "<Esc>"):
            editor.feed(key)
        editor.execute("w")
        assert first.read_text() == "!\nalpha\nbravo\n"
        assert editor.view_pane(1, 0, 3)["cursor"] == [2, 1]
        for key in "uj0x":
            editor.feed(key)
        assert editor.document.text == "alpha\nravo"
        assert editor.document.dirty
        assert editor.view_pane(1, 0, 2)["cursor"] == [1, 0]

        editor.execute("earlier")
        assert editor.document.text == "!\nalpha\nbravo"
        assert not editor.document.dirty
        assert editor.view_pane(1, 0, 3)["cursor"] == [2, 1]
        editor.execute("later")
        assert editor.document.text == "alpha\nravo"
        assert editor.document.dirty
        assert editor.view_pane(1, 0, 2)["cursor"] == [1, 0]
        assert first.read_text() == "!\nalpha\nbravo\n"
    finally:
        editor.close()


def test_write_quit_protects_hidden_changes_and_write_all_saves_them(tmp_path):
    editor, first, second = make_editor(tmp_path)
    editor.feed("x")
    editor.open_path(second)
    editor.feed("x")
    editor.execute("wq")
    assert not editor.closed
    assert "No write since last change in buffer 1" in editor.status
    assert first.read_text() == "alpha\nbravo\n"
    assert second.read_text() == "harlie\n"
    editor.execute("wqa")
    assert editor.closed
    assert first.read_text() == "lpha\nbravo\n"


def test_write_all_failure_retains_unsaved_buffer_and_session(tmp_path):
    editor, first, second = make_editor(tmp_path)
    second.chmod(0o444)
    editor.feed("x")
    editor.open_path(second)
    editor.feed("x")
    editor.execute("wqa")
    assert not editor.closed
    assert "read-only" in editor.status
    assert first.read_text() == "lpha\nbravo\n"
    assert second.read_text() == "charlie\n"
    assert editor.document.text == "harlie"
    assert editor.document.dirty


def test_write_buffer_close_saves_before_replacing_the_buffer_in_splits(tmp_path):
    editor, first, second = make_editor(tmp_path)
    try:
        editor.execute("split")
        editor.open_path(second, activate=False)
        for key in ("x", *":write-buffer-close", "<CR>"):
            editor.feed(key)
        assert first.read_bytes() == b"lpha\nbravo\n"
        assert editor.view(0, 1)["buffers"] == [{"number": 2, "path": str(second), "dirty": False}]
        assert editor.pane_layout()["panes"] == [(1, 2), (2, 2)]
        assert editor.pane_layout()["active"] == 2
        assert not editor.closed
    finally:
        editor.close()


def test_write_buffer_close_leaves_the_buffer_open_on_a_save_conflict(tmp_path):
    editor, first, second = make_editor(tmp_path)
    try:
        editor.open_path(second, activate=False)
        editor.feed("x")
        document = editor.document
        before = editor.view(0, 2)
        first.write_text("external edit\n")
        editor.execute("wbc")
        assert "changed on disk" in editor.status
        assert editor.document is document
        assert document.dirty and document.text == "lpha\nbravo"
        assert editor.view(0, 2)["buffers"] == before["buffers"]
        assert editor.view(0, 2)["cursor"] == before["cursor"]
        assert first.read_bytes() == b"external edit\n"
        assert not editor.closed
    finally:
        editor.close()


def test_write_buffer_close_can_name_an_unnamed_buffer(tmp_path):
    path = tmp_path / "new file.txt"
    editor = Editor(Document())
    try:
        for key in "idraft":
            editor.feed(key)
        editor.execute(f'wbc "{path}"')
        assert path.read_bytes() == b"draft\n"
        assert editor.view(0, 1)["buffers"] == [{"number": 2, "path": "", "dirty": False}]
        assert editor.document.text == ""
        assert editor.mode == "normal" and not editor.closed
    finally:
        editor.close()


def test_buffer_delete_and_safe_naming_of_replacement_buffer(tmp_path):
    editor, first, _ = make_editor(tmp_path)
    editor.feed("x")
    editor.execute("bd")
    assert "No write" in editor.status
    assert editor.document.text == "lpha\nbravo"
    editor.execute("bd!")
    assert editor.view(0, 1)["buffers"] == [{"number": 2, "path": "", "dirty": False}]
    for key in ["i", "X", "<Esc>"]:
        editor.feed(key)
    editor.execute(f"w {first}")
    assert "already exists" in editor.status
    assert editor.document.path is None
    assert editor.document.dirty
    target = tmp_path / "renamed buffer.txt"
    editor.execute(f'w "{target}"')
    assert editor.document.path == target
    assert target.read_text() == "X\n"
    assert first.read_text() == "alpha\nbravo\n"


def test_buffer_close_others_keeps_the_current_view_and_reuses_it_in_other_splits(tmp_path):
    editor, first, second = make_editor(tmp_path)
    third = tmp_path / "third.txt"
    third.write_text("delta\n")
    try:
        editor.execute(f'vsplit "{second}"')
        editor.execute("save-selection")
        editor.open_path(third, activate=False)
        for key in ("<C-w>", "h", "x", "j", "v", "l"):
            editor.feed(key)
        document = editor.document
        before = editor.view(0, 2)
        for key in (*":buffer-close-others", "<CR>"):
            editor.feed(key)
        assert editor.status == "Closed 2 other buffers"
        assert editor.document is document
        assert document.text == "lpha\nbravo"
        assert editor.pane_layout()["panes"] == [(1, 1), (2, 1)]
        assert editor.pane_layout()["active"] == 1
        after = editor.view(0, 2)
        assert after["buffers"] == [{"number": 1, "path": str(first), "dirty": True}]
        for field in ("cursor", "selection", "mode"):
            assert after[field] == before[field]

        for key in ("<Esc>", "u", "<C-o>"):
            editor.feed(key)
        assert document.text == "alpha\nbravo"
        assert editor.status == "No earlier navigation jump"
    finally:
        editor.close()


def test_buffer_close_others_refuses_all_closes_when_another_buffer_is_dirty(tmp_path):
    editor, first, second = make_editor(tmp_path)
    third = tmp_path / "modified.txt"
    third.write_text("delta\n")
    try:
        editor.open_path(second, activate=False)
        modified = editor.open_path(third).document
        editor.feed("x")
        editor.open_path(first)
        before = editor.view(0, 2)

        editor.execute("buffer-close-others")
        assert "No write since last change" in editor.status
        assert str(third) in editor.status
        after = editor.view(0, 2)
        assert after["buffers"] == before["buffers"]
        assert after["buffer"] == before["buffer"]
        assert modified.text == "elta"
        assert third.read_text() == "delta\n"

        editor.execute("wa")
        editor.execute("bco")
        assert editor.view(0, 2)["buffers"] == [{"number": 1, "path": str(first), "dirty": False}]
        assert third.read_text() == "elta\n"
    finally:
        editor.close()


def test_buffer_close_others_skip_visible_keeps_modified_buffers_in_splits(tmp_path):
    editor, first, second = make_editor(tmp_path)
    third = tmp_path / "hidden.txt"
    third.write_text("hidden\n")
    try:
        editor.execute(f'vsplit "{second}"')
        editor.feed("x")
        editor.open_path(third, activate=False)
        for key in ("<C-w>", "h"):
            editor.feed(key)
        editor.execute("buffer-close-others --skip-visible")
        assert editor.status == "Closed 1 other buffer"
        assert editor.pane_layout()["panes"] == [(1, 1), (2, 2)]
        assert editor.view(0, 2)["buffers"] == [
            {"number": 1, "path": str(first), "dirty": False},
            {"number": 2, "path": str(second), "dirty": True},
        ]
        assert editor.view_pane(2, 0, 1)["lines"] == ["harlie"]
        editor.execute("bco -s")
        assert editor.status == "No other buffers to close"
    finally:
        editor.close()


def test_buffer_close_all_replaces_closed_buffers_with_one_editable_scratch(tmp_path):
    editor, first, second = make_editor(tmp_path)
    try:
        editor.execute("save-selection")
        editor.execute(f'vsplit "{second}"')
        editor.execute("save-selection")
        for key in (*"v$:buffer-close-all", "<CR>"):
            editor.feed(key)
        assert editor.status == "Closed 2 buffers"
        assert not editor.closed
        state = editor.view(0, 1)
        number = state["buffer"]
        assert state["buffers"] == [{"number": number, "path": "", "dirty": False}]
        assert state["cursor"] == [0, 0]
        assert state["selection"] is None and state["mode"] == "normal"
        assert state["lines"] == [""]
        assert editor.pane_layout()["panes"] == [(1, number), (2, number)]
        assert editor.pane_layout()["active"] == 2
        assert first.read_bytes() == b"alpha\nbravo\n"
        assert second.read_bytes() == b"charlie\n"
        editor.feed("<C-o>")
        assert editor.status == "No earlier navigation jump"

        for key in ("i", "x", "<Esc>"):
            editor.feed(key)
        assert editor.view_pane(1, 0, 1)["lines"] == ["x"]
    finally:
        editor.close()


@pytest.mark.parametrize("current_is_dirty", [True, False], ids=["current", "hidden"])
def test_buffer_close_all_closes_nothing_if_any_buffer_is_dirty(tmp_path, current_is_dirty):
    editor, first, second = make_editor(tmp_path)
    try:
        editor.feed("x")
        editor.open_path(second, activate=not current_is_dirty)
        before = editor.view(0, 2)
        layout = editor.pane_layout()
        editor.execute("bca")
        assert "No write since last change" in editor.status
        assert str(first) in editor.status
        assert not editor.closed
        assert editor.pane_layout() == layout
        after = editor.view(0, 2)
        for field in ("buffer", "buffers", "cursor", "lines"):
            assert after[field] == before[field]
        editor.open_path(first)
        assert editor.document.text == "lpha\nbravo"
        editor.feed("u")
        assert editor.document.text == "alpha\nbravo"
    finally:
        editor.close()


def test_failed_edit_leaves_active_buffer_untouched(tmp_path):
    editor, first, second = make_editor(tmp_path)
    second.write_bytes(b"\xff")
    editor.feed("x")
    editor.execute(f'e "{second}"')
    assert "utf-8" in editor.status
    assert editor.document.path == first
    assert editor.document.dirty
    assert len(editor.view(0, 2)["buffers"]) == 1


def test_macro_groups_edits_once_in_each_buffer(tmp_path):
    first, second = tmp_path / "a.txt", tmp_path / "b.txt"
    first.write_text("abcdef\n")
    second.write_text("uvwxyz\n")
    editor = Editor(Document.open(first))
    editor.open_path(second, activate=False)
    for key in ["q", "a", "x", ":", "b", "n", "<CR>", "x", ":", "b", "p", "<CR>", "x", "q", "@", "a"]:
        editor.feed(key)
    assert editor.document.text == "ef"
    editor.feed("u")
    assert editor.document.text == "cdef"
    editor.execute("bn")
    assert editor.document.text == "wxyz"
    editor.feed("u")
    assert editor.document.text == "vwxyz"


def test_clean_reload_preserves_cursor_and_starts_new_undo_history(tmp_path):
    editor, first, _ = make_editor(tmp_path)
    for key in ["x", "u", "j", "l", "l"]:
        editor.feed(key)
    first.write_text("different\nbr\n")
    editor.poll()
    assert editor.document.text == "different\nbr"
    assert editor.view(0, 2)["cursor"] == [1, 1]
    editor.feed("<C-r>")
    assert editor.document.text == "different\nbr"
    editor.execute("w")
    assert "written" in editor.status


def test_reload_all_reloads_active_split_and_hidden_buffers(tmp_path):
    editor, first, second = make_editor(tmp_path)
    hidden = tmp_path / "hidden.txt"
    hidden.write_text("old hidden\n")
    try:
        for key in "jlx":
            editor.feed(key)
        editor.execute(f'vsplit "{second}"')
        for key in "llx":
            editor.feed(key)
        hidden_buffer = editor.open_path(hidden)
        editor.feed("x")
        editor.open_path(second)

        first.write_bytes(b"first from disk\r\nX\r\n")
        second.write_text("second from disk\n")
        hidden.write_text("hidden from disk\n")
        for key in (*":reload-all", "<CR>"):
            editor.feed(key)
        assert editor.status == "Reloaded 3 buffers"
        assert editor.pane_layout()["active"] == 2
        assert editor.pane_layout()["panes"] == [(1, 1), (2, 2)]
        assert editor.view_pane(1, 0, 2)["lines"] == ["first from disk", "X"]
        assert editor.view_pane(1, 0, 2)["cursor"] == [1, 0]
        assert editor.view(0, 2)["cursor"] == [0, 2]
        assert editor.document.text == "second from disk"
        assert hidden_buffer.document.text == "hidden from disk"
        assert all(not buffer["dirty"] for buffer in editor.view(0, 2)["buffers"])
        editor.feed("u")
        assert editor.document.text == "second from disk"
    finally:
        editor.close()


def test_reload_all_keeps_unnamed_and_unreadable_buffers_and_continues(tmp_path):
    missing = tmp_path / "missing.txt"
    invalid = tmp_path / "invalid.txt"
    readable = tmp_path / "readable.txt"
    for path in (missing, invalid, readable):
        path.write_text("original\n")
    scratch = Document()
    editor = Editor(scratch)
    try:
        missing_buffer = editor.open_path(missing)
        editor.feed("x")
        invalid_buffer = editor.open_path(invalid)
        editor.feed("x")
        readable_buffer = editor.open_path(readable, activate=False)
        editor.execute("b 1")
        for key in ("i", *"draft", "<Esc>"):
            editor.feed(key)

        missing.unlink()
        invalid.write_bytes(b"\xff")
        readable.write_text("reloaded\n")
        editor.execute("rla")
        assert editor.status.startswith("Reloaded 1 buffer; could not reload:")
        assert str(missing) in editor.status and str(invalid) in editor.status
        assert editor.document is scratch
        assert scratch.text == "draft" and scratch.dirty
        assert missing_buffer.document.text == "riginal" and missing_buffer.document.dirty
        assert invalid_buffer.document.text == "riginal" and invalid_buffer.document.dirty
        assert readable_buffer.document.text == "reloaded" and not readable_buffer.document.dirty
        assert not missing.exists()
        assert invalid.read_bytes() == b"\xff"
    finally:
        editor.close()


def test_split_preserves_visual_selection_through_edits_and_undo(tmp_path):
    editor, _, _ = make_editor(tmp_path)
    try:
        for key in ["j", "v", "l", "<C-w>", "v"]:
            editor.feed(key)
        assert editor.view_pane(1, 0, 2)["selection"]["spans"] == [None, [0, 2]]
        assert editor.view(0, 2)["selection"] is None
        for key in ["g", "g", "O", "!", "<Esc>"]:
            editor.feed(key)
        state = editor.view_pane(1, 0, 3)
        assert state["lines"] == ["!", "alpha", "bravo"]
        assert state["cursor"] == [2, 1]
        assert state["selection"]["spans"] == [None, None, [0, 2]]
        editor.feed("u")
        for key in ["<C-w>", "h", "y"]:
            editor.feed(key)
        assert editor.register.text == "br"
        assert editor.document.text == "alpha\nbravo"
    finally:
        editor.close()


def test_line_ending_conversion_keeps_split_and_active_visual_ranges_at_line_end(tmp_path):
    editor, _, _ = make_editor(tmp_path)
    try:
        for key in ("v", "$", "<C-w>", "v"):
            editor.feed(key)
        other = editor.view_pane(1, 0, 2)["selection"]
        for key in (*"0v$:line-ending crlf", "<CR>"):
            editor.feed(key)
        assert editor.document.text == "alpha\r\nbravo"
        assert editor.view(0, 2)["selection"] == other
        assert editor.view_pane(1, 0, 2)["selection"] == other

        for key in ("<Esc>", "u"):
            editor.feed(key)
        assert editor.document.text == "alpha\nbravo"
        assert editor.view_pane(1, 0, 2)["selection"] == other
        editor.feed("<C-r>")
        for key in ("<C-w>", "h", "y"):
            editor.feed(key)
        assert editor.register.text == "alpha\r\n"
    finally:
        editor.close()


def test_new_opens_a_scratch_in_the_same_pane_and_preserves_the_previous_buffer(tmp_path):
    editor, first, second = make_editor(tmp_path)
    try:
        editor.execute(f'vsplit "{second}"')
        for key in "lxvl":
            editor.feed(key)
        original = editor.document
        before = editor.view(0, 1)
        for key in (*":new", "<CR>"):
            editor.feed(key)
        assert editor.pane_layout() == {
            "active": 2, "layout": ("vertical", 1, 2), "panes": [(1, 1), (2, 3)], "overlay": False,
        }
        scratch = editor.document
        assert scratch is not original
        state = editor.view(0, 1)
        assert (state["path"], state["lines"], state["cursor"], state["dirty"]) == ("", [""], [0, 0], False)
        assert editor.view_pane(1, 0, 1)["path"] == str(first)
        assert second.read_bytes() == b"charlie\n"

        editor.execute("b#")
        assert editor.document is original
        assert original.text == "carlie" and original.dirty
        after = editor.view(0, 1)
        for field in ("cursor", "selection", "mode"):
            assert after[field] == before[field]
        for key in ("<Esc>", "u"):
            editor.feed(key)
        assert original.text == "charlie"
        assert scratch.text == ""
    finally:
        editor.close()


def test_new_preserves_edits_in_an_unnamed_buffer_and_records_a_jump():
    original = Document()
    editor = Editor(original)
    try:
        for key in ("i", *"draft", "<Esc>"):
            editor.feed(key)
        editor.execute("new")
        assert editor.pane_layout()["panes"] == [(1, 2)]
        editor.feed("<C-o>")
        assert editor.document is original
        assert editor.view(0, 1)["cursor"] == [0, 4]
        assert original.text == "draft" and original.dirty
    finally:
        editor.close()


@pytest.mark.parametrize(("key", "axis", "back"), [("s", "horizontal", "k"), ("v", "vertical", "h")])
def test_scratch_split_opens_a_distinct_empty_buffer(tmp_path, key, axis, back):
    editor, first, _ = make_editor(tmp_path)
    try:
        original = editor.document
        for key_event in "j2l":
            editor.feed(key_event)
        editor.feed("<C-w>")
        assert ("n", "New scratch split") in editor.view(0, 2)["leader"]["bindings"]
        editor.feed("n")
        assert editor.view(0, 2)["leader"]["bindings"] == [("s", "Horizontal split"), ("v", "Vertical split")]
        editor.feed(key)

        assert editor.pane_layout() == {
            "active": 2, "layout": (axis, 1, 2), "panes": [(1, 1), (2, 2)], "overlay": False,
        }
        scratch = editor.document
        assert scratch is not original
        state = editor.view(0, 2)
        assert (state["lines"], state["path"], state["dirty"], state["cursor"]) == ([""], "", False, [0, 0])
        source = editor.view_pane(1, 0, 2)
        assert (source["path"], source["lines"], source["cursor"]) == (str(first), ["alpha", "bravo"], [1, 2])

        editor.feed("i")
        editor.paste("scratch text")
        for key_event in ("<Esc>", "<C-w>", back):
            editor.feed(key_event)
        assert editor.document is original
        assert editor.view(0, 2)["cursor"] == [1, 2]
        assert original.text == "alpha\nbravo"
        assert original.undo_stack == []
        assert scratch.text == "scratch text"
        assert scratch.dirty
    finally:
        editor.close()


@pytest.mark.parametrize(("command", "axis"), [
    ("hsplit-new", "horizontal"),
    ("vsplit-new", "vertical"),
])
def test_scratch_split_commands_open_an_empty_buffer_and_keep_unsaved_edits(tmp_path, command, axis):
    editor, first, _ = make_editor(tmp_path)
    try:
        for key in ("x", "j", "l", *f":{command}", "<CR>"):
            editor.feed(key)
        assert editor.pane_layout() == {
            "active": 2, "layout": (axis, 1, 2), "panes": [(1, 1), (2, 2)], "overlay": False,
        }
        scratch = editor.view(0, 2)
        assert (scratch["path"], scratch["lines"], scratch["cursor"], scratch["dirty"]) == ("", [""], [0, 0], False)
        source = editor.view_pane(1, 0, 2)
        assert (source["path"], source["lines"], source["cursor"], source["dirty"]) == (
            str(first), ["lpha", "bravo"], [1, 1], True,
        )
        assert first.read_bytes() == b"alpha\nbravo\n"
    finally:
        editor.close()


@pytest.mark.parametrize(("key", "axis", "reference", "filename", "back"), [
    ("f", "horizontal", "./docs/café.txt.", "café.txt", "k"),
    ("F", "vertical", '"docs/second file.txt"', "second file.txt", "h"),
])
def test_open_file_under_cursor_in_split_keeps_original_buffer_and_cursor(tmp_path, key, axis, reference, filename, back):
    source = tmp_path / "notes" / "links.txt"
    target = source.parent / "docs" / filename
    target.parent.mkdir(parents=True)
    source.write_text(f"links\nDon't skip {reference}; it doesn't belong here.\n")
    target.write_text("on disk\n")
    editor = Editor(Document.open(source), root=tmp_path)
    try:
        original = editor.document
        # The target already has unsaved edits; the split should show the same buffer.
        loaded = editor.open_path(target, activate=False)
        loaded.document.begin(0)
        loaded.document.replace(0, len("on disk"), "unsaved")
        loaded.document.commit(0)
        for key_event in (*"j13l", "<C-w>", key):
            editor.feed(key_event)
        assert editor.pane_layout() == {
            "active": 2, "layout": (axis, 1, 2), "panes": [(1, 1), (2, 2)], "overlay": False,
        }
        assert editor.document is loaded.document
        assert editor.view(0, 2)["lines"] == ["unsaved"]
        assert editor.view(0, 2)["path"] == str(target)
        assert target.read_text() == "on disk\n"
        assert editor.view_pane(1, 0, 2)["cursor"] == [1, 13]
        assert editor.view_pane(1, 0, 2)["path"] == str(source)
        for key_event in ("<C-w>", back):
            editor.feed(key_event)
        assert editor.document is original
        assert editor.view(0, 2)["cursor"] == [1, 13]
    finally:
        editor.close()


def test_open_file_under_cursor_resolves_relative_paths_from_unnamed_buffer(tmp_path):
    target = tmp_path / "new file.txt"
    target.write_text("opened\n")
    editor = Editor(Document("`new file.txt`"), root=tmp_path)
    try:
        for key in (" ", "w", "F"):
            editor.feed(key)
        assert editor.pane_layout()["layout"] == ("vertical", 1, 2)
        assert editor.view(0, 1)["path"] == str(target)
        assert editor.view_pane(1, 0, 1)["path"] == ""
    finally:
        editor.close()


def test_gf_opens_file_in_current_pane_and_preserves_source_buffer(tmp_path):
    source = tmp_path / "notes" / "links.txt"
    target = source.parent / "docs" / "second file.txt"
    sibling = tmp_path / "sidebar.txt"
    target.parent.mkdir(parents=True)
    source.write_text('notes\nSee "docs/second file.txt" for details.\n')
    target.write_text("opened\n")
    sibling.write_text("sidebar\n")
    editor = Editor(Document.open(source), root=tmp_path)
    try:
        original = editor.document
        editor.execute(f'vsplit "{sibling}"')
        for key in (*"2l", "<C-w>", "h", "i", "!", "<Esc>", *"j8lgf"):
            editor.feed(key)
        assert editor.pane_layout() == {
            "active": 1, "layout": ("vertical", 1, 2), "panes": [(1, 3), (2, 2)], "overlay": False,
        }
        assert editor.view(0, 2)["path"] == str(target)
        assert editor.view(0, 2)["lines"] == ["opened"]
        assert editor.view_pane(2, 0, 2)["cursor"] == [0, 2]
        assert editor.view_pane(2, 0, 2)["path"] == str(sibling)

        editor.execute("b#")
        assert editor.document is original
        assert editor.document.dirty
        assert editor.document.line(0) == "!notes"
        assert editor.view(0, 2)["cursor"] == [1, 8]
        assert source.read_text().startswith("notes\n")

        editor.execute("b#")
        editor.feed("<C-o>")
        assert editor.document is original
        assert editor.view(0, 2)["cursor"] == [1, 8]
        editor.feed("<Tab>")
        assert editor.view(0, 2)["path"] == str(target)
        assert editor.pane_layout()["active"] == 1
    finally:
        editor.close()


@pytest.mark.parametrize("keys", [("<C-w>", "f"), ("g", "f")])
@pytest.mark.parametrize(("reference", "status"), [
    ("missing.txt", "is missing"),
    ("directory", "is not a regular file"),
    ("binary.txt", "utf-8"),
    ("   ", "No file path under cursor"),
])
def test_open_file_under_cursor_failure_does_not_create_a_pane_or_buffer(tmp_path, keys, reference, status):
    (tmp_path / "directory").mkdir()
    (tmp_path / "binary.txt").write_bytes(b"\xff")
    editor = Editor(Document(reference), root=tmp_path)
    try:
        for key in keys:
            editor.feed(key)
        assert editor.pane_layout()["layout"] == 1
        state = editor.view(0, 1)
        assert len(state["buffers"]) == 1
        assert state["cursor"] == [0, 0]
        assert status in state["status"]
        assert not (tmp_path / "missing.txt").exists()
    finally:
        editor.close()


def test_scratch_split_menu_can_cancel_without_leaving_visual_mode(tmp_path):
    editor, _, _ = make_editor(tmp_path)
    try:
        for key in "jvl":
            editor.feed(key)
        selection = editor.view(0, 2)["selection"]
        for key in (" ", "w", "n", "<Esc>"):
            editor.feed(key)
        state = editor.view(0, 2)
        assert state["leader"] is None
        assert state["selection"] == selection
        assert editor.pane_layout()["panes"] == [(1, 1)]
        assert len(state["buffers"]) == 1

        for key in " wns":
            editor.feed(key)
        assert editor.pane_layout()["layout"] == ("horizontal", 1, 2)
        assert editor.view(0, 2)["mode"] == "normal"
        assert editor.view_pane(1, 0, 2)["selection"] == selection
    finally:
        editor.close()


def test_transpose_split_keeps_both_buffers_cursors_and_visual_selection(tmp_path):
    editor, first, second = make_editor(tmp_path)
    try:
        for key in "jlvl":
            editor.feed(key)
        editor.execute(f'vsplit "{second}"')
        for key in "3l":
            editor.feed(key)
        assert editor.pane_layout()["layout"] == ("vertical", 1, 2)
        assert editor.view_pane(1, 0, 2)["selection"]["anchor"] == [1, 1]

        editor.feed("<C-w>")
        assert ("t", "Transpose split") in editor.view(0, 2)["leader"]["bindings"]
        editor.feed("t")
        assert editor.pane_layout() == {
            "active": 2, "layout": ("horizontal", 1, 2), "panes": [(1, 1), (2, 2)], "overlay": False,
        }
        top, bottom = (editor.view_pane(pane, 0, 2) for pane in (1, 2))
        assert (top["path"], top["cursor"]) == (str(first), [1, 2])
        assert top["selection"]["spans"] == [None, [1, 3]]
        assert (bottom["path"], bottom["cursor"]) == (str(second), [0, 3])

        for key in ("<C-w>", "k", " ", "w", "t"):
            editor.feed(key)
        assert editor.pane_layout()["active"] == 1
        assert editor.pane_layout()["layout"] == ("vertical", 1, 2)
        assert editor.view(0, 2)["selection"] == top["selection"]
        for key in ("<C-w>", "l"):
            editor.feed(key)
        assert editor.pane_layout()["active"] == 2
        assert editor.view(0, 2)["cursor"] == bottom["cursor"]
    finally:
        editor.close()


def test_transpose_flips_only_the_nearest_split_and_ignores_a_single_pane(tmp_path):
    editor, _, _ = make_editor(tmp_path)
    try:
        for key in ("<C-w>", "t"):
            editor.feed(key)
        assert editor.pane_layout()["layout"] == 1

        for key in ("<C-w>", "s", "<C-w>", "v", "<C-w>", "t"):
            editor.feed(key)
        assert editor.pane_layout()["layout"] == ("horizontal", 1, ("horizontal", 2, 3))
        assert editor.pane_layout()["active"] == 3

        for key in ("<C-w>", "w", "<C-w>", "t"):
            editor.feed(key)
        assert editor.pane_layout()["layout"] == ("vertical", 1, ("horizontal", 2, 3))
        assert editor.pane_layout()["active"] == 1
    finally:
        editor.close()


def test_swap_nested_panes_moves_buffers_cursors_and_focus_with_their_panes(tmp_path):
    editor, first, second = make_editor(tmp_path)
    third, fourth = tmp_path / "third.txt", tmp_path / "fourth.txt"
    third.write_text("delta echo\n")
    fourth.write_text("foxtrot\n")
    try:
        def feed(*keys):
            for key in keys:
                editor.feed(key)

        feed("<C-w>", "H", "j", "l")
        assert editor.pane_layout()["layout"] == 1
        editor.execute(f'vsplit "{second}"')
        feed("2", "l")
        editor.execute(f'split "{third}"')
        feed("4", "l", "<C-w>", "h")
        assert editor.pane_layout()["active"] == 1
        editor.execute(f'split "{fourth}"')
        feed(*"3lv2l")

        assert editor.pane_layout()["layout"] == ("vertical", ("horizontal", 1, 4), ("horizontal", 2, 3))
        expected_views = [
            (first, [1, 1]), (second, [0, 2]), (third, [0, 4]), (fourth, [0, 5]),
        ]
        selection = editor.view(0, 2)["selection"]
        for key, layout in [
            ("L", ("vertical", ("horizontal", 1, 3), ("horizontal", 2, 4))),
            ("K", ("vertical", ("horizontal", 1, 3), ("horizontal", 4, 2))),
            ("H", ("vertical", ("horizontal", 4, 3), ("horizontal", 1, 2))),
            ("J", ("vertical", ("horizontal", 3, 4), ("horizontal", 1, 2))),
        ]:
            feed("<C-w>", key)
            assert editor.pane_layout()["layout"] == layout
            assert editor.pane_layout()["active"] == 4
            assert editor.view(0, 2)["selection"] == selection
            for pane, (path, cursor) in enumerate(expected_views, 1):
                state = editor.view_pane(pane, 0, 2)
                assert (state["buffer"], state["path"], state["cursor"]) == (pane, str(path), cursor)

        final_layout = editor.pane_layout()
        feed("<C-w>", "H", "<C-w>", "J")
        assert editor.pane_layout() == final_layout
        feed("<C-w>", "k", "<C-w>", "l")
        assert editor.pane_layout()["active"] == 1
        assert editor.view(0, 2)["cursor"] == [1, 1]
    finally:
        editor.close()


def test_reload_and_buffer_deletion_update_all_split_panes(tmp_path):
    editor, first, second = make_editor(tmp_path)
    try:
        editor.feed("j")
        editor.feed("l")
        editor.execute("split")
        editor.feed("k")
        first.write_text("changed\nsecond line\n")
        editor.poll()
        assert editor.view_pane(1, 0, 2)["cursor"] == [1, 1]
        assert editor.view_pane(1, 0, 2)["lines"] == ["changed", "second line"]
        assert editor.view(0, 2)["cursor"] == [0, 1]
        editor.open_path(second, activate=False)
        editor.execute("bd")
        assert editor.pane_layout()["panes"] == [(1, 2), (2, 2)]
        assert editor.view_pane(1, 0, 2)["lines"] == ["charlie"]
    finally:
        editor.close()


def test_external_conflicts_require_explicit_resolution(tmp_path):
    editor, first, second = make_editor(tmp_path)
    editor.feed("x")
    editor.open_path(second)
    first.write_text("external\n")
    editor.execute("wa")
    assert "changed on disk" in editor.status
    assert first.read_text() == "external\n"
    editor.execute("b#")
    assert editor.document.text == "lpha\nbravo"
    editor.execute("e!")
    editor.feed("u")
    assert editor.document.text == "external"
    first.unlink()
    editor.poll()
    assert editor.document.text == "external"
    editor.execute("e!")
    assert "missing" in editor.status
    editor.execute("w")
    assert not first.exists()
    editor.execute("w!")
    assert first.read_text() == "external\n"
    editor.execute("w")
    assert "written" in editor.status
