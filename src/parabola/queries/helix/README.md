# Helix syntax queries

The `.scm` files in this directory come from [Helix revision `ffcec2e`](https://github.com/helix-editor/helix/tree/ffcec2edeb996a0169ca50e5d3e707cf1a1fb4b4/runtime/queries): `python/highlights.scm`, `python/injections.scm`, `python/locals.scm`, `python/textobjects.scm`, and `comment/highlights.scm`. Only trailing whitespace was removed. These files are distributed under the [Mozilla Public License 2.0](LICENSE-MPL-2.0).

`rust-textobjects.scm` is based on the Rust function, class, parameter, test, comment, and entry patterns in `rust/textobjects.scm` at that same revision. It also captures bodyless function signatures and unit structs, groups leading attributes with type declarations and impl blocks, and anchors the test attribute to the following function and its intervening attributes or comments. It is distributed under the same license.

`xml-textobjects.scm` and `html-textobjects.scm` use the `@xml-element.around` patterns from the corresponding Helix queries. They capture paired tags so the inner object includes everything between them, including whitespace. The XML query uses node names from the packaged Tree-sitter XML grammar. These files use the same license.

The native extension uses Helix's [tree-house 0.4.0](https://crates.io/api/v1/crates/tree-house/0.4.0/download) and [tree-house-bindings 0.3.2](https://crates.io/api/v1/crates/tree-house-bindings/0.3.2/download), also under the MPL 2.0. The links provide the source for the versions included in the extension. See [additional licenses](LICENSE-GRAMMARS.txt) for the bundled Tree-sitter library and grammars.

The documentation renderer uses the same Markdown parser as Helix, [pulldown-cmark](https://crates.io/crates/pulldown-cmark). See [Markdown dependency licenses](LICENSE-MARKDOWN.txt).
