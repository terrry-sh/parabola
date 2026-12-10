# Helix syntax highlighting

The `.scm` files in this directory come from [Helix revision `ffcec2e`](https://github.com/helix-editor/helix/tree/ffcec2edeb996a0169ca50e5d3e707cf1a1fb4b4/runtime/queries): `python/highlights.scm`, `python/injections.scm`, `python/locals.scm`, and `comment/highlights.scm`. Only trailing whitespace was removed. These files are distributed under the [Mozilla Public License 2.0](LICENSE-MPL-2.0).

The native extension uses Helix's [tree-house 0.4.0](https://crates.io/api/v1/crates/tree-house/0.4.0/download) and [tree-house-bindings 0.3.2](https://crates.io/api/v1/crates/tree-house-bindings/0.3.2/download), also under the MPL 2.0. The links provide the source for the versions included in the extension. See [additional licenses](LICENSE-GRAMMARS.txt) for the bundled Tree-sitter library and grammars.

The documentation renderer uses the same Markdown parser as Helix, [pulldown-cmark](https://crates.io/crates/pulldown-cmark). See [Markdown dependency licenses](LICENSE-MARKDOWN.txt).
