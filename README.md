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
| `Space d` | `:diagnostics` | Browse problems in the current file |
| `Space D` | `:workspace-diagnostics` | Browse problems in the active language workspace |
| `Space k` | `:hover` | Show type information and documentation under the cursor |
| `Space a` | `:code-actions` | Preview and apply code actions at the cursor or for a Visual selection |
| `Space g` | `:changes` | Review and edit Git changes |

Type to filter, use Up/Down or Ctrl-P/Ctrl-N to preview, and press Enter to open or Escape to cancel. Project discovery honors nested `.gitignore` rules. Ctrl-D toggles dotfiles; Ctrl-R toggles regex search in the project search picker. Search defaults to literal text and uses unsaved in-project buffers in place of their disk contents. No `rg`, `fd`, or `fzf` installation is required.

Pass several paths to open a session with multiple buffers. Use `:edit <path>` to open another file, `:ls` to list buffers, `:bn` / `:bp` to cycle, `:b N` to select by number, and `:b#` to return to the previous buffer. Switching preserves unsaved text, undo history, and cursor positions. `:w` writes the current buffer, `:wa` writes all modified buffers, and `:wqa` writes them and quits. `:q` refuses to discard unsaved changes in any buffer; `:q!` explicitly discards them. `:bd` closes the current buffer, and `:bd!` discards its edits. To name an unnamed buffer, use `:w <new-path>`.

Clean buffers reload when their files change on disk, with fresh undo history. Ordinary saves refuse to overwrite external edits or recreate a deleted file. Use `:e!` to take the disk version or `:w!` to keep the buffer version. If the file is missing, its text stays visible.

Use `h`, `j`, `k`, `l` or arrows to move; `w`, `b`, and `e` to move by word; and `gg` / `G` to jump. Insert text with `i`, `a`, or `o`, then press Escape. Try `dw` to delete a word, `yy` and `p` to copy and paste a line, `/` and `n` to search, and `u` / Ctrl-R to undo and redo. Use `:w` to save, `:q` to quit, or `:wq` for both. `:q!` discards unsaved edits.

In Normal mode, Ctrl-O (or `:jump-back`) goes to an older jump, and Ctrl-I (or Tab) goes to a newer one. Both keys accept a count. The session jump list includes `gg` / `G`, searches, file opens, and symbol, reference, and definition jumps.

Use `f`/`F` to find a character on the current line or `t`/`T` to stop next to it. Repeat the find with `;` or reverse it with `,`. Use `iw` or `aw` with a command such as `ciw`, `daw`, or `viw` to select the inner word or the word with adjacent whitespace. `iW` and `aW` treat punctuation as part of the same nonblank word.

Press `v` to select characters or `V` to select whole lines. Use motions to extend the selection, `o` to swap ends, `y` to yank, `d` to delete, `c` to change, and `p` or `P` to replace it from the unnamed register. `P` preserves the source register. Escape returns to Normal mode.

Press Ctrl-V for a rectangular selection. Use `o` to switch to the opposite corner or `O` to swap left and right corners. Yank or delete the rectangle, use `c` to change it, `r` to replace its cells, or `I` and `A` to type at its left or right edge. Paste a yanked block with `p` or `P`.

Press `.` to repeat the last change at the cursor. Type `qa` to start recording a macro in register `a`, `q` to stop, and `@a` to replay it. `@@` replays the last invoked register, `3@a` runs it three times, and `qA` appends to register `a`. A replay groups its edits into one undo step unless the macro itself invokes undo, redo, or save.

Press `Q` to toggle an extra cursor at the current position, or select several lines and press `Q` to mark one on each line. Use `[C` and `]C` to jump between marks, `q=` to toggle relative movement at all cursors, Ctrl-L to clear the marks, and `gQ` to restore them. `i`, `a`, `I`, `A`, `x`, and supported `d` and `c` motions edit all marked positions and the primary cursor. Undo and redo apply to the whole edit at once.

`*` searches forward for the word under the cursor and `#` searches backward. After a word search or `/pattern`, use `zqn` to place a cursor at every match. For example, `*zqncw` starts replacing every occurrence of a word.

The default config path is `$XDG_CONFIG_HOME/parabola/config.toml`, or `~/.config/parabola/config.toml`. An example:

```toml
[editor]
insert-final-newline = false
leader = " "  # Default. Use "\\" for a backslash leader and Space to move right.

[keybindings]
files = "f"
pick-buffer = "b"
project-search = "/"
symbols = "s"
workspace-symbols = "S"
references = "r"
diagnostics = "d"
workspace-diagnostics = "D"
hover = "k"
code-actions = "a"
changes = "g"
```

## Git Changes

Run `:changes` or `Space g` in a Git checkout. To open there directly, run `parabola --changes .`. Parabola uses the `git` executable on `PATH` for repository status and baselines. The normal file picker still opens on a directory launch without `--changes`.

- Use `j`/`k` or the arrow keys to browse the changed files and preview their diffs. Ctrl-U/Ctrl-D scroll the preview. `S` means staged, `W` means unstaged, `?` means untracked, `!` means unmerged, and `*` means unsaved. The normal file picker shows these same badges.
- Press Enter to edit at the first hunk. The diff compares `HEAD` with your live buffer and updates as you type. The deleted lines and collapsed context are display rows; Vim motions and edits operate on the file itself, revealing context as needed. `⏎` marks a changed line without a final newline. Save with `:w`. Press F3 to return to the sidebar or Escape from the sidebar to close Changes.
- Use Tab in the sidebar or F4 in Changes to switch to the read-only staged diff against `HEAD`. Stage and commit with your usual Git tool.
- Use `[c` and `]c` to jump between hunks in the editable diff or in the normal editor. The normal editor marks additions, replacements, and deletions in the gutter.

## Themes

Set `theme` at the top level of `config.toml`, before any TOML table:

```toml
theme = "dark"
```

Parabola ships `default` (the terminal's normal colors with ANSI syntax highlighting), `dark`, and `light`. Use `:theme <name>` or `:colorscheme <name>` to switch for the current session, and `:theme` to show the active theme.

Put custom themes in the `themes/` directory next to `config.toml`. With `--config`, use the `themes/` directory next to that file. For example, save this as `themes/twilight.toml` and run `:theme twilight`:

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

Python, Rust, Markdown, YAML, TOML, and JSON have built-in Tree-sitter highlighting. Python uses bundled ty for type checking and code intelligence and Ruff for lint diagnostics, fixes, and formatting. The other built-in languages discover `rust-analyzer`, `marksman`, `yaml-language-server`, `taplo`, and `vscode-json-language-server` on `PATH`.

Python highlighting uses [Helix's highlighter and queries](src/parabola/queries/helix/README.md). It distinguishes built-ins, parameters, types, and decorators, highlights expressions inside f-strings, and recognizes comment tags and regular expressions in supported `re` calls.

Language servers stay running per workspace and receive edits from hidden buffers. Python can use a nearer `pyproject.toml` than the navigation root. To run Ruff on save, opt into either `format-on-save = true` or `fix-on-save = true` under `[language.python]`. Both default to off; when both are enabled, safe fixes run before formatting.

Symbol and reference pickers use the active language server. Type a name to query the workspace symbol picker. References exclude the declaration, and previews show unsaved text when the target is already open.

Put the cursor on a symbol and run `:rename new_name` to preview the language server's edits across the workspace. Use Up/Down to review the edits, Enter to apply them all, or Escape to cancel. Affected files become modified buffers, including files that weren't open. Each affected buffer gets one undo step. Use `:wa` when you're ready to write the changes to disk.

Diagnostics underline the affected text and show their message when the cursor is on it. In the diagnostics picker, Enter jumps to the selected problem and Ctrl-F opens its code actions. Browse the edit previews and press Enter to apply an action or Escape to cancel.

The workspace diagnostics picker includes ty errors in unopened files and current diagnostics from open buffers, including Ruff diagnostics on unsaved text. It follows the active language workspace, which can be narrower than the navigation root. Reopen the picker to request a fresh workspace check.

Hover documentation and signature help render Markdown with syntax-highlighted code. Scroll hover with Ctrl-U/Ctrl-D, and use Alt-P/Alt-N to cycle through language-server responses or signature overloads. Signature help opens automatically while typing a call and highlights the active parameter.

In Insert mode, completions appear near the cursor as you type. Use Up/Down or Ctrl-P/Ctrl-N to select an item, then Enter or Tab to accept it. Ctrl-N requests suggestions on demand and Ctrl-E dismisses the popup. Enter and Tab keep their normal Insert-mode behavior until you select a suggestion.

Use `:servers` to see available servers, `:complete` to list completions, `:definition` to jump, `:fix` to list fixes on the cursor line, and `:format` to format. Select an offered item with `:pick N`. An alternative Python server can replace ty while retaining Ruff:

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

The headless instance accepts one UI connection at a time. Disconnecting leaves the editing session running. Its local API uses standard MessagePack-RPC request and response arrays on a Unix-domain socket. Version 1 supports:

| Method | Arguments | Result |
| --- | --- | --- |
| `parabola.info` | `[]` | `{"version": 1}` |
| `parabola.view` | `[top, height]` or `[top, height, changes_top]` | Document lines and render state for the requested viewport |
| `parabola.key` | `[key]` | `{"closed": boolean}` after handling a key such as `w`, `<Esc>`, or `<CR>` |

Rows and document columns are zero-based. View columns and highlight ranges count Unicode code points. If highlight ranges overlap, the first matching range takes precedence. When Visual mode is active, `parabola.view` also returns `selection`: an anchor, a `linewise` flag, and per-visible-row half-open spans (or `null` for an unselected row). For characterwise and linewise selections a span may include a position past the text to indicate a selected line ending. When `blockwise` is `true`, the spans are in display cells instead, and a `null` end means through that row's end of line. Clients pull view state to display changes.

`extra_cursors` lists visible marked positions in document coordinates, including the primary position when marked. `cursor_count` counts all marks, and `follow` indicates whether relative Normal-mode motions are mirrored.

`buffer` is the current buffer number. `buffers` lists the open buffers as `{number, path, dirty}` entries; numbers stay stable until the buffer is closed. Buffer commands work through `parabola.key` just as they do in the TUI.

When Changes is open, `changes` includes sidebar `labels`, `selected`, `focus`, `staged`, and the diff `rows`. Diff rows use display coordinates: `top` is the first returned display row and `cursor_row` is relative to it. Editable rows have a zero-based document `line`; deleted and folded rows have none. `changes_top` scrolls the editable projection without changing the document viewport. In the normal editor, `git_marks` holds gutter markers for visible document rows when a comparison is available.

`theme` contains the active `name` and a `styles` map of scope names to style tables with palette references resolved. [Highlight scope aliases](src/parabola/theme.py) map span names such as `number` to theme scopes such as `constant.numeric`. Attached TUIs use the server's active theme, including session changes made through `parabola.key`.

## Development

```sh
uv run pytest
uv run python tests/record_fixtures.py --nvim /path/to/nvim-0.12.7
cargo clippy --locked -- -D warnings
```

The checked-in JSON cases run without Neovim. The base suite covers Parabola's own cases and the original Vimlet sample. A separate suite imports 286 additional cases from [Vimlet 0.2.1](https://github.com/codersauce/vimlet/blob/v0.2.1/tests/conformance.json), covering supported commands without repeating base scenarios. Each imported case keeps its one-based upstream index. See the [Vimlet license notice](tests/fixtures/VIMLET-LICENSE).

To reproduce the import, save the linked upstream JSON locally and run:

```sh
uv run python tests/import_vimlet.py /path/to/conformance.json
uv run python tests/record_fixtures.py --suite vimlet --nvim /path/to/nvim-0.12.7
```

The importer checks the upstream file's SHA-256. The recorder independently checks expected text, UTF-8 byte cursor offset, mode, unnamed register, and active Visual anchor against Neovim. Pass `--write` to regenerate expectations. The suite covers characterwise, linewise, and blockwise Visual mode, word text objects, dot repeat, and macros for implemented commands.

Multicursor expectations use Neovim `v0.13.0-dev-2253+g9ac77ca701`. Verify them separately:

```sh
uv run python tests/record_fixtures.py --suite multicursor --nvim /path/to/pinned/nvim
```

The [build pin](tests/fixtures/neovim-multicursor-pin.json) records the source commit and release archive checksums. The nightly tag moves; use an archive matching the pin, or build from the pinned commit in a Neovim checkout with its Git history. To verify both references together, pass the stable executable to `--nvim` and the development executable to `--nvim-multicursor`.

[CI](.github/workflows/ci.yml) runs lint, tests, and a clean wheel-install smoke test on macOS and Linux with Python 3.12 and 3.13.

See the [implementation plan](docs/implementation-plan.md) and [ADRs](docs/adr/) for scope and design decisions.
