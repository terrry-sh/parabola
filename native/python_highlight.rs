use std::fmt::Display;
use std::sync::LazyLock;
use std::time::Duration;

use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use ropey::Rope;
use tree_house::highlighter::{Highlight, Highlighter};
use tree_house::{InjectionLanguageMarker, Language, LanguageConfig, LanguageLoader, Syntax};
use tree_house_bindings::{Grammar, InputEdit, Point};

const PYTHON: Language = Language(0);
const COMMENT: Language = Language(1);
const REGEX: Language = Language(2);
const PARSE_TIMEOUT: Duration = Duration::from_millis(100);

// Map Helix's hierarchical capture names onto the styles exposed by Parabola.
const STYLES: &[(&str, &str)] = &[
    ("comment", "comment"),
    ("string", "string"),
    ("operator", "operator"),
    ("keyword", "keyword"),
    ("constant", "literal"),
    ("constant.numeric", "number"),
    ("constant.character.escape", "escape"),
    ("number", "number"),
    ("escape", "escape"),
    ("character", "literal"),
    ("property", "member"),
    ("punctuation", "punctuation"),
    ("punctuation.special", "interpolation"),
    ("function", "function"),
    ("function.builtin", "builtin"),
    ("function.method", "method"),
    ("constructor", "type"),
    ("type", "type"),
    ("type.builtin", "type"),
    ("decorator", "decorator"),
    ("namespace", "namespace"),
    ("variable", "variable"),
    ("variable.parameter", "parameter"),
    ("variable.other.member", "member"),
    ("variable.builtin", "builtin"),
    ("label", "parameter"),
    ("ui.text", "comment"),
    ("hint", "annotation"),
    ("info", "annotation"),
    ("warning", "annotation"),
    ("error", "annotation"),
    ("tag", "annotation"),
    ("markup.link.url", "annotation"),
];

static CONFIG: LazyLock<Result<PythonLanguages, String>> = LazyLock::new(|| {
    let python = language(
        Grammar::try_from(tree_sitter_python::LANGUAGE),
        concat!(
            include_str!("../src/parabola/queries/helix/python-highlights.scm"),
            "\n",
            include_str!("python-highlights.scm"),
        ),
        include_str!("../src/parabola/queries/helix/python-injections.scm"),
        include_str!("../src/parabola/queries/helix/python-locals.scm"),
    )?;
    let comment = language(
        Grammar::try_from(tree_sitter_comment::LANGUAGE),
        include_str!("../src/parabola/queries/helix/comment-highlights.scm"),
        "",
        "",
    )?;
    let regex = language(
        Grammar::try_from(tree_sitter_regex::LANGUAGE),
        tree_sitter_regex::HIGHLIGHTS_QUERY,
        "",
        "",
    )?;
    Ok(PythonLanguages([python, comment, regex]))
});

fn language(
    grammar: Result<Grammar, impl Display>,
    highlights: &str,
    injections: &str,
    locals: &str,
) -> Result<LanguageConfig, String> {
    let grammar = grammar.map_err(|error| error.to_string())?;
    let config = LanguageConfig::new(grammar, highlights, injections, locals)
        .map_err(|error| error.to_string())?;
    config.configure(|mut scope| {
        loop {
            if let Some(index) = STYLES.iter().position(|(name, _)| *name == scope) {
                return Some(Highlight::new(index as u32));
            }
            scope = scope.rsplit_once('.')?.0;
        }
    });
    Ok(config)
}

struct PythonLanguages([LanguageConfig; 3]);

impl LanguageLoader for PythonLanguages {
    fn language_for_marker(&self, marker: InjectionLanguageMarker) -> Option<Language> {
        match marker {
            InjectionLanguageMarker::Name("comment") => Some(COMMENT),
            InjectionLanguageMarker::Name("regex") => Some(REGEX),
            _ => None,
        }
    }

    fn get_config(&self, language: Language) -> Option<&LanguageConfig> {
        self.0.get(language.idx())
    }
}

fn config() -> PyResult<&'static PythonLanguages> {
    CONFIG
        .as_ref()
        .map_err(|error| PyRuntimeError::new_err(error.clone()))
}

pub fn byte_point(rope: &Rope, offset: usize) -> (u32, Point) {
    let row = rope.char_to_line(offset);
    let byte = rope.char_to_byte(offset);
    (
        byte as u32,
        Point {
            row: row as u32,
            col: (byte - rope.line_to_byte(row)) as u32,
        },
    )
}

pub fn update(syntax: &mut Syntax, rope: &Rope, edit: InputEdit) -> Result<(), tree_house::Error> {
    let Ok(loader) = CONFIG.as_ref() else {
        return Err(tree_house::Error::NoRootConfig);
    };
    syntax.update(rope.slice(..), PARSE_TIMEOUT, &[edit], loader)
}

pub type Spans = Vec<Vec<(usize, usize, &'static str)>>;

pub fn visible(
    syntax: &mut Option<Result<Syntax, tree_house::Error>>,
    rope: &Rope,
    top: usize,
    end: usize,
) -> PyResult<Spans> {
    let loader = config()?;
    let syntax =
        syntax.get_or_insert_with(|| Syntax::new(rope.slice(..), PYTHON, PARSE_TIMEOUT, loader));
    let mut spans = vec![Vec::new(); end - top];
    let Ok(syntax) = syntax else {
        return Ok(spans);
    };
    let start_byte = rope.line_to_byte(top);
    let end_byte = rope.line_to_byte(end);
    if start_byte == end_byte {
        return Ok(spans);
    }
    let mut highlighter = Highlighter::new(
        syntax,
        rope.slice(..),
        loader,
        start_byte as u32..end_byte as u32,
    );
    let mut offset = start_byte;
    while offset < end_byte {
        let boundary = (highlighter.next_event_offset() as usize).min(end_byte);
        if boundary <= offset {
            highlighter.advance();
            continue;
        }
        if let Some(style) = highlighter.active_highlights().next_back() {
            let first = rope.byte_to_line(offset);
            let last = rope.byte_to_line(boundary - 1);
            let start_char = rope.byte_to_char(offset);
            let end_char = rope.byte_to_char(boundary);
            for row in first..=last {
                let line = rope.line(row);
                let line_start = rope.line_to_char(row);
                let mut line_length = line.len_chars();
                if line.get_char(line_length.saturating_sub(1)) == Some('\n') {
                    line_length -= 1;
                    if line.get_char(line_length.saturating_sub(1)) == Some('\r') {
                        line_length -= 1;
                    }
                }
                let start = start_char.saturating_sub(line_start);
                let stop = (end_char - line_start).min(line_length);
                if start < stop {
                    spans[row - top].push((start, stop, STYLES[style.idx()].1));
                }
            }
        }
        offset = boundary;
    }
    Ok(spans)
}
