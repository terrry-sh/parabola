"""Built-in language detection, Tree-sitter queries, and server defaults."""

import re
import sys
import tomllib
from dataclasses import dataclass, replace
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
    indent_style: int | None = None
    filenames: tuple[str, ...] = ()


JS_QUERY = """
(comment) @comment [(string) (template_string) (regex)] @string (number) @number
[(true) (false) (null)] @literal
(function_declaration name: (identifier) @function)
(method_definition name: (property_identifier) @method)
["async" "await" "break" "case" "catch" "class" "const" "continue" "default" "do" "else" "export"
 "extends" "finally" "for" "from" "function" "if" "import" "in" "let" "new" "of" "return" "static"
 "switch" "throw" "try" "typeof" "var" "while" "yield"] @keyword
"""
TS_QUERY = JS_QUERY + """
[(type_identifier) (predefined_type)] @type
["as" "enum" "interface" "namespace" "private" "public" "readonly" "type"] @keyword
"""
JSX_QUERY = """
(jsx_opening_element name: (identifier) @type)
(jsx_closing_element name: (identifier) @type)
(jsx_self_closing_element name: (identifier) @type)
"""
C_QUERY = """
(comment) @comment [(string_literal) (char_literal) (system_lib_string)] @string (number_literal) @number
[(primitive_type) (type_identifier)] @type (function_declarator declarator: (identifier) @function)
["break" "case" "const" "continue" "default" "do" "else" "enum" "for" "if" "return" "sizeof"
 "static" "struct" "switch" "typedef" "union" "while"] @keyword
"""
C_BLOCK = ("/*", "*/")
TS_SERVERS = ("typescript-language-server",)


LANGUAGES = {
    "javascript": LanguageDefaults((".js", ".mjs", ".cjs"), 2, "//", TS_SERVERS, JS_QUERY + JSX_QUERY, C_BLOCK),
    "jsx": LanguageDefaults((".jsx",), 2, "//", TS_SERVERS, JS_QUERY + JSX_QUERY, C_BLOCK),
    "typescript": LanguageDefaults((".ts", ".mts", ".cts"), 2, "//", TS_SERVERS, TS_QUERY, C_BLOCK),
    "tsx": LanguageDefaults((".tsx",), 2, "//", TS_SERVERS, TS_QUERY + JSX_QUERY, C_BLOCK),
    "css": LanguageDefaults(
        (".css",), 2, "", ("vscode-css-language-server",),
        '(comment) @comment (string_value) @string [(integer_value) (float_value)] @number '
        '(property_name) @keyword [(tag_name) (class_name) (id_name)] @type (color_value) @literal', C_BLOCK,
    ),
    "go": LanguageDefaults(
        (".go",), 4, "//", ("gopls",),
        '(comment) @comment [(interpreted_string_literal) (raw_string_literal) (rune_literal)] @string '
        '[(int_literal) (float_literal)] @number (type_identifier) @type '
        '(function_declaration name: (identifier) @function) '
        '["break" "case" "chan" "const" "continue" "default" "defer" "else" "for" "func" "go" "if" "import" '
        '"interface" "map" "package" "range" "return" "select" "struct" "switch" "type" "var"] @keyword',
        C_BLOCK, indent_style=0,
    ),
    "bash": LanguageDefaults(
        (".sh", ".bash", ".bashrc", ".bash_profile"), 2, "#", ("bash-language-server",),
        '(comment) @comment [(string) (raw_string) (ansi_c_string)] @string (number) @number '
        '(command_name) @function (variable_name) @parameter '
        '["case" "do" "done" "elif" "else" "esac" "fi" "for" "function" "if" "then" "until" "while"] @keyword',
        filenames=(".bashrc", ".bash_profile", ".profile"),
    ),
    "c": LanguageDefaults((".c", ".h"), 4, "//", ("clangd",), C_QUERY, C_BLOCK),
    "cpp": LanguageDefaults(
        (".cpp", ".cxx", ".cc", ".hpp", ".hxx", ".hh", ".ipp"), 4, "//", ("clangd",),
        C_QUERY + '(raw_string_literal) @string ["class" "namespace" "new" "delete" "template" '
        '"public" "private" "protected" "throw" "try" "catch" "using" "virtual"] @keyword', C_BLOCK,
    ),
    "java": LanguageDefaults(
        (".java",), 4, "//", ("jdtls",),
        '[(line_comment) (block_comment)] @comment [(string_literal) (character_literal)] @string '
        '[(decimal_integer_literal) (decimal_floating_point_literal) (hex_integer_literal)] @number '
        '(type_identifier) @type (method_declaration name: (identifier) @method) '
        '["class" "interface" "public" "private" "protected" "return" "new" "if" "else" "for" "while" '
        '"package" "import" "static" "final" "extends" "implements" "throw" "try" "catch"] @keyword', C_BLOCK,
    ),
    "lua": LanguageDefaults(
        (".lua",), 2, "--", ("lua-language-server",),
        '(comment) @comment (string) @string (number) @number (function_declaration name: (identifier) @function) '
        '["do" "end" "for" "function" "if" "then" "else" "elseif" "in" "local" "repeat" "return" "until" "while"] @keyword',
        ("--[[", "]]"),
    ),
    "ruby": LanguageDefaults(
        (".rb", ".rake", ".gemspec"), 2, "#", ("ruby-lsp",),
        '(comment) @comment (string) @string [(integer) (float)] @number (constant) @type '
        '(method name: (identifier) @method) ["class" "module" "def" "end" "do" "if" "else" "elsif" "unless" '
        '"until" "while" "yield" "return" "begin" "rescue" "ensure"] @keyword',
        filenames=("Gemfile", "Rakefile"),
    ),
    "php": LanguageDefaults(
        (".php", ".phtml"), 4, "//", ("intelephense",),
        '(comment) @comment [(string) (encapsed_string)] @string [(integer) (float)] @number '
        '(function_definition name: (name) @function) ["class" "interface" "function" "public" "private" '
        '"protected" "static" "namespace" "use" "return" "if" "else" "foreach" "for" "while" "new"] @keyword', C_BLOCK,
    ),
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
    "typescript-language-server": ("typescript-language-server", "--stdio"),
    "vscode-css-language-server": ("vscode-css-language-server", "--stdio"),
    "gopls": ("gopls",),
    "bash-language-server": ("bash-language-server", "start"),
    "clangd": ("clangd",),
    "jdtls": ("jdtls",),
    "lua-language-server": ("lua-language-server",),
    "ruby-lsp": ("ruby-lsp",),
    "intelephense": ("intelephense", "--stdio"),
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


def configured_languages(servers):
    return {name: replace(defaults, servers=servers[name]) if name in servers else defaults
            for name, defaults in LANGUAGES.items()}


def project_languages(root, configured):
    path = root / ".parabola" / "languages.toml"
    if not path.is_file():
        return configured
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    tables = data.get("language", {})
    if data.keys() - {"language"} or not isinstance(tables, dict):
        raise ValueError(f"{path}: expected [language.name] tables")
    languages = configured.copy()
    extensions = {}
    filenames = {}
    for name, settings in tables.items():
        context = f"{path}: language.{name}"
        if name not in LANGUAGES or not isinstance(settings, dict):
            raise ValueError(f"{context}: expected a built-in language table")
        defaults = configured[name]
        allowed = {"extensions", "filenames", "tab-width", "indent-style", "comment-token", "servers"}
        if unknown := settings.keys() - allowed:
            raise ValueError(f"{context}: unknown settings {', '.join(sorted(unknown))}")
        tab_width = settings.get("tab-width", defaults.tab_width)
        indent = settings.get("indent-style", defaults.indent_style)
        if type(tab_width) is not int or not 1 <= tab_width <= 16:
            raise ValueError(f"{context}.tab-width must be 1–16")
        if "indent-style" in settings:
            if indent == "tabs":
                indent = 0
            elif type(indent) is not int or not 1 <= indent <= 16:
                raise ValueError(f"{context}.indent-style must be tabs or 1–16")
        comment = settings.get("comment-token", defaults.comment)
        if not isinstance(comment, str) or (comment and (not comment.isprintable() or comment.strip() != comment)):
            raise ValueError(f"{context}.comment-token must be a printable token or empty")
        for key in ("extensions", "filenames", "servers"):
            values = settings.get(key, [])
            if not isinstance(values, list) or any(not isinstance(item, str) or not item for item in values):
                raise ValueError(f"{context}.{key} must be a list of nonempty strings")
        servers = tuple(settings.get("servers", defaults.servers))
        if set(servers) - set(defaults.servers):
            raise ValueError(f"{context}.servers must be selected from the enabled servers for {name}")
        for suffix in settings.get("extensions", []):
            suffix = suffix.removeprefix(".").lower()
            if not suffix or "." in suffix or "/" in suffix or suffix in extensions:
                raise ValueError(f"{context}: invalid or duplicate extension {suffix!r}")
            extensions[suffix] = name
        for filename in settings.get("filenames", []):
            if "/" in filename or filename in filenames:
                raise ValueError(f"{context}: invalid or duplicate filename {filename!r}")
            filenames[filename] = name
        languages[name] = replace(
            defaults, tab_width=tab_width, indent_style=indent, comment=comment, servers=servers,
        )
    # Move reassigned suffixes and filenames out of their original language.
    for name, defaults in languages.items():
        suffixes = [suffix for suffix in defaults.extensions if suffix[1:] not in extensions]
        names = [file for file in defaults.filenames if file not in filenames]
        suffixes.extend("." + ext for ext, language in extensions.items() if language == name)
        names.extend(file for file, language in filenames.items() if language == name)
        languages[name] = replace(defaults, extensions=tuple(suffixes), filenames=tuple(names))
    return languages


def detect(path, first_line="", languages=LANGUAGES):
    if path is not None:
        filename = Path(path).name
        for name, defaults in languages.items():
            if filename in defaults.filenames:
                return name
        suffix = Path(path).suffix.lower()
        for name, defaults in languages.items():
            if suffix in defaults.extensions:
                return name
    if first_line.startswith("#!"):
        match = re.search(r"(?:^|[/\s])(python|node|ruby|bash|sh|lua|php)[\d.]*(?:\s|$)", first_line[2:])
        if match:
            program = match[1]
            return {"node": "javascript", "sh": "bash"}.get(program, program)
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
        module = {"jsx": "javascript", "tsx": "typescript"}.get(name, name)
        grammar = import_module("tree_sitter_" + module)
        entry = f"language_{name}" if name in {"typescript", "tsx", "php", "xml"} else "language"
        self.language = Language(getattr(grammar, entry)())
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
