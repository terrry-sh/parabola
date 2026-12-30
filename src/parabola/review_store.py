"""Local review records. Locations always refer to the original Git objects."""

import fcntl
import hashlib
import json
import os
import tempfile
from uuid import uuid4

from .changes import display_path
from .review_git import branch_pair, current, state_directory

TYPES = ("Note", "Issue", "Suggestion", "Question", "Praise")


def valid_type(value):
    return isinstance(value, str) and 0 < len(value) <= 40 and value.isprintable() and value == value.strip()


def location(note):
    name = display_path(note["source"] or "Review")
    if note["start"]:
        name += f":{note['start']}"
        if note["end"] != note["start"]:
            name += f"-{note['end']}"
        if note["side"] == "old":
            name += " (old)"
    return name


def saved_records(root):
    branch = current(root)
    results = []
    for path in state_directory(root).glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("branch", "") in ("", branch):
                validate(data, data["target"])
                results.append((path.stat().st_mtime_ns, data))
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
    return [data for _, data in sorted(results, key=lambda item: item[0], reverse=True)]


def saved_reviews(root):
    return [(data["target"], len(data["comments"])) for data in saved_records(root)]


def saved_output(root, target, as_json):
    """Read the last saved snapshot without resolving or refreshing its revisions."""
    records = saved_records(root)
    if target is None:
        items = [
            {
                "target": data["target"],
                "base": data["base"],
                "head": data["head"],
                "branch": data.get("branch", ""),
                "comments": len(data["comments"]),
                "reviewed_files": sum(mark["done"] for mark in data["marks"].values()),
            }
            for data in records
        ]
        if as_json:
            return json.dumps(items, indent=2) + "\n"
        return "".join(
            f"{item['target']}\t{item['reviewed_files']} reviewed\t{item['comments']} comments\n" for item in items
        )
    if target not in ("working", "staged", "unstaged") and " " not in target:
        target = "".join(branch_pair(root, target))
    for data in records:
        if data["target"] == target:
            return export_comments(target, data["base"], data["head"], data["comments"], as_json)
    raise ValueError(f"No saved review for {target}. Use --list-reviews to see available targets.")


def validate(data, target):
    if (
        data["version"] != 1
        or data["target"] != target
        or not all(isinstance(data[k], str) for k in ("target", "base", "head"))
    ):
        raise ValueError("Unrecognized review data")
    pos = data["position"]
    if (
        not isinstance(pos, dict)
        or pos
        and (
            not isinstance(pos["path"], str)
            or pos["side"] not in ("old", "new")
            or pos["style"] not in ("auto", "unified", "split", "collapsed")
            or any(type(pos[key]) is not int or pos[key] < 0 for key in ("index", "line"))
        )
    ):
        raise ValueError("Invalid review position")
    for mark in data["marks"].values():
        if (
            type(mark["done"]) is not bool
            or not isinstance(mark["hunks"], list)
            or any(type(n) is not int or n <= 0 for n in mark["hunks"])
        ):
            raise ValueError("Invalid review marks")
    if not isinstance(data["comments"], list):
        raise TypeError("Expected a list of comments")
    for note in data["comments"]:
        if (
            not all(isinstance(note[key], str) for key in ("id", "path", "source", "text", "author", "revision"))
            or type(note["start"]) is not int
            or type(note["end"]) is not int
            or not 0 <= note["start"] <= note["end"]
            or note["side"] not in ("old", "new")
            or not note["text"].strip()
            or not valid_type(note["type"])
            or type(note["outdated"]) is not bool
            or type(note["resolved"]) is not bool
            or "replacement" in note
            and not (isinstance(note["replacement"], str) and isinstance(note.get("original"), str))
            or "identity" not in note
        ):
            raise ValueError("Invalid review annotation")


class ReviewStore:
    def __init__(self, root, comparison):
        self.comparison = comparison
        self.types = TYPES
        key = hashlib.sha256(comparison.storage_key.encode()).hexdigest()
        self.path = state_directory(root) / (key + ".json")
        self.original = None
        self.marks = {}
        self.comments = []
        self.position = {}
        self.checkpoint = comparison.head
        self.error = ""
        try:
            self.original = self.path.read_bytes()
            data = json.loads(self.original)
            validate(data, comparison.target)
            self.marks = {
                name: mark
                for name, mark in data["marks"].items()
                if name in comparison.files and mark["identity"] == comparison.files[name].identity
            }
            self.position = data["position"]
            self.checkpoint = data.get("checkpoint", data.get("head", comparison.head))
            if not isinstance(self.checkpoint, str):
                self.checkpoint = comparison.head
            for note in data["comments"]:
                file = comparison.files.get(note["path"])
                if note["path"]:
                    note["outdated"] = file is None or file.identity != note["identity"]
                self.comments.append(note)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            self.error = f"Could not read saved review: {error}"

    def save(self):
        if self.error:
            raise ValueError(self.error)
        payload = json.dumps(self.data(), sort_keys=True).encode()
        if payload == self.original:
            return
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            current = self.path.read_bytes() if self.path.exists() else None
            if current != self.original:
                raise ValueError("Review changed in another session. Export before reopening.")
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as tmp:
                try:
                    tmp.write(payload)
                    tmp.close()
                    os.replace(tmp.name, self.path)
                finally:
                    if os.path.exists(tmp.name):
                        os.unlink(tmp.name)
            self.original = payload

    def data(self):
        c = self.comparison
        return {
            "version": 1,
            "target": c.target,
            "base": c.base,
            "head": c.head,
            "marks": self.marks,
            "comments": self.comments,
            "position": self.position,
            "checkpoint": self.checkpoint,
            "branch": c.branch,
        }

    def reviewed(self, path):
        return self.marks.get(path, {}).get("done", False)

    def mark(self, path, hunk=None, count=0):
        mark = self.marks.setdefault(
            path, {"identity": self.comparison.files[path].identity, "done": False, "hunks": []}
        )
        if hunk is None:
            mark.update(done=not mark["done"], hunks=[])
        else:
            marked = set(range(1, count + 1)) if mark["done"] else set(mark["hunks"])
            marked.symmetric_difference_update([hunk])
            mark.update(done=len(marked) == count, hunks=sorted(marked))

    def new_note(self, path="", side="new", start=0, end=0, author="You"):
        file = self.comparison.files.get(path)
        revision = self.comparison.base if side == "old" else self.comparison.head
        source = file.source if file and side == "old" else path
        return {
            "id": uuid4().hex,
            "author": author,
            "type": self.types[0],
            "text": "",
            "path": path,
            "source": source,
            "side": side,
            "start": start,
            "end": end,
            "revision": revision,
            "resolved": False,
            "outdated": False,
            "identity": file.identity if file else None,
        }

    def public_comments(self):
        return public_comments(self.comments)

    def export(self, as_json=False):
        c = self.comparison
        return export_comments(c.target, c.base, c.head, self.comments, as_json)


def public_comments(notes):
    result = []
    for note in notes:
        public = note.copy()
        del public["identity"]
        public.update(path=display_path(note["path"]), source=display_path(note["source"]))
        result.append(public)
    return result


def export_comments(target, base, head, notes, as_json=False):
    comments = sorted(public_comments(notes), key=lambda n: (n["outdated"], n["path"], n["start"]))
    if as_json:
        return json.dumps({"target": target, "base": base, "head": head, "comments": comments}, indent=2) + "\n"
    lines = [f"# Review — {target}", "", f"`{base or 'empty'}` → `{head}`"]
    for outdated, title in [(False, "Comments"), (True, "Outdated comments")]:
        group = [n for n in comments if n["outdated"] == outdated]
        if not group:
            continue
        lines.extend(["", f"## {title}", ""])
        for index, note in enumerate(group, 1):
            state = " · resolved" if note["resolved"] else ""
            rev = " @ " + note["revision"][:12] if outdated else ""
            lines.append(f"{index}. **{note['type']}** `{location(note)}{rev}` · {note['author']}{state}")
            if "replacement" in note:
                fence = "```"
                while fence in note["replacement"]:
                    fence += "`"
                lines.append("   " + fence + "suggestion")
                lines.extend("   " + line for line in note["replacement"].split("\n"))
                lines.append("   " + fence)
            else:
                lines.extend("   " + line for line in note["text"].split("\n"))
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"
