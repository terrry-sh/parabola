"""Motions, text objects, and selection over supported syntax trees."""

from bisect import bisect_left, bisect_right
from functools import cache
from json import dumps
from pathlib import Path

from tree_sitter import Query, QueryCursor

HELIX_QUERIES = Path(__file__).with_name("queries") / "helix"


@cache
def textobject_query(language, name):
    return Query(language, (HELIX_QUERIES / f"{name}-textobjects.scm").read_text(encoding="utf-8"))


@cache
def comment_query(language):
    nodes = [f"({name})" for name in ("comment", "Comment", "line_comment", "block_comment", "js_comment")
             if language.id_for_node_kind(name, True) is not None]
    return Query(language, f"[{' '.join(nodes)}] @comment.inside") if nodes else None


def format_subtree(nodes):
    lines = []
    open_depths = []
    for depth, field, kind, named in nodes:
        closed = 0
        while open_depths and open_depths[-1] >= depth:
            open_depths.pop()
            closed += 1
        if closed:
            lines[-1] += ")" * closed
        label = f"{field}: " if field is not None else ""
        if named:
            text = f"({kind}"
            open_depths.append(depth)
        else:
            text = dumps(kind, ensure_ascii=False)
        lines.append("  " * depth + label + text)
    if lines:
        lines[-1] += ")" * len(open_depths)
    return "\n".join(lines)


class Structure:
    def __init__(self, document):
        self.document = document
        self.revision = None
        self.captures = {}
        self.starts = {}

    def _ranges(self, capture):
        doc = self.document
        if doc.change_count != self.revision:
            self.revision = doc.change_count
            self.captures.clear()
            self.starts.clear()
        if capture not in self.captures:
            self._capture(capture)
        return self.captures.get(capture, ())

    def motion(self, offset, kind, count, *, forward):
        ranges = self._ranges("comment.inside" if kind == "comment" else f"{kind}.around")
        if kind not in self.starts:
            self.starts[kind] = sorted({start for start, _ in ranges})
        starts = self.starts[kind]
        index = bisect_right(starts, offset) + count - 1 if forward else bisect_left(starts, offset) - count
        return starts[index] if 0 <= index < len(starts) else None

    def text_object(self, offset, kind, count, *, around):
        doc = self.document
        objects = self._ranges(f"{kind}.around")
        enclosing = sorted(
            ((start, end) for start, end in objects if start <= offset < end),
            key=lambda span: span[1] - span[0],
        )
        if not enclosing:
            row, _ = doc.coordinates(offset)
            line_end = doc.line_end(row)
            next_on_line = next((span for span in objects if offset < span[0] < line_end), None)
            if next_on_line is not None:
                enclosing = [next_on_line]
        if count > len(enclosing):
            return None
        start, end = enclosing[count - 1]
        if around:
            return self._with_separator(start, end) if kind == "parameter" else (start, end)
        return self._inside(kind, start, end, offset)

    def _with_separator(self, start, end):
        doc = self.document
        row, column = doc.coordinates(end)
        suffix = doc.line(row)[column:]
        if doc.rope.slice(end - 1, end) == ",":
            return start, end + len(suffix) - len(suffix.lstrip(" \t"))
        if not suffix.lstrip(" \t").startswith(","):
            row, column = doc.coordinates(start)
            prefix = doc.line(row)[:column].rstrip(" \t")
            if prefix.endswith(","):
                start = doc.line_start(row) + len(prefix) - 1
        return start, end


class PythonStructure(Structure):
    def scopes_at(self, offset):
        return self.document.rope.python_scopes(offset)

    def layers_at(self, offset):
        return self.document.rope.python_layers(offset)

    def subtree(self, start, end):
        return self.document.rope.python_subtree(start, end)

    def named_selection(self, start, end, action):
        return self.document.rope.python_named_selection(start, end, action)

    def named_children(self, start, end, *, siblings=False):
        return self.document.rope.python_named_children(start, end, siblings=siblings)

    def enclosing_nodes(self, start, end):
        return self.document.rope.python_enclosing_nodes(start, end)

    def _capture(self, capture):
        self.captures[capture] = self.document.rope.python_text_objects(capture)

    def _inside(self, kind, start, end, offset):
        parts = [(left, right) for left, right in self._ranges(f"{kind}.inside") if start <= left < right <= end]
        if kind == "entry":
            # Dictionary keys and values are separate captures. A sequence entry is itself an object.
            return next((part for part in parts if part[0] <= offset < part[1]), parts[0] if parts else (start, end))
        return max(parts, key=lambda span: span[1] - span[0], default=None)


class TreeStructure(Structure):
    def __init__(self, document, syntax):
        super().__init__(document)
        self.syntax = syntax
        self.element_contents = {}

    def _capture(self, capture):
        if capture == "comment.inside":
            query = comment_query(self.syntax.language)
            nodes = QueryCursor(query).captures(self.syntax.parse(self.document).root_node) if query is not None else {}
            rope = self.document.rope
            self.captures[capture] = sorted(
                (rope.byte_to_char(node.start_byte), rope.byte_to_char(node.end_byte))
                for node in nodes.get(capture, ()) if node.start_byte < node.end_byte
            )
            return
        if capture != "xml-element.around" or self.syntax.name not in {"xml", "html"}:
            self.captures[capture] = ()
            return
        doc = self.document
        root = self.syntax.parse(doc).root_node
        query = textobject_query(self.syntax.language, self.syntax.name)
        self.element_contents.clear()
        elements = set()
        for _, match in QueryCursor(query).matches(root):
            node = match[capture][0]
            if node.start_byte >= node.end_byte:
                continue
            span = doc.rope.byte_to_char(node.start_byte), doc.rope.byte_to_char(node.end_byte)
            elements.add(span)
            if "xml-element.open" in match:
                opening, closing = match["xml-element.open"][0], match["xml-element.close"][0]
                if opening.is_missing or closing.is_missing:
                    continue
                self.element_contents[span] = (
                    doc.rope.byte_to_char(opening.end_byte), doc.rope.byte_to_char(closing.start_byte),
                )
        self.captures[capture] = sorted(elements)

    def _inside(self, kind, start, end, offset):
        return self.element_contents.get((start, end))

    def _named_node(self, start_byte, end_byte):
        root = self.syntax.parse(self.document).root_node
        return root.named_descendant_for_byte_range(start_byte, end_byte) or root

    def scopes_at(self, offset):
        byte = self.document.rope.char_to_byte(offset)
        root = self.syntax.parse(self.document).root_node
        node = root.descendant_for_byte_range(byte, byte)
        scopes = []
        while node is not None:
            scopes.append(node.type)
            node = node.parent
        return scopes[::-1]

    def layers_at(self, _offset):
        # These parsers have a root language and no injection queries.
        return (self.syntax.name,)

    def subtree(self, start, end):
        doc = self.document
        root = self.syntax.parse(doc).root_node
        node = root.descendant_for_byte_range(doc.rope.char_to_byte(start), doc.rope.char_to_byte(end))
        if node is None:
            return []
        nodes = []
        pending = [(node, 0, None)]
        while pending:
            node, depth, field = pending.pop()
            nodes.append((depth, field, node.type, node.is_named))
            for index in range(node.child_count - 1, -1, -1):
                pending.append((node.child(index), depth + 1, node.field_name_for_child(index)))
        return nodes

    def named_children(self, start, end, *, siblings=False):
        rope = self.document.rope
        start_byte, end_byte = rope.char_to_byte(start), rope.char_to_byte(end)
        if siblings:
            root = self.syntax.parse(self.document).root_node
            node = root.descendant_for_byte_range(start_byte, end_byte) or root
            node = node.parent
            while node is not None and node.child_count <= 1:
                node = node.parent
            if node is None:
                return []
        else:
            node = self._named_node(start_byte, end_byte)
        # The Markdown parser may see a synthetic newline after the buffer.
        eof = rope.char_to_byte(len(rope))
        return [
            (rope.byte_to_char(child.start_byte), rope.byte_to_char(min(child.end_byte, eof)))
            for child in node.named_children if child.start_byte < min(child.end_byte, eof)
        ]

    def enclosing_nodes(self, start, end):
        rope = self.document.rope
        eof = rope.char_to_byte(len(rope))
        node = self._named_node(rope.char_to_byte(start), rope.char_to_byte(end))
        while node is not None:
            left, right = node.start_byte, min(node.end_byte, eof)
            if node.is_named and left < right:
                yield rope.byte_to_char(left), rope.byte_to_char(right)
            node = node.parent

    def named_selection(self, start, end, action):
        rope = self.document.rope
        start_byte, end_byte = rope.char_to_byte(start), rope.char_to_byte(end)
        # The Markdown parser may see a synthetic newline after the buffer.
        eof = rope.char_to_byte(len(rope))
        node = self._named_node(start_byte, end_byte)
        if action == "expand":
            while node is not None:
                left, right = node.start_byte, min(node.end_byte, eof)
                if node.is_named and left < right and (left, right) != (start_byte, end_byte):
                    break
                node = node.parent
        elif action in {"previous", "next"}:
            sibling_attribute = "prev_named_sibling" if action == "previous" else "next_named_sibling"
            ancestor, node = node, None
            while ancestor is not None and node is None:
                node = getattr(ancestor, sibling_attribute)
                while node is not None and node.start_byte >= min(node.end_byte, eof):
                    node = getattr(node, sibling_attribute)
                ancestor = ancestor.parent
        else:
            return None
        if node is None:
            return None
        return rope.byte_to_char(node.start_byte), rope.byte_to_char(min(node.end_byte, eof))


class RustStructure(TreeStructure):
    def __init__(self, document, syntax):
        super().__init__(document, syntax)
        self.query = textobject_query(syntax.language, syntax.name)
        self.inside = {}

    def _capture(self, capture):
        if self.captures:
            return
        rope = self.document.rope
        kinds = ("function", "parameter", "class", "test", "comment", "entry")
        ranges = {f"{kind}.around": set() for kind in kinds}
        ranges["comment.inside"] = set()
        self.inside.clear()
        root = self.syntax.parse(self.document).root_node
        for _, match in QueryCursor(self.query).matches(root):
            if "comment.inside" in match:
                ranges["comment.inside"].update(
                    (rope.byte_to_char(node.start_byte), self._node_end(node)) for node in match["comment.inside"]
                )
                continue
            outer = next(name for name in match if name.endswith(".around"))
            kind = outer.removesuffix(".around")
            around = match[outer]
            inside = match.get(f"{kind}.inside")
            if (inside and inside[0].is_extra) or (kind == "entry" and around[0].is_extra):
                continue
            start = rope.byte_to_char(min(node.start_byte for node in around))
            end = self._node_end(max(around, key=lambda node: node.end_byte))
            if start >= end:
                continue
            ranges[outer].add((start, end))
            if inside:
                self.inside.setdefault((kind, start, end), []).extend(self._inner_range(node, kind) for node in inside)
        self.captures = {name: sorted(spans) for name, spans in ranges.items()}

    def _node_end(self, node):
        rope = self.document.rope
        end = rope.byte_to_char(node.end_byte)
        if node.type == "line_comment":
            # Rust line comments can capture the CR or the entire line ending.
            if rope.slice(end - 1, end) == "\n":
                end -= 1
            if end < len(rope) and rope.slice(end - 1, end + 1) == "\r\n":
                end -= 1
        return end

    def _inner_range(self, node, kind):
        rope = self.document.rope
        start = rope.byte_to_char(node.start_byte)
        end = rope.byte_to_char(node.end_byte)
        if (kind == "class" or (kind in {"function", "test"} and node.type == "block")) and node.child_count:
            # Keep body delimiters and surrounding whitespace when changing the contents.
            opening, closing = node.child(0), node.child(node.child_count - 1)
            closer = {"{": "}", "(": ")"}.get(opening.type) if opening is not None else None
            if closer is not None:
                start = rope.byte_to_char(opening.end_byte)
            if closing is not None and closing.type == closer:
                end = rope.byte_to_char(closing.start_byte)
            text = rope.slice(start, end)
            content = text.strip()
            if content:
                start += len(text) - len(text.lstrip())
            end = start + len(content)
        return start, end

    def _inside(self, kind, start, end, offset):
        if kind == "comment":
            document = self.document
            line_end = document.line_end(document.rope.char_to_line(offset))
            return next(
                ((left, right) for left, right in self._ranges("comment.inside")
                 if start <= left <= line_end and offset < right <= end),
                None,
            )
        parts = self.inside.get((kind, start, end), ())
        if kind == "entry":
            return next((part for part in parts if part[0] <= offset < part[1]), parts[0] if parts else (start, end))
        return parts[-1] if parts else None
