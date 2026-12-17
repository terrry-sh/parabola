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
