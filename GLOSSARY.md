# Parabola

Parabola is a terminal-first editor with Neovim-style editing and a core that can run independently of the terminal.

## Language

**Editor core**

The library that owns the editing session and applies editor commands. The TUI calls it in-process; a headless adapter can expose it to another process.

**Input engine**

The modal logic that interprets a sequence of keys as a Vim motion, operator, or other command. The editor core provides document access and applies edits.

**Document**

The editable text and undo history owned by a buffer.

**Buffer**

A numbered entry in the editing session that owns a document and its dirty state, even when hidden.

**View**

The cursor, selection, scroll position, and extra cursors used to present a buffer.

**Navigation root**

The fixed directory that bounds project file discovery and text search for an editing session.

**Language workspace**

The root and open documents served by a language-server instance. Its root can be nearer to a file than the navigation root.

**Picker**

A keyboard-driven list of navigation targets or proposed edits with a preview. Previewing an item does not open it or change the active buffer.

**Review**

A saved comparison with comments, suggestions and reviewed marks. A branch review normally shows changes from the branches’ common ancestor to the feature tip. A local review can compare the index or a snapshot of the working tree, including unsaved buffers.

**Review checkpoint**

A saved branch tip used as the starting point for an incremental review. Refreshing a review preserves the checkpoint until you explicitly advance it.

**Hunk**

A group of nearby changed lines in a file. Review keeps hunk identity independent of the amount of unchanged context displayed.

**Jump list**

The session's history of cursor locations before jumps. Jumping backward captures the departure point so it can be revisited when jumping forward.

**Semantic rename**

A language-server operation that renames a symbol and its usages. Confirming a rename edits buffers, which can be reviewed and saved through the usual commands.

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
