# Parabola implementation plan

Parabola starts as a single-process terminal editor for macOS and Linux. Its editing style comes from Neovim, and its document model follows Helix. The [ADRs](adr/) record why those boundaries exist; the [glossary](../GLOSSARY.md) defines the terms used here.

## 1. Prove the editing core

1. Expose Ropey to Python through a small PyO3 binding, packaged with maturin. Start with line and slice reads, range edits, and byte/character/line conversion. Exercise those operations on a large file and on text with tabs, combining characters, wide characters, and CRLF. Keep the Python API if measurements or integration show that more document operations belong in Rust.
2. Build a Python document and transaction model. Following [Helix's transaction](https://github.com/helix-editor/helix/blob/master/helix-core/src/transaction.rs) and [position](https://github.com/helix-editor/helix/blob/master/helix-core/src/position.rs) conventions, use zero-based Ropey character offsets and half-open edit ranges. Account for graphemes and terminal cell widths separately from storage offsets. Convert positions at integration boundaries: UTF-8 byte columns for Neovim, the negotiated encoding for LSP. The pinned reference determines the visible behavior of supported Vim motions.
3. Seed language-independent JSON fixtures from [Vimlet's 393-case corpus](https://github.com/codersauce/vimlet/blob/v0.2.1/tests/conformance.json). Select cases within the MVP scope, record expectations using the [pinned Neovim release](adr/0002-neovim-editing-reference.md), and use [upstream functional tests](https://github.com/neovim/neovim/tree/master/test/functional/editor) to find gaps. Record initial text and state, keys, and expected text, mode, and cursor; add register or undo assertions where relevant. Pin the test options and wait for Neovim to finish processing the keys before recording results. Run the checked-in fixtures directly against Parabola; use Neovim over stdio RPC to regenerate or verify expectations.
4. Evaluate [Vimlet 0.2.1](https://github.com/codersauce/vimlet/tree/v0.2.1) using counts, operator-plus-motion sequences such as `dw` and `cw`, yank and paste, and Insert-mode undo. Adopt it only if it can interpret input while Python owns the document and undo grouping, with a small adapter and no second authoritative buffer. Otherwise implement the same slice in Python and keep the fixtures.

**Engine decision:** Use the Python input engine for the MVP. Vimlet's upstream trace matched 22 of the 25 selected cases against the pinned reference; `gg`, `G`, and Insert-mode redo differed in cursor position. For this slice it is simpler to keep modal dispatch in Python than to adapt Vimlet's host operations and document-version acknowledgments across the Python/Rust boundary.

**Done when:** A headless Python entry point runs representative fixtures through the same input and edit path the TUI will use, and the results support a decision on Vimlet.

## 2. Ship the single-file TUI

| Workflow | MVP scope |
| --- | --- |
| Open | Open one UTF-8 file from the command line. |
| Navigate | Normal mode, counts, basic directional, line and word motions. |
| Edit | Insert mode and `<Esc>`; `i`, `a`, `o`, `x`; delete, change and yank with common motions; `p`; undo and redo. |
| Find | `/` to search and `n` to repeat the search. |
| Finish | `:w` to write and `:q` to quit; protect unsaved edits from accidental quit. |

Keep file conventions close to Helix: detect LF or CRLF for new lines in an existing document, default new documents to LF on the initial platforms, and use Helix's [`insert-final-newline`](https://docs.helix-editor.com/master/editor.html) default on write, configurable through TOML. Check these file behaviors separately from the Neovim editing fixtures.

**Done when:** On macOS and Linux, a user can launch the TUI with a file, move and search, edit and undo, save, and quit. The TUI uses in-process library calls.

**Editing follow-ups:** The core supports characterwise, linewise, and blockwise Visual mode, dot repeat, and recording and playing named-register macros. Blockwise selections use display columns and support rectangular edits, registers, and repeat. Native multicursor supports cursor placement and navigation, relative motion following, simultaneous Insert, delete and change commands, and grouped undo. The same pinned Neovim release verifies base editing and multicursor. The terminal and headless view expose selections, extra cursors, and recording state.

## 3. Ship built-in language support

- Bundle syntax grammars and queries, file detection, and editing defaults for Python, Rust, Markdown, YAML, TOML, and JSON. Use [Helix's language definitions](https://github.com/helix-editor/helix/blob/master/languages.toml) as a reference.
- Surface completion, diagnostics, and navigation where the configured language server supports them. Discover externally installed servers for Rust, Markdown, YAML, TOML, and JSON and report when one is unavailable.
- Provide ty for Python type checking and code intelligence, and Ruff for lint diagnostics, fixes, and formatting. Ship TOML configuration for using alternative Python servers without enabling competing providers by default.

**Done when:** All six file types highlight after installation. Python gets its default LSP features without a separate server setup, and the other five can use their configured servers without editor plugins.

## 4. Add the headless adapter with the first external client

Use Parabola's own methods and events over MessagePack-RPC on a local Unix-domain socket. Reuse the same editor core and design the wire API against an actual client's input, view, and lifecycle needs.

**Done when:** A separate client can attach to a headless process, send input, display edits, and save through the same editor core the TUI uses.

## Next rounds

| Round | Deliverable | Verification |
| --- | --- | --- |
| Editing | Add `f`/`F` and `t`/`T`, repeat them with `;` and `,`, and support `iw`, `aw`, `iW`, and `aW` with operators and characterwise Visual mode. | Compare movement, register contents, change, and undo against the pinned Neovim release. |
| Search and multicursor | Search for the word under the cursor with `*`/`#`. Add `zqn` to mark matches from the current search for simultaneous editing. | Compare word search, match placement, and grouped undo against the pinned Neovim release. |
| Delivery | Run checks on macOS and Linux and smoke-test the built wheel in a clean Python environment. | Run pytest and lint, build and install the wheel, and check the installed CLI and native extension before pushing. |
| Multi-file editing | Open and switch buffers without losing edits, cursor state, or undo history. Protect hidden changes on quit and keep cross-file definition jumps in the same session. | Exercise switching, save failures, quit protection, and cross-file navigation through the editor, TUI, and headless entry points. |

## 5. Make the terminal a Python daily driver

- Give each session a fixed navigation root. Open the file picker on directory launch. Provide file, buffer, and project search pickers with shared keys and non-mutating previews. Use Space as the default Normal-mode leader and show the configured picker bindings when it is pressed.
- Walk the project in Python with Git ignore rules, hiding dotfiles by default. Search literal text by default with a regex toggle, and search unsaved in-scope buffers in place of their disk contents. Debounce content search and discard results from obsolete queries.
- Keep ty and Ruff running per language workspace and synchronize hidden buffers. Give ty the project's configuration and Python environment. Make Ruff formatting and fixes on save separate TOML opt-ins.
- Reload clean buffers after external edits, preserving the view position where possible. Reject ordinary writes on conflict, and use `:e!` or `:w!` to resolve conflicts explicitly. A reload starts a fresh undo history; a deleted file stays visible.

**Done when:** In a Python project, you can find files and text, jump to a definition, switch between unsaved buffers, and save safely in the terminal.

## 6. Ship semantic navigation and rename

- Provide current-file and workspace symbol pickers, and a references picker that excludes the declaration. Preview unsaved text and discard obsolete replies.
- Use a session jump list for searches, `gg` / `G`, file opens, and semantic navigation. Support counted Ctrl-O and Ctrl-I in Normal mode, and verify jump behavior against pinned Neovim.
- Preview and confirm a symbol rename across the active language workspace. Apply it as one undoable transaction per affected buffer; use the normal save commands to write the changes.

**Done when:** With bundled ty, a Python project can navigate between symbols and usages, revisit jumps in both directions, and review and apply a rename covering both unsaved and unopened files.

## 7. Review Python diagnostics across the workspace

- Add a workspace diagnostics picker that combines project-wide reports from ty with live diagnostics from open buffers. Preview and jump to errors in unopened files without opening them merely to inspect the result.
- Bound results to the active language workspace, keep unsaved buffers authoritative, and cancel pending checks when the picker closes.

**Done when:** From one Python file, you can find an error in an unopened workspace file, preview it, jump there, and return with the jump list.

## 8. Close ten Helix gaps for Python and Rust

Ship in the order below. Use Helix's [language configuration](https://docs.helix-editor.com/master/languages.html), [commands](https://docs.helix-editor.com/master/commands.html), and [completion UI](https://github.com/helix-editor/helix/blob/master/helix-term/src/ui/completion.rs) as behavior references. Keep Parabola's existing keys and opt-in save actions.

### First: make large projects and everyday edits work

1. **Share rust-analyzer across a Cargo workspace.** Resolve member crates to their owning workspace instead of starting at each nearest `Cargo.toml`. Keep standalone and excluded crates independent. Support explicit root boundaries for nested projects, preserving Python's nearest `pyproject.toml` default.
   **Done when:** Two member crates share one server and cross-crate navigation works. An excluded crate and two independent Python packages each get their own roots.
2. **Resolve completion details and auto-imports on demand.** Request `completionItem/resolve` from the originating server when supported. Show documentation for the highlighted item and include deferred import edits even on immediate acceptance.
   **Done when:** Selecting a Rust type or Python name supplied with a deferred import inserts both edits exactly once. One undo removes both, and late replies cannot change a newer selection.
3. **Restart or stop language servers in place.** Add `:lsp-restart` and `:lsp-stop`, defaulting to the current file's servers with an optional server name. Show stopped and failed states in `:servers`.
   **Done when:** Restarting ty leaves Ruff running, resends unsaved text from visible and hidden buffers, and clears obsolete diagnostics. A stopped server stays stopped until restarted.
4. **Format on save across languages.** Generalize `format-on-save` to Rust and other languages. Let a user-configured stdin/stdout formatter override LSP formatting for whole files, with the buffer path available as an argument. Keep Ruff's safe fixes before formatting.
   **Done when:** A Rust file formats through rust-analyzer or a configured `rustfmt` invocation. Python runs each enabled step once. A formatter failure leaves the buffer and disk intact and reports the error.

### Next: configure providers and finish refactors

5. **Pass settings to language servers.** Support nested user settings at initialization and answer `workspace/configuration` by requested section. Merge overrides with built-in defaults, including ty's workspace diagnostics.
   **Done when:** A user can enable Clippy checks in rust-analyzer and configure Ruff line length. Verify the values received by each server and that ty still reports unopened-file errors.
6. **Choose providers per feature.** Add Helix-style `only-features` and `except-features` to server entries alongside existing name-only lists. Apply filters before requesting or merging results, including pushed diagnostics.
   **Done when:** An alternate Python server can provide completion while ty handles navigation and Ruff handles formatting and fixes. Excluded providers contribute no duplicate results.
7. **Preview and apply deferred, multi-file code actions.** Resolve actions that arrive without edits via `codeAction/resolve`. Reuse rename's workspace edit validation and per-buffer undo for text changes. Show every affected file in `Space a` before applying.
   **Done when:** A two-file refactor updates an unsaved buffer and an unopened file as modified buffers. Cancelling or changing either target after preview applies nothing. Unsupported file operations are reported rather than partly applied.
8. **Run language-server workspace commands.** Add `:lsp-workspace-command` with a picker of advertised commands labeled by server. Route command-only code actions through the same execution path. Handle `workspace/applyEdit` with the validation from feature 7.
   **Done when:** A command runs once on the selected server. A requested edit can be reviewed and accepted or declined, and the server receives the correct result. Commands requiring unavailable arguments explain what is missing.

### Then: navigate offline and debug locally

9. **Fall back to Tree-sitter symbols.** Use syntax queries for `Space s` and `Space S` when no symbol provider is ready. Reuse project ignore rules, live buffer contents, picker previews, and jump history. Make workspace scans cancellable.
   **Done when:** With servers disabled, find a decorated Python method and a Rust `impl` method across files, including an unsaved rename. Previewing leaves the buffer list alone; Ctrl-O returns after a jump.
10. **Start a local debug session.** Implement the first [Helix-style debugger](https://docs.helix-editor.com/master/keymap.html#space-mode) workflow over the Debug Adapter Protocol. Use user-defined launch templates for `debugpy` and `lldb-dap`. Start with a Python script or an already-built Rust binary, breakpoints, continue, step over, stack frames, locals, and stop.
    **Done when:** In each language, stop at a breakpoint, inspect a local, step, and end the session without losing edits. Missing adapters produce an actionable message.

**Verification:** Use deterministic server or adapter fixtures for delayed replies, failures, and cancellation. Exercise shared editor behavior through both terminal and headless views. Smoke-test with bundled ty/Ruff and a two-crate Cargo workspace using rust-analyzer; run debugger checks when the adapters are installed.

GUI work, broad Vim parity, large-file performance, and a dedicated references panel are later work.
