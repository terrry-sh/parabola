"""The file, comment and commit sections of the review sidebar."""

from .changes import display_path
from .review_store import location


def comment_label(note):
    status = "!" if note["outdated"] else "✓" if note["resolved"] else "●"
    return f"{status} {location(note)}  {note['text'].splitlines()[0]}"


def commit_label(oid, subject, chosen):
    return f"{'✓' if oid in chosen else ' '} {oid[:8]}  {subject}"


def sidebar(review, height):
    # Reserve space for the file list, and keep the focused section usable on
    # small terminals. Each section scrolls its own selection into view.
    sections = []
    if review.show_comments and review.navigator:
        sections.append("comments")
    if review.show_commits and review.comparison.commits:
        sections.append("commits")
    if height < 4 + 2 * len(sections):
        sections = [review.focus] if review.focus in sections and height >= 3 else []
    extra = max(2, height // (len(sections) + 2)) if sections else 0
    tree = review.tree()
    size = max(0, height - 1 - extra * len(sections))
    offset = max(0, review.tree_index - size + 1)
    labels = [display_path(item[0]) for item in tree[offset : offset + size]]
    selected = review.tree_index - offset
    panels = []
    for index, name in enumerate(sections):
        notes = name == "comments"
        items = review.navigator if notes else review.comparison.commits
        current = review.comment_index if notes else review.commit_index
        start = max(0, current - extra + 2)
        page = items[start : start + extra - 1]
        rows = (
            [comment_label(note) for note in page]
            if notes
            else [commit_label(oid, subject, review.chosen_commits) for oid, subject in page]
        )
        panels.append(
            {
                "name": name,
                "title": f"{name.title()} · {current + 1}/{len(items)}",
                "top": 1 + size + index * extra,
                "selected": current - start,
                "labels": [display_path(label) for label in rows],
            }
        )
    return labels, selected, panels
