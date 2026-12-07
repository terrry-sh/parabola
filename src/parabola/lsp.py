"""Connect built-in editor actions to stdio language servers."""

import json
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from urllib.parse import unquote, urlparse

from .languages import LANGUAGES, resolve_server


def utf_units(text, encoding):
    if encoding == "utf-8":
        return len(text.encode())
    if encoding == "utf-32":
        return len(text)
    return len(text.encode("utf-16-le")) // 2


def protocol_position(document, offset, encoding):
    row, column = document.coordinates(offset)
    return {"line": row, "character": utf_units(document.line(row)[:column], encoding)}


def document_offset(document, position, encoding):
    row, target = position["line"], position["character"]
    if row == document.line_count and target == 0:
        return len(document.rope)
    line = document.line(row)
    if target < 0:
        raise ValueError("negative LSP column")
    units = 0
    for column, char in enumerate(line):
        if units == target:
            return document.offset(row, column)
        units += utf_units(char, encoding)
        if units > target:
            raise ValueError("LSP position splits a character")
    return document.line_end(row)


def workspace_root(path, language):
    markers = {
        "python": ("pyproject.toml", "setup.py", "pyrightconfig.json"),
        "rust": ("Cargo.toml",),
        "markdown": (".marksman.toml",),
    }.get(language, ())
    return next((parent for parent in path.parents if any((parent / marker).exists()
                for marker in (*markers, ".git"))), path.parent)


class LanguageServer:
    def __init__(self, name, command, root):
        self.name = name
        self.process = subprocess.Popen(command, cwd=root, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.inbox = SimpleQueue()
        self.callbacks = {}
        self.next_id = 1
        self.capabilities = None
        self.encoding = "utf-16"
        self.diagnostics = []
        self.sent_text = None
        self.version = 0
        Thread(target=self._read, daemon=True).start()
        self.request("initialize", {
            "processId": os.getpid(),
            "rootUri": root.as_uri(),
            "workspaceFolders": [{"uri": root.as_uri(), "name": root.name}],
            "capabilities": {
                "general": {"positionEncodings": ["utf-8", "utf-16", "utf-32"]},
                "textDocument": {
                    "completion": {"completionItem": {"snippetSupport": False}},
                    "codeAction": {"codeActionLiteralSupport": {"codeActionKind": {"valueSet": ["quickfix"]}}},
                },
            },
        }, self._initialize)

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

    def request(self, method, params, callback):
        identifier = self.next_id
        self.next_id += 1
        self.send(id=identifier, method=method, params=params)
        self.callbacks[identifier] = callback

    def notify(self, method, params):
        self.send(method=method, params=params)

    def _initialize(self, result):
        self.capabilities = result["capabilities"]
        self.encoding = self.capabilities.get("positionEncoding", "utf-16")
        self.notify("initialized", {})

    def poll(self, uri, report):
        while not self.process.stdin.closed:
            try:
                message = self.inbox.get_nowait()
            except Empty:
                return
            method = message.get("method")
            if method is not None:
                params = message.get("params", {})
                if method == "textDocument/publishDiagnostics" and params["uri"] == uri:
                    version = params.get("version")
                    if version is None or version == self.version:
                        self.diagnostics = params["diagnostics"]
                if "id" in message:
                    identifier = message["id"]
                    if method == "workspace/configuration":
                        self.send(id=identifier, result=[None] * len(params.get("items", [])))
                    elif method in {"client/registerCapability", "client/unregisterCapability", "window/workDoneProgress/create"}:
                        self.send(id=identifier, result=None)
                    else:
                        self.send(id=identifier, error={"code": -32601, "message": "Method not supported"})
            else:
                callback = self.callbacks.pop(message.get("id"), None)
                if "error" in message:
                    report(f"{self.name}: {message['error']['message']}")
                elif callback is not None:
                    callback(message.get("result"))

    def sync(self, language, uri, text):
        if self.capabilities is None or text == self.sent_text:
            return
        self.version += 1
        if self.sent_text is None:
            self.notify("textDocument/didOpen", {"textDocument": {
                "uri": uri, "languageId": language, "version": self.version, "text": text,
            }})
        else:
            settings = self.capabilities.get("textDocumentSync", 0)
            sync_kind = settings.get("change", 0) if isinstance(settings, dict) else settings
            change = {"text": text}
            if sync_kind == 2:
                old_lines = self.sent_text.split("\n")
                change["range"] = {
                    "start": {"line": 0, "character": 0},
                    "end": {"line": len(old_lines) - 1,
                            "character": utf_units(old_lines[-1], self.encoding)},
                }
            if sync_kind:
                self.notify("textDocument/didChange", {
                    "textDocument": {"uri": uri, "version": self.version}, "contentChanges": [change],
                })
            self.diagnostics = []
        self.sent_text = text

    def save(self, uri):
        settings = (self.capabilities or {}).get("textDocumentSync", {})
        save = settings.get("save") if isinstance(settings, dict) else None
        if save:
            params = {"textDocument": {"uri": uri}}
            if isinstance(save, dict) and save.get("includeText"):
                params["text"] = self.sent_text
            self.notify("textDocument/didSave", params)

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


@dataclass
class Choice:
    title: str
    apply: Callable[[], None]


class LanguageServices:
    def __init__(self, editor, language):
        self.editor = editor
        self.language = language
        path = editor.document.path.resolve()
        self.uri = path.as_uri()
        self.servers = []
        self.missing = []
        self.choices = []
        self.changed = -1
        root = workspace_root(path, language)
        for name in editor.config.language_servers.get(language, LANGUAGES[language].servers):
            command = resolve_server(name, editor.config.server_commands)
            if command is None:
                self.missing.append(name)
                continue
            try:
                self.servers.append(LanguageServer(name, command, root))
            except OSError as error:
                self.missing.append(f"{name} ({error})")

    def report(self, status):
        self.editor.status = status

    def poll(self):
        if self.editor.services is not self:
            return
        document = self.editor.document
        if self.changed != document.change_count:
            self.text = document.text
            self.changed = document.change_count
            self.choices = []
        for server in self.servers[:]:
            try:
                server.poll(self.uri, self.report)
                if server not in self.servers:
                    continue
                if server.process.poll() is not None:
                    raise OSError("process exited")
                server.sync(self.language, self.uri, self.text)
            except OSError as error:
                self.missing.append(f"{server.name} ({error})")
                self.servers.remove(server)
                server.close()

    def close(self):
        for server in self.servers:
            server.close()
        self.servers.clear()

    def save(self):
        self.poll()
        for server in self.servers:
            try:
                server.save(self.uri)
            except OSError as error:
                self.report(str(error))

    @property
    def diagnostics(self):
        return [(server, item) for server in self.servers for item in server.diagnostics]

    def command(self, command):
        self.poll()
        if self.editor.services is not self:
            return
        if command == "servers":
            active = [server.name for server in self.servers]
            self.report(f"Servers: {', '.join(active) or 'none'}; unavailable: {', '.join(self.missing) or 'none'}")
            return
        if command == "diagnostics":
            self.offer([
                Choice(f"{server.name}: {item['message']}",
                       lambda item=item, server=server: self.jump(self.uri, item["range"], server.encoding))
                for server, item in self.diagnostics
            ], "No diagnostics")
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
        method, capability = {
            "complete": ("completion", "completionProvider"),
            "definition": ("definition", "definitionProvider"),
            "format": ("formatting", "documentFormattingProvider"),
            "fix": ("codeAction", "codeActionProvider"),
        }[command]
        servers = self.servers
        if self.language == "python" and command in {"format", "fix"}:
            servers = sorted(servers, key=lambda server: server.name != "ruff")
        server = next((item for item in servers if (item.capabilities or {}).get(capability)), None)
        if server is None:
            self.report(f"No ready language server for {command}; see :servers")
            return
        params = {"textDocument": {"uri": self.uri}}
        doc = self.editor.document
        offset = self.editor.cursor
        if command == "complete":
            row, column = doc.coordinates(offset)
            offset = self.editor._horizontal(row, column, 1, insert=True)
        position = protocol_position(doc, offset, server.encoding)
        if command in {"complete", "definition"}:
            params["position"] = position
        elif command == "format":
            params["options"] = {"tabSize": LANGUAGES[self.language].tab_width, "insertSpaces": True}
        else:
            row = position["line"]
            line = self.editor.document.line(row)
            params["range"] = {"start": {"line": row, "character": 0},
                               "end": {"line": row, "character": utf_units(line, server.encoding)}}
            params["context"] = {"only": ["quickfix"], "diagnostics": [
                item for item in server.diagnostics
                if item["range"]["start"]["line"] <= row <= item["range"]["end"]["line"]
            ]}
        revision = self.editor.document.change_count

        def complete_request(result):
            if self.editor.services is not self:
                return
            if revision != self.editor.document.change_count or self.editor.mode != "normal":
                self.report("Document changed; run the language command again")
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
        if command == "format":
            if result:
                self.apply_edits(result, encoding, formatting=True)
            else:
                self.report("No formatting changes")
        elif command == "definition":
            entries = result if isinstance(result, list) else [result] if result else []
            choices = []
            for item in entries:
                uri = item.get("targetUri") or item["uri"]
                span = item.get("targetSelectionRange") or item["range"]
                choices.append(Choice(unquote(urlparse(uri).path),
                                      lambda uri=uri, span=span: self.jump(uri, span, encoding)))
            if len(choices) == 1:
                choices[0].apply()
            else:
                self.offer(choices, "Definition not found")
        elif command == "complete":
            entries = result.get("items", []) if isinstance(result, dict) else result or []
            choices = []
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
            for item in entries:
                edit = item.get("textEdit") or {"range": default_range,
                                                "newText": item.get("insertText", item["label"])}
                edit = {"range": edit.get("range") or edit.get("replace"), "newText": edit["newText"]}
                if item.get("insertTextFormat") != 2:
                    edits = [edit, *item.get("additionalTextEdits", [])]
                    choices.append(Choice(item["label"], lambda edits=edits: self.apply_edits(edits, encoding)))
            self.offer(choices, "No completions")
        else:
            choices = []
            for item in result or []:
                workspace = item.get("edit")
                if workspace:
                    choices.append(Choice(item["title"],
                                          lambda workspace=workspace: self.apply_workspace(workspace, encoding)))
            self.offer(choices, "No available fixes on this line")

    def jump(self, uri, span, encoding):
        if uri != self.uri:
            target = urlparse(uri)
            if target.scheme != "file" or target.netloc not in {"", "localhost"}:
                raise ValueError("Definition is not a local file")
            self.editor.open_path(Path(unquote(target.path)))
        offset = document_offset(self.editor.document, span["start"], encoding)
        self.editor.cursor = self.editor._normal_position(offset)

    def apply_workspace(self, workspace, encoding):
        edits = workspace.get("changes", {})
        if set(edits) - {self.uri}:
            raise ValueError("This fix changes files outside the current document")
        edits = list(edits.get(self.uri, []))
        for change in workspace.get("documentChanges", []):
            if change.get("textDocument", {}).get("uri") != self.uri:
                raise ValueError("This fix changes files outside the current document")
            edits.extend(change["edits"])
        self.apply_edits(edits, encoding)

    def apply_edits(self, edits, encoding, *, formatting=False):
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
        changes.sort(key=lambda change: change[:2])
        previous = len(doc.rope)
        for start, end, _ in reversed(changes):
            if not 0 <= start <= end <= previous:
                raise ValueError("Overlapping language server edits")
            previous = start
        cursor = self.editor.cursor
        doc.begin(cursor)
        for start, end, text in reversed(changes):
            doc.replace(start, end, text)
            if start <= cursor:
                cursor = start + len(text) + max(0, cursor - end)
        self.editor.cursor = self.editor._normal_position(cursor)
        doc.commit(self.editor.cursor)
        self.report("Language server edits applied")
