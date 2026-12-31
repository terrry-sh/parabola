import json
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

from parabola import review_git
from parabola.document import Document
from parabola.editor import Editor
from parabola.rpc import RemoteEditor, dispatch
from parabola.terminal import draw_review


def git(root, *args):
    return (
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Tester",
                "-c",
                "user.email=test@example.org",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            cwd=root,
            check=True,
            capture_output=True,
        )
        .stdout.decode()
        .strip()
    )


def commit(root, message):
    git(root, "add", ".")
    git(root, "commit", "-qm", message)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    file = root / "a.py"
    file.write_text("def value():\n    return 1\n" + "# context\n" * 20 + "print('old')\n")
    (root / "old name").write_text("renamed\n")
    (root / "gone").write_text("bye\n")
    commit(root, "start")
    git(root, "checkout", "-qb", "feature/topic")
    file.write_text(file.read_text().replace("return 1", "return 2").replace("old", "new"))
    (root / "old name").rename(root / "new name")
    (root / "gone").unlink()
    (root / "dir").mkdir()
    (root / "dir/b").write_text("one\ntwo\nthree\n")
    (root / "bin").write_bytes(b"\x00\x01")
    (root / "uv.lock").write_text("lockfile")
    commit(root, "change")
    git(root, "switch", "-q", "main")
    (root / "main-only").write_text("unrelated\n")
    commit(root, "unrelated")
    return root


@pytest.fixture
def editor(repo):
    editor = Editor(Document.open(repo / "a.py"))
    try:
        yield editor
    finally:
        editor.close()


def wait(editor, condition=lambda state: any(r["kind"] == "insert" for r in state["rows"]), width=100):
    deadline = monotonic() + 6
    while monotonic() < deadline:
        editor.poll()
        state = editor.view(0, 30, 0, width)["review"]
        if state and condition(state):
            return state
        sleep(0.01)
    raise AssertionError(state)


def keys(editor, *sequence):
    for key in sequence:
        editor.feed(key)


def start(editor):
    editor.execute("review main...feature/topic")
    return wait(editor)


def test_pinned_branch_and_root_comparisons(repo):
    branch = review_git.compare(repo, "main...feature/topic")
    assert "main-only" not in branch.files
    assert len(branch.commits) == 1
    assert branch.files["new name"].source == "old name"
    assert branch.files["bin"].binary
    assert branch.files["gone"].removed == 1
    assert "main-only" in review_git.compare(repo, "main..feature/topic").files
    assert len(review_git.compare(repo, "commit " + branch.base).files) == 3
    assert not review_git.compare(repo, "main").files
    with pytest.raises(ValueError):
        review_git.compare(repo, "--bad...main")


def test_picker_splits_buffer_isolation_and_navigation(editor, repo):
    keys(editor, "I", "!", "<Esc>")
    editor.execute("vsplit")
    original = editor.pane_layout()
    keys(editor, " ", "R")
    assert wait(editor, lambda v: "menu" in v)["menu"]["title"] == "Feature branch"
    keys(editor, *"topic", "<CR>", *"main", "<CR>")
    state = wait(editor)
    assert state["title"] == "main...feature/topic"
    assert any(row["kind"] == "fold" for row in state["rows"])
    assert any(row["kind"] == "insert" and row["new"]["text"] == "    return 2" for row in state["rows"])
    assert editor.pane_layout()["overlay"]
    editor.paste("must not edit")
    keys(editor, "]", "c", "j")
    assert editor.review.row().old == 2
    keys(editor, "t")
    split = editor.view(0, 30, 0, 160)["review"]
    row = split["rows"][split["cursor_row"]]
    assert row["old"]["number"] == row["new"]["number"] == 2
    assert row["old"]["emphasis"] and row["new"]["highlights"]
    keys(editor, "<C-w>", "l", "t")
    assert editor.review.row().new == 2
    keys(editor, "g", "f")
    assert editor.review.menu.title.endswith("read only")
    keys(editor, "<Esc>", "q")
    assert editor.pane_layout() == original
    assert editor.document.text.startswith("!")
    editor.feed("u")
    assert editor.document.text.startswith("def")
    assert git(repo, "branch", "--show-current") == "main"
    assert git(repo, "status", "--porcelain") == ""


def test_comments_export_restore_and_new_commits(editor, repo, tmp_path):
    start(editor)
    keys(editor, "]", "c", "j", "c", "<Tab>")
    editor.paste("Why change?\nPlease explain.")
    keys(editor, "<C-s>")
    assert editor.review.store.comments[0]["side"] == "old"
    assert editor.review.store.comments[0]["type"] == "Issue"
    keys(editor, "R", "r")
    assert editor.review.path == "bin"
    editor.feed("r")
    wait(editor, lambda v: v["path"] == "dir/b" and any(r["kind"] == "insert" for r in v["rows"]))
    keys(editor, "j", "j", "v", "j", "c", "!", "<C-s>")
    note = editor.review.store.comments[1]
    assert (note["start"], note["end"]) == (1, 2)
    keys(editor, "x")
    assert note["resolved"]
    editor.execute(f"review-export {tmp_path}/review.md")
    assert "a.py:2 (old)" in (tmp_path / "review.md").read_text()
    editor.execute(f"review-export {tmp_path}/review.json")
    assert json.loads((tmp_path / "review.json").read_text())["comments"][1]["resolved"]
    editor.feed("q")
    other = Editor(root=repo)
    try:
        start(other)
        assert other.review.path == "dir/b"
        assert other.review.store.reviewed("a.py")
        assert other.review.store.comments[0]["text"] == "Why change?\nPlease explain."
        previous = other.review.comparison.head
        git(repo, "switch", "-q", "feature/topic")
        (repo / "a.py").write_text("def value(): return 3\n")
        commit(repo, "new commit")
        other.feed("<C-r>")
        wait(other, lambda v: v["head"] != previous)
        assert other.review.store.comments[0]["outdated"]
        assert not other.review.store.reviewed("a.py")
        assert other.review.store.reviewed("bin")
        assert not other.review.store.comments[1]["outdated"]
        assert "Outdated comments" in other.review.store.export()
    finally:
        other.close()


def test_review_filters_history_search_and_blame(editor):
    start(editor)
    keys(editor, "/", *"three", "<CR>")
    wait(editor, lambda v: v["path"] == "dir/b")
    assert editor.review.row().new == 3
    editor.feed("B")
    wait(editor, lambda v: any((r.get("new") or {}).get("author") == "Tester" for r in v["rows"]))
    keys(editor, "p", *".lock", "<CR>")
    assert editor.review.visible == ["uv.lock"]
    assert len(editor.review.rows("uv.lock")) == 1
    keys(editor, " ")
    wait(editor, lambda v: any(r.get("new", {}).get("no_newline") for r in v["rows"]))
    keys(editor, "L")
    state = wait(editor, lambda v: "menu" in v)
    assert "change" in state["menu"]["labels"][0]
    editor.feed("<CR>")
    wait(editor, lambda v: v["title"].startswith("commit "))
    editor.feed("q")
    wait(editor, lambda v: v["title"] == "main...feature/topic" and "menu" in v)


def test_source_jump_resume_and_editor_note(repo):
    git(repo, "switch", "-q", "feature/topic")
    editor = Editor(root=repo)
    try:
        start(editor)
        keys(editor, "]", "c", "j", "j", "g", "f")
        assert not editor.reviewing
        assert editor.document.path == repo / "a.py"
        assert editor.document.coordinates(editor.cursor) == (1, 0)
        keys(editor, " ", "R")
        assert editor.review.row().new == 2
        editor.feed("q")
        editor.execute("review-note")
        keys(editor, *"question", "<C-s>")
        assert editor.review.store.comments[0]["start"] == 2
    finally:
        editor.close()


@pytest.mark.parametrize("width", [1, 38, 80, 150])
def test_review_rendering_and_paste(editor, width):
    start(editor)

    def write(y, x, text, style):
        assert 0 <= y < 20 and 0 <= x < width, (x, y, text)

    def move(y, x):
        assert 0 <= y < 20 and 0 <= x < width

    screen = SimpleNamespace(addstr=write, move=move, erase=lambda: None)
    styles = SimpleNamespace(attr=lambda *scopes: scopes)
    for key in ("w", "<F3>", "<F3>", "?", "<Esc>", "C", "界", "<CR>", "b", "<C-s>"):
        editor.feed(key)
        view = editor.view(0, 18, 0, width)["review"]
        draw_review(screen, view, 20, width, styles)
    assert editor.review.store.comments[-1]["text"] == "界\nb"


def test_live_review_clients(repo, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    address = Path("r.sock")
    process = subprocess.Popen(
        [sys.executable, "-m", "parabola", "--listen", str(address), "--review", "main...feature/topic", str(repo)],
        stderr=subprocess.PIPE,
    )
    try:
        deadline = monotonic() + 5
        while True:
            try:
                ui = RemoteEditor(address)
                break
            except (FileNotFoundError, ConnectionRefusedError):
                if monotonic() >= deadline or process.poll() is not None:
                    raise
                sleep(0.01)
        agent = RemoteEditor(address)
        try:
            state = wait(ui)
            snapshot = agent.call("parabola.review")
            request = {
                "base": state["base"],
                "head": snapshot["head"],
                "path": "a.py",
                "start": 2,
                "text": "Agent note",
            }
            identifier = agent.call("parabola.review_comment", request)
            wait(ui, lambda v: any(row["note"] == identifier for row in v["rows"]))
            with pytest.raises(ValueError):
                agent.call("parabola.review_comment", request | {"head": "stale"})
            agent.call("parabola.review_resolve", request | {"id": identifier, "resolved": True})
            assert agent.call("parabola.review")["comments"][0]["resolved"]
            keys(ui, "q", ":", "q", "a", "<CR>")
            assert process.wait(timeout=3) == 0
        finally:
            ui.close()
            agent.close()
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=3)
        assert not process.stderr.read()


def test_no_checkout_and_invalid_refs(tmp_path, editor):
    other = Editor(root=tmp_path)
    try:
        other.execute("review")
        assert "No Git" in other.status
        assert dispatch(other, [0, 1, "parabola.review", []])[2]
    finally:
        other.close()
    editor.execute("review bad...missing")
    state = wait(editor, lambda v: not editor.review.request)
    assert state["status"] and state["rows"] == []


def test_watch_pauses_during_draft_and_reconciles_changes(editor, repo):
    state = start(editor)
    editor.execute("review-watch")
    keys(editor, "]", "c", "j", "c")
    editor.paste("Original behaviour")
    git(repo, "switch", "-q", "feature/topic")
    (repo / "a.py").write_text("# updated\n")
    commit(repo, "adjustment")
    editor.poll()
    assert editor.review.watching is None
    assert editor.review.comparison.head == state["head"]
    editor.feed("<C-s>")
    wait(editor, lambda v: v["head"] != state["head"])
    assert editor.review.store.comments[0]["outdated"]
    assert editor.review.store.comments[0]["revision"] == state["base"]


def test_annotation_edits_tree_and_unreviewed_filter(editor):
    start(editor)
    keys(editor, "C", "a", "<CR>", "b", "<Up>", "!", "<C-s>", "e", "?", "<C-s>")
    assert editor.review.store.comments[0]["text"] == "a!\nb?"
    keys(editor, "d", "j", "<CR>")
    assert editor.review.store.comments == []
    keys(editor, "H", "r")
    assert "a.py" not in editor.review.visible
    keys(editor, "H", "[", "f")
    assert editor.review.path == "a.py"
    editor.view(0, 30)
    keys(editor, "<F3>", "j", "j", " ")
    assert "dir" in editor.review.directories
    assert not any("dir/b" == name for _, name, _ in editor.review.tree())
    keys(editor, " ", "j", "<CR>")
    assert editor.review.focus == "diff"
    assert editor.review.path == "dir/b"


def test_invalid_records_and_concurrent_saves_preserve_feedback(editor, repo):
    start(editor)
    other = Editor(root=repo)
    try:
        start(other)
        keys(editor, "C", "a", "<C-s>")
        path = editor.review.store.path
        before = path.read_bytes()
        keys(other, "C", "b", "<C-s>")
        assert "another session" in other.review.message
        assert path.read_bytes() == before
        assert "b" in other.review.store.export()
    finally:
        other.close()
    editor.feed("q")
    path.write_text('{"version": 1, "target": "main...feature/topic", "position": {"index": -1}}')
    fresh = Editor(root=repo)
    try:
        start(fresh)
        assert fresh.review.store.error
    finally:
        fresh.close()
    assert json.loads(path.read_text())["position"]["index"] == -1


def test_unchanged_renames_non_regular_and_remote_refs(repo):
    git(repo, "switch", "-q", "feature/topic")
    (repo / "link").symlink_to("/does/not/exist")
    (repo / "empty").touch()
    commit(repo, "add files")
    git(repo, "update-ref", "refs/remotes/origin/topic", "HEAD")
    comparison = review_git.compare(repo, "main...origin/topic")
    assert "origin/topic" in review_git.branches(repo)[0]
    assert "Symlink" in review_git.load_diff(repo, comparison.files["link"]).note
    assert "Empty" in review_git.load_diff(repo, comparison.files["empty"]).note
    assert "Renamed" in review_git.load_diff(repo, comparison.files["new name"]).note


def test_hidden_lines_keep_comment_anchors_across_layouts(editor):
    start(editor)
    keys(editor, "]", "c", "j", "c", "!", "<C-s>", "t", "t")
    state = editor.view(0, 24, 0, 120)["review"]
    assert state["layout"] == "collapsed"
    assert any("old 2" in row["text"] for row in state["rows"])
    editor.feed("<CR>")
    assert editor.review.row().old == 2
    review = editor.review
    rev = review.comparison
    identifier = review.rpc(
        "parabola.review_comment",
        [{"base": rev.base, "head": rev.head, "path": "a.py", "start": 14, "text": "Read this"}],
    )
    rows = review.rows("a.py")
    index = next(i for i, row in enumerate(rows) if row.note == identifier)
    assert rows[index - 1].new == 14
    assert review.row().old == 2


def test_cursor_stays_on_current_file_when_previous_file_is_loading(editor):
    start(editor)
    review = editor.review
    review.cache.clear()
    review.jump("dir/b")
    review.screen_row = 18
    state = editor.view(0, 24)["review"]
    assert state["rows"][state["cursor_row"]]["path"] == "dir/b"


def test_working_and_staged_snapshots(editor, repo):
    path = repo / "a.py"
    path.write_text("staged\n")
    git(repo, "add", "a.py")
    path.write_text("disk\n")
    (repo / "other").write_text("new file\n")
    (repo / ".git/info/exclude").write_text("ignored\n")
    (repo / "ignored").write_text("ignored\n")
    index = (repo / ".git/index").read_bytes()
    keys(editor, "I", *"# unsaved ", "<Esc>")
    editor.execute("review working")
    wait(editor)
    review = editor.review
    snapshot = review.comparison
    assert set(snapshot.files) == {"a.py", "other"}
    assert snapshot.files["a.py"].frozen.text.startswith("# unsaved def")
    assert review_git.load_diff(repo, snapshot.files["other"]).after == ["new file\n"]
    (repo / "other").write_text("different\n")
    assert snapshot.files["other"].frozen.text == "new file\n"
    keys(editor, "C", "!", "<C-s>", "<C-r>")
    wait(editor, lambda v: v["head"] != snapshot.head)
    assert not review.store.comments[0]["outdated"]
    editor.execute("review staged")
    wait(editor, lambda v: v["title"] == "staged")
    assert list(review.comparison.files) == ["a.py"]
    assert review_git.load_diff(repo, review.comparison.files["a.py"]).after == ["staged\n"]
    assert not review.store.comments
    assert (repo / ".git/index").read_bytes() == index
    assert path.read_text() == "disk\n"
    assert editor.document.dirty


def test_branch_plus_working_and_picker(editor, repo):
    git(repo, "switch", "-q", "feature/topic")
    (repo / "dir/b").write_text("uncommitted\n")
    (repo / "added").write_text("new\n")
    editor.execute("review main --working")
    wait(editor)
    comparison = editor.review.comparison
    assert comparison.base == git(repo, "merge-base", "main", "HEAD")
    assert "main-only" not in comparison.files
    assert comparison.files["dir/b"].frozen.text == "uncommitted\n"
    assert comparison.files["gone"].status == "D"
    assert comparison.files["new name"].source == "old name"
    assert comparison.files["added"].added == 1
    editor.execute("review")
    wait(editor, lambda v: "menu" in v)
    keys(editor, *"working tree", "<CR>")
    wait(editor, lambda v: v["title"] == "working")
    assert set(editor.review.visible) == {"added", "dir/b"}
    editor.execute("review")
    wait(editor, lambda v: "menu" in v)
    keys(editor, *"staged", "<CR>")
    wait(editor, lambda v: v["title"] == "staged")
    assert not editor.review.visible
    editor.execute("review")
    wait(editor, lambda v: "menu" in v)
    keys(editor, *"+ working", "<CR>", *"main", "<CR>")
    wait(editor, lambda v: v["title"] == "main --working")
    assert editor.review.comparison.head == comparison.head


def test_unsaved_new_file_roundtrip_and_refresh(editor, repo):
    new = repo / "unsaved.py"
    editor.open_path(new)
    keys(editor, "i", *"first", "<Esc>")
    editor.execute("review working")
    state = wait(editor)
    assert state["path"] == "unsaved.py"
    keys(editor, "]", "c", "j", "g", "f")
    assert not editor.reviewing and editor.document.dirty
    editor.execute("review-note")
    keys(editor, *"note", "<C-s>", "q", "A", "!", "<Esc>", " ", "R", "<C-r>")
    wait(editor, lambda v: v["head"] != state["head"])
    assert editor.review.store.comments[0]["outdated"]
    assert not new.exists()


def test_unborn_local_review(tmp_path):
    git(tmp_path, "init", "-qb", "main")
    (tmp_path / "first").write_text("one\n")
    git(tmp_path, "add", "first")
    (tmp_path / "second").write_text("two\n")
    assert list(review_git.compare(tmp_path, "staged").files) == ["first"]
    assert list(review_git.compare(tmp_path, "working").files) == ["first", "second"]


def test_combined_commit_picker_isolates_nonadjacent_patches(editor, repo):
    for name in ("first", "skipped", "third"):
        (repo / name).write_text(name + "\n")
        commit(repo, name)
    objects = git(repo, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)")
    index = (repo / ".git/index").read_bytes()
    editor.execute("review-commits HEAD~3..HEAD")
    state = wait(editor, lambda v: "menu" in v)
    assert state["menu"]["labels"][0].endswith("third")
    keys(editor, " ", "<Down>", " ", "<CR>")
    wait(editor, lambda v: v["head"].startswith("selection:"))
    comparison = editor.review.comparison
    assert list(comparison.files) == ["first", "third"]
    assert review_git.load_diff(repo, comparison.files["third"]).after == ["third\n"]
    assert [title for _, title in comparison.commits] == ["third", "first"]
    assert (repo / ".git/index").read_bytes() == index
    assert git(repo, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)") == objects
    editor.feed("q")
    wait(editor, lambda v: "menu" in v and len(v["menu"]["labels"]) == 3)
    assert "skipped" in editor.review.visible


def test_dependent_commit_selection_reports_conflict(repo):
    (repo / "dependency").write_text("one\n")
    commit(repo, "add dependency")
    (repo / "dependency").write_text("two\n")
    commit(repo, "use dependency")
    with pytest.raises(ValueError, match="Include its dependencies"):
        review_git.combine(repo, ["HEAD~2", "HEAD"])
    assert git(repo, "status", "--porcelain") == ""


def test_incremental_scope_refreshes_on_resume_and_includes_reverts(editor, repo):
    start(editor)
    review = editor.review
    original = review.comparison.head
    keys(editor, "C", "!", "<C-s>", "r", "r", "q")
    git(repo, "switch", "-q", "feature/topic")
    (repo / "dir/b").unlink()
    (repo / "a.py").write_text("return 3\n")
    commit(repo, "follow up")
    keys(editor, " ", "R", "o", "j", "<CR>")
    wait(editor, lambda v: v["base"] == original)
    assert set(review.visible) == {"a.py", "dir/b"}
    assert review.comparison.files["dir/b"].status == "D"
    assert not review.store.comments
    keys(editor, "l", "<CR>")
    wait(editor, lambda v: v["title"].startswith("commit "))
    editor.feed("q")
    wait(editor, lambda v: v["title"].startswith("Since ") and "menu" in v)
    keys(editor, "<Esc>", "q")
    wait(editor, lambda v: v["title"] == "main...feature/topic")
    assert review.store.comments[0]["outdated"]
    assert review.store.checkpoint == original
    keys(editor, "o", "j", "j", "<CR>")
    assert "bin" not in review.visible and "a.py" in review.visible
    keys(editor, "o", "j", "j", "j", "<CR>")
    assert review.visible == ["a.py"]
    keys(editor, "o", "<CR>")
    assert len(review.visible) == len(review.comparison.files)
    editor.execute("review-checkpoint")
    assert review.store.checkpoint == git(repo, "rev-parse", "HEAD")
    editor.execute("review-since")
    wait(editor, lambda v: "No new commits" in v["status"])


def test_suggestion_range_modal_drafts_and_export(editor, repo):
    original = editor.document.text
    start(editor)
    keys(editor, "]", "c", "j", "j", "v", "j", "s")
    review = editor.review
    assert review.draft["original"] == "    return 2\n# context"
    assert review.composer.mode == "normal"
    keys(editor, "$", "r", "3", "<C-s>")
    note = review.store.comments[0]
    assert (note["start"], note["end"]) == (2, 3)
    assert note["replacement"] == "    return 3\n# context"
    assert "```suggestion\n       return 3" in review.store.export()
    assert json.loads(review.store.export(True))["comments"][0]["replacement"] == note["replacement"]
    keys(editor, "e", "A", "!", "<Esc>", "<Esc>")
    assert review.draft is None and not note["replacement"].endswith("!")
    keys(editor, "S", *"first draft", "<Esc>", "c", "i", "w", *"pass", "<Esc>", "u", "<C-r>", ":", "w", "<CR>")
    assert review.store.comments[-1]["text"] == "first pass"
    assert editor.document.text == original and not editor.document.dirty
    assert git(repo, "status", "--porcelain") == ""


def test_fuzzy_focus_sticky_and_regex(editor):
    start(editor)
    review = editor.review
    keys(editor, "z", "&", "G")
    state = editor.view(0, 8, 0, 100)["review"]
    assert state["rows"][0]["sticky"]
    assert state["rows"][state["cursor_row"]]["new"]["number"] == 23
    assert {r["path"] for r in state["rows"]} == {"a.py"}
    keys(editor, "F", *"drb", "<CR>")
    wait(editor, lambda v: v["path"] == "dir/b" and any(r["kind"] == "insert" for r in v["rows"]))
    keys(editor, "G", "j")
    assert review.path == "dir/b" and review.row().new == 3
    keys(editor, "g", "g", "/", "<C-r>", *"^t.o$", "<CR>")
    state = editor.view(0, 10, 0, 100)["review"]
    assert state["rows"][state["cursor_row"]]["new"]["emphasis"] == [[0, 3]]
    keys(editor, "/", "[", "<CR>")
    assert "Invalid" in review.message
    keys(editor, "z", "p", *r"^(dir/|a\.py$)", "<CR>")
    assert review.visible == ["a.py", "dir/b"]
    keys(editor, "X", *r"\.py$", "<CR>")
    assert review.visible == ["dir/b"]
    keys(editor, "o", "<CR>")
    assert len(review.visible) == len(review.comparison.files)


def test_configurable_review_keys(repo, tmp_path):
    from parabola.config import Config

    config = tmp_path / "config.toml"
    config.write_text('[keys.review]\nJ = "]f"\nzz = ":review-scope"\nr = false\n')
    editor = Editor(root=repo, config=Config.load(config))
    try:
        start(editor)
        keys(editor, "r", "J")
        assert editor.review.path == "bin" and not editor.review.store.marks
        keys(editor, "z", "z")
        assert editor.review.menu.title == "Review scope"
        keys(editor, "<Esc>", "C", "J", "r", "z", "z", "<C-s>")
        assert editor.review.store.comments[0]["text"] == "Jrzz"
    finally:
        editor.close()


def wait_revert(editor):
    return wait(editor, lambda v: not editor.review.request and not editor.review.loading and "menu" not in v)


def test_review_revert_confirm_grouped_changes_and_undo(editor, repo):
    path = repo / "a.py"
    original = path.read_text()
    edited = original.replace("return 1", "return 99").replace("# context", "# more", 1).replace("old", "last")
    path.write_text(edited)
    editor.execute("review working")
    wait(editor)
    keys(editor, "]", "c", "u")
    assert editor.review.menu.action == "revert"
    keys(editor, "<CR>")
    assert path.read_text() == edited
    keys(editor, "u", "y")
    state = wait_revert(editor)
    assert "U to undo" in state["status"]
    assert path.read_text() == original.replace("old", "last")
    assert editor.document.text + editor.document.final_ending == path.read_text()
    assert not editor.document.dirty
    assert git(repo, "diff", "--cached") == ""
    keys(editor, "g", "g", "]", "c")
    editor.execute("review-revert-hunk")
    keys(editor, "y")
    wait_revert(editor)
    assert path.read_text() == original
    assert not editor.review.visible
    keys(editor, "U")
    wait_revert(editor)
    assert path.read_text() == original.replace("old", "last")
    editor.execute("review-undo")
    wait_revert(editor)
    assert path.read_text() == edited
    keys(editor, "q", "u")
    assert editor.document.text + editor.document.final_ending == original.replace("old", "last")


def test_review_revert_dirty_buffer_without_writing(editor, repo):
    path = repo / "a.py"
    original = path.read_text()
    keys(editor, "I", "#", "<Esc>", "G", "A", "!", "<Esc>")
    modified = editor.document.text
    editor.execute("review working")
    wait(editor)
    keys(editor, "]", "c", "j", "u")
    assert "buffer" in editor.review.menu.title
    keys(editor, "y")
    wait_revert(editor)
    assert editor.document.text == modified[1:]
    assert path.read_text() == original
    assert editor.document.dirty
    keys(editor, "U")
    wait_revert(editor)
    assert editor.document.text == modified
    assert path.read_text() == original


def test_review_unstage_one_hunk_keeps_disk_and_unsaved_edits(editor, repo):
    path = repo / "a.py"
    original = path.read_text()
    staged = original.replace("return 1", "return 2").replace("old", "staged")
    path.write_text(staged)
    git(repo, "add", "a.py")
    path.write_text("other work\n")
    keys(editor, "I", "#", "<Esc>")
    unsaved = editor.document.text
    editor.execute("review staged")
    wait(editor)
    keys(editor, "]", "c", "u")
    assert "Unstage" in editor.review.menu.title
    keys(editor, "y")
    wait_revert(editor)
    assert git(repo, "show", ":a.py") == original.replace("old", "staged").strip()
    assert path.read_text() == "other work\n"
    assert editor.document.text == unsaved
    keys(editor, "U")
    wait_revert(editor)
    assert git(repo, "show", ":a.py") == staged.strip()
    assert path.read_text() == "other work\n"


@pytest.mark.parametrize("target", ["working", "staged"])
@pytest.mark.parametrize("added", [True, False])
def test_review_add_delete_hunk_and_inverse(editor, repo, target, added):
    name = "added path" if added else "gone"
    path = repo / name
    if added:
        path.write_bytes(b"no trailing newline")
        path.chmod(0o755)
    else:
        path.unlink()
    if target == "staged":
        git(repo, "add", "--", name)
    original = git(repo, "status", "--porcelain")
    editor.execute("review " + target)
    wait(editor, lambda v: any(r["kind"] == "hunk" for r in v["rows"]))
    keys(editor, "]", "c", "u", "y")
    wait_revert(editor)
    assert not editor.review.visible
    if target == "staged":
        assert git(repo, "diff", "--cached") == ""
        assert path.exists() == added
    elif added:
        assert not path.exists()
    else:
        assert path.read_bytes() == b"bye\n"
    keys(editor, "U")
    wait_revert(editor)
    assert git(repo, "status", "--porcelain") == original
    if added:
        assert path.read_bytes() == b"no trailing newline"
        assert path.stat().st_mode & 0o111
    else:
        assert not path.exists()


def test_review_revert_only_checked_out_tip(editor, repo):
    start(editor)
    keys(editor, "]", "c", "u")
    assert "Read-only" in editor.review.message
    assert editor.review.menu is None
    git(repo, "switch", "-q", "feature/topic")
    editor._check_external(editor._buffer)
    head = git(repo, "rev-parse", "HEAD")
    editor.execute("revert-hunk")
    keys(editor, "y")
    state = wait_revert(editor)
    assert state["title"] == "main --working"
    assert git(repo, "rev-parse", "HEAD") == head
    assert "return 1" in (repo / "a.py").read_text()
    assert "print('new')" in (repo / "a.py").read_text()
    assert git(repo, "diff", "--cached") == ""
    keys(editor, "U")
    wait_revert(editor)
    assert git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("target", ["working", "staged"])
def test_review_revert_rechecks_after_confirmation(editor, repo, target):
    path = repo / "a.py"
    path.write_text("changed\n")
    if target == "staged":
        git(repo, "add", "a.py")
    editor.execute("review " + target)
    wait(editor)
    keys(editor, "]", "c", "u")
    assert editor.review.menu
    path.write_text("later change\n")
    if target == "staged":
        git(repo, "add", "a.py")
    keys(editor, "y")
    assert "changed" in editor.review.message.lower()
    assert not editor.review.reverts
    assert path.read_text() == "later change\n"
    if target == "staged":
        assert git(repo, "show", ":a.py") == "later change"


def test_review_undo_protects_newer_local_edits(editor, repo):
    path = repo / "a.py"
    path.write_text("replace me\n")
    editor.execute("review working")
    wait(editor)
    keys(editor, "]", "c", "u", "y")
    wait_revert(editor)
    path.write_text("more edits\n")
    keys(editor, "U")
    assert "changed" in editor.review.message
    assert path.read_text() == "more edits\n"


def test_stage_reviewed_only_with_literal_names_and_hidden_files(editor, repo):
    (repo / "gone").unlink()
    (repo / "[a]*").write_text("literal\n")
    (repo / "another").write_text("unreviewed\n")
    editor.execute("review working")
    wait(editor)
    keys(editor, "r", "]", "f", "r")
    assert editor.review.store.reviewed("[a]*")
    assert editor.review.store.reviewed("gone")
    keys(editor, "H", ":", *"stage", "<CR>")
    menu = editor.review.menu
    assert menu.action == "stage" and [name for _, name in menu.items] == ["[a]*", "gone"]
    keys(editor, "<CR>", "<Esc>")
    assert not git(repo, "diff", "--cached")
    editor.execute("review-stage")
    keys(editor, "y")
    wait(editor, lambda v: v["status"] == "Staged reviewed files")
    assert git(repo, "diff", "--cached", "--name-only").splitlines() == ["[a]*", "gone"]
    assert (repo / "another").read_text() == "unreviewed\n"
    assert editor.review.visible == ["another"]


def test_stage_validates_entire_batch_before_updating_index(editor, repo):
    for name in ("one", "two"):
        (repo / name).write_text(name + "\n")
    editor.execute("review working")
    wait(editor)
    keys(editor, "r", "r")
    editor.execute("stage")
    (repo / "two").write_text("other\n")
    keys(editor, "y")
    assert "Nothing staged" in editor.review.message
    assert git(repo, "diff", "--cached") == ""
    editor.execute("stage")
    git(repo, "add", "two")
    keys(editor, "y")
    assert "Index changed" in editor.review.message
    assert git(repo, "diff", "--cached", "--name-only") == "two"


def test_stage_refuses_unsaved_reviewed_buffer(editor, repo):
    (repo / "a.py").write_text("disk\n")
    keys(editor, "I", "!", "<Esc>")
    editor.execute("review working")
    wait(editor)
    keys(editor, "r", ":", *"stage", "<CR>", "y")
    assert "Save reviewed buffers" in editor.review.message
    assert git(repo, "diff", "--cached") == ""


def test_generated_attribute_from_other_branch_and_toggles(editor, repo):
    git(repo, "switch", "-q", "feature/topic")
    (repo / ".gitattributes").write_text("a.py linguist-generated=true\nuv.lock -linguist-generated\n")
    commit(repo, "classify files")
    git(repo, "switch", "-q", "main")
    start(editor)
    assert editor.review.folded == {"a.py"}
    editor.execute("set nogenerated")
    assert not editor.review.folded
    editor.execute("generated")
    assert editor.review.folded == {"a.py"}
    editor.execute("set wrap")
    editor.execute("set noworddiff")
    editor.execute("set relativenumber!")
    state = editor.view(0, 25, 0, 100)["review"]
    assert editor.review.wrap and not editor.review.words
    assert state["rows"][1]["relative"] == 1


def test_review_addresses_counts_and_side_specific_jumps(editor):
    start(editor)
    review = editor.review
    keys(editor, "2", "]", "c")
    assert review.row().hunk == 2
    keys(editor, "1", "4", "G")
    assert review.row().new == 14
    keys(editor, "3", "k")
    assert review.row().new == 11
    editor.execute("o2")
    assert review.row().old == 2 and review.side == "old"
    editor.execute("2")
    assert review.row().new == 2 and review.side == "new"
    editor.execute("999")
    assert "No new line" in review.message
    assert review.row().new == 2
    keys(editor, "2", "]", "f", "3", "G")
    wait(editor, lambda v: review.row().new == 3)
    assert review.path == "dir/b"
    keys(editor, "g", "t")
    assert review.screen_row == 0
    editor.execute("zz")
    assert review.screen_row > 0


def test_paste_range_yank_comment_navigator_and_clear(editor, monkeypatch):
    copied = []
    monkeypatch.setattr("parabola.review.clipboard_text", copied.append)
    start(editor)
    review = editor.review
    keys(editor, "]", "c", "j", "j", "v", "j", "y")
    assert copied == ["    return 2\n# context\n"]
    assert review.selection is None
    keys(editor, "v", "k")
    editor.paste("a question\nsecond line")
    assert review.draft and review.composer.mode == "insert"
    keys(editor, "<C-s>", "Y")
    assert copied[-1] == "a question\nsecond line"
    note = review.store.comments[0]
    assert (note["start"], note["end"]) == (2, 3)
    keys(editor, "S", *"summary", "<C-s>", "<F4>")
    state = editor.view(0, 20, 0, 100)["review"]
    assert state["focus"] == "comments"
    assert state["panels"][0]["title"] == "Comments · 1/2"
    keys(editor, "j", "x", "k", "<CR>")
    assert review.store.comments[1]["resolved"]
    assert review.focus == "diff" and review.row().new == 3
    editor.execute("summary")
    assert len(review.menu.items) == 1
    keys(editor, "<Esc>", "r")
    editor.execute("clearc")
    keys(editor, "<CR>")
    assert len(review.store.comments) == 2
    editor.execute("clearc")
    keys(editor, "y")
    assert not review.store.comments and review.store.marks
    editor.execute("clear")
    keys(editor, "y")
    assert not review.store.marks


def test_tree_path_search_expands_without_moving_and_filter_stats(editor):
    start(editor)
    review = editor.review
    keys(editor, "<F3>", "O", "/", *"dir/b", "<CR>")
    assert review.tree()[review.tree_index][1] == "dir/b"
    assert review.path == "a.py"
    keys(editor, "<CR>")
    assert review.path == "dir/b"
    keys(editor, "<F3>", "i", *"^dir/", "<CR>")
    assert review.visible == ["dir/b"]
    assert "1 visible" in review.summary and "+3 −0" in review.summary
    keys(editor, "e", "b", "<CR>")
    assert not review.visible
    keys(editor, "I", "E", "o")
    assert review.path in review.visible and not review.directories


def test_search_positions_headers_comments_escape_and_help(editor):
    start(editor)
    review = editor.review
    keys(editor, "C", *"a finding", "<C-s>", "/", *"finding", "<CR>")
    state = wait(editor, lambda v: "[1/1]" in v["status"])
    assert state["rows"][state["cursor_row"]]["kind"] == "comment"
    keys(editor, "<Esc>")
    assert editor.reviewing and not review.highlight
    keys(editor, "n")
    assert review.highlight
    keys(editor, "/", *"dir/b", "<CR>")
    wait(editor, lambda v: v["path"] == "dir/b")
    assert review.row().kind == "file"
    keys(editor, "/", *"return", "<CR>")
    wait(editor, lambda v: "[1/2]" in v["status"])
    keys(editor, "n")
    assert "[2/2]" in editor.view(0, 30, 0, 100)["review"]["status"]
    keys(editor, "?", "/", *"scope", "<CR>")
    assert all("scope" in label.lower() for label, _ in review.menu.matches())
    keys(editor, "?")
    assert review.menu is None


def test_sidebar_commit_selection_and_narrow_panel_rendering(editor, repo):
    git(repo, "switch", "-q", "feature/topic")
    (repo / "last").write_text("one more\n")
    commit(repo, "more")
    start(editor)
    keys(editor, "C", "!", "<C-s>", "<F5>", " ")
    for width in (38, 100, 150):
        height = 14
        view = editor.view(0, height - 2, 0, width)["review"]
        assert [p["name"] for p in view["panels"]] == ["comments", "commits"]

        def position(y, x, *args, width=width, height=height):
            assert 0 <= x < width and 0 <= y < height

        screen = SimpleNamespace(addstr=position, move=position, erase=lambda: None)
        draw_review(screen, view, height, width, SimpleNamespace(attr=lambda *scopes: scopes))
    keys(editor, " ", "<CR>")
    wait(editor, lambda v: v["head"].startswith("selection:"))
    assert {subject for _, subject in editor.review.comparison.commits} == {"change", "more"}


def test_review_settings_plain_draft_and_modal_toggle(repo, tmp_path):
    from parabola.config import Config

    config = tmp_path / "config.toml"
    config.write_text(
        "[review]\nvim-comments=false\nsingle-file=true\nshow-commits=true\nrelative-line-numbers=true\n"
    )
    editor = Editor(root=repo, config=Config.load(config))
    try:
        start(editor)
        review = editor.review
        assert review.relative and review.single and review.show_commits
        keys(editor, "S", *"one", "<C-j>", *"two", "<CR>")
        assert review.store.comments[0]["text"] == "one\ntwo"
        keys(editor, "S", "!", "<Esc>")
        assert review.draft is None
        editor.execute("set vim")
        keys(editor, "S", "!", "<Esc>")
        assert review.composer.mode == "normal"
        keys(editor, "<Esc>")
        editor.execute("set minimal")
        assert editor.pane_layout()["review_minimal"]
        assert editor.view(0, 24, 0, 130)["review"]["panel"] == 0
        editor.execute("set nominimal")
        assert editor.view(0, 24, 0, 130)["review"]["panel"] > 0
    finally:
        editor.close()
    config.write_text("[review]\nword-diff=7\n")
    with pytest.raises(TypeError, match="review.word-diff"):
        Config.load(config)


def test_review_theme_preview_and_context_collapse(editor):
    start(editor)
    review = editor.review
    before = editor.theme
    editor.execute("theme")
    editor.feed("<Down>" if review.menu.selected == 0 else "<Up>")
    preview = editor.view(0, 25, 0, 100)["review"]["preview_theme"]
    assert preview != before
    editor.feed("<Esc>")
    assert editor.theme == before
    editor.execute("theme " + preview["name"])
    assert editor.theme == preview
    rows = review.rows(review.path)
    fold = next(i for i, row in enumerate(rows) if row.kind == "fold")
    review.move(fold)
    editor.feed("<CR>")
    assert review.row().kind == "context"
    editor.feed("<CR>")
    assert review.row().kind == "fold"
    editor.execute("wq")
    assert not editor.reviewing and not editor.closed


def test_review_leader_aliases_and_search_repeat(editor):
    start(editor)
    review = editor.review
    keys(editor, ";", "n", ";", "s", ";", "f")
    assert review.relative and review.show_commits and review.single
    keys(editor, ";", "p", *"drb", "<CR>")
    wait(editor, lambda v: review.path == "dir/b" and "dir/b" in review.cache)
    keys(editor, ";", "c", "!", "<C-s>")
    assert review.store.comments[0]["path"] == ""
    keys(editor, "/", "t", "<CR>")
    assert review.row().new == 2
    keys(editor, "n")
    assert review.row().new == 3
    keys(editor, "N")
    assert review.row().new == 2


def test_unstaged_revert_and_undo_preserve_the_index(editor, repo):
    path = repo / "a.py"
    path.write_text("staged version\n")
    git(repo, "add", "a.py")
    git(repo, "rm", "gone")
    path.write_text("unstaged version\n")
    editor.execute("review unstaged")
    wait(editor)
    assert editor.review.visible == ["a.py"]
    diff = editor.review.cache["a.py"].diff
    assert diff.before == ["staged version\n"]
    assert diff.after == ["unstaged version\n"]
    keys(editor, "]", "c", "u", "y")
    wait_revert(editor)
    assert not editor.review.visible
    assert path.read_text() == "staged version\n"
    keys(editor, "U")
    wait(editor)
    assert path.read_text() == "unstaged version\n"
    assert git(repo, "show", ":a.py") == "staged version"
    assert git(repo, "diff", "--cached", "--name-only").splitlines() == ["a.py", "gone"]


def test_unstaged_revert_rechecks_index_after_confirmation(editor, repo):
    path = repo / "a.py"
    path.write_text("working copy\n")
    editor.execute("review unstaged")
    wait(editor)
    keys(editor, "]", "c", "u")
    path.write_text("other staged version\n")
    git(repo, "add", "a.py")
    path.write_text("working copy\n")
    keys(editor, "y")
    assert "Index changed" in editor.review.message
    assert path.read_text() == "working copy\n"
    assert git(repo, "show", ":a.py") == "other staged version"


def test_unstaged_includes_dirty_buffer_when_disk_matches_index(editor, repo):
    path = repo / "a.py"
    path.write_text("staged\n")
    git(repo, "add", "a.py")
    editor._check_external(editor._buffer)
    keys(editor, "I", "!", "<Esc>")
    editor.execute("review unstaged")
    wait(editor)
    diff = editor.review.cache["a.py"].diff
    assert diff.before == ["staged\n"] and diff.after == ["!staged\n"]
    keys(editor, "]", "c", "u", "y")
    wait_revert(editor)
    assert not editor.review.visible
    keys(editor, "U")
    wait(editor)
    assert editor.document.text == "!staged"
    assert path.read_text() == "staged\n"


def test_local_watch_defers_during_draft_and_pauses_on_switch(editor, repo):
    path = repo / "sample"
    path.write_text("first\n")
    editor.execute("review working")
    old = wait(editor)
    editor.execute("review-watch")
    keys(editor, "C", "a")
    path.write_text("second\n")
    editor.poll()
    assert editor.review.watching is None
    keys(editor, "<C-s>")
    wait(editor, lambda v: v["head"] != old["head"])
    assert editor.review.store.comments[0]["outdated"]
    git(repo, "switch", "-q", "feature/topic")
    editor.review.next_check = 0
    wait(editor, lambda v: not editor.review.watch)
    assert "Checkout changed" in editor.review.message
    assert editor.review.comparison.branch == "main"


def test_review_ignore_negation_progress_and_hidden_comment(editor, repo):
    (repo / ".tuicrignore").write_text("*.py\ndir/*\n!dir/b\n")
    start(editor)
    review = editor.review
    assert "a.py" not in review.visible and "dir/b" in review.visible
    assert review.stats().startswith("0/5 reviewed")
    editor.execute("set noignore")
    keys(editor, "g", "g", "C", "!", "<C-s>")
    assert review.store.comments[0]["path"] == "a.py"
    editor.execute("set ignore!")
    keys(editor, "@", "<CR>")
    assert review.menu.action == "note"
    assert review.path in review.visible and "a.py" not in review.visible
    assert "a.py" in review.store.export()


def test_untracked_and_ignore_toggles_exclude_staging_candidates(editor, repo):
    (repo / ".tuicrignore").write_text(".tuicrignore\nnew\n")
    (repo / "new").write_text("untracked\n")
    (repo / "gone").write_text("edited\n")
    editor.execute("review unstaged")
    wait(editor)
    assert editor.review.visible == ["gone"]
    editor.execute("set noignore")
    keys(editor, "g", "g", "r", "r", "r")
    editor.execute("set nountracked")
    assert editor.review.visible == ["gone"]
    editor.execute("set untracked!")
    assert "new" in editor.review.visible
    editor.execute("set ignore")
    editor.execute("stage")
    assert editor.review.menu.items == [("gone", "gone")]
    keys(editor, "y")
    wait(editor, lambda v: v["status"] == "Staged reviewed files")
    assert git(repo, "diff", "--cached", "--name-only") == "gone"


def test_custom_comment_types_survive_config_changes(editor, repo, tmp_path):
    from parabola.config import Config

    config = tmp_path / "config.toml"
    config.write_text('[review]\ncomment-types = ["Nit", "Blocker"]\n')
    custom = Editor(root=repo, config=Config.load(config))
    try:
        start(custom)
        keys(custom, "C", "<Tab>", "!", "<C-s>")
        assert custom.review and custom.review.store.comments[0]["type"] == "Blocker"
    finally:
        custom.close()
    start(editor)
    assert "**Blocker**" in editor.review.store.export()
    keys(editor, "e", "<Tab>", "<C-s>")
    assert editor.review.store.comments[0]["type"] == "Note"
    for invalid in ('["Nit", "Nit"]', '[""]', "[]", '[" leading"]'):
        config.write_text(f"[review]\ncomment-types = {invalid}\n")
        with pytest.raises(ValueError, match="comment-types"):
            Config.load(config)


def test_saved_review_cli_uses_snapshot_even_if_ref_deleted(editor, repo):
    def cli(*args):
        return subprocess.run(
            [sys.executable, "-m", "parabola", *args, str(repo)], check=False, capture_output=True, text=True
        )

    start(editor)
    keys(editor, "C", *"Fix this", "<C-s>", "r", "q")
    store = editor.review.store
    original = store.path.read_bytes()
    git(repo, "branch", "-D", "feature/topic")
    result = cli("--list-reviews", "--json")
    assert result.returncode == 0, result.stderr
    (item,) = json.loads(result.stdout)
    assert item["target"] == "main...feature/topic"
    assert item["comments"] == item["reviewed_files"] == 1
    assert cli("--review", item["target"], "--stdout").stdout == store.export()
    assert json.loads(cli("--review", item["target"], "--stdout", "--json").stdout) == json.loads(store.export(True))
    missing = cli("--review", "working", "--stdout")
    assert missing.returncode == 1 and "No saved review" in missing.stderr
    assert store.path.read_bytes() == original


def test_unstaged_watch_detects_index_only_change_and_guards_undo(editor, repo):
    path = repo / "a.py"
    original = path.read_text()
    path.write_text("local edit\n")
    editor.execute("review unstaged")
    wait(editor)
    keys(editor, "]", "c", "u", "y")
    wait_revert(editor)
    assert path.read_text() == original
    old_base = editor.review.comparison.base
    path.write_text("new staged version\n")
    git(repo, "add", "a.py")
    path.write_text(original)
    editor.execute("review-watch")
    wait(editor, lambda state: state["base"] != old_base and "a.py" in editor.review.cache)
    assert editor.review.cache["a.py"].diff.before == ["new staged version\n"]
    keys(editor, "U")
    assert "Index changed" in editor.review.message
    assert path.read_text() == original
    assert git(repo, "show", ":a.py") == "new staged version"


@pytest.mark.parametrize("target", ["working", "unstaged", "staged", "main...feature/topic"])
def test_undo_immediately_after_confirming_a_revert(editor, repo, target):
    path = repo / "a.py"
    if target == "main...feature/topic":
        git(repo, "switch", "-q", "feature/topic")
        editor._check_external(editor._buffer)
    else:
        path.write_bytes(b"changed without a final newline")
        if target == "staged":
            git(repo, "add", "a.py")
    disk = path.read_bytes()
    index = git(repo, "rev-parse", ":a.py")
    head = git(repo, "rev-parse", "HEAD")
    editor.execute("review " + target)
    wait(editor)
    keys(editor, "]", "c", "u", "y")
    assert editor.review.request and editor.review.request[0] == "revert"
    if target == "staged":
        assert git(repo, "rev-parse", ":a.py") != index
    else:
        assert path.read_bytes() != disk
    # The next key can arrive before the worker has finished refreshing the diff.
    keys(editor, "U")
    state = wait_revert(editor)
    assert path.read_bytes() == disk
    assert git(repo, "rev-parse", ":a.py") == index
    assert git(repo, "rev-parse", "HEAD") == head
    assert not editor.review.reverts
    assert "Hunk restored" in state["status"]


def test_jump_to_hunk_from_tree_then_revert_and_restore_last_change(editor, repo):
    path = repo / "a.py"
    original = path.read_bytes()
    edited = original.replace(b"return 1", b"return 42")
    path.write_bytes(edited)
    editor.execute("review working")
    wait(editor)
    keys(editor, "<F3>", "]", "c", "u")
    assert editor.review.menu and editor.review.menu.action == "revert"
    assert path.read_bytes() == edited
    keys(editor, "y")
    state = wait_revert(editor)
    assert not state["rows"] and path.read_bytes() == original
    keys(editor, "U")
    wait_revert(editor)
    assert path.read_bytes() == edited
    assert editor.review.visible == ["a.py"]


def test_repeated_undo_while_refreshing_restores_hunks_in_reverse_order(editor, repo):
    path = repo / "a.py"
    original = path.read_bytes()
    edited = original.replace(b"return 1", b"return 42").replace(b"old", b"other")
    path.write_bytes(edited)
    editor.execute("review working")
    wait(editor)
    keys(editor, "]", "c", "u", "y")
    wait_revert(editor)
    assert path.read_bytes() == original.replace(b"old", b"other")
    keys(editor, "g", "g", "]", "c", "u", "y")
    assert path.read_bytes() == original
    keys(editor, "U", "U")
    wait_revert(editor)
    assert path.read_bytes() == edited
    assert not editor.review.reverts


def test_queued_undo_rechecks_for_intervening_edits(editor, repo):
    path = repo / "a.py"
    path.write_text("edited\n")
    editor.execute("review working")
    wait(editor)
    keys(editor, "]", "c", "u", "y", "U")
    path.write_text("external edit\n")
    state = wait_revert(editor)
    assert "changed" in state["status"].lower() or "differs" in state["status"].lower()
    assert path.read_text() == "external edit\n"
    assert len(editor.review.reverts) == 1
