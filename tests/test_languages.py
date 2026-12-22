from time import monotonic, sleep
from types import SimpleNamespace

import pytest

from parabola.config import Config
from parabola.document import Document
from parabola.documentation import documentation_page
from parabola.editor import Editor
from parabola.languages import Highlighting, detect
from parabola.lsp import Diagnostic


@pytest.mark.parametrize(("file", "text", "language", "kind"), [
    ("file.js", "const x = 2;", "javascript", "keyword"),
    ("file.jsx", "const x = <Hello></Hello>;", "jsx", "type"),
    ("file.ts", "const x: number = 2;", "typescript", "type"),
    ("file.tsx", "const x = <Hello />;", "tsx", "type"),
    ("file.css", ".box { color: #abc; }", "css", "literal"),
    ("file.go", "package main", "go", "keyword"),
    ("script", "#!/usr/bin/env bash", "bash", "comment"),
    ("file.c", "int main() {}", "c", "function"),
    ("file.cpp", "class Widget {};", "cpp", "keyword"),
    ("file.java", "class Main {}", "java", "keyword"),
    ("file.lua", "local n = 10", "lua", "number"),
    ("Gemfile", 'gem "rails"', "ruby", "string"),
    ("file.php", "<?php echo 42;", "php", "number"),
    ("file.py", 'print("界")', "python", "string"),
    ("file.rs", "fn main() {}", "rust", "keyword"),
    ("file.md", "# Heading", "markdown", "keyword"),
    ("file.yaml", "key: true", "yaml", "keyword"),
    ("file.toml", "key = 1", "toml", "number"),
    ("file.json", '{"界": false}', "json", "keyword"),
    ("file.xml", '<root id="é"/>', "xml", "keyword"),
    ("file.html", "<p>é</p>", "html", "keyword"),
])
def test_bundled_highlighting(file, text, language, kind):
    doc = Document(text)
    assert detect(file, text) == language
    spans = Highlighting(language).visible(doc, 0, 1)[0]
    assert any(style == kind and 0 <= start < end <= len(text) for start, end, style in spans)


def test_python_highlights_definitions_annotations_decorators_and_keywords(tmp_path):
    lines = [
        '@app.route("/hello")',
        "async def café(self, name: str, items: list[Item] | None = None) -> models.Response:",
        "    if name is not None:",
        '        raise ValueError("missing")',
        "    return await self.render(True, ..., retry=False)",
        "class Report(Base, models.Mixin): pass",
        "type Alias = Report",
        "match = False",
        "match value:",
        "    case None: pass",
        "from pathlib import Path",
        "MAX_RETRIES = 3  # TODO: validate",
        r'pattern = re.compile(r"[a-z]\d+")',
    ]
    path = tmp_path / "syntax.py"
    path.write_text("\n".join(lines))
    editor = Editor(Document.open(path), Config(language_servers={"python": ()}), enable_languages=True)
    try:
        spans = editor.view(0, len(lines))["highlights"]
        for row, text, expected in [
            (0, "@", "decorator"), (0, "route", "decorator"), (0, "/hello", "string"),
            (1, "async", "keyword"), (1, "café", "function"), (1, "str", "type"),
            (1, "self", "builtin"), (1, "name", "parameter"),
            (1, "list", "type"), (1, "Item", "type"), (1, "Response", "type"), (1, "None", "type"),
            (2, "name", "parameter"), (2, "not", "keyword"), (2, "None", "literal"),
            (3, "raise", "keyword"), (3, "ValueError", "type"),
            (4, "await", "keyword"), (4, "True", "literal"), (4, "...", "punctuation"),
            (4, "render", "method"), (4, "retry", "parameter"),
            (5, "Report", "type"), (5, "Base", "type"), (5, "Mixin", "type"),
            (6, "type", "keyword"), (6, "Alias", "type"),
            (7, "match", "variable"), (7, "False", "literal"), (8, "match", "keyword"), (9, "case", "keyword"),
            (10, "pathlib", "namespace"), (11, "MAX_RETRIES", "literal"), (11, "TODO", "annotation"),
            (12, "[", "punctuation"), (12, "-", "operator"), (12, r"\d", "escape"), (12, "+", "operator"),
        ]:
            column = lines[row].index(text)
            assert next((style for start, end, style in spans[row] if start <= column < end), None) == expected, text
    finally:
        editor.close()


def test_python_f_strings_highlight_nested_expressions_and_keep_unicode_columns():
    lines = [
        'text = f"""界 {{literal}} {plain}',
        r'hello {len(name) + 2!r:0{width}d} {"nested\n"}',
        'last"""  # comment',
    ]
    document = Document("\r\n".join(lines), line_ending="\r\n")
    highlighting = Highlighting("python")
    spans = highlighting.visible(document, 0, len(lines))
    for row, text, expected in [
        (0, "界", "string"), (0, "{{", "escape"), (0, "literal", "string"),
        (0, "{plain", "interpolation"), (0, "plain", "variable"),
        (1, "hello", "string"), (1, "len", "builtin"), (1, "+", "operator"), (1, "2", "number"),
        (1, "!r", "escape"), (1, "{width", "interpolation"), (1, "width", "variable"),
        (1, "nested", "string"), (1, r"\n", "escape"),
        (2, 'last', "string"), (2, "# comment", "comment"),
    ]:
        column = lines[row].index(text)
        assert next((style for start, end, style in spans[row] if start <= column < end), None) == expected, text
    for line, row_spans in zip(lines, spans, strict=True):
        assert all(0 <= start < end <= len(line) for start, end, _ in row_spans)
    assert highlighting.visible(document, 1, 2) == spans[1:2]

    document.begin(0)
    document.replace(0, len(document.rope), "result = False")
    document.commit(0)
    assert [9, 14, "literal"] in highlighting.visible(document, 0, 1)[0]
    document.undo()
    assert highlighting.visible(document, 1, 2) == spans[1:2]


def test_tree_sitter_highlight_name_reports_a_live_python_injection(tmp_path):
    path = tmp_path / "example.py"
    original = "# saved\n"
    path.write_text(original)
    editor = Editor(Document.open(path), Config(language_servers={"python": ()}), enable_languages=True)
    try:
        editor.feed("o")
        editor.paste(r'pattern = re.compile(r"[界a-z]\d+")')
        editor.feed("<Esc>")
        editor.cursor = editor.document.text.index(r"\d")
        for key in (*":tree-sitter-highlight-name", "<CR>"):
            editor.feed(key)
        assert editor.status == "Tree-sitter highlight: constant.character.escape"
        assert path.read_text() == original
        assert len(editor.document.undo_stack) == 1
        assert editor.document.text[editor.cursor:].startswith(r"\d")
    finally:
        editor.close()


def test_tree_sitter_highlight_name_reports_missing_highlights_and_preserves_visual_mode(tmp_path):
    path = tmp_path / "example.html"
    path.write_text("<p>plain</p>")
    editor = Editor(Document.open(path), enable_languages=True)
    try:
        editor.feed("v")
        editor.feed("l")
        for key in (*":tree-sitter-highlight-name", "<CR>"):
            editor.feed(key)
        assert editor.status == "Tree-sitter highlight: keyword"
        assert editor.mode == "visual" and editor.visual_anchor == 0 and editor.cursor == 1
        for key in ("<Esc>", "2", "l"):
            editor.feed(key)
        editor.execute("tree-sitter-highlight-name")
        assert editor.status == "No Tree-sitter highlight under the cursor"

        editor.execute("new")
        editor.execute("tree-sitter-highlight-name")
        assert editor.status == "No Tree-sitter highlighting for this buffer"
    finally:
        editor.close()


@pytest.mark.parametrize(("filename", "original", "replacement", "target", "before", "after"), [
    (
        "example.py", "def café():\n    return 0\n", "build([42])", "42",
        "module > function_definition > block > return_statement > integer",
        "module > function_definition > block > return_statement > call > argument_list > list > integer",
    ),
    (
        "example.json", '{"clé": 0}\n', '[{"nested": true}]', "true",
        "document > object > pair > number",
        "document > object > pair > array > object > pair > true",
    ),
])
def test_tree_sitter_scopes_reports_enclosing_nodes_after_unsaved_edits(
    tmp_path, filename, original, replacement, target, before, after,
):
    path = tmp_path / filename
    path.write_text(original)
    editor = Editor(Document.open(path))
    try:
        editor.cursor = original.index("0")
        editor.execute("tree-sitter-scopes")
        assert editor.status == f"Tree-sitter scopes: {before}"

        editor.feed("v")
        editor.paste(replacement)
        position = editor.document.text.index(target)
        editor.cursor = position
        for key in (*"v:tree-sitter-scopes", "<CR>"):
            editor.feed(key)
        assert editor.status == f"Tree-sitter scopes: {after}"
        assert (editor.mode, editor.visual_anchor, editor.cursor) == ("visual", position, position)
        assert path.read_text() == original
        assert len(editor.document.undo_stack) == 1

        for key in ("<Esc>", "u"):
            editor.feed(key)
        editor.execute("tree-sitter-scopes")
        assert editor.status == f"Tree-sitter scopes: {before}"
    finally:
        editor.close()


def test_tree_sitter_layers_reports_a_regex_injection_created_by_an_unsaved_edit(tmp_path):
    path = tmp_path / "example.py"
    original = 'pattern = r"[界a-z]\\d+"\n# TODO: check the pattern\n'
    path.write_text(original)
    editor = Editor(Document.open(path))
    try:
        editor.cursor = original.index(r"\d")
        editor.execute("tree-sitter-layers")
        assert editor.status == "Tree-sitter layers: python"

        editor.feed("V")
        editor.paste(r'pattern = re.compile(r"[界a-z]\d+")')
        text = editor.document.text
        editor.cursor = text.index(r"\d")
        for key in (*":tree-sitter-layers", "<CR>"):
            editor.feed(key)
        assert editor.status == "Tree-sitter layers: python, regex"
        assert path.read_text() == original
        assert len(editor.document.undo_stack) == 1

        editor.cursor = text.index('")')
        editor.execute("tree-sitter-layers")
        assert editor.status == "Tree-sitter layers: python"
        editor.cursor = text.index("TODO")
        editor.execute("tree-sitter-layers")
        assert editor.status == "Tree-sitter layers: python, comment"

        editor.feed("u")
        editor.cursor = original.index(r"\d")
        editor.execute("tree-sitter-layers")
        assert editor.status == "Tree-sitter layers: python"
    finally:
        editor.close()


def test_tree_sitter_layers_reports_the_root_only_for_json_and_no_layers_in_scratch(tmp_path):
    path = tmp_path / "example.json"
    path.write_text('{"clé": 42}\n')
    editor = Editor(Document.open(path))
    try:
        editor.execute("tree-sitter-layers")
        assert editor.status == "Tree-sitter layers: json"
        editor.execute("new")
        editor.execute("tree-sitter-layers")
        assert editor.status == "No Tree-sitter layers for this buffer"
    finally:
        editor.close()


def test_tree_sitter_subtree_shows_a_live_python_call_and_scrolls_without_moving_the_cursor(tmp_path):
    path = tmp_path / "example.py"
    original = "café = 0\n"
    path.write_text(original)
    editor = Editor(Document.open(path))
    try:
        editor.cursor = original.index("0")
        editor.execute("ts-subtree")
        assert editor.view(0, 2)["documentation"]["lines"] == ["(integer)"]

        editor.feed("v")
        editor.paste("build([42, 99])")
        editor.cursor = editor.document.text.index("build")
        for key in (*"v$:tree-sitter-subtree", "<CR>"):
            editor.feed(key)
        state = editor.view(0, 2)
        popup = state["documentation"]
        assert popup["kind"] == "subtree"
        assert popup["lines"] == [
            "(call", "  function: (identifier)", "  arguments: (argument_list", '    "("',
            "    (list", '      "["', "      (integer)", '      ","', "      (integer)",
            '      "]")', '    ")"))',
        ]
        assert path.read_text() == original
        assert len(editor.document.undo_stack) == 1
        editor.feed("<C-d>")
        scrolled = editor.view(0, 2)
        assert scrolled["documentation"]["scroll"] == 4
        assert scrolled["cursor"] == state["cursor"] and scrolled["selection"] == state["selection"]
        editor.feed("<Esc>")
        assert editor.view(0, 2)["documentation"] is None
        assert editor.mode == "visual"
    finally:
        editor.close()


def test_tree_sitter_subtree_uses_the_smallest_node_covering_a_backward_json_selection(tmp_path):
    path = tmp_path / "example.json"
    original = '{"clé": 0}\n'
    path.write_text(original)
    editor = Editor(Document.open(path))
    try:
        editor.cursor = start = original.index("0")
        editor.feed("v")
        replacement = '{"nested": [true]}'
        editor.paste(replacement)
        editor.cursor = start
        editor.feed("v")
        editor.cursor = start + len(replacement) - 1
        editor.feed("o")
        for key in (*":ts-subtree", "<CR>"):
            editor.feed(key)
        lines = editor.view(0, 1)["documentation"]["lines"]
        assert lines[0] == "(object"
        assert "    value: (array" in lines
        assert "      (true)" in lines
        assert sum("(object" in line for line in lines) == 1
        assert editor.cursor == start
        editor.execute("new")
        editor.execute("ts-subtree")
        assert editor.view(0, 1)["documentation"] is None
        assert editor.status == "No Tree-sitter subtree under the selection"
    finally:
        editor.close()


def test_bundled_ty_ruff_diagnostics_fixes_and_format(tmp_path):
    path = tmp_path / "example.py"
    path.write_text('import os\nx: int = "bad"\ny= 1\n')
    editor = Editor(Document.open(path), enable_languages=True)

    try:
        wait_for(editor, lambda: {server.name for server, _ in editor.services.diagnostics} == {"ty", "ruff"})
        editor.cursor = editor.document.offset(0, 7)
        state = editor.view(0, 3)
        assert [7, 9] in state["diagnostic_spans"][0]
        assert "ruff" in state["diagnostic_message"]
        assert "unused" in state["diagnostic_message"]
        editor.cursor = editor.document.offset(2, 0)
        for key in (" ", "d", *"unused"):
            editor.feed(key)
        wait_for(editor, lambda: editor.picker.results)
        assert editor.view(0, 24)["picker"]["preview"][0] == "import os"
        assert editor.document.coordinates(editor.cursor) == (2, 0)
        editor.feed("<C-f>")
        wait_for(editor, lambda: editor.picker.results)
        assert editor.document.line(0) == "import os"
        index = next(index for index, item in enumerate(editor.picker.results)
                     if "Remove unused import" in item.title)
        for _ in range(index):
            editor.feed("<Down>")
        assert "-import os" in editor.view(0, 24)["picker"]["preview"]
        editor.feed("<CR>")
        assert editor.document.text == 'x: int = "bad"\ny= 1'
        assert editor.view(0, 3)["diagnostic_spans"] == [[], []]
        editor.execute("format")
        wait_for(editor, lambda: editor.document.text == 'x: int = "bad"\ny = 1')
        editor.feed("u")
        assert editor.document.text == 'x: int = "bad"\ny= 1'
    finally:
        editor.close()


def wait_for(editor, check):
    deadline = monotonic() + 8
    while monotonic() < deadline:
        editor.poll()
        if check():
            return
        sleep(0.02)
    pytest.fail(f"Language server action timed out: {editor.status}; {editor.services.missing}")


def test_workspace_diagnostics_cover_unopened_and_unsaved_files(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "example"\nversion = "0.1.0"\n')
    source, hidden, unopened = (root / name for name in ("source.py", "hidden.py", "unopened.py"))
    source.write_text("import os\n")
    hidden.write_text("value: int = 1\n")
    unopened.write_text('"🌍"; value: int = "bad"\n')
    (tmp_path / "outside.py").write_text('value: int = "bad"\n')
    editor = Editor(Document.open(source), root=tmp_path, enable_languages=True)
    try:
        editor.open_path(hidden)
        for key in ("c", "c", *'value: int = "unsaved"', "<Esc>"):
            editor.feed(key)
        editor.execute("b#")
        for key in (" ", "D"):
            editor.feed(key)
        wait_for(editor, lambda: {item.path for item in editor.picker.results} >= {source, hidden, unopened})
        labels = [item.title for item in editor.picker.results]
        assert any(label.startswith("source.py:1") and "(ruff)" in label for label in labels)
        assert any(label.startswith("hidden.py:1") and "(ty)" in label and "unsaved" in label for label in labels)
        assert not any("outside.py" in label for label in labels)
        for key in "unopened.py":
            editor.feed(key)
        assert len(editor.view(0, 24)["buffers"]) == 2
        assert editor.document.path == source
        assert editor.view(0, 24)["picker"]["preview"] == ['"🌍"; value: int = "bad"']
        editor.feed("<CR>")
        assert editor.document.path == unopened
        assert editor.document.coordinates(editor.cursor) == (0, 18)
        editor.feed("<C-o>")
        assert editor.document.path == source
        assert hidden.read_text() == "value: int = 1\n"
    finally:
        editor.close()


def test_closing_workspace_diagnostics_cancels_a_pending_request(tmp_path, monkeypatch):
    path = tmp_path / "example.py"
    path.write_text("value = 1\n")
    editor = Editor(Document.open(path), Config(language_servers={"python": ("ty",)}), enable_languages=True)
    try:
        server = editor.services.servers[0]
        wait_for(editor, lambda: server.capabilities)
        sent = []
        notify = server.notify

        def capture(method, params):
            if method == "$/cancelRequest":
                sent.append(params["id"])
            notify(method, params)

        monkeypatch.setattr(server, "notify", capture)
        editor.execute("workspace-diagnostics")
        wait_for(editor, lambda: editor.picker.workspace.requests)
        identifier = editor.picker.workspace.requests[server]
        editor.feed("<Esc>")
        assert sent == [identifier]
        assert identifier not in server.callbacks
        server.inbox.put({"id": identifier, "error": {"message": "cancelled"}})
        editor.poll()
        assert editor.picker is None
        assert editor.status == ""
    finally:
        editor.close()


def test_reopening_workspace_diagnostics_notifies_ty_of_unopened_file_changes(tmp_path):
    source, original, added = (tmp_path / name for name in ("source.py", "original.py", "added.py"))
    source.write_text("value = 1\n")
    original.write_text('value: int = "old error"\n')
    editor = Editor(Document.open(source), Config(language_servers={"python": ("ty",)}), enable_languages=True)
    try:
        editor.execute("workspace-diagnostics")
        wait_for(editor, lambda: any(item.path == original for item in editor.picker.results))
        editor.feed("<Esc>")
        original.write_text("value: int = 1\n")
        added.write_text('value: int = "new error"\n')
        editor.execute("workspace-diagnostics")
        wait_for(editor, lambda: any(item.path == added for item in editor.picker.results))
        assert all(item.path != original for item in editor.picker.results)
        assert len(editor.view(0, 24)["buffers"]) == 1
    finally:
        editor.close()


def test_ty_definition_and_completion(tmp_path):
    path = tmp_path / "example.py"
    path.write_text('def demo():\n    pass\n\ndemo()\nx: str = "hello"\nx.uppe\n')
    editor = Editor(Document.open(path), enable_languages=True)
    try:
        wait_for(editor, lambda: any(server.name == "ty" and server.capabilities
                                     for server in editor.services.servers))
        editor.cursor = editor.document.offset(3, 1)
        editor.execute("definition")
        wait_for(editor, lambda: editor.document.coordinates(editor.cursor) == (0, 4))
        editor.cursor = editor.document.offset(5, 5)
        editor.execute("complete")
        wait_for(editor, lambda: any(choice.title == "upper" for choice in editor.services.choices))
        index = next(index for index, choice in enumerate(editor.services.choices, 1)
                     if choice.title == "upper")
        editor.execute(f"pick {index}")
        assert editor.document.line(5) == "x.upper"
    finally:
        editor.close()


def test_ty_selects_references_as_editable_visual_ranges_in_the_current_buffer(tmp_path):
    path = tmp_path / "example.py"
    source = 'café = 1\nprint(café, "café")\ndef other():\n    café = 2\n    return café'
    path.write_text(source)
    editor = Editor(Document.open(path), enable_languages=True)
    try:
        wait_for(editor, lambda: any(server.name == "ty" and server.capabilities for server in editor.services.servers))
        editor.cursor = editor.document.offset(1, 7)
        for key in " h":
            editor.feed(key)
        wait_for(editor, lambda: editor.mode == "visual")
        state = editor.view(0, 5)
        assert state["picker"] is None
        assert state["selection"]["spans"] == [None, [6, 10], None, None, None]
        assert state["marked_selections"] == [[[0, 4]], [], [], [], []]
        for key in ("c", "X", "<Esc>"):
            editor.feed(key)
        assert editor.document.text == source.replace("café = 1", "X = 1").replace("print(café", "print(X")
        editor.feed("u")
        assert editor.document.text == source
    finally:
        editor.close()


def test_ty_hover_and_signature_help_follow_the_cursor(tmp_path):
    path = tmp_path / "example.py"
    path.write_text('def greet(name: str, punctuation: str = "!") -> str:\n'
                    '    """Return a greeting."""\n'
                    '    return name + punctuation\n\n'
                    'greet\n')
    editor = Editor(Document.open(path), enable_languages=True)
    try:
        editor.cursor = editor.document.offset(4, 0)
        editor.feed(" ")
        editor.feed("k")
        wait_for(editor, lambda: editor.view(0, 6)["documentation"])
        hover = editor.view(0, 6)["documentation"]
        assert hover["kind"] == "hover"
        assert "Return a greeting." in hover["lines"]
        assert [0, 3, "keyword"] in hover["spans"][0]
        assert any(style == "parameter" for row in hover["spans"] for _, _, style in row)
        editor.feed("<C-d>")
        assert editor.view(0, 6)["documentation"]["scroll"] > 0
        editor.feed("<C-u>")
        assert editor.view(0, 6)["documentation"]["scroll"] == 0
        editor.feed("<Esc>")
        assert editor.view(0, 6)["documentation"] is None

        def active_parameter():
            popup = editor.view(0, 6)["documentation"]
            if popup and popup["active"]:
                start, end = popup["active"]
                return popup["lines"][0][start:end]
            return ""

        editor.feed("A")
        editor.feed("(")
        wait_for(editor, lambda: active_parameter() == "name: str")
        for key in '"Ada",':
            editor.feed(key)
        wait_for(editor, lambda: active_parameter().startswith("punctuation: str"))
        editor.feed("<Esc>")
        assert editor.view(0, 6)["documentation"] is None
    finally:
        editor.close()


def test_markdown_documentation_formats_prose_and_highlights_fenced_code():
    text = "# Tip\n\nUse **names** and `tags`.\n\n- Check the type\n\n```py\nasync def café():\n    pass\n```"
    page = documentation_page({"kind": "markdown", "value": text})
    assert page.lines == ["Tip", "", "Use names and tags.", "", "• Check the type", "", "async def café():", "    pass"]
    assert page.spans[0] == [[0, 3, "heading"]]
    assert [4, 9, "strong"] in page.spans[2]
    assert [14, 18, "code"] in page.spans[2]
    assert [10, 14, "function"] in page.spans[6]
    assert documentation_page({"kind": "plaintext", "value": "**literal**"}).lines == ["**literal**"]


def test_hover_keeps_one_page_for_each_language_server(tmp_path, monkeypatch):
    path = tmp_path / "example.py"
    path.write_text("name = 1\n")
    editor = Editor(Document.open(path), enable_languages=True)
    try:
        wait_for(editor, lambda: all(server.capabilities is not None for server in editor.services.servers))
        requests = {}
        for server in editor.services.servers:
            monkeypatch.setitem(server.capabilities, "hoverProvider", True)

            def request(method, params, callback, *, on_error=None, server=server):
                assert method == "textDocument/hover"
                requests[server.name] = callback

            monkeypatch.setattr(server, "request", request)
        editor.execute("hover")
        wait_for(editor, lambda: set(requests) == {"ty", "ruff"})
        requests["ruff"]({"contents": {"kind": "markdown", "value": "**Ruff rule**"}})
        assert editor.view(0, 4)["documentation"] is None
        requests["ty"]({"contents": {"language": "python", "value": "name: int"}})
        popup = editor.view(0, 4)["documentation"]
        assert popup["count"] == 2
        assert (popup["server"], popup["lines"]) == ("ty", ["name: int"])
        editor.feed("<A-n>")
        popup = editor.view(0, 4)["documentation"]
        assert (popup["server"], popup["lines"], popup["spans"]) == ("ruff", ["Ruff rule"], [[[0, 9, "strong"]]])
        editor.feed("<A-p>")
        assert editor.view(0, 4)["documentation"]["server"] == "ty"
    finally:
        editor.close()


def test_visual_code_actions_use_selection_and_rank_quick_fixes(tmp_path, monkeypatch):
    path = tmp_path / "example.py"
    path.write_text("éabc\n")
    editor = Editor(Document.open(path), Config(language_servers={"python": ("ruff",)}), enable_languages=True)
    try:
        server = editor.services.servers[0]
        wait_for(editor, lambda: (server.capabilities or {}).get("codeActionProvider"))
        expected_end = len("éab".encode()) if server.encoding == "utf-8" else len("éab")
        diagnostics = [
            {"message": message, "range": {"start": {"line": 0, "character": start},
                                          "end": {"line": 0, "character": end}}}
            for message, start, end in [("inside", 0, expected_end), ("outside", expected_end, expected_end + 1)]
        ]
        server.documents[editor.services.uri].diagnostics = diagnostics
        requests = []

        def request(method, params, callback, *, on_error=None):
            assert method == "textDocument/codeAction"
            requests.append((params, callback))

        monkeypatch.setattr(server, "request", request)
        for key in ("v", "l", "l", " ", "a"):
            editor.feed(key)
        wait_for(editor, lambda: requests)
        params, receive = requests[0]
        span = params["range"]
        assert span["start"] == {"line": 0, "character": 0}
        assert span["end"] == {"line": 0, "character": expected_end}
        assert params["context"]["diagnostics"] == diagnostics[:1]
        edit = {"changes": {path.as_uri(): [{"range": span, "newText": "new"}]}}
        receive([
            {"title": "Source", "kind": "source", "isPreferred": True, "edit": edit},
            {"title": "Other quick fix", "kind": "quickfix", "isPreferred": True, "edit": edit},
            {"title": "Fix a diagnostic", "kind": "quickfix", "diagnostics": [{"message": "Problem"}], "edit": edit},
            {"title": "Disabled", "kind": "quickfix", "disabled": {"reason": "Unavailable"}, "edit": edit},
        ])
        popup = editor.view(0, 8)["picker"]
        assert popup["labels"] == ["Fix a diagnostic", "Other quick fix", "Source"]
        assert "+newc" in popup["preview"]
        assert editor.document.text == "éabc"
        editor.feed("<CR>")
        assert editor.mode == "normal"
        assert editor.document.text == "newc"
    finally:
        editor.close()


def test_signature_help_discards_stale_replies_and_cycles_utf16_parameter_spans(tmp_path, monkeypatch):
    path = tmp_path / "example.py"
    path.write_text("call\n")
    editor = Editor(Document.open(path), Config(language_servers={"python": ("ty",)}), enable_languages=True)
    try:
        server = editor.services.servers[0]
        wait_for(editor, lambda: (server.capabilities or {}).get("signatureHelpProvider"))
        replies = []

        def request(method, params, callback, *, on_error=None):
            assert method == "textDocument/signatureHelp"
            replies.append(callback)

        monkeypatch.setattr(server, "request", request)
        editor.feed("A")
        wait_for(editor, lambda: len(replies) == 1)
        editor.feed("(")
        wait_for(editor, lambda: len(replies) == 2)
        replies[0]({"signatures": [{"label": "obsolete"}]})
        assert editor.view(0, 4)["documentation"] is None
        replies[1]({"signatures": [
            {"label": "(🌍, name: str)", "parameters": [{"label": [5, 14]}]},
            {"label": "(value: int)", "parameters": [{"label": "value: int"}]},
        ]})
        popup = editor.view(0, 4)["documentation"]
        assert popup["active"] == (4, 13)
        editor.feed("<A-n>")
        assert editor.view(0, 4)["documentation"]["lines"] == ["(value: int)"]
        editor.feed("<A-p>")
        assert editor.view(0, 4)["documentation"]["selected"] == 0
        editor.feed("<Esc>")
        assert editor.view(0, 4)["documentation"] is None
    finally:
        editor.close()


def test_inlay_hints_follow_lsp_positions_without_editing_the_buffer(tmp_path, monkeypatch):
    path = tmp_path / "example.py"
    text = 'call("😀", value)\r\nend'
    path.write_bytes(text.encode())
    editor = Editor(Document.open(path), Config(language_servers={"python": ("ty",)}), enable_languages=True)
    try:
        server = editor.services.servers[0]
        wait_for(editor, lambda: server.capabilities is not None)
        monkeypatch.setitem(server.capabilities, "inlayHintProvider", {})
        monkeypatch.setattr(server, "encoding", "utf-16")
        requests = []

        def request(method, params, callback, *, on_error=None):
            assert method == "textDocument/inlayHint"
            requests.append((params, callback))
            return -len(requests)

        monkeypatch.setattr(server, "request", request)
        assert editor.view(0, 2)["inlay_hints"] == []
        assert not requests
        editor.execute("inlay-hints")
        wait_for(editor, lambda: len(requests) == 1)
        params, receive = requests[0]
        assert params["range"] == {"start": {"line": 0, "character": 0}, "end": {"line": 1, "character": 3}}

        editor.cursor = editor.document.offset(0, 10)
        for key in "viw":
            editor.feed(key)
        before = editor.view(0, 2)
        hints = [
            {"position": {"line": 0, "character": 11}, "label": [{"value": "name"}, {"value": "="}],
             "kind": 2, "paddingRight": True, "textEdits": [{"newText": "ignored"}]},
            {"position": {"line": 1, "character": 3}, "label": ": str", "kind": 1, "paddingLeft": True},
            {"position": {"line": 0, "character": 7}, "label": "inside a surrogate pair"},
            {"position": {"line": 0, "character": 999}, "label": "outside the line"},
        ]
        receive(hints)
        after = editor.view(0, 2)
        assert after["inlay_hints"] == [[(10, "name= ", "parameter")], [(3, " : str", "type")]]
        assert {**after, "inlay_hints": []} == before
        assert editor.document.text == text
        assert not editor.document.dirty
        editor.feed("d")
        assert editor.document.text == 'call("😀", )\r\nend'
        assert editor.register.text == "value"
        receive(hints)
        assert editor.view(0, 2)["inlay_hints"] == []
        wait_for(editor, lambda: len(requests) == 2)
        editor.execute("inlay-hints")
        requests[1][1](hints)
        assert editor.view(0, 2)["inlay_hints"] == []
        editor.feed("u")
        assert editor.document.text == text
    finally:
        editor.close()


def test_ty_insert_completion_applies_as_part_of_the_insert(tmp_path):
    path = tmp_path / "example.py"
    path.write_text('value: str = "hello"\nvalue.\nvalue.\n')
    editor = Editor(Document.open(path), enable_languages=True)
    try:
        editor.cursor = editor.document.offset(1, 5)
        for key in ("A", *"uppe"):
            editor.feed(key)
        wait_for(editor, lambda: "upper" in (editor.view(0, 3)["completion"] or {}).get("labels", []))
        popup = editor.view(0, 3)["completion"]
        assert popup["selected"] is None
        for _ in range(popup["labels"].index("upper") + 1):
            editor.feed("<C-n>")
        editor.feed("<CR>")
        assert editor.mode == "insert"
        assert editor.view(0, 3)["completion"] is None
        editor.feed("<Esc>")
        assert editor.document.line(1) == "value.upper"
        editor.cursor = editor.document.offset(2, 5)
        editor.feed(".")
        assert editor.document.line(2) == "value.upper"
        editor.feed("u")
        assert editor.document.line(2) == "value."
        editor.feed("u")
        assert editor.document.line(1) == "value."
    finally:
        editor.close()


def test_snippet_completion_navigates_and_undoes_import_and_placeholders_together(tmp_path, monkeypatch):
    path = tmp_path / "example.py"
    initial = 'header\r\nvalue = "😀"; w'
    path.write_bytes(initial.encode())
    editor = Editor(Document.open(path), Config(language_servers={"python": ("ty",)}), enable_languages=True)
    try:
        server = editor.services.servers[0]
        wait_for(editor, lambda: (server.capabilities or {}).get("completionProvider"))
        monkeypatch.setattr(server, "encoding", "utf-16")
        requests = []

        def request(method, params, callback, *, on_error=None):
            assert method == "textDocument/completion"
            requests.append((params, callback))

        monkeypatch.setattr(server, "request", request)
        for key in ("G", "A", "r", "<C-n>"):
            editor.feed(key)
        wait_for(editor, lambda: len(requests) == 1)
        params, receive = requests[0]
        end = params["position"]
        assert end == {"line": 1, "character": len('value = "😀"; wr'.encode("utf-16-le")) // 2}
        start = {**end, "character": end["character"] - 2}
        opening = {"line": 0, "character": 0}
        receive({
            "itemDefaults": {"insertTextFormat": 2, "editRange": {"start": start, "end": end}},
            "items": [{
                "label": "wrap",
                "textEditText": "wrap(${2|none,some|}, ${1:name}, $1)$0",
                "additionalTextEdits": [{
                    "range": {"start": opening, "end": opening}, "newText": "import helper\n",
                }],
            }],
        })
        editor.feed("<CR>")
        line = 'value = "😀"; wrap(none, name, name)'
        state = editor.view(2, 1)
        assert state["lines"] == [line]
        assert state["mode"] == "insert"
        assert state["selection"]["spans"] == [[line.index("name"), line.index("name") + 4]]
        editor.feed("<Tab>")
        assert editor.cursor == editor.document.offset(2, line.index("none"))
        editor.feed("<S-Tab>")
        editor.paste("first")
        for key in ("<Tab>", "Z", "<Tab>"):
            editor.feed(key)
        edited = 'import helper\r\nheader\r\nvalue = "😀"; wrap(Z, first, first)'
        assert editor.document.text == edited
        assert editor.cursor == len(edited)
        assert editor.view(2, 1)["selection"] is None
        editor.feed("<Esc>")
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == initial
        editor.feed("<C-r>")
        assert editor.document.text == edited
    finally:
        editor.close()


def test_ex_completion_snippet_handles_nested_and_touching_tabstops(tmp_path, monkeypatch):
    path = tmp_path / "example.py"
    path.write_text("st")
    editor = Editor(Document.open(path), Config(language_servers={"python": ("ty",)}), enable_languages=True)
    try:
        server = editor.services.servers[0]
        wait_for(editor, lambda: (server.capabilities or {}).get("completionProvider"))

        def request(method, params, callback, *, on_error=None):
            assert method == "textDocument/completion"
            callback([{
                "label": "example", "insertTextFormat": 2,
                "insertText": (
                    r"\$ ${2/(.*)/${1:/upcase}/} ${1:outer ${2:inner}} $1 "
                    r"${3:other ${2/(.*)/${1:/upcase}/}} $3 ${4|x\,y,z|} ${5}${6} ${7/(.*)/${1:-static}/}$0!"
                ),
            }])

        monkeypatch.setattr(server, "request", request)
        editor.execute("complete")
        editor.execute("pick 1")
        assert editor.document.text == "$ INNER outer inner outer inner other INNER other INNER x,y  static!"
        for key in ("<Tab>", "ß"):
            editor.feed(key)
        assert editor.document.text == "$ SS outer ß outer ß other SS other SS x,y  static!"
        for key in ("<Left>", "y", "<Tab>", "<Tab>", "<Tab>", "Q", "<Tab>", "R", "<Tab>"):
            editor.feed(key)
        edited = "$ YSS outer yß outer yß other YSS other YSS x,y QR static!"
        assert editor.document.text == edited
        assert editor.cursor == len(editor.document.text) - 1
        editor.feed("<Esc>")
        assert len(editor.document.undo_stack) == 1
        editor.feed("u")
        assert editor.document.text == "st"
        editor.feed("<C-r>")
        assert editor.document.text == edited
    finally:
        editor.close()


def test_insert_completion_ignores_replies_to_obsolete_requests(tmp_path, monkeypatch):
    path = tmp_path / "example.py"
    path.write_text("value = 1\n")
    editor = Editor(Document.open(path), enable_languages=True)
    try:
        wait_for(editor, lambda: any((server.capabilities or {}).get("completionProvider")
                                     for server in editor.services.servers))
        server = next(server for server in editor.services.servers if server.name == "ty")
        replies = []

        def request(method, params, callback, *, on_error=None):
            assert method == "textDocument/completion"
            replies.append(callback)

        monkeypatch.setattr(server, "request", request)
        editor.feed("i")
        editor.feed("<C-n>")
        wait_for(editor, lambda: len(replies) == 1)
        editor.feed("x")
        editor.feed("<C-n>")
        wait_for(editor, lambda: len(replies) == 2)
        replies[0]([{"label": "obsolete"}])
        assert editor.view(0, 3)["completion"] is None
        replies[1]([{"label": "example"}])
        assert editor.view(0, 3)["completion"] == {"labels": ["example"], "selected": 0}
        editor.feed("<C-e>")
        assert editor.view(0, 3)["completion"] is None
        editor.feed("<CR>")
        assert editor.mode == "insert"
        assert editor.document.text == "x\nvalue = 1"
    finally:
        editor.close()


def test_external_server_override_reports_missing_server(tmp_path):
    file = tmp_path / "data.json"
    file.write_text('{"enabled":true}')
    settings = tmp_path / "config.toml"
    settings.write_text('[language.json]\nservers = ["custom"]\n'
                        '[language-server.custom]\ncommand = ["nonexistent-parabola-test-server"]\n')
    editor = Editor(Document.open(file), Config.load(settings), enable_languages=True)
    try:
        editor.execute("servers")
        assert editor.status == "Servers: none; unavailable: custom"
        assert editor.view(0, 1)["highlights"]
    finally:
        editor.close()


def test_goto_commands_use_capabilities_and_ignore_stale_replies(tmp_path):
    path = tmp_path / "example.py"
    path.write_text("é + source\nimplementation\n")
    editor = Editor(Document.open(path), Config(language_servers={"python": ()}), enable_languages=True)
    requests = []
    server = SimpleNamespace(
        capabilities={"declarationProvider": True, "typeDefinitionProvider": True, "implementationProvider": True},
        encoding="utf-8", name="test-lsp", sync=lambda *args: None,
        request=lambda method, params, receive: requests.append((method, params, receive)),
    )
    editor.services.servers.append(server)
    try:
        editor.cursor = editor.document.line(0).index("source")
        for key in "gDgygi":
            editor.feed(key)
        assert [method for method, _, _ in requests] == [
            "textDocument/declaration", "textDocument/typeDefinition", "textDocument/implementation",
        ]
        assert all(params["position"] == {"line": 0, "character": 5} for _, params, _ in requests)
        target = {"line": 1, "character": 0}
        response = {"targetUri": path.as_uri(), "targetSelectionRange": {"start": target, "end": target}}
        requests[0][2](response)
        assert editor.document.coordinates(editor.cursor) == (0, 4)
        requests[-1][2](response)
        assert editor.document.coordinates(editor.cursor) == (1, 0)
        editor.feed("<C-o>")
        assert editor.document.coordinates(editor.cursor) == (0, 4)
    finally:
        editor.close()


def test_select_references_validates_utf16_ranges_and_ignores_obsolete_replies(tmp_path):
    path = tmp_path / "example.py"
    path.write_text("🙂 name name\nn\u0301ame\n")
    editor = Editor(Document.open(path), Config(language_servers={"python": ()}), enable_languages=True)
    requests = []
    server = SimpleNamespace(
        capabilities={"documentHighlightProvider": {}}, encoding="utf-16", name="test-lsp",
        sync=lambda *args: None, diagnostics=lambda uri: [],
        request=lambda method, params, receive: requests.append((method, params, receive)),
    )
    editor.services.servers.append(server)

    def highlight(row, start, end):
        return {"range": {"start": {"line": row, "character": start}, "end": {"line": row, "character": end}}}

    try:
        doc = editor.document
        editor.cursor = doc.offset(0, 3)
        editor.execute("select-references")
        editor.execute("vsplit")
        requests[-1][2]([highlight(0, 3, 7)])
        assert editor.mode == "normal"

        editor.cursor = doc.offset(0, 7)
        editor.execute("select-references")
        editor.feed("x")
        requests[-1][2]([highlight(0, 3, 7)])
        assert editor.mode == "normal"
        editor.feed("u")

        for key in "v h":
            editor.feed(key)
        method, params, receive = requests[-1]
        assert method == "textDocument/documentHighlight"
        assert params == {"textDocument": {"uri": path.as_uri()}, "position": {"line": 0, "character": 8}}
        receive([
            highlight(1, 0, 5), highlight(0, 8, 12), highlight(0, 3, 7), highlight(0, 3, 7),
            highlight(0, 1, 3), highlight(0, 3, 50), highlight(1, 1, 3), highlight(2, 0, 1),
        ])
        state = editor.view(0, 2)
        assert state["selection"]["spans"] == [[7, 11], None]
        assert state["marked_selections"] == [[[2, 6]], [[0, 5]]]
        assert editor.status == "3 references selected"

        editor.execute("'<,'>select-references")
        requests[-1][2](None)
        state = editor.view(0, 2)
        assert state["selection"]["spans"] == [[7, 11], None]
        assert state["marked_selections"] == [[[2, 6]], [[0, 5]]]
        assert editor.status == "No references in this buffer"
    finally:
        editor.close()


def test_visual_range_formatting_uses_server_coordinates_and_is_undoable(tmp_path):
    path = tmp_path / "example.py"
    path.write_text("é🙂 x= 1\nunselected= 2")
    editor = Editor(Document.open(path), Config(language_servers={"python": ()}), enable_languages=True)
    requests = []
    server = SimpleNamespace(
        capabilities={"documentRangeFormattingProvider": True}, encoding="utf-16", name="test-lsp",
        sync=lambda *args: None, request=lambda method, params, receive: requests.append((method, params, receive)),
    )
    editor.services.servers.append(server)
    try:
        for key in "3lv$=":
            editor.feed(key)
        method, params, receive = requests[0]
        assert method == "textDocument/rangeFormatting"
        assert params["range"] == {"start": {"line": 0, "character": 4}, "end": {"line": 1, "character": 0}}
        edit = {"range": {"start": params["range"]["start"], "end": {"line": 0, "character": 8}},
                "newText": "x = 1"}
        receive([edit])
        assert editor.mode == "normal"
        assert editor.document.text == "é🙂 x = 1\nunselected= 2"
        editor.feed("u")
        assert editor.document.text == "é🙂 x= 1\nunselected= 2"
    finally:
        editor.close()


def test_lsp_formatting_uses_indent_style_and_discards_results_for_the_previous_style(tmp_path):
    path = tmp_path / "example.py"
    path.write_text("    x = 1")
    editor = Editor(Document.open(path), Config(language_servers={"python": ()}), enable_languages=True)
    requests = []
    editor.services.servers.append(SimpleNamespace(
        capabilities={"documentFormattingProvider": True}, encoding="utf-16", name="test-lsp",
        sync=lambda *args: None, request=lambda method, params, receive: requests.append((method, params, receive)),
    ))
    try:
        editor.execute("indent-style 2")
        editor.execute("format")
        method, params, receive = requests[-1]
        assert method == "textDocument/formatting"
        assert params["options"] == {"tabSize": 2, "insertSpaces": True}

        editor.execute("indent-style tabs")
        prefix = {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 4}}
        receive([{"range": prefix, "newText": "  "}])
        assert editor.document.text == "    x = 1"
        assert editor.status == "Indent style changed; run the language command again"

        editor.execute("format")
        _, params, receive = requests[-1]
        assert params["options"] == {"tabSize": 4, "insertSpaces": False}
        receive([{"range": prefix, "newText": "\t"}])
        assert editor.document.text == "\tx = 1"
    finally:
        editor.close()


def test_diagnostic_navigation_skips_duplicate_and_end_of_line_positions(tmp_path, monkeypatch):
    path = tmp_path / "example.py"
    path.write_text("first\nsecond\nlast")
    editor = Editor(Document.open(path), Config(language_servers={"python": ()}), enable_languages=True)
    try:
        positions = [5, 5, 6, 13]
        monkeypatch.setattr(editor.services, "current_diagnostics",
                            lambda: [SimpleNamespace(start=start) for start in positions])
        for key in "]d]d":
            editor.feed(key)
        assert editor.cursor == 6
        for key in "]D":
            editor.feed(key)
        assert editor.cursor == 13
        editor.feed("<C-o>")
        assert editor.cursor == 6
    finally:
        editor.close()


def test_yank_diagnostic_copies_current_messages_at_a_utf16_cursor_to_clipboard(tmp_path, monkeypatch):
    path = tmp_path / "example.py"
    path.write_text("é🙂bad")
    editor = Editor(Document.open(path), Config(language_servers={"python": ()}), enable_languages=True)
    writes = []
    monkeypatch.setattr("parabola.editor.clipboard_text", writes.append)

    def issue(start, end, message):
        return {"range": {"start": {"line": 0, "character": start}, "end": {"line": 0, "character": end}},
                "message": message}

    services = editor.services
    text = services.text()
    services.servers.append(SimpleNamespace(
        name="test-lsp", encoding="utf-16", capabilities={}, documents={services.uri: SimpleNamespace(text=text)},
        diagnostics=lambda uri: [
            issue(0, 3, "ends at the cursor"),
            issue(3, 3, "point diagnostic"),
            issue(3, 6, "message\n  Detail"),
            issue(4, 6, "starts after the cursor"),
        ],
    ))
    try:
        for key in (*"yy2l:yank-diagnostic", "<CR>"):
            editor.feed(key)
        assert writes == ["point diagnostic\nmessage\n  Detail"]
        assert editor.status == "Yanked 2 diagnostics to register +"
        assert editor.register.text == "é🙂bad\n"
        assert editor.document.text == text

        editor.feed("x")
        editor.execute("yank-diagnostic")
        assert editor.status == "No diagnostics under the cursor or active Visual range"
        assert len(writes) == 1
    finally:
        editor.close()


def test_yank_diagnostic_uses_only_the_active_visual_range_and_writes_named_register(tmp_path, monkeypatch):
    text = "marked\r\nalpha beta"
    path = tmp_path / "example.py"
    path.write_bytes(text.encode())
    editor = Editor(Document.open(path), Config(language_servers={"python": ()}), enable_languages=True)
    server = SimpleNamespace(name="test-lsp")
    start = text.index("alpha")
    issues = [
        Diagnostic(server, {"message": "marked"}, 0, 6, 1),
        Diagnostic(server, {"message": "intersects"}, start + 2, start + 8, 1),
        Diagnostic(server, {"message": "point"}, start + 4, start + 4, 1),
        Diagnostic(server, {"message": "outside"}, start + 5, start + 5, 1),
    ]
    monkeypatch.setattr(editor.services, "current_diagnostics", lambda: issues)
    try:
        editor.execute('set-register " saved')
        for key in "viwgQj0ve":
            editor.feed(key)
        before = editor.view(0, 2)
        for key in (*":yank-diagnostic a", "<CR>"):
            editor.feed(key)
        assert editor.named_registers["a"].text == "intersects\r\npoint"
        assert editor.named_registers["a"].kind == "v"
        assert editor.register.text == "saved"
        assert editor.document.text == text
        after = editor.view(0, 2)
        for field in ("cursor", "selection", "marked_selections", "mode"):
            assert after[field] == before[field]
    finally:
        editor.close()


def test_yank_diagnostic_in_visual_block_ignores_text_between_selected_columns(tmp_path, monkeypatch):
    path = tmp_path / "example.py"
    path.write_text("aa bb\ncc dd")
    editor = Editor(Document.open(path), Config(language_servers={"python": ()}), enable_languages=True)
    server = SimpleNamespace(name="test-lsp")
    issues = [
        Diagnostic(server, {"message": "overlaps both rows"}, 3, 10, 1),
        Diagnostic(server, {"message": "outside the rectangle"}, 6, 8, 1),
    ]
    monkeypatch.setattr(editor.services, "current_diagnostics", lambda: issues)
    try:
        for key in ("3", "l", "<C-v>", "j", *':yank-diagnostic "', "<CR>"):
            editor.feed(key)
        assert editor.register.text == "overlaps both rows"
        assert editor.status == 'Yanked 1 diagnostic to register "'
        assert editor.mode == "visual-block"
    finally:
        editor.close()


def test_cross_file_definition_preserves_unsaved_source_buffer(tmp_path):
    source = tmp_path / "example.py"
    target = tmp_path / "helpers.py"
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "example"\nversion = "0.1.0"\n')
    source.write_text("from helpers import finish\nfinish()\n")
    target.write_text("def finish():\n    return 1\n")
    editor = Editor(Document.open(source), enable_languages=True)
    try:
        for key in ["G", "A", " ", "#", "X", "<Esc>", "0"]:
            editor.feed(key)
        wait_for(editor, lambda: any(server.name == "ty" and server.capabilities
                                     for server in editor.services.servers))
        previous_services = editor.services
        editor.execute("definition")
        wait_for(editor, lambda: editor.document.path == target)
        assert editor.view(0, 2)["cursor"] == [0, 4]
        assert previous_services.servers == editor.services.servers
        editor.execute("jump-back")
        assert editor.document.path == source
        assert editor.document.coordinates(editor.cursor) == (1, 0)
        editor.feed("<C-i>")
        assert editor.document.path == target
        assert editor.document.coordinates(editor.cursor) == (0, 4)
        for key in ["0", "i", *"# unsaved helper", "<CR>", "<Esc>"]:
            editor.feed(key)
        editor.execute("b#")
        assert editor.document.path == source
        assert editor.document.line(1) == "finish() #X"
        assert editor.document.dirty
        assert source.read_text() == "from helpers import finish\nfinish()\n"
        editor.execute("definition")
        wait_for(editor, lambda: editor.document.path == target)
        assert editor.view(0, 2)["cursor"] == [1, 4]
        assert target.read_text() == "def finish():\n    return 1\n"
    finally:
        editor.close()


def test_ty_symbol_and_reference_pickers_use_the_active_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "pyproject.toml").write_text('[project]\nname = "example"\nversion = "0.1.0"\n')
    source, target = workspace / "example.py", workspace / "helpers.py"
    source.write_text('from helpers import finish\n"🌍"; pass\n', encoding="utf-8")
    target.write_text("def finish():\n    return 1\n")
    (workspace / "unopened.py").write_text("def workspace_match():\n    pass\n")
    (tmp_path / "outside.py").write_text("def workspace_match_outside():\n    pass\n")
    editor = Editor(Document.open(source), enable_languages=True, root=tmp_path)
    try:
        editor.open_path(target)
        for key in ["G", "o", "<C-d>", *"def unsaved_name():", "<CR>", *"pass", "<Esc>"]:
            editor.feed(key)
        editor.execute("b#")
        for key in ["G", "c", "c", *'"🌍"; finish() # unsaved reference', "<Esc>", "0"]:
            editor.feed(key)
        previous_cursor = editor.cursor

        for key in [" ", "S", *"workspace_match"]:
            editor.feed(key)
        wait_for(editor, lambda: editor.picker.results)
        picker = editor.view(0, 24)["picker"]
        assert picker["labels"] == ["workspace_match  function  unopened.py:1"]
        assert picker["preview"] == ["def workspace_match():", "    pass"]
        assert len(editor.view(0, 24)["buffers"]) == 2
        editor.feed("<Esc>")

        for key in [" ", "S", *"unsaved_name"]:
            editor.feed(key)
        wait_for(editor, lambda: editor.picker.results)
        assert "def unsaved_name():" in editor.view(0, 24)["picker"]["preview"]
        assert editor.document.path == source
        editor.feed("<CR>")
        assert editor.document.path == target
        assert editor.document.coordinates(editor.cursor) == (2, 4)

        for key in [" ", "s", *"finish"]:
            editor.feed(key)
        wait_for(editor, lambda: editor.picker.results)
        assert editor.view(0, 24)["picker"]["labels"] == ["finish  function  :1"]
        editor.feed("<CR>")
        assert editor.document.coordinates(editor.cursor) == (0, 4)
        for key in [" ", "r", *"example.py"]:
            editor.feed(key)
        wait_for(editor, lambda: editor.picker.results)
        picker = editor.view(0, 24)["picker"]
        assert '"🌍"; finish() # unsaved reference' in picker["preview"]
        assert "example.py:2:6" in picker["labels"]
        assert all(result.path == source for result in editor.picker.items)
        editor.feed("<Down>")
        editor.feed("<CR>")
        assert editor.document.path == source
        assert editor.document.coordinates(editor.cursor) == (1, 5)
        assert editor.document.dirty
        editor.execute("jump-back")
        assert editor.document.path == target
        assert editor.document.coordinates(editor.cursor) == (0, 4)
        assert editor.document.dirty
        editor.execute("jump-back")
        assert editor.document.coordinates(editor.cursor)[0] == 2
        editor.execute("jump-back")
        assert editor.document.path == source
        assert editor.cursor == previous_cursor
    finally:
        editor.close()


def test_workspace_symbol_picker_discards_obsolete_responses(tmp_path, monkeypatch):
    path = tmp_path / "example.py"
    path.write_text("def name(): pass\n")
    editor = Editor(Document.open(path), enable_languages=True)
    try:
        wait_for(editor, lambda: any((server.capabilities or {}).get("workspaceSymbolProvider")
                                     for server in editor.services.servers))
        server = next(server for server in editor.services.servers if server.name == "ty")
        callbacks = {}

        def request(method, params, callback, *, on_error):
            assert method == "workspace/symbol"
            callbacks[params["query"]] = callback, on_error

        monkeypatch.setattr(server, "request", request)
        editor.execute("workspace-symbols")
        editor.feed("a")
        wait_for(editor, lambda: "a" in callbacks)
        editor.feed("b")
        wait_for(editor, lambda: "ab" in callbacks)
        callbacks["ab"][0]([])
        callbacks["a"][0]([{"name": "obsolete"}])
        callbacks["a"][1]("Outdated request error")
        assert editor.picker.error == "No matching workspace symbols"

        editor.feed("c")
        wait_for(editor, lambda: "abc" in callbacks)
        editor.feed("<Esc>")
        editor.execute("pick-buffer")
        callbacks["abc"][0]([])
        assert editor.picker.kind == "pick-buffer"
        assert editor.picker.results
    finally:
        editor.close()


def test_ty_rename_reviews_unsaved_and_unopened_files_without_writing(tmp_path):
    source, opened, unopened = (tmp_path / name for name in ("defs.py", "client.py", "other.py"))
    source.write_text("def old_name():\n    return 1\n")
    opened.write_text("from defs import old_name\n")
    unopened.write_text("from defs import old_name\nold_name()\n")
    editor = Editor(Document.open(source), enable_languages=True)
    try:
        hidden = editor.open_path(opened)
        typed_reference = '"🌍"; old_name()'
        for key in ["o", *typed_reference, "<Esc>"]:
            editor.feed(key)
        editor.execute("b#")
        editor.cursor = 4
        for key in [":", *"rename new_name", "<CR>"]:
            editor.feed(key)
        wait_for(editor, lambda: editor.picker.results)
        picker = editor.view(0, 24)["picker"]
        assert picker["labels"] == [
            "client.py:1:18", "client.py:2:6", "defs.py:1:5", "other.py:1:18", "other.py:2:1",
        ]
        editor.feed("<Down>")
        assert editor.view(0, 24)["picker"]["preview"] == [
            f"- {typed_reference}", '+ "🌍"; new_name()',
        ]
        assert len(editor.view(0, 24)["buffers"]) == 2
        assert editor.document.path == source
        editor.feed("<Esc>")
        assert editor.document.text.startswith("def old_name")
        assert hidden.document.text.endswith(typed_reference)

        editor.execute("rename new_name")
        wait_for(editor, lambda: editor.picker.results)
        editor.feed("<CR>")
        assert editor.document.text.startswith("def new_name")
        assert editor.cursor == 4
        assert hidden.document.text == 'from defs import new_name\n"🌍"; new_name()'
        assert len(editor.view(0, 24)["buffers"]) == 3
        assert all(item["dirty"] for item in editor.view(0, 24)["buffers"])
        assert all("new_name" not in path.read_text() for path in (source, opened, unopened))
        editor.feed("u")
        assert editor.document.text.startswith("def old_name")
        editor.feed("<C-r>")
        editor.execute("b#")
        editor.feed("u")
        assert hidden.document.text.endswith(typed_reference)
        editor.feed("<C-r>")
        editor.execute("wa")
        assert [path.read_text().count("new_name") for path in (source, opened, unopened)] == [1, 2, 2]
    finally:
        editor.close()


def test_rename_rejects_entire_preview_if_target_changes_on_disk(tmp_path):
    source, target = tmp_path / "defs.py", tmp_path / "client.py"
    source.write_text("def old_name(): pass\n")
    target.write_text("from defs import old_name\nold_name()\n")
    editor = Editor(Document.open(source), enable_languages=True)
    try:
        editor.cursor = 4
        editor.execute("rename new_name")
        wait_for(editor, lambda: editor.picker.results)
        target.write_text("# changed on disk\nfrom defs import old_name\nold_name()\n")
        editor.feed("<CR>")
        assert "changed since the rename request" in editor.status
        assert editor.document.text == "def old_name(): pass"
        assert not editor.document.dirty
        assert len(editor.view(0, 24)["buffers"]) == 1
    finally:
        editor.close()


@pytest.mark.parametrize(("hook", "expected"), [
    ("format-on-save", "import os\n\nvalue = [1, 2]\n"),
    ("fix-on-save", "\nvalue=[1,2]\n"),
])
def test_python_save_hooks_are_independent(tmp_path, hook, expected):
    path = tmp_path / "example.py"
    original = "import os\n\nvalue=[1,2]\n"
    path.write_text(original)
    config = tmp_path / "editor.toml"
    config.write_text(f"[language.python]\n{hook} = true\n")
    editor = Editor(Document.open(path), Config.load(config))
    try:
        editor.execute("w")
        assert path.read_text() == expected
        assert not editor.document.dirty
        assert editor.document.text == expected.rstrip("\n")
        editor.feed("u")
        assert editor.document.text == original.rstrip("\n")
        assert editor.document.dirty
    finally:
        editor.close()


def test_project_languages_apply_to_buffers_and_split_views_only_under_root(tmp_path):
    root = tmp_path / "app"
    (root / ".parabola").mkdir(parents=True)
    (root / ".parabola" / "languages.toml").write_text(
        '[language.typescript]\nextensions = ["custom", "js"]\nfilenames = ["Build"]\n'
        'tab-width = 6\nindent-style = 3\ncomment-token = "///"\nservers = []\n'
        '[language.javascript]\ntab-width = 5\n'
    )
    config = Config(language_servers={"javascript": (), "typescript": ("missing",)})
    editor = Editor(Document("let x: number = 5", path=root / "main.js"), config, root=root, enable_languages=True)
    try:
        assert editor.language == "typescript"
        assert editor.services.missing == []
        assert (editor.tab_width, editor.indent_style) == (6, 3)
        assert [7, 13, "type"] in editor.view(0, 1)["highlights"][0]
        for key in "gcc>>":
            editor.feed(key)
        assert editor.document.text == "   /// let x: number = 5"
        editor.execute("vsplit")
        editor.open_path(tmp_path / "other.js")
        assert editor.language == "javascript"
        assert (editor.tab_width, editor.indent_style) == (2, 2)
        inactive = editor.view_pane(1, 0, 1)
        assert (inactive["language"], inactive["tab_width"], inactive["indent_width"]) == ("typescript", 6, 3)
        for filename in ("Build", "m.CUSTOM"):
            editor.open_path(root / filename)
            assert editor.language == "typescript"
        editor.open_path(root / "script.mjs")
        assert (editor.language, editor.tab_width) == ("javascript", 5)
        editor.open_path(tmp_path / "external.ts")
        assert editor.services.missing == ["missing"]
    finally:
        editor.close()


@pytest.mark.parametrize("setting", ['servers = ["unknown"]', 'tab-width = 0', 'indent-style = false',
                                     'extensions = ["js", ".js"]', 'command = ["ignored"]'])
def test_project_language_settings_validate_before_starting_services(tmp_path, setting):
    (tmp_path / ".parabola").mkdir()
    (tmp_path / ".parabola/languages.toml").write_text(f"[language.javascript]\n{setting}\n")
    with pytest.raises(ValueError, match="language.javascript"):
        Editor(root=tmp_path, enable_languages=True)


def test_java_comments_and_structural_selection_follow_live_edits(tmp_path):
    doc = Document("class A {\n  int n;\n}", path=tmp_path / "A.java")
    editor = Editor(doc, Config(language_servers={"java": ()}), enable_languages=True)
    try:
        for key in "jgccgg];":
            editor.feed(key)
        assert editor.view(0, 3)["cursor"] == [1, 2]
        assert editor.view(0, 3)["highlights"][1] == [[2, 11, "comment"]]
        editor.execute("tree-sitter-scopes")
        assert "line_comment" in editor.status
        for key in "mo":
            editor.feed(key)
        assert editor.view(0, 3)["selection"]["spans"][1] == [2, 11]
    finally:
        editor.close()
