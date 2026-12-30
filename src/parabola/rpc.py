"""Parabola's MessagePack-RPC adapter for a single local UI client."""

import os
import select
import socket

import msgpack

REVIEW_METHODS = ("parabola.review", "parabola.review_comment", "parabola.review_resolve")
MAX_MESSAGE = 8 * 1024 * 1024


def messages():
    return msgpack.Unpacker(raw=False, max_buffer_size=MAX_MESSAGE)


def send(connection, message):
    connection.sendall(msgpack.packb(message, use_bin_type=True))


def dispatch(editor, request):
    if not isinstance(request, list) or len(request) != 4 or request[0] != 0 or type(request[1]) is not int:
        raise ValueError("expected a MessagePack-RPC request")
    _, identifier, method, arguments = request
    result, error = None, None
    if method == "parabola.info" and arguments == []:
        result = {"version": 1}
    elif method in REVIEW_METHODS and isinstance(arguments, list):
        if editor.review is None:
            error = "No active review"
        else:
            try:
                result = editor.review.rpc(method, arguments)
            except (OSError, ValueError) as exc:
                error = str(exc)
    elif (method == "parabola.view" and isinstance(arguments, list) and len(arguments) in {2, 3, 4}
          and all(type(argument) is int for argument in arguments)
          and arguments[0] >= 0 and 1 <= arguments[1] <= 500
          and (len(arguments) == 2 or arguments[2] >= 0)
          and (len(arguments) < 4 or 1 <= arguments[3] <= 16384)):
        result = editor.view(*arguments)
    elif method == "parabola.panes" and arguments == []:
        result = editor.pane_layout()
    elif (method == "parabola.pane_view" and isinstance(arguments, list) and len(arguments) == 3
          and all(type(argument) is int for argument in arguments)
          and arguments[1] >= 0 and 1 <= arguments[2] <= 500):
        try:
            result = editor.view_pane(*arguments)
        except KeyError:
            error = "No such window"
    elif (method == "parabola.key" and isinstance(arguments, list) and len(arguments) in {1, 2, 3, 4}
          and isinstance(arguments[0], str) and 0 < len(arguments[0]) <= 32
          and (len(arguments) == 1 or valid_viewport_size(arguments[1]))
          and (len(arguments) < 3 or type(arguments[2]) is int and 0 <= arguments[2] < arguments[1][0])
          and (len(arguments) < 4 or type(arguments[3]) is int and arguments[3] >= 0)):
        editor.feed(arguments[0], viewport_size=arguments[1] if len(arguments) >= 2 else None,
                    viewport_cursor_row=arguments[2] if len(arguments) >= 3 else None,
                    viewport_left=arguments[3] if len(arguments) == 4 else 0)
        result = {"closed": editor.closed}
    elif (method == "parabola.paste" and isinstance(arguments, list) and len(arguments) == 1
          and isinstance(arguments[0], str)):
        editor.paste(arguments[0])
        result = {"closed": editor.closed}
    else:
        error = "Unknown method or invalid parameters"
    return [1, identifier, error, result]


def valid_viewport_size(size):
    return (isinstance(size, list) and len(size) == 2 and all(type(side) is int for side in size)
            and 1 <= size[0] <= 500 and size[1] >= 1)


def serve(editor, path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        previous = os.umask(0o177)
        try:
            listener.bind(os.fspath(path))
        finally:
            os.umask(previous)
        identity = path.stat()
        try:
            listener.listen()
            serve_clients(editor, listener)
        finally:
            try:
                current = path.lstat()
                if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                    path.unlink()
            except FileNotFoundError:
                pass


def serve_clients(editor, listener):
    # Only one connection drives the UI. Review-only clients can query the
    # same session while it is attached. All mutations stay on the core thread.
    clients = {}
    ui = None
    try:
        while not editor.closed:
            editor.poll()
            ready, _, _ = select.select([listener, *clients], [], [], 0.15)
            for connection in ready:
                if connection is listener:
                    client, _ = listener.accept()
                    client.settimeout(0.15)
                    clients[client] = messages()
                    continue
                try:
                    payload = connection.recv(65_536)
                    if not payload:
                        raise EOFError
                    unpacker = clients[connection]
                    unpacker.feed(payload)
                    for request in unpacker:
                        if not isinstance(request, list) or len(request) != 4:
                            raise ValueError("Invalid request")
                        if request[2] not in ("parabola.info", *REVIEW_METHODS):
                            if ui is not None and ui is not connection:
                                send(connection, [1, request[1], "Another UI is attached", None])
                                continue
                            ui = connection
                        send(connection, dispatch(editor, request))
                        if editor.closed:
                            return
                except (EOFError, ValueError, OSError, msgpack.UnpackException):
                    if ui is connection:
                        ui = None
                    del clients[connection]
                    connection.close()
    finally:
        for connection in clients:
            connection.close()


class RemoteEditor:
    def __init__(self, path):
        self.connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.connection.settimeout(3)
        self.unpacker = messages()
        self.identifier = 0
        self.closed = False
        try:
            self.connection.connect(os.fspath(path))
            if self.call("parabola.info") != {"version": 1}:
                raise ValueError("unsupported Parabola server version")
        except BaseException:
            self.close()
            raise

    def call(self, method, *arguments):
        self.identifier += 1
        send(self.connection, [0, self.identifier, method, list(arguments)])
        while True:
            response = next(self.unpacker, None)
            if response is None:
                payload = self.connection.recv(65_536)
                if not payload:
                    raise OSError("Parabola server disconnected")
                self.unpacker.feed(payload)
                continue
            if not isinstance(response, list) or len(response) != 4 or response[:2] != [1, self.identifier]:
                raise ValueError("invalid Parabola server response")
            if response[2] is not None:
                raise ValueError(response[2])
            return response[3]

    def close(self):
        self.connection.close()

    def poll(self):
        pass

    def view(self, top, height, changes_top=0, width=None):
        if width is not None:
            return self.call("parabola.view", top, height, changes_top, width)
        if changes_top:
            return self.call("parabola.view", top, height, changes_top)
        return self.call("parabola.view", top, height)

    def pane_layout(self):
        return self.call("parabola.panes")

    def view_pane(self, number, top, height):
        return self.call("parabola.pane_view", number, top, height)

    def feed(self, key, *, viewport_size=None, viewport_cursor_row=None, viewport_left=0):
        arguments = (key,) if viewport_size is None else (key, viewport_size)
        if viewport_size is not None and viewport_cursor_row is not None:
            arguments += (viewport_cursor_row,)
            if viewport_left:
                arguments += (viewport_left,)
        self.closed = self.call("parabola.key", *arguments)["closed"]

    def paste(self, text):
        self.closed = self.call("parabola.paste", text)["closed"]
