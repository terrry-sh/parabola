# Parabola

Parabola is a terminal-first editor with a small set of Neovim-style editing commands, built-in language support, and an optional headless mode.

## Run it

On macOS or Linux, install Python 3.12 or newer and Rust, then run:

```sh
uv sync
uv run parabola notes.txt
```

Run `parabola .` from a project to open its file picker (or `uv run parabola /path/to/project` from this checkout). A file launch opens the file directly and roots navigation at its nearest Git checkout or its parent directory.

Press Space in Normal mode to show the leader menu, then press a listed key to run its command. Escape closes the menu.

| Default keys | Command | Action |
| --- | --- | --- |
| `Space f` | `:files` | Find files under the navigation root |
| `Space b` | `:pick-buffer` | Switch between open buffers |
| `Space /` | `:project-search` | Find text across the project |
| `Space s` | `:symbols` | Browse symbols in the current file |
| `Space S` | `:workspace-symbols` | Find symbols by name in the active language workspace |
| `Space r` | `:references` | Find usages of the symbol under the cursor |
| `Space h` | `:select-references` | Select occurrences of the symbol under the cursor in this buffer |
| `Space d` | `:diagnostics` | Browse problems in the current file |
| `Space D` | `:workspace-diagnostics` | Browse problems in the active language workspace |
| `Space k` | `:hover` | Show type information and documentation under the cursor |
| `Space a` | `:code-actions` | Preview and apply code actions at the cursor or for a Visual selection |
| `Space g` | `:changes` | Review and edit Git changes |
| `Space R` | `:review` | Start or resume a code review |
| `Space j` | `:jumplist` | Browse previous jumps with a preview |
| `Space ?` | `:command-palette` | Find and run a command by name |
| `Space '` | `:last-picker` | Reopen the last picker with its query and options |
| `Space e` | `:file-explorer` | Browse the project directory tree |
| `Space .` | `:file-explorer-here` | Browse from the current file's directory |
| `Space w` | `:windows` | Show split-window commands |

Type to filter, use Up/Down or Ctrl-P/Ctrl-N to preview, and press Enter to open or Escape to cancel. Project discovery honors nested `.gitignore` rules. Ctrl-D toggles dotfiles; Ctrl-R toggles regex search in the project search picker. Search defaults to literal text and uses unsaved in-project buffers in place of their disk contents. No `rg`, `fd`, or `fzf` installation is required.

In the file explorer, Right expands a directory, Left collapses it or selects its parent, and Enter opens a file or toggles a directory. Ctrl-D toggles dotfiles. The explorer lists ignored files too, so you can open them directly.

Pass several paths to open a session with multiple buffers. Use `:edit <path>` to open another file, `:ls` to list buffers, `:bn` / `:bp` to cycle, `:b N` to select by number, and `:b#` to return to the previous buffer. Switching preserves unsaved text, undo history, and cursor positions. `:w` writes the current buffer, `:wa` writes all modified buffers, and `:wqa` writes them and quits. `:bd` closes the current buffer, and `:bd!` discards its edits. To name an unnamed buffer, use `:w <new-path>`.

Use `:buffer-close-others` (`:bco`) to keep the current buffer and close the others. It closes nothing if any buffer it would close has unsaved edits. Add `--skip-visible` (or `-s`) to also keep buffers shown in other windows.

Use `:buffer-close-all` (`:bca`) to replace all buffers with one empty scratch buffer, keeping the editor and its windows open. If any buffer has unsaved edits, it closes nothing.

Use `:new` to open an empty scratch buffer in the current window. The previous buffer stays open with its unsaved edits; return to it with `:b#`.

Use `:read <path>` (`:r`) to insert a file as whole lines below the current line, or below the last line of a Visual selection. Inserted lines use the current buffer’s line endings, and one `u` undoes the insertion.

Use `:show-directory` (`:pwd`) to see the editor’s working directory, which `:edit` and `:read` use for relative paths.

Use `:change-current-directory <path>` (`:cd`) to change the working directory for relative file commands. Use `:cd -` to return to the previous directory, or `:cd` to go home. The project picker keeps its original navigation root.

Use `:push-directory <path>` (`:pushd`) to save the current directory and switch to another. Use `:pop-directory` (`:popd`) to return to the most recently saved directory. Failed changes leave the directory stack intact.

Use `:show-directory-stack` to list saved directories in pop order, most recent first.

Use `:split` to open a window below or `:vsplit` to open one to the right. Both accept an optional file path and otherwise show the current buffer. Windows have independent cursors, Visual selections, and scroll positions. Windows showing the same buffer see edits immediately and share undo history.

Use `:hsplit-new` (`:hnew`) to open an empty scratch buffer below, or `:vsplit-new` (`:vnew`) to open one to the right.

Use `Ctrl-W n s` to open a new empty buffer below or `Ctrl-W n v` to open one to the right. The scratch pane gets focus, and its buffer stays unnamed until you save it with `:w <path>`. These commands also work after `Space w` instead of `Ctrl-W`.

Use `gf` in Normal mode to open the file under the cursor in the current pane. `Ctrl-O` or `:b#` returns to the source buffer. Use `Ctrl-W f` to open the file in a split below, or `Ctrl-W F` for a split to the right. Relative paths resolve from the current file's directory, or from the workspace root in an unnamed buffer. Quote paths containing spaces.

Press `Ctrl-W t` or `Space w t` to switch the split containing the active pane between side-by-side and stacked, keeping the same panes and focus.

After `Ctrl-W` or `Space w`, use `H`, `J`, `K`, or `L` to swap the active pane with its neighbor to the left, down, up, or right. Buffers and cursors move with their panes, and focus follows the active pane.

Press `Ctrl-W` or `Space w`, then `s` or `v` to split; `h`, `j`, `k`, or `l` (or arrow keys) to focus an adjacent window; `w` or `W` to cycle forward or backward; `c` to close; or `o` to keep only the current window. `:close` and `:only` leave the buffers open. `:q` closes the current window if there are several, or quits from the last one. Use `:qa` to quit all windows at once. Quitting checks for unsaved changes in every buffer; `:qa!` or `:q!` from the last window discards those changes.

Clean buffers reload when their files change on disk, with fresh undo history. Ordinary saves refuse to overwrite external edits or recreate a deleted file. Use `:e!` to take the disk version or `:w!` to keep the buffer version. If the file is missing, its text stays visible.

Use `:reload-all` (`:rla`) to discard unsaved edits in file-backed buffers and reload them from disk, including hidden buffers. Unnamed buffers and any buffers whose files cannot be read keep their text.

Use `:update` to save the current buffer only if it has unsaved changes. It follows the same save rules as `:w`.

Use `:write-buffer-close` (`:wbc`) to save and close the current buffer while keeping its windows open. If saving fails, the buffer stays open. For an unnamed buffer, supply a new file path as with `:w <new-path>`.

Use `:line-ending` to see the current buffer's default. `:line-ending lf` or `:line-ending crlf` converts existing line breaks, including any final newline, and sets the default for newly inserted lines. The conversion is one undo step; use `:w` to save it.

Use `:encoding` to see the current buffer’s file encoding, or `:encoding windows-1252` to change how it is saved and reloaded. Existing text stays as it is; use `:w` to write it in the new encoding, or `:e!` to reread the file in that encoding. Files open as UTF-8 by default. To open a file in another encoding directly, use `:edit ++enc=windows-1252 <path>`. Encoding names follow Python’s text codecs. A save fails without changing the file if the encoding cannot represent its text.

Use `:indent-style` to see how the current buffer indents. `:indent-style tabs` (or `:indent-style t`) uses tabs, and `:indent-style 2` uses two spaces per level. Values from 1 to 16 are supported. This affects new indentation and formatting requests without rewriting existing whitespace or changing how wide tabs appear.

Use `h`, `j`, `k`, `l` or arrows to move; `w`, `b`, and `e` to move by word; and `gg` / `G` to jump. Insert text with `i`, `a`, or `o`, then press Escape. Try `dw` to delete a word, `yy` and `p` to copy and paste a line, `/` and `n` to search, and `u` / Ctrl-R to undo and redo. Use `:w` to save, `:q` to quit, or `:wq` for both. `:q!` discards unsaved edits.

Use `g-` and `g+` in Normal mode to visit older and newer edits in creation order, including branches left behind when you undo and make a new edit. Both accept counts. `:earlier` and `:later` take an optional count or time span such as `30s` or `2m`, measured from the current revision. `u` and Ctrl-R follow the current branch.

In Insert mode, press Ctrl-G then `u` to start a new undo block without moving the cursor or leaving Insert mode. After returning to Normal mode, `u` undoes the text typed after the checkpoint separately.

Use `{` and `}` to move backward and forward by paragraph. They stop at empty lines, form feeds in the first column, and standard Vim roff paragraph or section macros. A line containing only spaces or tabs stays part of the paragraph. The motions take counts, extend Visual selections, and work with operators such as `y}` and `d2{`.

Use `[w` / `]w` for previous or next subword starts and `[W` / `]W` for previous or next subword ends. They skip underscores and split at lowercase-to-uppercase transitions, so `parseHTTP_response` has three parts: `parse`, `HTTP`, and `response`. These motions take counts, extend Visual selections, and work with operators.

Use `12|` to move to display column 12 of the current document line, or `|` for column 1. Tabs and wide characters count by their displayed width, even with soft wrap enabled. The requested column carries through subsequent `j` and `k` motions, and `|` extends Visual selections.

Use `ga`, `:character-info`, or `:char` to see the Unicode code points and UTF-8 bytes of the grapheme under the cursor. This includes combining marks and joined emoji.

In Normal mode, use `r` followed by a character to replace text, `J` to join lines, and `D` or `C` to delete or change through the end of the line. Use `gv` to reselect the previous Visual range in the current buffer.

Use `gA` in Normal or Visual mode to select the whole buffer characterwise, including its final line break if present. It replaces any marked ranges and secondary cursors with a single selection.

Use `gX` to extend the active and marked ranges to the boundaries of the lines they touch. It preserves each range's direction and selects any existing line breaks characterwise. `V` still uses Vim-style linewise editing.

Use `gH` or `gL` in Normal or Visual mode to extend the active and marked ranges upward or downward. A partial range first expands to the full lines it touches; an already complete range adds a line in the requested direction. A count repeats that step. The resulting ranges face backward with `gH` and forward with `gL`.

Use `g{` or `g}` to move the head of each range up or down by whole lines, keeping its anchor line fixed. These commands can shrink a range or reverse it as the head crosses the anchor. Completing a partial range to full lines uses the first step of the count.

Use `g<BS>` (g, then Backspace) in characterwise or linewise Visual mode to trim partial first and last lines from the active and marked ranges. Single-line ranges stay as they are. A selection spanning only two partial lines collapses to the start of the second line.

In Visual mode, `J` joins the lines in each active or marked range. A range on one line joins that line with the next, and the final line break is preserved. Joins remove leading indentation and repeated line-comment leaders. Use `g Space` to select the spaces inserted at the joins; press Escape and `u` to undo all the joins together.

Use `~` in Normal mode to toggle case and advance, or give a count such as `3~`. In Visual mode, `~` toggles case, `u` lowercases, and `U` uppercases the selected text. One `u` in Normal mode undoes the conversion.

Use `[ Space` and `] Space` to add blank lines above or below the current line or Visual selection. A count adds that many lines in one undo step. The cursor stays on the same text, and the command does not enter Insert mode.

Use Ctrl-A and Ctrl-X to increase or decrease the integer under the cursor or the next one on the line. A count changes the amount; `.` repeats the edit. In Visual mode, these keys adjust the first integer on each selected line or block row, including in independently marked ranges. Decimal numbers and `0b`, `0o`, and `0x` literals keep their padding and digit grouping; prefixed numbers stop at zero when decremented.

Ctrl-O (or `:jump-back`) goes to an older jump, and Ctrl-I (or Tab) goes to a newer one. Both keys accept a count. The session jump list includes `gg` / `G`, `{` / `}`, searches, file opens, and symbol, reference, and definition jumps.

Use Ctrl-S or `:save-selection` to add the cursor and any Visual or marked ranges to the jump list. After moving away, return with Ctrl-O or reopen the saved selection from `Space j`. Saved ranges track edits and undo in their buffer.

Use `g.` to jump to the end of the latest applied edit in the current buffer. Undo moves that target to the preceding edit; redo brings it back. In Visual mode, `g.` extends the selection from its anchor. Ctrl-O returns to where you jumped from.

In Normal mode, `gm` (or `:last-modified-buffer`) switches to the most recently edited other buffer from this pane's history, even if you saved it. Once you've edited two buffers and switched away from each, `gm` can toggle between them. Use `:b#` to switch to the previously visited buffer regardless of edits.

Press `gW` to label visible words of two or more characters in the active pane. Type a two-letter label to jump to that word, or Escape to cancel. In Visual mode, the jump extends the selection from its anchor through the target word.

Use `f`/`F` to find a character on the current line or `t`/`T` to stop next to it. Repeat the find with `;` or reverse it with `,`. Use `iw` or `aw` with a command such as `ciw`, `daw`, or `viw` to select the inner word or the word with adjacent whitespace. `iW` and `aW` treat punctuation as part of the same nonblank word.

Use `%` to jump to the matching `()`, `[]`, or `{}`. Use bracket or quote text objects with the same operators: `ci(` changes a parenthesized expression, `da[` removes a bracketed expression and its brackets, and `vi"` selects the contents of a double-quoted string. Brackets can span lines; quote objects stay on the current line.

In Python buffers, use `]f` / `[f` for functions, `]t` / `[t` for classes, `]a` / `[a` for arguments or parameters, `]T` / `[T` for tests, and `]e` / `[e` for collection entries. A count skips that many matches. The same objects work with `i` or `a` for operators and Visual selections: `cif` changes a function body, `daf` deletes its definition and decorators, and `daa` removes an argument with its separator. `ic` / `ac` select a comment or comment group. Use `mo` to expand to a syntax node or its parent, `mi` to shrink back, and `m[` / `m]` to select the previous or next sibling.

Rust also supports `[f` / `]f` and `if` / `af` for functions and closures, and `[a` / `]a` and `ia` / `aa` for parameters, arguments, generics, and struct literal fields. For example, `daa` removes an initializer field with its comma. `af` includes leading attributes and can select a bodyless trait method signature. In a function with a body, `cif` leaves the braces in place. Use `mo` / `mi` to expand or shrink a syntax-node selection and `m[` / `m]` to select a sibling. These commands use the live Tree-sitter parse, so they work on unsaved edits without `rust-analyzer`.

In Rust, `[t` / `]t` jump between structs, enums, unions, traits, and `impl` blocks. `at` includes the declaration and its leading attributes; `it` selects the body contents inside braces or tuple-struct parentheses. A unit struct has an `at` object and no inner body.

Use `[T` / `]T` to jump between Rust `#[test]` functions. `iT` selects the test body inside its braces, and `aT` includes the function, `#[test]`, and any intervening attributes or comments.

In Rust, `ic` selects one comment. `ac` selects a group of line comments or a whole block comment. Both include the comment delimiters.

Use `[;` and `];` to jump to the previous or next parsed comment, including unsaved comments. A count skips individual comments, and Visual mode extends the selection from its anchor.

Use `[e` / `]e` to move between Rust entries in arrays, tuples, tuple patterns, and `vec!` initializers, as well as enum variants and struct fields. `ae` selects the whole entry, and `ie` selects the part under the cursor when a field has separate components, such as its name and value. For entries without separate parts, both select the whole entry.

The same node-selection keys work on headings, paragraphs, and list items in Markdown; values, object members, and array elements in JSON; scalars, mapping entries, and sequence items in YAML; and values, keys, and tables in TOML. They use the live Tree-sitter parse, including unsaved edits.

`m[` selects the previous named sibling with the cursor at its start; `m]` selects the next with the cursor at its end. If there is no sibling in the requested direction, they look for a named sibling of the nearest enclosing node that has one.

Use `mI` to turn the immediate named children of the current syntax node and any marked syntax nodes into independent Visual ranges. For example, expand to an argument list with `mo`, then use `mI` to select each argument without its separators. Ranges with no named children stay as they are.

Use `mA` to select named siblings as independent Visual ranges. It looks for the nearest parent with more than one child, then selects that parent's named children. Select any argument and press `mA` to select all the arguments without their separators.

Use `mb` to move to the start of the enclosing syntax node and `me` to move just past its end. The motions skip boundaries already at the cursor; a count moves across that many distinct boundaries. In Visual mode they extend the selection from its existing anchor.

Use `gcc` to toggle a line comment or `gc` with a motion or Visual selection to comment multiple lines in languages with line comments. Use `gCC` or Visual `gC` for block comments in languages with paired comment delimiters. `>>` and `<<` shift indentation; use `>` or `<` with a motion or in Visual mode. In Insert mode, Ctrl-T and Ctrl-D shift the current line.

With a Visual selection, press `S` followed by a bracket or quote to surround it. Use `mr` followed by the old and new delimiter to replace a surrounding pair (for example, `mr)]` changes parentheses to square brackets), or `md` followed by a delimiter to remove the pair.

Use `"+y` with a motion or in Visual mode, or `"+yy` for a whole line, to yank to the system clipboard. Use `"+p` or `"+P` to paste from it. On macOS this uses `pbcopy` and `pbpaste`; on Linux it uses `wl-copy`/`wl-paste`, `xclip`, or `xsel` when available. In a headless session, the clipboard belongs to the machine running the editor.

Use `:show-clipboard-provider` to see which commands Parabola selects for clipboard copy and paste without accessing the clipboard.

In Visual mode, use `Space Y` or `:yank-active-to-clipboard` to copy only the active range to the system clipboard. The active selection, marked ranges, and editor registers stay in place.

Use `:clipboard-yank-join ' | '` to copy the active and marked characterwise or linewise ranges in document order with ` | ` between them. Without an argument it uses the buffer's line ending; use `''` to join without a separator. Linewise ranges keep their internal line breaks. This command keeps the selections and editor registers in place.

Use `:yank-join ' | '` to join the same ranges into the unnamed register as a single characterwise yank. It accepts the same separator syntax and keeps the selections in place. Press Escape and use `p` or `P` to put the joined text.

For named text registers, use `"ayy` to copy a line to `a`, `"ap` to put it, or `"Ayy` to append. Use Ctrl-R then `a` to insert the register while typing. `"_d` and `"_c` leave the current yank intact.

Use `:clear-register a` to clear both text and any recorded macro in register `a`. Use `:clear-register "` for the unnamed yank, `:clear-register /` for the last search, or `:clear-register +` for the system clipboard. With no argument, `:clear-register` clears all of these.

Use `:set-register a some text` to put literal text in register `a`; uppercase `A` appends. Quotes and backslashes in the text are kept as typed. Use `"` for the unnamed register, `/` for the search pattern, or `+` for the system clipboard.

Pasting from a terminal that supports bracketed paste inserts the text as a unit, preserving tabs and indentation and using the buffer's line endings. Auto-pairs, auto-indent, and completion don't run on pasted text. In Normal mode, a paste goes after the cursor; in Visual mode, it replaces the selection.

Press `v` to select characters or `V` to select whole lines. Use motions to extend the selection, `o` to swap ends, `y` to yank, `d` to delete, `c` to change, and `p` or `P` to replace it from the unnamed register. `P` preserves the source register. Escape returns to Normal mode.

Press Ctrl-V for a rectangular selection. Use `o` to switch to the opposite corner or `O` to swap left and right corners. Yank or delete the rectangle, use `c` to change it, `r` to replace its cells, or `I` and `A` to type at its left or right edge. Paste a yanked block with `p` or `P`.

Press `.` to repeat the last change at the cursor. Type `qa` to start recording a macro in register `a`, `q` to stop, and `@a` to replay it. `@@` replays the last invoked register, `3@a` runs it three times, and `qA` appends to register `a`. A replay groups its edits into one undo step unless the macro invokes undo, redo, save, or an undo checkpoint.

Press `Q` to toggle an extra cursor at the current position, or select several lines and press `Q` to mark one on each line. Use `[C` and `]C` to jump between marks, `q=` to toggle relative movement at all cursors, Ctrl-L to clear the marks, and `gQ` to restore them. `i`, `a`, `I`, `A`, `x`, and supported `d` and `c` motions edit all marked positions and the primary cursor. Undo and redo apply to the whole edit at once.

To edit independent Visual ranges, select text with `v`, `V`, or a text object and press `gQ` in Visual mode to mark it. Move and repeat for as many ranges as you want. Leave the final range active and use `d`, `c`, `y`, `p`, `P`, or bracketed paste to operate on them all. For example, `viwgQwviwc` changes two words of different lengths; type the replacement once and press Escape. Overlapping ranges are edited once, and ranges that meet at the same insertion point after `c` share a cursor. Yanks collect text in document order separated by line breaks. One `u` undoes the edit across all ranges. Applied ranges become point cursors; Ctrl-L in Normal mode clears any remaining marks.

Use `:sort` to sort the contents of two or more independent Visual ranges while leaving the text between them in place. Use `-i` or `--insensitive` to ignore case, and `-r` or `--reverse` for descending order. To sort selected lines, split them into ranges with `gS` first. The cursors follow their text, and one `u` undoes the sort.

Press `[v` or `]v` in characterwise or linewise Visual mode to copy the active and marked ranges above or below. Copies are spaced by each range's height in document lines. Characterwise copies use the same display columns, skipping rows where an endpoint would land past the text or inside a tab or wide character. A count requests more copies, and the last copy of the active range becomes active.

Press `g;` in Visual mode to return to Normal mode with a point cursor at the active end of each range, including marked ranges. Existing point cursors are kept, coincident cursors become one, and the document is unchanged.

Press `g,` in Visual mode to keep only the active range. This drops marked ranges and secondary cursors while preserving the active span and its direction.

Press `g-` to drop the active range and activate the next marked range in document order. If the active range is last, the previous range becomes active. With no marked ranges, the selection stays as it is.

Press `gO` in Visual mode to swap the anchor and active end of the current selection and every marked range. Press `g:` to make every range face forward, with its active end at the later position. Both commands preserve the selected text. Use `o` to swap only the current selection.

In characterwise or linewise Visual mode, press `_` to trim leading and trailing whitespace from the active and marked ranges. The remaining text stays selected characterwise. Whitespace-only ranges drop out; if none remain, the editor returns to Normal mode. The document is unchanged.

Press `&` with independent single-line Visual ranges to align their starts in display columns. For example, select `=` signs with `gs`, then press `&` to align the first `=` on each line, then the second, and so on. Alignment adds spaces before the ranges, leaves point cursors on the aligned text, and undoes in one step.

Press `g&` to align selection heads instead: the end edge of a forward range and the start edge of a backward range. Tabs keep their original text. If tabs inside the ranges prevent the heads from reaching a common display column using padding, the command leaves the buffer unchanged.

`*` searches forward for the word under the cursor and `#` searches backward. After a word search or `/pattern`, use `zqn` to place a cursor at every match. For example, `*zqncw` starts replacing every occurrence of a word.

In Visual mode, press `z*` to set the search pattern from the selected text without moving. It treats regex characters literally and adds word boundaries where the selection starts or ends at a word edge. Use `:search-selection` to omit those boundaries. Marked ranges and individual block rows contribute alternative matches. Use `n` or `N` to navigate the matches, or leave Visual mode and press `zqn` to mark them.

Use `:search-word-bounded` to require word boundaries around the entire current search pattern, including each alternative. The command leaves the cursor and search direction in place; `n`, `N`, and `zqn` use the updated pattern.

In characterwise or linewise Visual mode, press `g` then Ctrl-N or Ctrl-P to add the next or previous search match as the active range. These commands use document order, wrap at the ends, and skip matches that overlap an existing range. The prior selection stays marked, and a count adds up to that many matches.

In Visual mode, press `gs`, enter a regex, and press Enter to turn matches inside the selection into independent Visual ranges. Press Enter on an empty prompt to reuse the last search. Characterwise and linewise selections allow multiline matches; block selections search each row's fully covered characters separately. Empty matches and matches that split a displayed character are skipped. The new ranges replace any previously marked ranges, and one `u` undoes a change across the matches.

Press `gK` in Visual mode, enter a regex, and press Enter to keep whole ranges that contain a match. If the active range doesn't match, the first matching marked range becomes active. A block stays selected if any row contains a match within its fully covered characters. If nothing matches, the selections stay as they are. Press Enter on an empty prompt to reuse the last search.

Press `g!` to do the inverse: drop whole ranges that contain a match. A block is dropped if any row contains a match within its fully covered characters. If the active range is dropped, the first remaining marked range becomes active. If every range matches, the selections stay as they are.

Press `g/` in Visual mode, enter a delimiter regex, and press Enter to select the nonempty pieces between matches. It splits the active selection and any marked ranges; in block mode it splits each selected row of the block separately. Delimiters stay in the document, and a zero-width match can split at a character boundary. Press Enter on an empty prompt to reuse the last search.

Press `gS` in characterwise or linewise Visual mode to split the selection and any marked ranges at line breaks. Each nonempty piece becomes an independent range, so commands like `c` and `d` edit the selected text while preserving the line endings and empty lines.

In characterwise or linewise Visual mode, press `gm` to select one span from the start of the first range to the end of the last, including any gaps. Press `gM` to merge only touching or overlapping ranges. With `gM`, unselected gaps keep ranges separate, and the merged range containing the active selection stays active.

In characterwise or linewise Visual mode, press `)` or `(` to activate the next or previous range in document order. A count moves by that many ranges, wrapping at either end. Press `[Q` or `]Q` to activate the first or last range directly. Each range keeps its span and direction.

With two or more independent Visual ranges, `g)` moves each range's contents to the next range in document order, wrapping at the end. `g(` moves contents in the opposite direction. A count rotates by that many positions. The rotation leaves point cursors at the moved text, and one `u` restores all the original contents.

Use `:s/old/new/` on the current line or `:%s/old/new/g` across the buffer. Pressing `:` in Visual mode fills in `'<,'>` so `s/old/new/g` runs on the selected lines. Substitution uses the same regex syntax as `/`; `\1` inserts a capture and `&` inserts the whole match. Add `g` for all matches on each line, `i` to ignore case, and `c` to confirm each match. At confirmation, use `y` to replace, `n` to skip, `a` to replace the rest, `l` to replace this match and stop, or `q` / Escape to stop. Accepted replacements undo together.

The default config path is `$XDG_CONFIG_HOME/parabola/config.toml`, or `~/.config/parabola/config.toml`. An example:

```toml
[editor]
insert-final-newline = false
leader = " "  # Default. Use "\\" for a backslash leader and Space to move right.
auto-indent = true  # Also enable indentation in plain-text buffers.
auto-pairs = false  # Set to true to auto-close brackets and quotes.
soft-wrap = false  # Set to true to wrap long lines in the terminal editor.
inlay-hints = false  # Set to true to display hints from capable language servers.

[keybindings]
files = "f"
pick-buffer = "b"
project-search = "/"
symbols = "s"
workspace-symbols = "S"
references = "r"
diagnostics = "d"
jumplist = "j"
command-palette = "?"
last-picker = "'"
file-explorer = "e"
file-explorer-here = "."
windows = "w"
workspace-diagnostics = "D"
hover = "k"
code-actions = "a"
changes = "g"
review = "R"
```

### Gutters, whitespace and status line

The default gutter shows Git marks when the buffer has changes. To choose which columns appear, set `gutters` in the existing `[editor]` table. This example also turns on indent guides, marks tabs and trailing spaces, and shows the file type and cursor position on the right.

```toml
[editor]
gutters = ["diagnostics", "line-numbers", "spacer", "diff"]
line-number = "relative"

[editor.indent-guides]
render = true
character = "│"
skip-levels = 0

[editor.whitespace.render]
space = "trailing"
tab = "all"
newline = "none"
nbsp = "all"

[editor.whitespace.characters]
space = "·"
tab = "→"
tabpad = " "
newline = "↵"
nbsp = "⍽"

[editor.statusline]
left = ["mode", "recording", "selections", "buffer", "file-base-name", "file-modification-indicator"]
center = ["diagnostics"]
right = ["file-type", "file-encoding", "file-line-ending", "separator", "position"]
```

Gutters appear in list order. An empty list hides all columns. `diagnostics` marks affected lines with `!`, `diff` reserves a cell for Git changes, and `spacer` inserts a blank column. Line numbers default to `absolute`. With `relative`, each pane shows its cursor's absolute line number and distances to other document lines. Wrapped continuations share the original line's number. Setting just `line-number` enables numbers, a spacer and a Git column.

Set `whitespace.render = "all"` or `"none"` under `[editor]` for all types, or configure each type as above. `"trailing"` marks spaces, tabs and nonbreaking spaces after the last non-whitespace character. Newline marks appear at actual line breaks when the row has room. Guides take precedence at the start of each full indent level. Each marker must fit in one terminal cell. Themes can style `ui.linenr`, `ui.linenr.selected`, `ui.virtual.indent-guide` and `ui.virtual.whitespace`.

Custom status lines also accept `file-name` for the full path, `total-line-numbers` and `position-percentage`. Omitted sections are empty. The center section hides when it would overlap either side.

### Keymaps

Use `[keys.normal]`, `[keys.insert]`, `[keys.visual]` and `[keys.review]` to customize keys by mode. The Visual table applies to characterwise, linewise, and blockwise selections. Existing bindings still work unless you override them.

```toml
[keys.normal]
"<C-s>" = ":w"
gh = "0"

[keys.insert]
jk = "<Esc>"

[keys.visual]
x = "y"

[keys.review]
J = "]f"
K = "[f"
"<F6>" = ":review-scope"
```

Values are built-in key sequences, Ex commands starting with `:`, or `false` to disable a binding. Use names such as `<Esc>`, `<CR>`, `<Left>`, `<F5>`, and `<Space>` for special keys. A mapped sequence uses the built-in meanings of its keys, so mappings do not expand recursively. A partial sequence waits up to half a second before resolving. In the example, `j` still types normally in Insert mode if you pause or follow it with a key other than `k`. Keymaps apply at editing-command boundaries; operator motions, leader-menu choices, prompts, and pickers keep their existing keys.

By default, Enter, `o`, and `O` carry over indentation in recognized languages. Python also indents multiline calls, collections, and suite headers, and aligns a closing delimiter typed on its own line. Set `auto-indent = false` to disable this.

Use `:wrap` or `:nowrap` to toggle soft wrap for the session. `gj` and `gk` move down and up by screen rows in the active pane; `j` and `k` always move by document lines. With soft wrap off, both pairs move by document lines.

Use `:reflow [width]` to hard-wrap the current line or selected lines at word boundaries, using 80 display columns by default. It refills paragraphs while preserving blank lines, indentation, comment leaders, and the buffer’s line endings. One `u` undoes the reflow.

In Normal and Visual mode, Ctrl-F and Ctrl-B move forward and backward by a full page of screen rows in the active pane. Ctrl-D and Ctrl-U move by half a page (rounded down, with a minimum of one row). A count multiplies the distance, and paging in Visual mode extends the selection.

Use `zt`, `zz`, and `zb` to scroll the active pane so the cursor's screen row is at the top, center, or bottom. These work in Normal and Visual mode, including on wrapped continuations. The cursor stays in place unless you give a line number, as in `20zz`.

Use `zm` to center the cursor horizontally in the active pane when soft wrap is off. It leaves the cursor and vertical scroll position in place.

Use `zj` and `zk` to scroll the active pane down or up by a screen row, including wrapped continuations. A count scrolls more rows. The cursor moves only if it would otherwise leave the pane, and Visual mode keeps the selection anchor.

Use `H`, `M`, and `L` to move the cursor to the top, middle, or bottom visible text row of the active pane. With soft wrap, these can land on a continuation of a document line. `H` and `L` take a count from the corresponding edge, and all three extend Visual selections.

## Git Changes

Run `:changes` or `Space g` in a Git checkout. To open there directly, run `parabola --changes .`. Parabola uses the `git` executable on `PATH` for repository status and baselines. The normal file picker still opens on a directory launch without `--changes`.

- Use `j`/`k` or the arrow keys to browse the changed files and preview their diffs. Ctrl-U/Ctrl-D scroll the preview. `S` means staged, `W` means unstaged, `?` means untracked, `!` means unmerged, and `*` means unsaved. The normal file picker shows these same badges.
- Press Enter to edit at the first hunk. The diff compares `HEAD` with your live buffer and updates as you type. The deleted lines and collapsed context are display rows; Vim motions and edits operate on the file itself, revealing context as needed. `⏎` marks a changed line without a final newline. Save with `:w`. Press F3 to return to the sidebar or Escape from the sidebar to close Changes.
- Use Tab in the sidebar or F4 in Changes to switch to the read-only staged diff against `HEAD`. Stage and commit with your usual Git tool.
- In the editor or editable diff, `:revert-hunk` restores the change under the cursor from HEAD in one buffer edit. Use `u` to undo or `:w` to save.
- Use `[c` and `]c` to jump between hunks, or `[G` and `]G` to go directly to the first and last hunk. These keys work in the editable diff and the normal editor. The normal editor marks additions, replacements, and deletions in the gutter.

## Code review

Press **Space R** to choose a feature branch and then its base, or pick a local snapshot. Type to filter, use the arrow keys to select, and press Enter to confirm each choice. You can pick local branches, remote-tracking branches and tags. To enter a commit ID directly, use a command.

```sh
parabola --review main...feature/auth .
```

A branch comparison reads committed Git objects, so you can review two other branches while your checkout contains local edits. Browsing and commenting leave the checkout and index untouched. Feedback stays local. Use `:changes` to edit the working tree directly.

| Command | Comparison |
| --- | --- |
| `:review` | Choose a branch comparison, working tree, staged or unstaged changes, or current branch with local edits |
| `:review main` | Review the current branch since its common ancestor with main |
| `:review feature/a...feature/b` | Review what feature/b introduced since its common ancestor with feature/a |
| `:review feature/a..feature/b` | Compare the two tips directly, including differences from changes unique to feature/a |
| `:review working` | Compare HEAD with the working tree, including staged changes, non-ignored untracked files and unsaved buffers |
| `:review staged` | Compare HEAD with the index |
| `:review unstaged` | Compare the index with the working tree, including untracked files and unsaved buffers |
| `:review main --working` | Compare the common ancestor of main and the current branch with the working tree |
| `:review-commits main..HEAD` | Pick one or more commits from a range to review together |
| `:review-commit HEAD~2` | Compare a single commit with its first parent, or an empty tree for a root commit |
| `:review-history` | Browse the focused file's history through renames |
| `:reviews` | Reopen a saved comparison |

Local reviews freeze the content when you open them. Press Ctrl-R to include later edits. In the commit picker, use Space or Tab to toggle commits and Enter to open the selection. With nothing marked, Enter opens the highlighted commit. Parabola replays the selected first-parent patches oldest first in a temporary Git index. If a patch depends on a skipped commit, include the dependency and try again. Press `q` to return to the commit picker.

The sidebar follows the cursor through a continuous diff. The file header stays visible while you scroll. At wider terminal sizes Review shows both sides together. In collapsed mode removed lines become markers. Press Enter on one to reveal its original text. Large files, binary content, symlinks and submodules have summary rows. Lockfiles and common generated files start folded. On Git versions that support reading attributes from a tree, Review also honors `linguist-generated` and `-linguist-generated` in the reviewed branch’s `.gitattributes`. Use `:generated` to toggle generated file folding.

| Keys | Action |
| --- | --- |
| `j` / `k`, Ctrl-D / Ctrl-U, `gg` / `G` | Move a row, half a screen, or to the beginning or end |
| Ctrl-F / Ctrl-B, Ctrl-E / Ctrl-Y | Move a full page or scroll by one row |
| `gt`, `gm`, `gb` | Position the current row at the top, middle or bottom. Also available as `:zt`, `:zz`, `:zb` |
| `42G`, `:42`, `:o42` | Jump to line 42 on the new side with either of the first two commands, or on the old side with the third |
| `[c` / `]c`, `[f` / `]f`, `[m` / `]m` | Previous / next hunk, file, or inline comment |
| `F`, `z`, `o` | Fuzzy-find a visible file, toggle single-file focus, or choose a review scope |
| `f`, F3, Ctrl-W `h` / `l` | Show or hide the sidebar, focus it, or switch sides |
| F4, F5, Ctrl-W `j` / `k` | Focus comments, focus commits, or cycle between panels |
| `Space`, Enter, `&`, `{` / `}` | Fold a file or directory, expand or collapse a gap, toggle full context, or adjust context |
| `t`, `T` | Cycle unified, split and collapsed layouts, or restore automatic layout |
| `w`, `W`, `B`, Left / Right | Toggle wrap, word highlighting or author names, or pan horizontally |
| `/`, `n` / `N` | Search visible code, headers and comments. Escape clears highlights and keeps the query for repeat searches |
| `p`, `X` | Include or exclude matching paths. Clear the prompt and press Enter to remove the filter |
| Ctrl-R in `/`, `p` or `X` | Switch between literal and regular expression matching |
| `H`, `A`, `a` | Hide reviewed files, show annotated files only, or toggle agent notes |
| `u`, `U` | Revert the current hunk, or undo a previous revert in this session |
| `r`, `R`, Tab / Shift-Tab | Toggle file or hunk progress, or jump between unreviewed files |
| `s`, `l`, `L` | Show the overview, comparison commits or file history |
| `gf` | Open matching local source with normal editing commands. If it differs, read the full snapshot instead |
| `?`, `q` | Show keys or return to the previous view |

Counts work with motions. Try `5j`, `2]c` or `3]f`. The shortcuts `;p`, `;e`, `;f`, `;s`, `;n` and `;c` open the file picker, toggle the sidebar, toggle focus, toggle the commit panel, toggle relative numbers and start a review comment. Use `?` then `/` to filter the shortcut list.

In single-file focus, scrolling, `gg`, `G`, search and hunk navigation stay inside the current file. Use `[f`, `]f`, the sidebar or `F` to change files. The commands `:review-files` and `:review-focus` also open the picker and toggle focus.

### Review panels and settings

In the **file tree** (F3), `o` expands all directories and `O` collapses them. Type `/` to find a path, use `n` or `N` to step through matches and press Enter to visit the file. The `i` and `e` prompts include or exclude paths by regular expression. Clear them with `I` and `E`. The additions and deletions in the status line reflect the visible paths.

The **comments** panel (F4) lists comments across files. Use `j` and `k` to select, Enter to jump, `e` to edit, `x` to resolve or reopen, `Y` to copy and `d` to request deletion. The **commits** panel (F5) accepts Space to mark commits and Enter to review the selection. Press the same function key again to return to the diff.

Set defaults in your Parabola configuration. The following values match a fresh installation.

```toml
[review]
single-file = false
show-comments = true
show-commits = false
show-reviewed = true
collapse-generated = true
relative-line-numbers = false
wrap = false
word-diff = true
minimal = false
vim-comments = true
include-untracked = true
use-ignore-file = true
comment-types = ["Note", "Issue", "Suggestion", "Question", "Praise"]
```

Within Review, `:set wrap`, `:set nowrap` and `:set wrap!` enable, disable and toggle wrapping. The same syntax works with `relativenumber`, `worddiff`, `comments`, `commits`, `reviewed`, `generated`, `minimal`, `vim`, `ignore` and `untracked`. Use `:theme` to preview themes, Enter to apply one and Escape to cancel.

Put Git-style patterns in `.tuicrignore` at the root of your checkout to skip paths in any comparison. For example, use `dist/*` followed by `!dist/README.md` on a separate line to keep the README visible. Refresh with Ctrl-R after editing the rules. Use `:set noignore` to show excluded paths and `:set nountracked` to hide untracked files. Excluded files stay out of progress totals and staging prompts. Their saved comments remain available in the comments panel and exports.

### Staging reviewed files

In `:review working`, `:review unstaged` or `:review main --working`, mark files with `r` and run `:stage` or `:review-stage`. Check the list and press `y` to stage **all changes in the listed files**, including reviewed paths hidden by search or progress filters. Escape cancels. Already staged and branch-only changes are skipped. The command checks the checkout, index and reviewed text before staging. Save unsaved buffers and refresh first. Use Git directly for non-text files and large files shown as summaries.

### Reverting hunks

Jump to a hunk with `]c` and press `u` or run `:review-revert-hunk`. Check the destination in the prompt. Press `y` to confirm or Escape to cancel. The other hunks stay intact.

- In a working-tree review, the revert writes the working file. If it has unsaved edits, the change stays in the buffer. Reverting a whole added file can delete it, and reverting a deletion recreates the file.
- In `:review unstaged`, the hunk returns to its staged version. Both revert and undo leave the index untouched.
- In `:review staged`, this unstages just the selected hunk. The working file and open buffers keep their edits.
- In a branch or single-commit review, the reviewed tip must be checked out and the file must match. The revert creates a local edit and opens a working-tree comparison. Press `q` to return to the committed comparison. Git history stays intact.

Press `U` or run `:review-undo` to reverse the last revert in the current local comparison, even if the file disappeared from the diff. Parabola keeps the last 30 reversions in memory and checks for newer edits before applying either action. Refresh with Ctrl-R if the snapshot is stale.

### Reviewing a branch in multiple passes

Marking a file complete advances to the next unreviewed file. Press `q` to return to editing and **Space R** to resume. Ctrl-R or `:review-refresh` reloads the branch tips. `:review-watch` toggles automatic refresh while Review is open. Watching follows branch tips, the index or working files according to the comparison. It pauses during comment entry, menus and selections. Switching branches stops a local watch.

Press `o` or run `:review-scope` to show the whole comparison, remaining unreviewed files or files with unresolved comments. On branch reviews you can also select commits or review changes since a checkpoint.

The first branch tip you review is the initial checkpoint. Run `:review-checkpoint` to move it to the tip currently on screen. After more commits arrive, `:review-since` refreshes the branch and compares that checkpoint directly with the latest tip. This catches reverts even when the file has disappeared from the full branch diff. The incremental comparison has its own comments and progress. Press `q` to return to the branch, then advance the checkpoint when ready.

### Comments and feedback

Press `c` on a code line or select a range with `v` and motion keys before pressing `c`. Use `C` for a file or `S` for the whole review. Tab and Shift-Tab cycle through the configured `comment-types`. New comments start with the first label. Saved comments keep their original labels when you change the list. Drafts start in Insert mode. Enter inserts a newline and Escape switches to Normal mode for Vim motions, edits and undo. Ctrl-S or `:w` saves the draft. Escape in Normal mode or `:q` discards it. The original path, side, revision and inclusive line range travel with the comment. From a matching unmodified local buffer, run `:review-note` to comment on the current line of the last comparison.

On the new side of a diff, press `I` on one line or select lines with `v` and press `s` to suggest a replacement. The draft starts in Normal mode with the original code. Edit it and save to attach the suggestion to the review. This leaves the source unchanged. Markdown exports include a suggestion block and JSON includes both original and replacement text.

Paste directly on a code line or range to start a comment. In a range, Enter starts a comment and `y` copies the source lines. Use `Y` to copy one comment. For plain text entry, run `:novim`. Enter then saves, Ctrl-J inserts a newline, and Escape cancels. Run `:set vim` to restore modal editing.

Press `@` to browse comments or run `:summary` for unresolved comments. On a comment, `e` edits, `d` asks for deletion and `x` resolves or reopens. Press `P` to preview Markdown or `y` to copy it to the editor host's clipboard. Use `:review-export notes.md` or `:review-export notes.json` to create a new file. Exports include filtered and resolved comments. Outdated comments retain their original revision.

List saved reviews or print their feedback directly from the terminal. Use the target shown by `--list-reviews`. Both commands accept `--json`. They read the last saved snapshot without refreshing revisions, so you can still export a branch comparison after deleting the branch.

```sh
parabola --list-reviews .
parabola --review main...feature/auth --stdout .
parabola --review unstaged --stdout --json .
```

Short commands inside Review include `:e` to reload, `:w` to save progress, `:wq` to save and return to the editor, `:sessions` for saved reviews, `:clip` to copy Markdown and `:file PATH` to export to a new file. `:clearc` asks before clearing comments. `:clear` asks before clearing comments and progress together.

Reviews are saved under `$XDG_STATE_HOME/parabola/reviews` (default `~/.local/state/parabola/reviews`), separated by checkout and comparison. Local snapshots also keep separate records per branch. Progress survives for files whose paths, modes and content still match. A changed or removed file's notes become outdated. If two sessions change the same review, the later save reports a conflict. Export that session's feedback before leaving.

## Themes

Set `theme` at the top level of `config.toml`, before any TOML table:

```toml
theme = "dark"
```

Use `:themes` to browse bundled and custom themes in a searchable picker with a live syntax-highlighted code preview. Type to filter, use Up/Down or Ctrl-P/Ctrl-N to preview the colors, press Enter to apply the selected theme for the current session, or Escape to restore the active theme. The active theme is marked in the list. The picker is also available in the command palette (`Space ?`).

Use `:theme <name>` or `:colorscheme <name>` to switch directly for the current session, and `:theme` to show the active theme. For example, `:theme pinkmare` switches to Pinkmare.

Parabola ships these themes:

| Family | Theme names |
| --- | --- |
| Parabola | `default` (terminal colors with ANSI syntax highlighting), `dark`, `light` |
| Catppuccin | `catppuccin_mocha`, `catppuccin_macchiato`, `catppuccin_frappe`, `catppuccin_latte` |
| Gruvbox | `gruvbox`, `gruvbox_light` |
| Rosé Pine | `rose_pine`, `rose_pine_dawn` |
| Solarized | `solarized_dark`, `solarized_light` |
| GitHub | `github_dark`, `github_light` |
| Other dark themes | `nord`, `dracula`, `tokyonight`, `kanagawa`, `onedark`, `monokai`, `night_owl`, `dark_plus`, `pinkmare` |

The community themes use palettes from [Helix's bundled themes](https://github.com/helix-editor/helix/tree/master/runtime/themes) and [Matsuuu's Pinkmare](https://github.com/Matsuuu/pinkmare), adapted to Parabola's syntax and interface scopes. Each theme file links to its palette source.

Put custom themes in the `themes/` directory next to `config.toml`. Custom themes take precedence over bundled themes with the same name, except for the reserved names `default`, `dark`, and `light`. Bundled themes inherit their bundled parents. With `--config`, use the `themes/` directory next to that file. For example, save this as `themes/twilight.toml` and run `:theme twilight`:

```toml
inherits = "dark"

"keyword" = { fg = "lavender", modifiers = ["bold"] }
"comment" = "#a6b0c0"
"ui.selection" = { bg = "#354766" }
"ui.statusline.insert" = { fg = "default", bg = "#305044" }

[palette]
lavender = "#c4a7e7"
```

A style can be a foreground color or a table with `fg`, `bg`, and `modifiers`. Colors can be `#rrggbb`, ANSI names such as `cyan` and `light-blue`, `default` for the terminal's foreground or background, or names from `[palette]`. Modifiers are `bold`, `dim`, `italic`, `underlined`, `reversed`, and `blink`, where supported by the terminal. Hex colors use direct color when curses and the terminal support it and are approximated otherwise. Monochrome terminals use the default theme's emphasis.

Themes inherit `default` unless they specify another parent. A child can replace individual styles or override palette entries used by inherited styles. Scopes are quoted TOML keys; lookup falls back from `function.method` to `function` if the more specific key is absent.

| Area | Scopes |
| --- | --- |
| Syntax and Markdown | `comment`, `keyword`, `string`, `constant.numeric`, `function`, `type`, and the other syntax scopes in the [default theme](src/parabola/themes/default.toml) |
| Editor | `ui.background`, `ui.text`, `ui.virtual`, `ui.selection` (or `ui.selection.primary`), `ui.cursor.secondary`, `diagnostic` |
| Status and command lines | `ui.statusline` with optional `.normal`, `.insert`, or `.select` variants; `ui.command` with optional `.prompt` or `.status` variants |
| Pickers, menus, and documentation | `ui.picker`, `ui.picker.prompt`, `ui.picker.selected`, `ui.picker.preview`, `ui.picker.preview.current`, `ui.picker.preview.label`, `ui.picker.hint`; `ui.menu`, `ui.menu.item`, `ui.menu.selected`; `ui.popup`, `ui.popup.info`, `ui.popup.info.title`, `ui.popup.info.active` |
| Git changes | `diff.insert`, `diff.replace`, `diff.delete`, `diff.fold` |

## Language features

Python, Rust, Markdown, YAML, TOML, JSON, XML, and HTML have built-in Tree-sitter highlighting. Python uses bundled ty for type checking and code intelligence and Ruff for lint diagnostics, fixes, and formatting. Rust, Markdown, YAML, TOML, and JSON discover `rust-analyzer`, `marksman`, `yaml-language-server`, `taplo`, and `vscode-json-language-server` on `PATH`.

These additional built-in grammars support live highlighting, syntax-node selection, comment navigation and indentation. Parabola discovers their language servers on `PATH`.

| Language IDs | File examples | Default server |
| --- | --- | --- |
| `javascript`, `jsx`, `typescript`, `tsx` | `.js`, `.mjs`, `.cjs`, `.jsx`, `.ts`, `.mts`, `.cts`, `.tsx` | `typescript-language-server` |
| `css` | `.css` | `vscode-css-language-server` |
| `go` | `.go` | `gopls` |
| `bash` | `.sh`, `.bash`, `.bashrc` | `bash-language-server` |
| `c`, `cpp` | `.c`, `.h`, `.cpp`, `.cc`, `.hpp` | `clangd` |
| `java` | `.java` | `jdtls` |
| `lua` | `.lua` | `lua-language-server` |
| `ruby` | `.rb`, `Gemfile`, `Rakefile` | `ruby-lsp` |
| `php` | `.php`, `.phtml` | `intelephense` |

For project-specific defaults, put `.parabola/languages.toml` in the navigation root. Parabola reads this file at startup and applies it to files within that root. For example, to treat headers as C++ and use tabs for indentation:

```toml
[language.cpp]
extensions = ["h"]
filenames = ["WidgetImpl"]
tab-width = 4
indent-style = "tabs"
comment-token = "//"
servers = ["clangd"]
```

Use one table per built-in language. Extensions are case-insensitive and override built-in associations. Exact filenames take priority. Tab widths and space indentation levels accept 1–16. The buffer's `:indent-style` setting overrides the project default. Project server lists can reorder or narrow the servers enabled for that language in the user configuration, including `servers = []` to disable them. Define executable commands in the user configuration.

Use `:tree-sitter-highlight-name` to see the theme scope Parabola uses for the syntax highlight under the cursor. It reads the live parse, including unsaved edits.

Use `:tree-sitter-scopes` to see the enclosing syntax nodes under the cursor, from the root to the innermost node. It also uses the live parse.

Use `:tree-sitter-layers` to see the root language and any injected languages under the cursor, such as `python, regex` inside a Python regex pattern.

Use `:tree-sitter-subtree` (`:ts-subtree`) to inspect the smallest syntax subtree spanning the cursor or active Visual selection. The popup includes field names and punctuation from the live parse. Scroll with Ctrl-U or Ctrl-D and close it with Escape.

In XML and HTML buffers, use `[x` and `]x` to move to the previous or next element's opening tag, including nested and self-closing elements. Counts skip elements in document order. In Visual mode these motions extend the selection from its anchor. They use the live parse, including unsaved edits.

Use `ix` for the contents between paired tags and `ax` for the whole element, including its tags. A count selects an enclosing element. For example, `cix` changes the contents while leaving the tags in place, and `dax` removes the entire element, including a self-closing tag.

Python highlighting uses [Helix's highlighter and queries](src/parabola/queries/helix/README.md). It distinguishes built-ins, parameters, types, and decorators, highlights expressions inside f-strings, and recognizes comment tags and regular expressions in supported `re` calls.

Language servers stay running per workspace and receive edits from hidden buffers. Python can use a nearer `pyproject.toml` than the navigation root. To run Ruff on save, opt into either `format-on-save = true` or `fix-on-save = true` under `[language.python]`. Both default to off; when both are enabled, safe fixes run before formatting.

Symbol and reference pickers use the active language server. Type a name to query the workspace symbol picker. References exclude the declaration, and previews show unsaved text when the target is already open.

Use `Space h` or `:select-references` in Normal or Visual mode to select the current symbol's occurrences in the active buffer using language-server document highlights. The occurrence under the cursor becomes the active Visual range when present. The others become marked ranges, so a Visual edit can change them all in one undo step.

Put the cursor on a symbol and run `:rename new_name` to preview the language server's edits across the workspace. Use Up/Down to review the edits, Enter to apply them all, or Escape to cancel. Affected files become modified buffers, including files that weren't open. Each affected buffer gets one undo step. Use `:wa` when you're ready to write the changes to disk.

Diagnostics underline the affected text and show their message when the cursor is on it. In the diagnostics picker, Enter jumps to the selected problem and Ctrl-F opens its code actions. Browse the edit previews and press Enter to apply an action or Escape to cancel.

Use `:yank-diagnostic` to copy the diagnostic messages under the cursor or overlapping the active Visual range to the system clipboard. Pass a register name, as in `:yank-diagnostic a`, to store the messages there instead.

The workspace diagnostics picker includes ty errors in unopened files and current diagnostics from open buffers, including Ruff diagnostics on unsaved text. It follows the active language workspace, which can be narrower than the navigation root. Reopen the picker to request a fresh workspace check.

Hover documentation and signature help render Markdown with syntax-highlighted code. Scroll hover with Ctrl-U/Ctrl-D, and use Alt-P/Alt-N to cycle through language-server responses or signature overloads. Signature help opens automatically while typing a call and highlights the active parameter.

In Insert mode, completions appear near the cursor as you type. Use Up/Down or Ctrl-P/Ctrl-N to select an item, then Enter or Tab to accept it. Ctrl-N requests suggestions on demand and Ctrl-E dismisses the popup. Enter and Tab keep their normal Insert-mode behavior until you select a suggestion.

When a completion inserts a snippet, Tab and Shift-Tab move between numbered placeholders in Insert mode. Type or paste to replace the selected default; repeated placeholders update together. Choice placeholders start with their first option, which you can replace. The last Tab moves to the snippet's final cursor position and restores ordinary Tab behavior. Escape leaves Insert mode and ends placeholder navigation. One `u` undoes the insert, including placeholder changes and any additional edits supplied by the completion.

TextMate-style transforms can format snippet variables and mirrored placeholders using regex captures, case changes, and conditional text. For example, `${1/(.+)/${1:/upcase}/}` displays an uppercase copy of placeholder 1 and updates as you edit it. Transformed copies are skipped when tabbing between placeholders.

Use `gd`, `gD`, `gy`, or `gi` to jump to a definition, declaration, type definition, or implementation when a language server supports the request. The corresponding commands are `:definition`, `:declaration`, `:type-definition`, and `:implementation`. Use `[d` / `]d` for the previous or next diagnostic, or `[D` / `]D` for the first or last one.

Set `[editor] inlay-hints = true` in `config.toml`, or run `:inlay-hints` to toggle them for the session. A capable language server can supply inline type and parameter labels. Hints are display-only: they may shift or wrap text on screen, but they do not change cursor coordinates, selections, copied text, or saved files. Themes can style `ui.virtual.inlay-hint` and its `.type` and `.parameter` scopes.

Use `:servers` to see available servers, `:complete` to list completions, `:fix` to list fixes on the cursor line, and `:format` to format the buffer. Press `=` in a Visual selection to format just that range when the server supports range formatting. Select an offered item with `:pick N`. An alternative Python server can replace ty while retaining Ruff:

```toml
[language.python]
servers = ["jedi", "ruff"]

[language-server.jedi]
command = ["jedi-language-server"]
```

## Headless mode

The default TUI uses the editor library in-process. To use separate processes:

```sh
uv run parabola --listen /path/to/parabola.sock notes.txt
uv run parabola --connect /path/to/parabola.sock
```

The headless instance accepts one controlling UI at a time. Other local connections can read and annotate the active review while the UI remains attached. Disconnecting leaves the editing session running. Its local API uses standard MessagePack-RPC request and response arrays on a Unix-domain socket. Version 1 supports:

| Method | Arguments | Result |
| --- | --- | --- |
| `parabola.info` | `[]` | `{"version": 1}` |
| `parabola.view` | `[top, height]`, `[top, height, changes_top]` or `[top, height, changes_top, width]` | Document lines and render state for the requested viewport |
| `parabola.panes` | `[]` | Active window ID, split layout, window/buffer pairs, and overlay state |
| `parabola.pane_view` | `[window, top, height]` | Document render state for a specific window |
| `parabola.key` | `[key]`, `[key, [height, width]]`, `[key, [height, width], cursor_row]`, or `[key, [height, width], cursor_row, left]` | `{"closed": boolean}` after handling a key such as `w`, `<Esc>`, or `<CR>` |
| `parabola.paste` | `[text]` | `{"closed": boolean}` after inserting a literal paste (up to 1,048,576 code points) |
| `parabola.review` | `[]` | Active comparison target, base and head identifiers, files, reviewed marks and comments |
| `parabola.review_comment` | `[{base, head, path, text, side?, start?, end?, type?}]` | Add an agent comment and return its ID |
| `parabola.review_resolve` | `[{base, head, id, resolved}]` | Update a comment's resolved flag and return its ID |

For review requests copy both revision IDs from `parabola.review`. Treat them as opaque strings because local snapshots and commit selections use synthetic IDs. Use the listed path even for a renamed file and choose `old` or `new` (default) with `side`. Review line numbers are **one-based and inclusive**. Omit both line fields for a file comment. A stale comparison or invalid location returns an error.

Rows and document columns are zero-based. View columns and highlight ranges count Unicode code points. If highlight ranges overlap, the first matching range takes precedence. When Visual mode is active, `parabola.view` also returns `selection`: an anchor, a `linewise` flag, and per-visible-row half-open spans (or `null` for an unselected row). For characterwise and linewise selections a span may include a position past the text to indicate a selected line ending. When `blockwise` is `true`, the spans are in display cells instead, and a `null` end means through that row's end of line. Clients pull view state to display changes.

Both document views include `display` with resolved gutter, numbering, whitespace, guide and status-line settings. They also include `indent_width`, `encoding`, `line_ending` and `final_newline`. Markers are overlays and line numbers use document rows. The Git Changes view has its own diff gutter.

For screen-row and page motions, pass the document area's full height (1–500) and width in terminal cells, including any pane separators and gutters. Without these dimensions, `gj` and `gk` use document lines, and the page keys don't move.

For `zj`, `zk`, `H`, `M`, `L`, and `gW`, also pass `cursor_row`, the cursor's zero-based screen row relative to the active pane. For `gW`, pass `left` if the pane is horizontally scrolled; it is the zero-based display-cell offset of the pane's text area.

`viewport_alignment` is `null` or the latest alignment request for the pane and buffer: `{sequence, placement, cursor}`. Apply each new sequence once, using the request's document cursor coordinates and the pane's display geometry. `placement` is `top`, `center`, `bottom`, `keep-row` (preserve the cursor's previous screen row when paging), `horizontal-center`, or a zero-based screen row number.

`marked_selections` contains the secondary Visual ranges as a list of half-open spans for each visible row, in code-point columns. It is empty when the window has no marked ranges.

`inlay_hints` contains virtual labels by visible row, as `[column, text, kind]` entries; `column` is a document code-point column, `text` includes server-requested padding, and `kind` is `type`, `parameter`, or an empty string. The labels are separate from `lines` and do not change any document coordinates.

`word_jump_labels` contains `[column, letter]` overlays by visible row during `gW`. Draw each letter in place of the grapheme at that code-point column without changing its display width. The list is empty when no jump is pending.

`extra_cursors` lists visible marked positions in document coordinates, including the primary position when marked. `cursor_count` counts all marks, and `follow` indicates whether relative Normal-mode motions are mirrored.

`buffer` is the current buffer number. `buffers` lists the open buffers as `{number, path, dirty}` entries; numbers stay stable until the buffer is closed. Buffer commands work through `parabola.key` just as they do in the TUI.

`parabola.panes` returns `{active, layout, panes, overlay}`. A layout is either a window ID or `[axis, first, second]`, where `horizontal` places the first child above the second and `vertical` places it to the left. `panes` contains `[window, buffer]` pairs. `overlay` is true when a picker, Review or Changes occupies the terminal workspace. `parabola.view` continues to report the focused window.

When Review is open, `parabola.panes` sets `review` to true. Pass the terminal width to `parabola.view` for responsive layout. The `review` object includes the comparison, layout, file labels, visible rows, cursor, focused side, status and any open menu or draft. Each code row carries `old` and `new` cells where available. A cell includes the original line number, text, syntax highlights and emphasis ranges.

When Changes is open, `changes` includes sidebar `labels`, `selected`, `focus`, `staged`, and the diff `rows`. Diff rows use display coordinates: `top` is the first returned display row and `cursor_row` is relative to it. Editable rows have a zero-based document `line`; deleted and folded rows have none. `changes_top` scrolls the editable projection without changing the document viewport. In the normal editor, `git_marks` holds gutter markers for visible document rows when a comparison is available.

`theme` contains the active `name` and a `styles` map of scope names to style tables with palette references resolved. [Highlight scope aliases](src/parabola/theme.py) map span names such as `number` to theme scopes such as `constant.numeric`. Attached TUIs use the server's active theme, including session changes made through `parabola.key`. While the theme picker is open, `picker.preview_theme` contains the resolved preview theme (or `null` when no valid theme is selected), and `picker.preview_spans` contains highlight ranges for the code sample when available. These affect display until the picker closes; only Enter changes the active `theme`.

## Development

```sh
uv run pytest
uv run python tests/record_fixtures.py --nvim /path/to/nvim-0.13.0
cargo clippy --locked -- -D warnings
```

The checked-in JSON cases run without Neovim. The base suite covers Parabola's own cases and the original Vimlet sample. A separate suite imports 286 additional cases from [Vimlet 0.2.1](https://github.com/codersauce/vimlet/blob/v0.2.1/tests/conformance.json), covering supported commands without repeating base scenarios. Each imported case keeps its one-based upstream index. See the [Vimlet license notice](tests/fixtures/VIMLET-LICENSE).

To reproduce the import, save the linked upstream JSON locally and run:

```sh
uv run python tests/import_vimlet.py /path/to/conformance.json
uv run python tests/record_fixtures.py --suite vimlet --nvim /path/to/nvim-0.13.0
```

The importer checks the upstream file's SHA-256. The recorder uses [Neovim v0.13.0](https://github.com/neovim/neovim/releases/tag/v0.13.0) for the base, Vimlet, and native multicursor suites. Run it without `--suite` to verify all three, or use `--suite multicursor` to verify just the multicursor cases. Pass `--write` to regenerate expectations.

The recorder checks text, UTF-8 byte cursor offset, mode, unnamed register, and the active Visual anchor, plus the marked positions and follow mode in multicursor cases. The [build pin](tests/fixtures/neovim-pin.json) records the source commit and release archive checksums.

[CI](.github/workflows/ci.yml) runs lint, tests, and a clean wheel-install smoke test on macOS and Linux with Python 3.12 and 3.13.

See the [implementation plan](docs/implementation-plan.md) and [ADRs](docs/adr/) for scope and design decisions.
