use std::fmt::Display;
use std::sync::LazyLock;
use std::time::Duration;

use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use ropey::Rope;
use tree_house::highlighter::{Highlight, Highlighter};
use tree_house::text_object::{CapturedNode, TextObjectQuery};
use tree_house::{InjectionLanguageMarker, Language, LanguageConfig, LanguageLoader, Syntax};
use tree_house_bindings::{Grammar, InactiveQueryCursor, InputEdit, Node, Point, Query};

const PYTHON: Language = Language(0);
const COMMENT: Language = Language(1);
const REGEX: Language = Language(2);
const LANGUAGE_NAMES: [&str; 3] = ["python", "comment", "regex"];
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

static TEXT_OBJECTS: LazyLock<Result<TextObjectQuery, String>> = LazyLock::new(|| {
    let loader = CONFIG.as_ref().map_err(Clone::clone)?;
    let query = Query::new(
        loader.0[PYTHON.idx()].grammar,
        include_str!("../src/parabola/queries/helix/python-textobjects.scm"),
        |_, _| Err("Unsupported text-object predicate".into()),
    )
    .map_err(|error| error.to_string())?;
    Ok(TextObjectQuery { query })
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
pub type CharRange = (usize, usize);
pub type SubtreeNode = (usize, Option<String>, String, bool);

fn parsed<'a>(
    syntax: &'a mut Option<Result<Syntax, tree_house::Error>>,
    rope: &Rope,
) -> PyResult<Option<&'a Syntax>> {
    let loader = config()?;
    Ok(syntax
        .get_or_insert_with(|| Syntax::new(rope.slice(..), PYTHON, PARSE_TIMEOUT, loader))
        .as_ref()
        .ok())
}

pub fn text_objects(
    syntax: &mut Option<Result<Syntax, tree_house::Error>>,
    rope: &Rope,
    capture: &str,
) -> PyResult<Vec<CharRange>> {
    let Some(syntax) = parsed(syntax, rope)? else {
        return Ok(Vec::new());
    };
    let query = TEXT_OBJECTS
        .as_ref()
        .map_err(|error| PyRuntimeError::new_err(error.clone()))?;
    let root = syntax.tree().root_node();
    let Some(nodes) = query.capture_nodes(
        capture,
        root,
        rope.slice(..),
        InactiveQueryCursor::new(0..u32::MAX, u32::MAX),
    ) else {
        return Ok(Vec::new());
    };
    let mut ranges = Vec::new();
    for captured in nodes {
        let decorated = match &captured {
            CapturedNode::Single(node)
                if matches!(capture, "function.around" | "class.around" | "test.around") =>
            {
                node.parent()
                    .filter(|parent| parent.kind() == "decorated_definition")
            }
            _ => None,
        };
        let (start, end) = decorated.map_or_else(
            || (captured.start_byte(), captured.end_byte()),
            |node| (node.start_byte() as usize, node.end_byte() as usize),
        );
        if start < end {
            ranges.push((rope.byte_to_char(start), rope.byte_to_char(end)));
        }
    }
    ranges.sort_unstable();
    ranges.dedup();
    Ok(ranges)
}

fn named_node(syntax: &Syntax, start: u32, end: u32) -> Node<'_> {
    let root = syntax.tree().root_node();
    root.named_descendant_for_byte_range(start, end)
        .unwrap_or(root)
}

pub fn scopes(
    syntax: &mut Option<Result<Syntax, tree_house::Error>>,
    rope: &Rope,
    offset: usize,
) -> PyResult<Vec<String>> {
    let Some(syntax) = parsed(syntax, rope)? else {
        return Ok(Vec::new());
    };
    let byte = rope.char_to_byte(offset) as u32;
    let node = syntax
        .tree()
        .root_node()
        .descendant_for_byte_range(byte, byte);
    let mut scopes: Vec<_> = std::iter::successors(node, Node::parent)
        .map(|node| node.kind().to_owned())
        .collect();
    scopes.reverse();
    Ok(scopes)
}

pub fn layers(
    syntax: &mut Option<Result<Syntax, tree_house::Error>>,
    rope: &Rope,
    offset: usize,
) -> PyResult<Vec<&'static str>> {
    let Some(syntax) = parsed(syntax, rope)? else {
        return Ok(Vec::new());
    };
    let byte = rope.char_to_byte(offset) as u32;
    Ok(syntax
        .layers_for_byte_range(byte, byte)
        .map(|layer| LANGUAGE_NAMES[syntax.layer(layer).language.idx()])
        .collect())
}

pub fn subtree(
    syntax: &mut Option<Result<Syntax, tree_house::Error>>,
    rope: &Rope,
    start: usize,
    end: usize,
) -> PyResult<Vec<SubtreeNode>> {
    let Some(syntax) = parsed(syntax, rope)? else {
        return Ok(Vec::new());
    };
    let start = rope.char_to_byte(start) as u32;
    let end = rope.char_to_byte(end) as u32;
    let Some(node) = syntax.descendant_for_byte_range(start, end) else {
        return Ok(Vec::new());
    };
    let mut cursor = node.walk();
    let mut depth = 0;
    let mut nodes = Vec::new();
    loop {
        let node = cursor.node();
        nodes.push((
            depth,
            cursor.field_name().map(str::to_owned),
            node.kind().to_owned(),
            node.is_named(),
        ));
        if cursor.goto_first_child() {
            depth += 1;
            continue;
        }
        while depth > 0 && !cursor.goto_next_sibling() {
            cursor.goto_parent();
            depth -= 1;
        }
        if depth == 0 {
            return Ok(nodes);
        }
    }
}

pub fn named_children(
    syntax: &mut Option<Result<Syntax, tree_house::Error>>,
    rope: &Rope,
    start: usize,
    end: usize,
    siblings: bool,
) -> PyResult<Vec<CharRange>> {
    let Some(syntax) = parsed(syntax, rope)? else {
        return Ok(Vec::new());
    };
    let start = rope.char_to_byte(start) as u32;
    let end = rope.char_to_byte(end) as u32;
    let node = if siblings {
        // Punctuation belongs to the same sibling group as the named nodes.
        let root = syntax.tree().root_node();
        let node = root.descendant_for_byte_range(start, end).unwrap_or(root);
        let Some(parent) = std::iter::successors(node.parent(), Node::parent)
            .find(|parent| parent.child_count() > 1)
        else {
            return Ok(Vec::new());
        };
        parent
    } else {
        named_node(syntax, start, end)
    };
    Ok(node
        .children()
        .filter(|child| child.is_named() && child.start_byte() < child.end_byte())
        .map(|child| {
            (
                rope.byte_to_char(child.start_byte() as usize),
                rope.byte_to_char(child.end_byte() as usize),
            )
        })
        .collect())
}

pub fn enclosing_nodes(
    syntax: &mut Option<Result<Syntax, tree_house::Error>>,
    rope: &Rope,
    start: usize,
    end: usize,
) -> PyResult<Vec<CharRange>> {
    let Some(syntax) = parsed(syntax, rope)? else {
        return Ok(Vec::new());
    };
    let node = named_node(
        syntax,
        rope.char_to_byte(start) as u32,
        rope.char_to_byte(end) as u32,
    );
    Ok(std::iter::successors(Some(node), Node::parent)
        .filter(|node| node.is_named() && node.start_byte() < node.end_byte())
        .map(|node| {
            (
                rope.byte_to_char(node.start_byte() as usize),
                rope.byte_to_char(node.end_byte() as usize),
            )
        })
        .collect())
}

fn named_sibling<'tree>(node: Node<'tree>, action: &str) -> Option<Node<'tree>> {
    let sibling_of: fn(&Node<'tree>) -> Option<Node<'tree>> = match action {
        "previous" => Node::prev_named_sibling,
        "next" => Node::next_named_sibling,
        _ => return None,
    };
    std::iter::successors(Some(node), Node::parent).find_map(|ancestor| {
        std::iter::successors(sibling_of(&ancestor), sibling_of)
            .find(|sibling| sibling.start_byte() < sibling.end_byte())
    })
}

pub fn named_selection(
    syntax: &mut Option<Result<Syntax, tree_house::Error>>,
    rope: &Rope,
    start: usize,
    end: usize,
    action: &str,
) -> PyResult<Option<CharRange>> {
    let Some(syntax) = parsed(syntax, rope)? else {
        return Ok(None);
    };
    let start = rope.char_to_byte(start) as u32;
    let end = rope.char_to_byte(end) as u32;
    let mut node = named_node(syntax, start, end);
    if action == "expand" {
        while node.start_byte() == start && node.end_byte() == end {
            let Some(parent) = node.parent() else {
                return Ok(None);
            };
            node = parent;
        }
    } else {
        let Some(sibling) = named_sibling(node, action) else {
            return Ok(None);
        };
        node = sibling;
    }
    Ok(Some((
        rope.byte_to_char(node.start_byte() as usize),
        rope.byte_to_char(node.end_byte() as usize),
    )))
}

pub fn visible(
    syntax: &mut Option<Result<Syntax, tree_house::Error>>,
    rope: &Rope,
    top: usize,
    end: usize,
) -> PyResult<Spans> {
    let loader = config()?;
    let mut spans = vec![Vec::new(); end - top];
    let Some(syntax) = parsed(syntax, rope)? else {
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
