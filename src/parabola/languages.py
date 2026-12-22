"""Built-in language detection, Tree-sitter queries, and server defaults."""

import sys
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from shutil import which

from tree_sitter import Language, Parser, Query, QueryCursor


@dataclass(frozen=True)
class LanguageDefaults:
    extensions: tuple[str, ...]
    tab_width: int
    comment: str
    servers: tuple[str, ...]
    query: str
    block_comment: tuple[str, str] | None = None


LANGUAGES = {
    "python": LanguageDefaults(
        (".py", ".pyi", ".pyw"), 4, "#", ("ty", "ruff"), "",
    ),
    "rust": LanguageDefaults(
        (".rs",), 4, "//", ("rust-analyzer",),
        '[(line_comment) (block_comment)] @comment [(string_literal) (raw_string_literal)] @string '
        '[(integer_literal) (float_literal)] @number ["fn" "let" "pub" "struct" "enum" '
        '"impl" "use" "match" "return"] @keyword',
        block_comment=("/*", "*/"),
    ),
    "markdown": LanguageDefaults(
        (".md", ".markdown"), 4, "", ("marksman",),
        '[(atx_heading) (setext_heading)] @keyword (fenced_code_block) @string',
        block_comment=("<!--", "-->"),
    ),
    "yaml": LanguageDefaults(
        (".yaml", ".yml"), 2, "#", ("yaml-language-server",),
        '(comment) @comment [(double_quote_scalar) (single_quote_scalar)] @string '
        '[(integer_scalar) (float_scalar)] @number (boolean_scalar) @keyword',
    ),
    "toml": LanguageDefaults(
        (".toml",), 2, "#", ("taplo",),
        '(comment) @comment (string) @string [(integer) (float)] @number (boolean) @keyword',
    ),
    "json": LanguageDefaults(
        (".json",), 2, "", ("vscode-json-language-server",),
        '(string) @string (number) @number [(true) (false) (null)] @keyword',
    ),
    "xml": LanguageDefaults(
        (".xml", ".svg", ".xsd", ".xsl", ".xslt", ".rss", ".atom"), 2, "", (),
        '(Comment) @comment (AttValue) @string '
        '(STag (Name) @keyword) (ETag (Name) @keyword) (EmptyElemTag (Name) @keyword)',
        block_comment=("<!--", "-->"),
    ),
    "html": LanguageDefaults(
        (".html", ".htm", ".xhtml", ".xht", ".shtml"), 2, "", (),
        '(comment) @comment (tag_name) @keyword (quoted_attribute_value) @string',
        block_comment=("<!--", "-->"),
    ),
}


SERVER_COMMANDS = {
    "ty": ("ty", "server"),
    "ruff": ("ruff", "server"),
    "jedi": ("jedi-language-server",),
    "pylsp": ("pylsp",),
    "rust-analyzer": ("rust-analyzer",),
    "marksman": ("marksman", "server"),
    "yaml-language-server": ("yaml-language-server", "--stdio"),
    "taplo": ("taplo", "lsp", "stdio"),
    "vscode-json-language-server": ("vscode-json-language-server", "--stdio"),
}


def detect(path, first_line=""):
    suffix = Path(path).suffix.lower() if path is not None else ""
    for name, defaults in LANGUAGES.items():
        if suffix in defaults.extensions:
            return name
    if first_line.startswith("#!") and "python" in first_line:
        return "python"
    return None


def resolve_server(name, configured):
    command = configured.get(name, SERVER_COMMANDS.get(name))
    if command is None:
        return None
    bundled = Path(sys.executable).parent / command[0]
    if name in {"ty", "ruff"} and name not in configured and bundled.is_file():
        return (str(bundled), *command[1:])
    executable = which(command[0])
    return (executable, *command[1:]) if executable else None


class SyntaxTree:
    """Cache the Tree-sitter parse of a live document for the Python bindings."""

    def __init__(self, name):
        self.name = name
        grammar = import_module("tree_sitter_" + name)
        self.language = Language(grammar.language_xml() if name == "xml" else grammar.language())
        self.parser = Parser(self.language)
        self.revision = None
        self.tree = None

    def parse(self, document):
        revision = document, document.change_count
        if revision != self.revision:
            source = document.text.encode()
            if self.name == "markdown" and not source.endswith(b"\n"):
                source += b"\n"
            self.tree = self.parser.parse(source)
            self.revision = revision
        return self.tree


class Highlighting:
    def __init__(self, name, *, syntax=None):
        self.name = name
        self.revision = None
        if name == "python":
            return
        self.syntax = syntax if syntax is not None else SyntaxTree(name)
        self.query = Query(self.syntax.language, LANGUAGES[name].query)
        self.spans = {}

    def visible(self, document, top, end):
        if self.name == "python":
            revision = document, document.change_count, top, end
            if revision != self.revision:
                self.spans = [[list(span) for span in row]
                              for row in document.rope.python_highlights(top, end)]
                self.revision = revision
            return self.spans
        revision = document, document.change_count
        if revision != self.revision:
            self.spans = {}
            tree = self.syntax.parse(document)
            cursor = QueryCursor(self.query)
            line_byte_lengths = {}
            for style, nodes in cursor.captures(tree.root_node).items():
                for node in nodes:
                    first, last = node.start_point.row, node.end_point.row
                    for row in range(first, min(last + 1, document.line_count)):
                        start = node.start_point.column if row == first else 0
                        if row not in line_byte_lengths:
                            line_byte_lengths[row] = len(document.line(row).encode())
                        stop = line_byte_lengths[row]
                        if row == last:
                            stop = min(stop, node.end_point.column)
                        if start < stop:
                            self.spans.setdefault(row, []).append([
                                document.byte_offset(row, start) - document.line_start(row),
                                document.byte_offset(row, stop) - document.line_start(row),
                                style,
                            ])
            self.revision = revision
        return [self.spans.get(row, []) for row in range(top, end)]
