"""Parabola's MessagePack-RPC adapter for a single local UI client."""

import os
import socket

import msgpack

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
    elif (method == "parabola.view" and isinstance(arguments, list) and len(arguments) in {2, 3}
          and all(type(argument) is int for argument in arguments)
          and arguments[0] >= 0 and 1 <= arguments[1] <= 500
          and (len(arguments) == 2 or arguments[2] >= 0)):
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
    elif (method == "parabola.key" and isinstance(arguments, list) and len(arguments) == 1
          and isinstance(arguments[0], str) and 0 < len(arguments[0]) <= 32):
        editor.feed(arguments[0])
        result = {"closed": editor.closed}
    elif (method == "parabola.paste" and isinstance(arguments, list) and len(arguments) == 1
          and isinstance(arguments[0], str)):
        editor.paste(arguments[0])
        result = {"closed": editor.closed}
    else:
        error = "Unknown method or invalid parameters"
    return [1, identifier, error, result]


def serve(editor, path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        previous = os.umask(0o177)
        try:
            listener.bind(os.fspath(path))
        finally:
            os.umask(previous)
        identity = path.stat()
        try:
            listener.listen(1)
            listener.settimeout(0.15)
            while not editor.closed:
                editor.poll()
                try:
                    connection, _ = listener.accept()
                except TimeoutError:
                    continue
                with connection:
                    connection.settimeout(0.15)
                    unpacker = messages()
                    while not editor.closed:
                        editor.poll()
                        try:
                            payload = connection.recv(65_536)
                            if not payload:
                                break
                            unpacker.feed(payload)
                            for request in unpacker:
                                send(connection, dispatch(editor, request))
                                if editor.closed:
                                    break
                        except TimeoutError:
                            continue
                        except (ValueError, OSError, msgpack.UnpackException):
                            break
        finally:
            try:
                current = path.lstat()
                if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                    path.unlink()
            except FileNotFoundError:
                pass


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

    def view(self, top, height, changes_top=0):
        if changes_top:
            return self.call("parabola.view", top, height, changes_top)
        return self.call("parabola.view", top, height)

    def pane_layout(self):
        return self.call("parabola.panes")

    def view_pane(self, number, top, height):
        return self.call("parabola.pane_view", number, top, height)

    def feed(self, key):
        self.closed = self.call("parabola.key", key)["closed"]

    def paste(self, text):
        self.closed = self.call("parabola.paste", text)["closed"]
