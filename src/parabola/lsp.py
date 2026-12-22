"""Connect built-in editor actions to stdio language servers."""

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import unified_diff
from itertools import islice
from keyword import iskeyword
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from time import monotonic, time_ns
from urllib.parse import unquote, urlparse

from .document import Document, character_column, disk_state, utf_units
from .documentation import Documentation, documentation_page, signature_page
from .languages import resolve_server
from .project import Result, navigation_root, python_file_snapshot
from .snippets import expand_snippet

LOCATION_REQUESTS = {
    "symbols": ("textDocument/documentSymbol", "documentSymbolProvider", "No symbols in this file"),
    "workspace-symbols": ("workspace/symbol", "workspaceSymbolProvider", "No matching workspace symbols"),
    "references": ("textDocument/references", "referencesProvider", "No references found"),
}
GOTO_REQUESTS = {
    "definition": ("definition", "definitionProvider", "Definition not found"),
    "declaration": ("declaration", "declarationProvider", "Declaration not found"),
    "type-definition": ("typeDefinition", "typeDefinitionProvider", "Type definition not found"),
    "implementation": ("implementation", "implementationProvider", "Implementation not found"),
}
SYMBOL_KINDS = (
    "", "file", "module", "namespace", "package", "class", "method", "property", "field",
    "constructor", "enum", "interface", "function", "variable", "constant", "string", "number",
    "boolean", "array", "object", "key", "null", "enum member", "struct", "event", "operator",
    "type parameter",
)
DIAGNOSTIC_SEVERITIES = ("Error", "Warning", "Info", "Hint")
DOCUMENTATION_REQUESTS = {
    "hover": ("textDocument/hover", "hoverProvider"),
    "signature": ("textDocument/signatureHelp", "signatureHelpProvider"),
}
CODE_ACTION_ORDER = {
    "quickfix": 7, "refactor.extract": 6, "refactor.inline": 5, "refactor.rewrite": 4,
    "refactor.move": 3, "refactor.surround": 2, "refactor": 1, "source": 1,
}


def code_action_priority(item):
    kind = item.get("kind")
    kind = kind.split(".") if isinstance(kind, str) else [""]
    category = CODE_ACTION_ORDER.get(".".join(kind[:2]), CODE_ACTION_ORDER.get(kind[0], 0))
    return category, bool(item.get("diagnostics")), bool(item.get("isPreferred"))


def protocol_position(document, offset, encoding):
    row, column = document.coordinates(offset)
    return {"line": row, "character": utf_units(document.line(row)[:column], encoding)}


def document_offset(document, position, encoding):
    row, target = position["line"], position["character"]
    if row == document.line_count and target == 0:
        return len(document.rope)
    column = character_column(document.line(row), target, encoding)
    return document.offset(row, column)


def inlay_hint_rows(document, response, encoding):
    rows = {}
    for item in response:
        try:
            position = item["position"]
            row, units = position["line"], position["character"]
            if type(row) is not int or not 0 <= row < document.line_count or type(units) is not int:
                continue
            line = document.line(row)
            if not 0 <= units <= utf_units(line, encoding):
                continue
            column = character_column(line, units, encoding)
            label = item["label"]
            if isinstance(label, list):
                label = "".join(part["value"] for part in label)
            if not isinstance(label, str):
                continue
            label = " ".join(label.splitlines()).replace("\t", " ")
            if not label.strip():
                continue
            label.encode("utf-8")
            text = (" " if item.get("paddingLeft") is True else "") + label
            if item.get("paddingRight") is True:
                text += " "
            kind = item.get("kind")
            kind = {1: "type", 2: "parameter"}.get(kind, "") if type(kind) is int else ""
            rows.setdefault(row, []).append((column, text, kind))
        except (KeyError, TypeError, ValueError):
            continue
    return rows


def file_uri_path(uri):
    target = urlparse(uri)
    if target.scheme != "file" or target.netloc not in {"", "localhost"}:
        raise ValueError("Location is not a local file")
    return Path(unquote(target.path))


def checked_changes(document, changes):
    changes = sorted(changes, key=lambda change: change[:2])
    previous = len(document.rope)
    for start, end, text in reversed(changes):
        if not 0 <= start <= end <= previous:
            raise ValueError("Overlapping language server edits")
        text.encode()
        previous = start
    return changes


def apply_changes(document, changes, cursor):
    changes = checked_changes(document, changes)
    document.begin(cursor)
    for start, end, text in reversed(changes):
        document.replace(start, end, text)
        if start <= cursor:
            cursor = start + len(text) + max(0, cursor - end)
    return cursor


def checked_document_offset(document, position, encoding):
    row, column = position["line"], position["character"]
    if type(row) is not int or type(column) is not int or not 0 <= row < document.line_count:
        raise ValueError("Invalid language server position")
    if not 0 <= column <= utf_units(document.line(row), encoding):
        raise ValueError("Invalid language server column")
    return document_offset(document, position, encoding)


def document_highlight_ranges(document, result, encoding):
    if not isinstance(result, list):
        return
    for item in result:
        try:
            span = item["range"]
            start = checked_document_offset(document, span["start"], encoding)
            end = checked_document_offset(document, span["end"], encoding)
        except (KeyError, TypeError, ValueError):
            continue
        if start < end:
            yield start, end


@dataclass
class RenameFile:
    path: Path
    document: Document
    buffer_number: int | None
    revision: int
    disk_version: tuple | None
    edits: list[tuple[int, int, str]] = field(default_factory=list)

    def validate(self, current):
        if (current != self.buffer_number or self.document.change_count != self.revision
                or self.document.disk_version != self.disk_version
                or disk_state(self.path) != self.disk_version):
            raise ValueError(f"{self.path} changed since the rename request; run :rename again")


def rename_files(edit, server, opened, synced, requested_at):
    if not edit:
        return []
    if edit.get("documentChanges") is not None:
        changes = []
        for item in edit["documentChanges"]:
            if "kind" in item:
                raise ValueError("Rename requires an unsupported file operation")
            changes.append((item["textDocument"], item["edits"]))
    else:
        changes = [({"uri": uri}, edits) for uri, edits in edit.get("changes", {}).items()]
    files = {}
    for identifier, edits in changes:
        uri = identifier["uri"]
        path = file_uri_path(uri)
        if not path.is_absolute():
            raise ValueError("Rename returned a relative file path")
        path = path.resolve()
        if not path.is_relative_to(server.root):
            raise ValueError(f"Rename targets a file outside the language workspace: {path}")
        server_document = synced.get(path.as_uri())
        version = identifier.get("version")
        if version is not None and (server_document is None or version != server_document.version):
            raise ValueError(f"{path} has an obsolete rename version")
        if path not in files:
            if path in opened:
                files[path] = opened[path]
            else:
                document = Document.open(path, must_exist=True)
                if document.disk_version[-1] > requested_at:
                    raise ValueError(f"{path} changed during the rename request; run :rename again")
                files[path] = RenameFile(path, document, None, 0, document.disk_version)
        target = files[path]
        target.validate(target.buffer_number)
        if target.document.dirty and (server_document is None or target.document.text != server_document.text):
            raise ValueError(f"{path} has unsaved edits that the rename server has not seen")
        ending = target.document.line_ending
        for item in edits:
            start = checked_document_offset(target.document, item["range"]["start"], server.encoding)
            end = checked_document_offset(target.document, item["range"]["end"], server.encoding)
            text = item["newText"]
            if not isinstance(text, str) or end < start:
                raise ValueError(f"Invalid rename edit in {path}")
            text = text.replace("\r\n", "\n").replace("\n", ending)
            text.encode()  # Validate before any buffer can be changed.
            if target.document.rope.slice(start, end) != text:
                target.edits.append((start, end, text))
    result = []
    for target in sorted(files.values(), key=lambda target: target.path):
        target.edits.sort(key=lambda item: item[:2])
        end = 0
        for start, stop, _ in target.edits:
            if start < end:
                raise ValueError(f"Overlapping rename edits in {target.path}")
            end = stop
        if target.edits:
            result.append(target)
    return result


def rename_results(files, root):
    for target in files:
        document = target.document
        for start, end, text in target.edits:
            row, column = document.coordinates(start)
            last_row, _ = document.coordinates(end)
            line_start, line_end = document.line_start(row), document.line_end(last_row)
            after = document.rope.slice(line_start, start) + text + document.rope.slice(end, line_end)
            before = document.rope.slice(line_start, line_end)
            preview = tuple(prefix + line.removesuffix("\r")
                            for prefix, snippet in (("- ", before), ("+ ", after))
                            for line in snippet.split("\n"))
            title = f"{target.path.relative_to(root)}:{row + 1}:{column + 1}"
            yield Result(title, target.path, row=row, preview=preview)


def symbol_locations(entries, uri, parent=""):
    for item in entries:
        name = item["name"]
        container = item.get("containerName") or parent
        qualified = f"{container}.{name}" if container else name
        kind = item.get("kind", 0)
        title = f"{qualified}  {SYMBOL_KINDS[kind]}" if 0 < kind < len(SYMBOL_KINDS) else qualified
        location = item.get("location")
        # Flat symbol results can point at the full declaration instead of its name.
        symbol = name if location is not None else None
        if location is None:
            location = {"uri": uri, "range": item["selectionRange"]}
        if "range" in location:
            yield title, location, symbol
        yield from symbol_locations(item.get("children", ()), uri, qualified)


LSP_LANGUAGE_IDS = {"jsx": "javascriptreact", "tsx": "typescriptreact", "bash": "shellscript"}


def workspace_root(path, language, root=None):
    if language == "python":
        root = root if root is not None and path.is_relative_to(root) else navigation_root(path)
        return next((parent for parent in path.parents if parent.is_relative_to(root)
                     and (parent / "pyproject.toml").is_file()), root)
    markers = {
        "rust": ("Cargo.toml",),
        "javascript": ("package.json", "jsconfig.json"),
        "jsx": ("package.json", "jsconfig.json"),
        "typescript": ("tsconfig.json", "package.json"),
        "tsx": ("tsconfig.json", "package.json"),
        "go": ("go.mod", "go.work"),
        "java": ("pom.xml", "build.gradle", "build.gradle.kts"),
        "ruby": ("Gemfile",),
        "php": ("composer.json",),
        "c": ("compile_commands.json", "CMakeLists.txt"),
        "cpp": ("compile_commands.json", "CMakeLists.txt"),
        "markdown": (".marksman.toml",),
    }.get(language, ())
    return next((parent for parent in path.parents if any((parent / marker).exists()
                 for marker in (*markers, ".git"))), path.parent)


def ruff_save_text(document, path, root, config):
    command = resolve_server("ruff", {})
    if command is None:
        raise ValueError("Ruff is unavailable for save hooks")
    text = document.text + document.final_ending
    actions = []
    if config.python_fix_on_save:
        actions.append(("check", "--fix-only", "--no-unsafe-fixes"))
    if config.python_format_on_save:
        actions.append(("format",))
    root = workspace_root(path, "python", root)
    for action in actions:
        try:
            result = subprocess.run(
                [command[0], *action, "--stdin-filename", str(path), "-"],
                input=text.encode("utf-8"), capture_output=True, cwd=root,
                check=False, timeout=5,
            )
        except subprocess.TimeoutExpired:
            raise ValueError(f"Ruff {action[0]} timed out") from None
        if result.returncode:
            raise ValueError(result.stderr.decode("utf-8", errors="replace").strip()
                             or f"Ruff {action[0]} failed")
        text = result.stdout.decode("utf-8")
    # The document's final newline policy is handled by save().
    trailing = "\r\n" if text.endswith("\r\n") else "\n" if text.endswith("\n") else ""
    return text[:-len(trailing)] if trailing else text


@dataclass
class SyncedDocument:
    text: str
    version: int
    diagnostics: list | None = None


class LanguageServer:
    def __init__(self, name, command, root):
        self.name = name
        self.root = root
        env = os.environ.copy()
        active = env.get("VIRTUAL_ENV")
        if name == "ty" and active:
            active = Path(active).resolve()
            if active == Path(sys.prefix).resolve() and active != (root / ".venv").resolve():
                env.pop("VIRTUAL_ENV")
        self.process = subprocess.Popen(command, cwd=root, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        self.inbox = SimpleQueue()
        self.callbacks = {}
        self.next_id = 1
        self.capabilities = None
        self.encoding = "utf-16"
        self.documents = {}
        self.pending_saves = set()
        self.workspace_files = None
        self.version = 0
        self.inlay_refresh = 0
        Thread(target=self._read, daemon=True).start()
        initialize = {
            "processId": os.getpid(),
            "rootUri": root.as_uri(),
            "workspaceFolders": [{"uri": root.as_uri(), "name": root.name}],
            "capabilities": {
                "general": {"positionEncodings": ["utf-8", "utf-16", "utf-32"]},
                "workspace": {
                    "workspaceEdit": {"documentChanges": True},
                    "inlayHint": {"refreshSupport": True},
                },
                "textDocument": {
                    "completion": {
                        "completionItem": {"snippetSupport": True},
                        "completionList": {"itemDefaults": ["editRange", "insertTextFormat"]},
                    },
                    **{method: {"linkSupport": True} for method, _, _ in GOTO_REQUESTS.values()},
                    "codeAction": {"codeActionLiteralSupport": {"codeActionKind": {"valueSet": ["quickfix"]}}},
                    "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
                    "hover": {"contentFormat": ["markdown", "plaintext"]},
                    "inlayHint": {"dynamicRegistration": False},
                    "signatureHelp": {"signatureInformation": {
                        "documentationFormat": ["markdown", "plaintext"],
                        "parameterInformation": {"labelOffsetSupport": True},
                        "activeParameterSupport": True,
                    }},
                },
            },
        }
        if name == "ty":
            initialize["initializationOptions"] = {"diagnosticMode": "workspace"}
        try:
            self.request("initialize", initialize, self._initialize)
        except OSError:
            self.close()
            raise

    def _read(self):
        stream = self.process.stdout
        try:
            while True:
                headers = {}
                while line := stream.readline():
                    if not line.strip():
                        break
                    name, value = line.decode("ascii").split(":", 1)
                    headers[name.lower()] = value.strip()
                if not line:
                    return
                length = int(headers["content-length"])
                if not 0 < length <= 32 * 1024 * 1024:
                    raise ValueError("invalid LSP message length")
                self.inbox.put(json.loads(stream.read(length)))
        except (OSError, ValueError, KeyError) as error:
            self.inbox.put({"error": {"message": str(error)}})

    def send(self, **message):
        body = json.dumps({"jsonrpc": "2.0", **message}).encode()
        self.process.stdin.write(f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
        self.process.stdin.flush()

    def request(self, method, params, callback, *, on_error=None):
        identifier = self.next_id
        self.next_id += 1
        self.send(id=identifier, method=method, params=params)
        self.callbacks[identifier] = callback, on_error
        return identifier

    def cancel_request(self, identifier):
        if self.callbacks.pop(identifier, None) is not None:
            self.notify("$/cancelRequest", {"id": identifier})

    def notify(self, method, params):
        self.send(method=method, params=params)

    def _initialize(self, result):
        self.capabilities = result["capabilities"]
        self.encoding = self.capabilities.get("positionEncoding", "utf-16")
        self.notify("initialized", {})

    def poll(self, report):
        while not self.process.stdin.closed:
            try:
                message = self.inbox.get_nowait()
            except Empty:
                return
            method = message.get("method")
            if method is not None:
                params = message.get("params", {})
                if method == "textDocument/publishDiagnostics":
                    document = self.documents.get(params["uri"])
                    version = params.get("version")
                    if document is not None and (version is None or version == document.version):
                        document.diagnostics = params["diagnostics"]
                if "id" in message:
                    identifier = message["id"]
                    if method == "workspace/configuration":
                        self.send(id=identifier, result=[None] * len(params.get("items", [])))
                    elif method == "workspace/inlayHint/refresh":
                        self.inlay_refresh += 1
                        self.send(id=identifier, result=None)
                    elif method in {"client/registerCapability", "client/unregisterCapability", "window/workDoneProgress/create"}:
                        self.send(id=identifier, result=None)
                    else:
                        self.send(id=identifier, error={"code": -32601, "message": "Method not supported"})
            else:
                identifier = message.get("id")
                handlers = self.callbacks.pop(identifier, None)
                if identifier is not None and handlers is None:
                    continue
                callback, on_error = handlers or (None, None)
                if "error" in message:
                    error = f"{self.name}: {message['error']['message']}"
                    (on_error or report)(error)
                elif callback is not None:
                    callback(message.get("result"))

    def sync(self, language, uri, text):
        previous = self.documents.get(uri)
        if self.capabilities is None or (previous is not None and text == previous.text):
            return
        self.version += 1
        if previous is None:
            self.notify("textDocument/didOpen", {"textDocument": {
                "uri": uri, "languageId": LSP_LANGUAGE_IDS.get(language, language),
                "version": self.version, "text": text,
            }})
        else:
            settings = self.capabilities.get("textDocumentSync", 0)
            sync_kind = settings.get("change", 0) if isinstance(settings, dict) else settings
            change = {"text": text}
            if sync_kind == 2:
                old_lines = previous.text.split("\n")
                change["range"] = {
                    "start": {"line": 0, "character": 0},
                    "end": {"line": len(old_lines) - 1,
                            "character": utf_units(old_lines[-1], self.encoding)},
                }
            if sync_kind:
                self.notify("textDocument/didChange", {
                    "textDocument": {"uri": uri, "version": self.version}, "contentChanges": [change],
                })
        self.documents[uri] = SyncedDocument(text, self.version)
        if uri in self.pending_saves:
            self.save(uri)

    def diagnostics(self, uri):
        document = self.documents.get(uri)
        return (document.diagnostics or []) if document is not None else []

    def save(self, uri):
        if uri not in self.documents:
            self.pending_saves.add(uri)
            return
        self.pending_saves.discard(uri)
        settings = (self.capabilities or {}).get("textDocumentSync", {})
        save = settings.get("save") if isinstance(settings, dict) else None
        if save:
            params = {"textDocument": {"uri": uri}}
            if isinstance(save, dict) and save.get("includeText"):
                params["text"] = self.documents[uri].text
            self.notify("textDocument/didSave", params)

    def forget(self, uri):
        self.pending_saves.discard(uri)
        if self.documents.pop(uri, None) is not None:
            self.notify("textDocument/didClose", {"textDocument": {"uri": uri}})

    def close(self):
        try:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
        finally:
            self.process.stdin.close()
            self.process.stdout.close()
            for _, on_error in self.callbacks.values():
                if on_error is not None:
                    on_error(f"{self.name}: server stopped")
            self.callbacks.clear()


@dataclass
class Choice:
    title: str
    apply: Callable[[], None]


@dataclass
class Completion:
    document: Document
    revision: int
    cursor: int
    deadline: float | None
    manual: bool
    choices: list[Choice] = field(default_factory=list)
    selected: int | None = None


@dataclass(frozen=True)
class Diagnostic:
    server: LanguageServer
    item: dict
    start: int
    end: int
    severity: int

    @property
    def message(self):
        return diagnostic_message(self.server, self.item)


def diagnostic_message(server, item):
    severity = item.get("severity", 1)
    if type(severity) is not int or not 1 <= severity <= 4:
        severity = 1
    return f"{DIAGNOSTIC_SEVERITIES[severity - 1]} ({server.name}): {' '.join(item['message'].split())}"


def workspace_diagnostic_result(root, path, server, item):
    position = item["range"]["start"]
    row, column = position["line"], position["character"]
    if type(row) is not int or type(column) is not int or row < 0 or column < 0:
        raise ValueError("Invalid diagnostic position")
    title = f"{path.relative_to(root)}:{row + 1}  {diagnostic_message(server, item)}"
    return Result(title, path, row=row, column=column, encoding=server.encoding)


class WorkspaceDiagnostics:
    def __init__(self, services):
        self.services = services
        self.root = (services.servers[0].root if services.servers
                     else workspace_root(services.buffer.path_key, services.language, services.editor.root))
        self.started = False
        self.requests = {}
        self.reports = {}
        self.errors = []
        self.closed = False
        self.cancelled = Event()
        self.inventory = None
        self.ty_provider = None

    def poll(self):
        if not self.started and not any(server.capabilities is None for server in self.services.servers):
            self.started = True
            self.services.editor.workspaces.sync()
            for server in self.services.servers:
                provider = (server.capabilities or {}).get("diagnosticProvider")
                if isinstance(provider, dict) and provider.get("workspaceDiagnostics"):
                    identifier = provider.get("identifier")
                    if server.name == "ty":
                        self.ty_provider = server, identifier
                        self.inventory = self.services.editor._picker_worker.submit(
                            python_file_snapshot, self.root, self.cancelled,
                        )
                    else:
                        self.request(server, identifier)
        if self.inventory is not None and self.inventory.done():
            future, self.inventory = self.inventory, None
            server, identifier = self.ty_provider
            if server not in self.services.servers:
                return
            try:
                self.refresh_files(server, future.result())
            except OSError as error:
                self.errors.append(str(error))
            self.request(server, identifier)

    @staticmethod
    def refresh_files(server, current):
        previous = server.workspace_files
        # The server may have cached a file during another language operation,
        # even before this picker's first workspace check.
        changes = [{"uri": uri, "type": 2 if previous is None or uri in previous else 1}
                   for uri, version in current.items() if previous is None or previous.get(uri) != version]
        if previous is not None:
            changes.extend({"uri": uri, "type": 3} for uri in previous.keys() - current.keys())
        if changes:
            server.notify("workspace/didChangeWatchedFiles", {"changes": changes})
        server.workspace_files = current

    def request(self, server, identifier):
        snapshot = server.documents.copy()

        def receive(response):
            self.requests.pop(server, None)
            if not self.closed:
                self.reports[server] = self.parse_reports(server, response, snapshot)

        def failed(error):
            self.requests.pop(server, None)
            if not self.closed:
                self.errors.append(error)

        params = {"previousResultIds": []}
        if identifier is not None:
            params["identifier"] = identifier
        try:
            self.requests[server] = server.request("workspace/diagnostic", params, receive, on_error=failed)
        except OSError as error:
            failed(str(error))

    def parse_reports(self, server, response, snapshot):
        reports = {}
        if not isinstance(response, dict):
            return reports
        for report in response.get("items") or ():
            try:
                if report.get("kind") != "full":
                    continue
                path = file_uri_path(report["uri"]).resolve()
                if not path.is_relative_to(self.root):
                    continue
                uri = path.as_uri()
                synced = snapshot.get(uri)
                version = synced.version if synced is not None else None
                if report.get("version") != version:
                    continue
                items = []
                for item in report["items"]:
                    try:
                        items.append(workspace_diagnostic_result(self.root, path, server, item))
                    except (ValueError, TypeError, KeyError, AttributeError):
                        continue
                reports[uri] = synced, items
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
                continue
        return reports

    def results(self):
        items = []
        covered = set()
        servers = self.services.servers
        documents = {service.uri: service for service in self.services.editor.workspaces.documents.values()}
        for server in servers:
            for uri, (synced, results) in self.reports.get(server, {}).items():
                if server.documents.get(uri) is not synced:
                    continue
                if synced is not None and synced.diagnostics is not None:
                    continue
                service = documents.get(uri)
                if service is not None:
                    document = service.buffer.document
                    if (synced is None and document.dirty) or service.revision != (document, document.change_count):
                        continue
                covered.add((server, uri))
                items.extend(results)
        for document in documents.values():
            path = document.buffer.path_key
            if not path.is_relative_to(self.root):
                continue
            for issue in document.current_diagnostics():
                if issue.server in servers and (issue.server, document.uri) not in covered:
                    row, column = document.buffer.document.coordinates(issue.start)
                    title = f"{path.relative_to(self.root)}:{row + 1}  {issue.message}"
                    items.append(Result(title, path, row=row, column=column, encoding="utf-32"))
        return sorted(items, key=lambda item: (item.path, item.row, item.column, item.title))

    def hint(self):
        if self.inventory is not None:
            return "Scanning workspace files"
        if self.requests:
            return "Waiting for workspace reports"
        if not self.started:
            return "Starting language servers"
        if self.errors:
            return self.errors[0]
        if not self.reports:
            return "Open buffers only; no server supports workspace diagnostics"
        return ""

    def close(self):
        self.closed = True
        self.cancelled.set()
        if self.inventory is not None:
            self.inventory.cancel()
        for server, identifier in self.requests.items():
            try:
                server.cancel_request(identifier)
            except OSError:
                pass
        self.requests.clear()


class LanguageWorkspaces:
    def __init__(self, editor):
        self.editor = editor
        self.servers = {}
        self.documents = {}

    def attach(self, buffer, language):
        root = workspace_root(buffer.path_key, language, self.editor.root)
        services = LanguageServices(self.editor, buffer, language)
        self.documents[buffer.number] = services
        defaults = self.editor.languages_for(buffer.path_key)[language]
        for name in dict.fromkeys(defaults.servers):
            key = root, name
            if key not in self.servers:
                command = resolve_server(name, self.editor.config.server_commands)
                if command is None:
                    self.servers[key] = name
                else:
                    try:
                        self.servers[key] = LanguageServer(name, command, root)
                    except OSError as error:
                        self.servers[key] = f"{name} ({error})"
            server = self.servers[key]
            if isinstance(server, str):
                services.missing.append(server)
            else:
                services.servers.append(server)

    def detach(self, number):
        services = self.documents.pop(number, None)
        if services is None:
            return
        services.cancel_inlay_hints()
        for server in services.servers[:]:
            try:
                server.forget(services.uri)
            except OSError as error:
                self.fail(server, error)

    def fail(self, server, error):
        key = next(key for key, value in self.servers.items() if value is server)
        message = f"{server.name} ({error})"
        self.servers[key] = message
        for services in self.documents.values():
            if server in services.servers:
                services.servers.remove(server)
                services.missing.append(message)
        server.close()
        self.editor.status = message

    def poll(self):
        self.sync()
        for server in tuple(self.servers.values()):
            if isinstance(server, str):
                continue
            try:
                if server.process.poll() is not None:
                    raise OSError("process exited")
                server.poll(self.report)
            except OSError as error:
                self.fail(server, error)
        self.sync()

    def sync(self):
        for services in self.documents.values():
            for server in services.servers[:]:
                try:
                    server.sync(services.language, services.uri, services.text())
                except OSError as error:
                    self.fail(server, error)

    def report(self, status):
        self.editor.status = status

    def close(self):
        for server in self.servers.values():
            if not isinstance(server, str):
                server.close()
        self.servers.clear()


@dataclass
class InlayHints:
    key: tuple[Document, int, tuple[tuple[LanguageServer, int], ...]]
    deadline: float | None
    requests: dict[LanguageServer, int] = field(default_factory=dict)
    rows: dict[LanguageServer, dict[int, list[tuple[int, str, str]]]] = field(default_factory=dict)


class LanguageServices:
    def __init__(self, editor, buffer, language):
        self.editor = editor
        self.buffer = buffer
        self.language = language
        self.uri = buffer.path_key.as_uri()
        self.servers = []
        self.missing = []
        self.choices = []
        self.completion = None
        self.documentation = None
        self.revision = None
        self.sent_text = ""
        self.activation = 0
        self.goto_request = 0
        self.inlay_hints = None

    def report(self, status):
        self.editor.status = status

    def text(self):
        document = self.buffer.document
        revision = document, document.change_count
        if self.revision != revision:
            self.sent_text = document.text
            self.revision = revision
            self.choices = []
        return self.sent_text

    def save(self):
        self.editor.workspaces.sync()
        for server in self.servers[:]:
            try:
                server.save(self.uri)
            except OSError as error:
                self.editor.workspaces.fail(server, error)

    @property
    def diagnostics(self):
        return [(server, item) for server in self.servers for item in server.diagnostics(self.uri)]

    def workspace_diagnostics(self):
        return WorkspaceDiagnostics(self)

    def current_diagnostics(self):
        document = self.buffer.document
        if self.revision != (document, document.change_count):
            return []
        issues = []
        for server, item in self.diagnostics:
            synced = server.documents.get(self.uri)
            if synced is None or synced.text != self.sent_text:
                continue
            try:
                start = document_offset(document, item["range"]["start"], server.encoding)
                end = document_offset(document, item["range"]["end"], server.encoding)
                severity = item.get("severity", 1)
                if type(severity) is int and 1 <= severity <= 4 and end >= start and isinstance(item["message"], str):
                    issues.append(Diagnostic(server, item, start, end, severity))
            except (ValueError, IndexError, KeyError, TypeError, OverflowError):
                continue
        return sorted(issues, key=lambda issue: (issue.start, issue.severity))

    def diagnostic_results(self):
        document = self.buffer.document
        results = []
        for issue in self.current_diagnostics():
            row, column = document.coordinates(issue.start)
            title = f"{row + 1}:{column + 1}  {issue.message}"
            results.append(Result(title, self.buffer.path_key, row=row, column=column,
                                  encoding="utf-32", diagnostic=issue))
        return results

    def _inlay_hint_key(self):
        servers = []
        for server in self.servers:
            provider = (server.capabilities or {}).get("inlayHintProvider")
            if provider is True or isinstance(provider, dict):
                servers.append((server, server.inlay_refresh))
        document = self.buffer.document
        return document, document.change_count, tuple(servers)

    def cancel_inlay_hints(self):
        state, self.inlay_hints = self.inlay_hints, None
        if state is not None:
            for server, identifier in state.requests.items():
                try:
                    server.cancel_request(identifier)
                except OSError:
                    pass

    def poll_inlay_hints(self, now):
        key = self._inlay_hint_key()
        if not key[2]:
            self.cancel_inlay_hints()
            return
        state = self.inlay_hints
        if state is None or state.key != key:
            self.cancel_inlay_hints()
            self.inlay_hints = InlayHints(key, now + 0.15)
            return
        if state.deadline is None or now < state.deadline:
            return
        state.deadline = None
        document, _, servers = key
        eof = len(document.rope)
        for server, _ in servers:
            params = {
                "textDocument": {"uri": self.uri},
                "range": {"start": {"line": 0, "character": 0},
                          "end": protocol_position(document, eof, server.encoding)},
            }
            try:
                state.requests[server] = server.request(
                    "textDocument/inlayHint", params,
                    lambda reply, server=server: self._receive_inlay_hints(state, server, reply),
                    on_error=lambda _, server=server: self._receive_inlay_hints(state, server, None),
                )
            except OSError:
                continue

    def _receive_inlay_hints(self, state, server, response):
        state.requests.pop(server, None)
        if state is self.inlay_hints and state.key == self._inlay_hint_key() and isinstance(response, list):
            state.rows[server] = inlay_hint_rows(state.key[0], response, server.encoding)

    def inlay_hint_view(self, top, end):
        state = self.inlay_hints
        if state is None or not state.rows or state.key != self._inlay_hint_key():
            return []
        result = []
        for row in range(top, end):
            hints = dict.fromkeys(hint for server, _ in state.key[2] for hint in state.rows.get(server, {}).get(row, ()))
            result.append(sorted(hints, key=lambda hint: hint[0]))
        return result

    def schedule_completion(self, *, manual=False):
        editor = self.editor
        if (editor.recording_register or editor.playback is not None or editor.cursor_insert
                or editor.block_insert or editor.snippet is not None):
            return
        if not self.servers:
            return
        document = self.buffer.document
        row, column = document.coordinates(editor.cursor)
        prefix = document.line(row)[:column]
        if manual or prefix.endswith(".") or re.search(r"[^\W\d]\w+$", prefix):
            self.completion = Completion(
                document, document.change_count, editor.cursor, monotonic() + (0 if manual else 0.15), manual,
            )

    def active_completion(self):
        popup = self.completion
        editor = self.editor
        if (popup is not None and editor.services is self and editor.mode == "insert"
                and (popup.document, popup.revision, popup.cursor)
                == (editor.document, editor.document.change_count, editor.cursor)):
            return popup
        return None

    def completion_key(self, key):
        popup = self.active_completion()
        if popup is not None and popup.choices:
            if key in {"<Down>", "<Up>", "<C-n>", "<C-p>"}:
                step = 1 if key in {"<Down>", "<C-n>"} else -1
                start = (0 if step < 0 else -1) if popup.selected is None else popup.selected
                popup.selected = (start + step) % len(popup.choices)
                return True
            if key in {"<CR>", "<Tab>"} and popup.selected is not None:
                self.completion = None
                try:
                    popup.choices[popup.selected].apply()
                except (ValueError, IndexError, TypeError, KeyError, OverflowError) as error:
                    self.report(str(error))
                return True
        self.completion = None
        if key == "<C-n>":
            self.schedule_completion(manual=True)
            return True
        return key == "<C-e>" and popup is not None

    def poll_completion(self):
        popup = self.active_completion()
        if popup is None or popup.deadline is None or monotonic() < popup.deadline:
            return
        server = next((server for server in self.servers if (server.capabilities or {}).get("completionProvider")), None)
        if server is None:
            if any(server.capabilities is None for server in self.servers):
                popup.deadline = monotonic() + 0.05
                return
            self.completion = None
            if popup.manual:
                self.report("No language server supports completion")
            return
        popup.deadline = None
        position = protocol_position(popup.document, popup.cursor, server.encoding)

        def failed(error):
            if self.active_completion() is popup:
                self.completion = None
                if popup.manual:
                    self.report(error)

        def receive(result):
            if self.active_completion() is not popup:
                return
            try:
                popup.choices = [
                    Choice(label, lambda edits=edits, snippet=snippet: self.apply_completion(
                        edits, server.encoding, snippet=snippet,
                    ))
                    for label, edits, snippet in islice(self.completion_edits(position, result, server.encoding), 100)
                ]
            except (ValueError, IndexError, TypeError, KeyError, AttributeError, OverflowError) as error:
                failed(str(error))
                return
            if not popup.choices:
                failed("No completions")
            elif popup.manual:
                popup.selected = 0

        try:
            server.request("textDocument/completion", {"textDocument": {"uri": self.uri}, "position": position},
                           receive, on_error=failed)
        except OSError as error:
            failed(str(error))

    def completion_view(self):
        popup = self.active_completion()
        if popup is None or not popup.choices:
            return None
        return {"selected": popup.selected, "labels": [choice.title for choice in popup.choices]}

    def cursor_context(self):
        editor = self.editor
        return editor.document, editor.document.change_count, editor.cursor, editor.mode

    def active_documentation(self):
        popup = self.documentation
        if (popup is not None and self.editor.services is self and self.editor.picker is None
                and popup.context == self.cursor_context()):
            return popup
        return None

    def schedule_documentation(self, kind, *, keep_pages=False):
        delay = 0.12 if kind == "signature" else 0
        previous = self.documentation
        popup = Documentation(kind, self.cursor_context(), monotonic() + delay)
        if keep_pages and previous is not None and previous.kind == kind:
            popup.pages, popup.selected, popup.preferred = previous.pages, previous.selected, previous.preferred
        self.documentation = popup

    def update_signature_help(self, previous_mode, command):
        editor = self.editor
        popup = self.documentation
        if editor.mode != "insert":
            if popup is not None and popup.kind == "signature":
                self.documentation = None
            return
        if not self.servers or editor.recording_register or editor.playback or editor.cursor_insert or editor.block_insert:
            return
        if previous_mode != "insert":
            self.schedule_documentation("signature")
            return
        if popup is not None and popup.kind == "signature" and popup.context != self.cursor_context():
            self.schedule_documentation("signature", keep_pages=command.text != ")")
        elif command.name == "insert_text":
            for server in self.servers:
                provider = (server.capabilities or {}).get("signatureHelpProvider")
                if isinstance(provider, dict) and command.text in (provider.get("triggerCharacters") or ()):
                    self.schedule_documentation("signature")
                    break

    def documentation_key(self, key):
        popup = self.active_documentation()
        if popup is None:
            return False
        if key in {"<A-n>", "<A-p>"} and len(popup.pages) > 1:
            step = 1 if key == "<A-n>" else -1
            popup.selected = (popup.selected + step) % len(popup.pages)
            popup.scroll = 0
            return True
        if popup.kind == "hover":
            if popup.scroll_key(key):
                return True
            self.documentation = None
            return key == "<Esc>"
        return False

    def poll_documentation(self):
        popup = self.active_documentation()
        if popup is None or popup.deadline is None or monotonic() < popup.deadline:
            return
        method, capability = DOCUMENTATION_REQUESTS[popup.kind]
        servers = [server for server in self.servers if (server.capabilities or {}).get(capability)]
        if not servers:
            if any(server.capabilities is None for server in self.servers):
                popup.deadline = monotonic() + 0.05
                return
            self.documentation = None
            if popup.kind == "hover":
                self.report("No language server supports hover")
            return
        if popup.kind == "signature":
            servers = servers[:1]
        popup.deadline = None
        document, _, cursor, _ = popup.context
        replies = {}

        def receive(server, response):
            if self.active_documentation() is not popup:
                return
            replies[server] = response
            if len(replies) != len(servers):
                return
            try:
                self.show_documentation(popup, [(server.name, replies[server]) for server in servers])
            except (ValueError, IndexError, KeyError, TypeError, AttributeError) as error:
                self.documentation = None
                if popup.kind == "hover":
                    self.report(str(error))

        for server in servers:
            position = protocol_position(document, cursor, server.encoding)
            try:
                server.request(method, {"textDocument": {"uri": self.uri}, "position": position},
                               lambda response, server=server: receive(server, response),
                               on_error=lambda _, server=server: receive(server, None))
            except OSError:
                receive(server, None)

    def show_documentation(self, popup, replies):
        if popup.kind == "hover":
            for name, reply in replies:
                if reply:
                    page = documentation_page(reply["contents"])
                    if page.lines:
                        page.server = name
                        popup.pages.append(page)
            if not popup.pages:
                self.documentation = None
                self.report("No hover documentation")
            return
        response = replies[0][1] or {}
        pages = [signature_page(signature, response.get("activeParameter", 0), self.language)
                 for signature in response.get("signatures", [])]
        if not pages:
            self.documentation = None
            return
        preferred = response.get("activeSignature", 0)
        if type(preferred) is not int or not 0 <= preferred < len(pages):
            preferred = 0
        popup.selected = min(popup.selected, len(pages) - 1) if preferred == popup.preferred else preferred
        popup.preferred = preferred
        popup.pages = pages

    def documentation_view(self):
        popup = self.active_documentation()
        return popup.view() if popup is not None else None

    def request_code_actions(self, picker):
        generation = picker.generation
        context = self.cursor_context()
        document, _, _, _ = context
        start, end = self.editor._code_action_bounds()
        diagnostic = picker.diagnostic
        self.editor.workspaces.sync()
        issues = self.current_diagnostics()
        if diagnostic is not None and diagnostic not in issues:
            picker.receive(generation, [], "Diagnostic changed; reopen the picker")
            return True
        servers = [diagnostic.server] if diagnostic is not None else self.servers
        capable = [server for server in servers if (server.capabilities or {}).get("codeActionProvider")]
        if not capable:
            if any(server.capabilities is None for server in servers):
                return False
            picker.receive(generation, [], "No language server supports code actions")
            return True
        replies = {}

        def receive(server, response):
            if self.editor.picker is not picker or picker.generation != generation:
                return
            if self.cursor_context() != context:
                picker.receive(generation, [], "Document changed; reopen the picker")
                return
            replies[server] = response
            if len(replies) == len(capable):
                items = self.code_action_results(document, context, {server: replies[server] for server in capable})
                picker.receive(generation, items, "" if items else "No text edits available for this location")

        for server in capable:
            if diagnostic is not None:
                action_range = diagnostic.item["range"]
                diagnostics = [diagnostic.item]
            else:
                action_range = {"start": protocol_position(document, start, server.encoding),
                                "end": protocol_position(document, end, server.encoding)}
                diagnostics = [
                    self.action_diagnostic(issue, server, document)
                    for issue in issues if issue.start < max(start + 1, end) and start < max(issue.start + 1, issue.end)
                ]
            params = {"textDocument": {"uri": self.uri}, "range": action_range,
                      "context": {"diagnostics": diagnostics, "triggerKind": 1}}
            if diagnostic is not None:
                params["context"]["only"] = ["quickfix"]
            try:
                server.request("textDocument/codeAction", params,
                               lambda response, server=server: receive(server, response),
                               on_error=lambda _, server=server: receive(server, None))
            except OSError:
                receive(server, None)
        return True

    @staticmethod
    def action_diagnostic(issue, server, document):
        if issue.server is server:
            return issue.item
        item = issue.item.copy()
        item.pop("data", None)
        item["range"] = {"start": protocol_position(document, issue.start, server.encoding),
                         "end": protocol_position(document, issue.end, server.encoding)}
        return item

    def code_action_results(self, document, context, replies):
        results = []
        before = document.text
        for server, response in replies.items():
            for item in response or []:
                if (not isinstance(item, dict) or item.get("disabled") or not item.get("edit")
                        or not isinstance(item.get("title"), str)):
                    continue
                try:
                    synced = server.documents.get(self.uri)
                    edits = self.workspace_edits(item["edit"], version=synced.version if synced is not None else None)
                    changes = checked_changes(document, self.edit_changes(edits, server.encoding))
                except (ValueError, IndexError, KeyError, TypeError, AttributeError, OverflowError):
                    continue
                pieces = []
                offset = 0
                for start, end, replacement in changes:
                    pieces.extend((before[offset:start], replacement))
                    offset = end
                pieces.append(before[offset:])
                after = "".join(pieces)
                if after == before:
                    continue
                preview = tuple(unified_diff(
                    before.replace("\r\n", "\n").split("\n"), after.replace("\r\n", "\n").split("\n"),
                    n=1, lineterm="",
                ))[2:]

                def apply(edits=edits, encoding=server.encoding):
                    if self.editor.services is not self or self.cursor_context() != context:
                        self.report("Document changed; reopen the picker")
                    else:
                        if self.editor.visual_anchor is not None:
                            self.editor._visual_exit(None)
                        self.apply_edits(edits, encoding)

                results.append((code_action_priority(item), Result(item["title"], row=0, preview=preview, apply=apply)))
        results.sort(key=lambda entry: entry[0], reverse=True)
        return [item for _, item in results]

    def request_rename(self, picker):
        generation = picker.generation

        def failed(error):
            picker.receive(generation, [], error)

        server = next((item for item in self.servers if (item.capabilities or {}).get("renameProvider")), None)
        if server is None:
            if any(item.capabilities is None for item in self.servers):
                return False
            failed("No language server supports rename; see :servers")
            return True
        if self.language == "python" and (not picker.query.isidentifier() or iskeyword(picker.query)):
            failed("Enter a valid Python identifier for rename")
            return True
        self.editor.workspaces.sync()
        if server not in self.servers:
            failed(f"{server.name}: server stopped")
            return True
        opened = {
            buffer.path_key: RenameFile(buffer.path_key, buffer.document, buffer.number,
                                        buffer.document.change_count, buffer.document.disk_version)
            for buffer in self.editor._buffers.values()
            if buffer.path_key is not None and buffer.path_key.is_relative_to(server.root)
        }
        origin = opened[self.buffer.path_key]
        synced = server.documents.copy()
        params = {
            "textDocument": {"uri": self.uri},
            "position": protocol_position(origin.document, self.editor.cursor, server.encoding),
            "newName": picker.query,
        }
        requested_at = time_ns()

        def receive(edit):
            if self.editor.picker is not picker or picker.generation != generation:
                return
            try:
                self.editor._validate_rename_file(origin)
                files = rename_files(edit, server, opened, synced, requested_at)
                for target in files:
                    self.editor._validate_rename_file(target)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RuntimeError) as error:
                failed(f"Cannot preview rename: {error}")
                return
            if not files:
                failed("No rename edits returned")
                return
            picker.file_count = len(files)
            picker.confirm = lambda: self.editor._apply_rename(origin, files)
            picker.receive(generation, list(rename_results(files, server.root)))

        try:
            server.request("textDocument/rename", params, receive, on_error=failed)
        except OSError as error:
            failed(str(error))
        return True

    def request_locations(self, picker):
        method, capability, empty = LOCATION_REQUESTS[picker.kind]
        server = next((item for item in self.servers if (item.capabilities or {}).get(capability)), None)
        generation = picker.generation

        def failed(error):
            picker.receive(generation, [], error)

        if server is None:
            if any(item.capabilities is None for item in self.servers):
                return False
            failed(f"No language server supports {picker.kind}; see :servers")
            return True
        self.editor.workspaces.sync()
        if server not in self.servers:
            failed(f"{server.name}: server stopped")
            return True

        doc = self.buffer.document
        revision = doc.change_count
        params = {"textDocument": {"uri": self.uri}}
        if picker.kind == "workspace-symbols":
            params = {"query": picker.query.strip()}
        elif picker.kind == "references":
            params["position"] = protocol_position(doc, self.editor.cursor, server.encoding)
            params["context"] = {"includeDeclaration": False}

        def receive(entries):
            if self.editor.picker is not picker or picker.generation != generation:
                return
            if self.editor.services is not self or self.buffer.document is not doc or doc.change_count != revision:
                failed("Document changed; reopen the picker")
                return
            items = self.location_results(picker.kind, entries or [], server)
            picker.receive(generation, items, "" if items else empty)

        try:
            server.request(method, params, receive, on_error=failed)
        except OSError as error:
            failed(str(error))
        return True

    def location_results(self, kind, entries, server):
        references = kind == "references"
        locations = (("", item, None) for item in entries) if references else symbol_locations(entries, self.uri)
        results = []
        seen = set()
        for name, location, symbol in locations:
            try:
                path = file_uri_path(location["uri"])
            except ValueError:
                continue
            if kind != "symbols" and not path.is_relative_to(server.root):
                continue
            position = location["range"]["start"]
            row, column = position["line"], position["character"]
            key = path, row, column, name
            if key in seen:
                continue
            seen.add(key)
            relative = path.relative_to(server.root) if path.is_relative_to(server.root) else path
            if references:
                title = f"{relative}:{row + 1}"
            elif kind == "workspace-symbols":
                title = f"{name}  {relative}:{row + 1}"
            else:
                title = f"{name}  :{row + 1}"
            results.append(Result(title, path, row=row, column=column, encoding=server.encoding, symbol=symbol))
        if kind != "workspace-symbols":
            results.sort(key=lambda item: (item.path, item.row, item.column, item.title))
        return results

    def command(self, command):
        self.editor.workspaces.poll()
        if self.editor.services is not self:
            return
        if command == "servers":
            active = [server.name for server in self.servers]
            self.report(f"Servers: {', '.join(active) or 'none'}; unavailable: {', '.join(self.missing) or 'none'}")
            return
        if command == "choices":
            self.show_choices()
            return
        if command.startswith("pick "):
            number = command[5:]
            if number.isascii() and number.isdigit() and len(number) <= 4 and 0 < int(number) <= len(self.choices):
                choice = self.choices[int(number) - 1]
                self.choices = []
                try:
                    choice.apply()
                except (ValueError, OSError, IndexError) as error:
                    self.report(str(error))
            else:
                self.report("Choose an available item with :pick N")
            return
        goto = GOTO_REQUESTS.get(command)
        selecting_references = command == "select-references"
        navigates = goto is not None or selecting_references
        selection = None
        if command == "format-selection":
            if self.editor.mode not in {"visual", "visual-line"}:
                self.report("Select characters or lines to format")
                return
            selection = self.editor._code_action_bounds()
        elif self.editor.mode != "normal" and not (selecting_references and self.editor.visual_anchor is not None):
            self.report("Return to Normal mode to run this language command")
            return
        if goto is not None:
            method, capability, _ = goto
        else:
            method, capability = {
                "complete": ("completion", "completionProvider"),
                "format": ("formatting", "documentFormattingProvider"),
                "format-selection": ("rangeFormatting", "documentRangeFormattingProvider"),
                "fix": ("codeAction", "codeActionProvider"),
                "select-references": ("documentHighlight", "documentHighlightProvider"),
            }[command]
        servers = self.servers
        if self.language == "python" and command in {"format", "format-selection", "fix"}:
            servers = sorted(servers, key=lambda server: server.name != "ruff")
        server = next((item for item in servers if (provider := (item.capabilities or {}).get(capability)) is True
                       or isinstance(provider, dict)), None)
        if server is None:
            self.report(f"No ready language server for {command}; see :servers")
            return
        params = {"textDocument": {"uri": self.uri}}
        doc = self.editor.document
        formatting = command in {"format", "format-selection"}
        indent_style = self.editor.indent_style
        offset = self.editor.cursor
        if command == "complete":
            row, column = doc.coordinates(offset)
            offset = self.editor._horizontal(row, column, 1, insert=True)
        position = protocol_position(doc, offset, server.encoding)
        if command == "complete" or navigates:
            params["position"] = position
        elif formatting:
            params["options"] = {"tabSize": indent_style or self.editor.tab_width, "insertSpaces": bool(indent_style)}
            if selection is not None:
                start, end = selection
                params["range"] = {"start": protocol_position(doc, start, server.encoding),
                                   "end": protocol_position(doc, end, server.encoding)}
        else:
            row = position["line"]
            line = self.editor.document.line(row)
            params["range"] = {"start": {"line": row, "character": 0},
                               "end": {"line": row, "character": utf_units(line, server.encoding)}}
            params["context"] = {"only": ["quickfix"], "diagnostics": [
                item for item in server.diagnostics(self.uri)
                if item["range"]["start"]["line"] <= row <= item["range"]["end"]["line"]
            ]}
        revision = doc, doc.change_count
        activation = self.activation
        mode, cursor = self.editor.mode, self.editor.cursor
        anchor, visual_session = self.editor.visual_anchor, self.editor.visual_session
        if navigates:
            self.goto_request += 1
            self.choices = []
        request = self.goto_request

        def complete_request(result):
            if self.editor.services is not self or self.activation != activation or self.editor.picker is not None:
                return
            if navigates and (request != self.goto_request or self.editor.cursor != cursor):
                return
            if command == "complete" and self.editor.cursor != cursor:
                return
            current = self.editor.document
            if revision != (current, current.change_count) or self.editor.mode != mode:
                self.report("Document changed; run the language command again")
                return
            if formatting and indent_style != self.editor.indent_style:
                self.report("Indent style changed; run the language command again")
                return
            if selection is not None and selection != self.editor._code_action_bounds():
                self.report("Selection changed; run the language command again")
                return
            if selecting_references and (
                self.editor.visual_anchor != anchor or self.editor.visual_session is not visual_session
                or self.editor.prompt or self.editor.word_jump is not None
                or self.editor.input.prefix or self.editor.input.operator
            ):
                return
            try:
                self.receive(command, server, position, result)
            except (ValueError, OSError, IndexError) as error:
                self.report(str(error))

        try:
            server.request(f"textDocument/{method}", params, complete_request)
            self.report(f"{server.name}: requesting {command}…")
        except OSError as error:
            self.report(str(error))

    def offer(self, choices, empty):
        self.choices = choices[:9999]
        if not choices:
            self.report(empty)
        else:
            self.show_choices()

    def show_choices(self):
        if self.choices:
            self.report(f"{len(self.choices)} choices; use :pick N")
        else:
            self.report("No choices")

    def receive(self, command, server, position, result):
        encoding = server.encoding
        if command in {"format", "format-selection"}:
            if result:
                self.apply_edits(result, encoding, formatting=True)
            else:
                self.report("No formatting changes")
        elif command == "select-references":
            spans = document_highlight_ranges(self.editor.document, result, encoding)
            count = self.editor._select_reference_ranges(spans)
            self.report(f"{count} reference{'s' if count != 1 else ''} selected" if count
                        else "No references in this buffer")
        elif command in GOTO_REQUESTS:
            entries = result if isinstance(result, list) else [result] if result else []
            choices = []
            for item in entries:
                if not isinstance(item, dict):
                    continue
                uri = item.get("targetUri") or item.get("uri")
                span = item.get("targetSelectionRange") or item.get("range")
                start = span.get("start") if isinstance(span, dict) else None
                if (not isinstance(uri, str) or not isinstance(start, dict)
                        or type(start.get("line")) is not int or type(start.get("character")) is not int):
                    continue
                try:
                    path = file_uri_path(uri)
                except ValueError:
                    continue
                choices.append(Choice(f"{path}:{start['line'] + 1}",
                                      lambda uri=uri, span=span: self.jump(uri, span, encoding, remember=True)))
            if len(choices) == 1:
                choices[0].apply()
            else:
                self.offer(choices, GOTO_REQUESTS[command][2])
        elif command == "complete":
            context = self.cursor_context()

            def apply(edits, snippet):
                if self.cursor_context() != context:
                    raise ValueError("Document or cursor changed; run :complete again")
                self.apply_completion(edits, encoding, snippet=snippet)

            self.offer([
                Choice(label, lambda edits=edits, snippet=snippet: apply(edits, snippet))
                for label, edits, snippet in self.completion_edits(position, result, encoding)
            ], "No completions")
        else:
            choices = []
            for item in result or []:
                workspace = item.get("edit")
                if workspace:
                    choices.append(Choice(item["title"],
                                          lambda workspace=workspace: self.apply_workspace(workspace, encoding)))
            self.offer(choices, "No available fixes on this line")

    def completion_edits(self, position, result, encoding):
        entries = result.get("items", []) if isinstance(result, dict) else result or []
        defaults = (result.get("itemDefaults") or {}) if isinstance(result, dict) else {}
        doc = self.editor.document
        offset = document_offset(doc, position, encoding)
        row, column = doc.coordinates(offset)
        line = doc.line(row)
        start = re.search(r"\w*$", line[:column]).start()
        end = column + re.match(r"\w*", line[column:]).end()
        default_range = {
            "start": protocol_position(doc, doc.offset(row, start), encoding),
            "end": protocol_position(doc, doc.offset(row, end), encoding),
        }
        edit_range = defaults.get("editRange") or default_range
        for item in entries:
            edit = item.get("textEdit") or {
                "range": edit_range.get("replace", edit_range),
                "newText": item.get("textEditText", item.get("insertText", item["label"])),
            }
            edit = {"range": edit.get("range") or edit.get("replace"), "newText": edit["newText"]}
            snippet = item.get("insertTextFormat", defaults.get("insertTextFormat")) == 2
            yield item["label"], [edit, *item.get("additionalTextEdits", [])], snippet

    def jump(self, uri, span, encoding, *, remember=False):
        self.editor._jump_location(file_uri_path(uri), span["start"], encoding, remember=remember)

    def workspace_edits(self, workspace, *, version=None):
        edits = workspace.get("changes", {})
        if set(edits) - {self.uri}:
            raise ValueError("This fix changes files outside the current document")
        edits = list(edits.get(self.uri, []))
        for change in workspace.get("documentChanges", []):
            target = change.get("textDocument", {})
            if target.get("uri") != self.uri:
                raise ValueError("This fix changes files outside the current document")
            if version is not None and target.get("version") not in {None, version}:
                raise ValueError("This fix is for an obsolete document version")
            edits.extend(change["edits"])
        return edits

    def apply_workspace(self, workspace, encoding):
        self.apply_edits(self.workspace_edits(workspace), encoding)

    def edit_changes(self, edits, encoding, *, formatting=False):
        doc = self.editor.document
        changes = []
        for edit in edits:
            span = edit["range"]
            start = document_offset(doc, span["start"], encoding)
            end = document_offset(doc, span["end"], encoding)
            text = edit["newText"].replace("\r\n", "\n").replace("\n", doc.line_ending)
            if formatting and end == len(doc.rope) and (doc.final_newline or self.editor.config.insert_final_newline):
                text = text.removesuffix(doc.line_ending)
            changes.append((start, end, text))
        return changes

    def apply_completion(self, edits, encoding, *, snippet):
        inserting = self.editor.mode == "insert"
        if not inserting and not snippet:
            self.apply_edits(edits, encoding)
            return
        changes = self.edit_changes(edits, encoding)
        start, end, text = changes[0]
        cursor = self.editor.cursor
        if inserting and not start <= cursor <= end:
            raise ValueError("Completion does not cover the insertion point")
        if snippet:
            document = self.editor.document
            row, column = document.coordinates(cursor)
            line = document.line(row)
            path = self.buffer.path_key
            variables = {
                "TM_FILENAME": path.name,
                "TM_FILENAME_BASE": path.stem,
                "TM_DIRECTORY": str(path.parent),
                "TM_FILEPATH": str(path),
                "TM_LINE_INDEX": str(row),
                "TM_LINE_NUMBER": str(row + 1),
                "TM_CURRENT_LINE": line,
                "TM_CURRENT_WORD": re.search(r"\w*$", line[:column])[0] + re.match(r"\w*", line[column:])[0],
                "TM_SELECTED_TEXT": "",
            }
            text, tabs = expand_snippet(text, variables)
            changes[0] = start, end, text
            self.editor._insert_snippet(changes, tabs)
        else:
            self.editor._apply_insert_changes(changes, primary=(start - cursor, end - cursor, text))
        if self.documentation is not None and self.documentation.kind == "signature":
            self.schedule_documentation("signature", keep_pages=True)

    def apply_edits(self, edits, encoding, *, formatting=False):
        changes = self.edit_changes(edits, encoding, formatting=formatting)
        doc = self.editor.document
        if self.editor.visual_anchor is not None:
            checked_changes(doc, changes)
            self.editor._visual_exit(None)
        cursor = self.editor.cursor
        self.editor.cursor = self.editor._normal_position(apply_changes(doc, changes, cursor))
        doc.commit(self.editor.cursor)
        self.report("Language server edits applied")
