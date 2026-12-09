# Reuse the Helix Python highlighter

Parabola uses Helix's standalone `tree-house` library and pinned runtime queries for Python highlighting, including comment and regular-expression injections. The adapter applies edits to the syntax tree over the existing Ropey buffer and converts visible byte ranges to Parabola's character columns; the terminal continues to own styling.
