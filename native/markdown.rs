use pulldown_cmark::{CodeBlockKind, Event, Options, Parser, Tag, TagEnd};
use pyo3::prelude::*;

type Line = Vec<(String, &'static str)>;
type Block = (Option<String>, Vec<Line>);

#[derive(Default)]
struct Markdown {
    blocks: Vec<Block>,
    lines: Vec<Line>,
    styles: Vec<&'static str>,
    code: Option<String>,
    lists: Vec<Option<u64>>,
    quotes: usize,
}

impl Markdown {
    fn newline(&mut self) {
        self.lines.push(Vec::new());
    }

    fn gap(&mut self) {
        if self.lines.last().is_some_and(|line| !line.is_empty()) {
            self.newline();
        }
        if self
            .lines
            .iter()
            .rev()
            .nth(1)
            .is_some_and(|line| !line.is_empty())
        {
            self.newline();
        }
    }

    fn write(&mut self, text: &str, style: &'static str) {
        if self.lines.is_empty() {
            self.newline();
        }
        for (index, text) in text.split('\n').enumerate() {
            if index > 0 {
                self.newline();
            }
            if !text.is_empty() {
                let line = self.lines.last_mut().unwrap();
                if line.is_empty() && self.quotes > 0 && self.code.is_none() {
                    line.push(("│ ".repeat(self.quotes), "quote"));
                }
                line.push((text.to_owned(), style));
            }
        }
    }

    fn finish_block(&mut self) {
        while self.lines.last().is_some_and(Vec::is_empty) {
            self.lines.pop();
        }
        if !self.lines.is_empty() {
            self.blocks
                .push((self.code.take(), std::mem::take(&mut self.lines)));
        }
    }

    fn item(&mut self) {
        if self.lines.last().is_some_and(|line| !line.is_empty()) {
            self.newline();
        }
        let indent = "  ".repeat(self.lists.len().saturating_sub(1));
        let prefix = match self.lists.last_mut().and_then(Option::as_mut) {
            Some(number) => {
                let prefix = format!("{number}. ");
                *number = number.saturating_add(1);
                prefix
            }
            None => "• ".to_owned(),
        };
        self.write(&(indent + &prefix), "quote");
    }

    fn event(&mut self, event: Event<'_>) {
        match event {
            Event::Start(Tag::CodeBlock(kind)) => {
                self.finish_block();
                self.code = Some(match kind {
                    CodeBlockKind::Fenced(info) => {
                        info.split_whitespace().next().unwrap_or("").to_lowercase()
                    }
                    CodeBlockKind::Indented => String::new(),
                });
            }
            Event::End(TagEnd::CodeBlock) => {
                self.finish_block();
                self.code = None;
            }
            Event::Start(Tag::Heading { .. }) => self.styles.push("heading"),
            Event::Start(Tag::Emphasis) => self.styles.push("emphasis"),
            Event::Start(Tag::Strong) => self.styles.push("strong"),
            Event::Start(Tag::Strikethrough) => self.styles.push("strike"),
            Event::Start(Tag::Link { .. } | Tag::Image { .. }) => self.styles.push("link"),
            Event::End(
                TagEnd::Emphasis
                | TagEnd::Strong
                | TagEnd::Strikethrough
                | TagEnd::Link
                | TagEnd::Image,
            ) => {
                self.styles.pop();
            }
            Event::End(TagEnd::Heading(_)) => {
                self.styles.pop();
                self.gap();
            }
            Event::Start(Tag::BlockQuote(_)) => self.quotes += 1,
            Event::End(TagEnd::BlockQuote(_)) => {
                self.quotes -= 1;
                self.gap();
            }
            Event::Start(Tag::List(number)) => self.lists.push(number),
            Event::End(TagEnd::List(_)) => {
                self.lists.pop();
                if self.lists.is_empty() {
                    self.gap();
                }
            }
            Event::Start(Tag::Item) => self.item(),
            Event::End(TagEnd::Paragraph) if self.lists.is_empty() => self.gap(),
            Event::End(TagEnd::Paragraph | TagEnd::Item) => {
                if self.lines.last().is_some_and(|line| !line.is_empty()) {
                    self.newline();
                }
            }
            Event::Text(text) | Event::Html(text) | Event::InlineHtml(text) => {
                self.write(&text, self.styles.last().copied().unwrap_or(""));
            }
            Event::Code(text) => self.write(&text, "code"),
            Event::SoftBreak => self.write(" ", self.styles.last().copied().unwrap_or("")),
            Event::HardBreak => self.newline(),
            Event::Rule => {
                self.gap();
                self.write("─", "quote");
                self.gap();
            }
            Event::TaskListMarker(done) => self.write(if done { "[x] " } else { "[ ] " }, "quote"),
            _ => {}
        }
    }
}

#[pyfunction]
pub fn markdown_blocks(source: &str) -> Vec<Block> {
    let mut markdown = Markdown::default();
    let options = Options::ENABLE_STRIKETHROUGH | Options::ENABLE_TASKLISTS;
    for event in Parser::new_ext(source, options) {
        markdown.event(event);
    }
    markdown.finish_block();
    markdown.blocks
}
