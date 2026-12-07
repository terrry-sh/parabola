# Parabola

Parabola is a terminal-first editor with Neovim-style editing and a core that can run independently of the terminal.

## Language

**Editor core**

The library that owns the editing session and applies editor commands. The TUI calls it in-process; a headless adapter can expose it to another process.

**Input engine**

The modal logic that interprets a sequence of keys as a Vim motion, operator, or other command. The editor core provides document access and applies edits.

**Document**

An open text buffer and its edit history. Cursor and viewport state describe how the session presents the document.

**Buffer**

A numbered entry in the editing session that keeps a document open, including its unsaved edits and cursor state, while another file is active.

**Visual selection**

The text between the anchor and the active cursor in Visual mode. Characterwise selections include both endpoints, linewise selections cover full lines, and blockwise selections cover a rectangle in terminal display columns.

**Transaction**

A group of text changes the editor commits as one undoable unit.

**Editing fixture**

A data-only example specifying initial text and editor state, keys to send, and the observable result to check.

**Editing reference**

The pinned Neovim build used to determine expected behavior for the editing commands Parabola supports. Base editing and multicursor have separate references.

**Extra cursor**

A marked position that participates in a multicursor edit. The primary cursor remains the active position and may itself be marked.

**Headless mode**

Running Parabola without its terminal interface so a separate client can display and control the editing session.
