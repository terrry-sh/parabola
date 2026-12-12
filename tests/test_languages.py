from time import monotonic, sleep

import pytest

from parabola.config import Config
from parabola.document import Document
from parabola.documentation import documentation_page
from parabola.editor import Editor
from parabola.languages import Highlighting, detect


@pytest.mark.parametrize(("file", "text", "language", "kind"), [
    ("file.py", 'print("界")', "python", "string"),
    ("file.rs", "fn main() {}", "rust", "keyword"),
    ("file.md", "# Heading", "markdown", "keyword"),
    ("file.yaml", "key: true", "yaml", "keyword"),
    ("file.toml", "key = 1", "toml", "number"),
    ("file.json", '{"界": false}', "json", "keyword"),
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
        for key in ["G", "o", *"def unsaved_name():", "<CR>", *"pass", "<Esc>"]:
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
