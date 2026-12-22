use pyo3::exceptions::PyIndexError;
use pyo3::prelude::*;
use ropey::Rope;
use tree_house::Syntax;
use tree_house_bindings::InputEdit;

mod markdown;
mod python_highlight;

#[pyclass(name = "Rope", module = "parabola._rope")]
struct Text {
    rope: Rope,
    python_syntax: Option<Result<Syntax, tree_house::Error>>,
}

fn index_error(error: ropey::Error) -> PyErr {
    PyIndexError::new_err(error.to_string())
}

#[pymethods]
impl Text {
    #[new]
    fn new(text: &str) -> Self {
        Self {
            rope: Rope::from_str(text),
            python_syntax: None,
        }
    }

    fn __len__(&self) -> usize {
        self.rope.len_chars()
    }

    fn __str__(&self) -> String {
        self.rope.to_string()
    }

    fn line_count(&self) -> usize {
        self.rope.len_lines()
    }

    fn line(&self, index: usize) -> PyResult<String> {
        self.rope
            .get_line(index)
            .map(|line| line.to_string())
            .ok_or_else(|| PyIndexError::new_err("line outside document"))
    }

    fn slice(&self, start: usize, end: usize) -> PyResult<String> {
        self.rope
            .get_slice(start..end)
            .map(|slice| slice.to_string())
            .ok_or_else(|| PyIndexError::new_err("range outside document"))
    }

    #[pyo3(signature = (start, end, text, *, update_syntax=true))]
    fn replace(
        &mut self,
        start: usize,
        end: usize,
        text: &str,
        update_syntax: bool,
    ) -> PyResult<()> {
        // Bulk edits can drop the cached tree and rebuild it on the next syntax query.
        let positions = (update_syntax
            && matches!(self.python_syntax, Some(Ok(_)))
            && start <= end
            && end <= self.rope.len_chars())
        .then(|| {
            (
                python_highlight::byte_point(&self.rope, start),
                python_highlight::byte_point(&self.rope, end),
            )
        });
        self.rope.try_remove(start..end).map_err(index_error)?;
        self.rope.insert(start, text);
        if let (
            Some(Ok(mut syntax)),
            Some(((start_byte, start_point), (old_end_byte, old_end_point))),
        ) = (self.python_syntax.take(), positions)
        {
            let (new_end_byte, new_end_point) =
                python_highlight::byte_point(&self.rope, start + text.chars().count());
            let edit = InputEdit {
                start_byte,
                old_end_byte,
                new_end_byte,
                start_point,
                old_end_point,
                new_end_point,
            };
            self.python_syntax =
                Some(python_highlight::update(&mut syntax, &self.rope, edit).map(|()| syntax));
        }
        Ok(())
    }

    fn python_highlights(&mut self, top: usize, end: usize) -> PyResult<python_highlight::Spans> {
        let end = end.min(self.rope.len_lines());
        if top >= end {
            return Ok(Vec::new());
        }
        python_highlight::visible(&mut self.python_syntax, &self.rope, top, end)
    }

    fn python_text_objects(&mut self, capture: &str) -> PyResult<Vec<python_highlight::CharRange>> {
        python_highlight::text_objects(&mut self.python_syntax, &self.rope, capture)
    }

    fn python_scopes(&mut self, offset: usize) -> PyResult<Vec<String>> {
        if offset > self.rope.len_chars() {
            return Err(PyIndexError::new_err("position outside document"));
        }
        python_highlight::scopes(&mut self.python_syntax, &self.rope, offset)
    }

    fn python_layers(&mut self, offset: usize) -> PyResult<Vec<&'static str>> {
        if offset > self.rope.len_chars() {
            return Err(PyIndexError::new_err("position outside document"));
        }
        python_highlight::layers(&mut self.python_syntax, &self.rope, offset)
    }

    fn python_subtree(
        &mut self,
        start: usize,
        end: usize,
    ) -> PyResult<Vec<python_highlight::SubtreeNode>> {
        if start > end || end > self.rope.len_chars() {
            return Err(PyIndexError::new_err("range outside document"));
        }
        python_highlight::subtree(&mut self.python_syntax, &self.rope, start, end)
    }

    fn python_named_selection(
        &mut self,
        start: usize,
        end: usize,
        action: &str,
    ) -> PyResult<Option<python_highlight::CharRange>> {
        if start > end || end > self.rope.len_chars() {
            return Err(PyIndexError::new_err("range outside document"));
        }
        python_highlight::named_selection(&mut self.python_syntax, &self.rope, start, end, action)
    }

    #[pyo3(signature = (start, end, *, siblings=false))]
    fn python_named_children(
        &mut self,
        start: usize,
        end: usize,
        siblings: bool,
    ) -> PyResult<Vec<python_highlight::CharRange>> {
        if start > end || end > self.rope.len_chars() {
            return Err(PyIndexError::new_err("range outside document"));
        }
        python_highlight::named_children(&mut self.python_syntax, &self.rope, start, end, siblings)
    }

    fn python_enclosing_nodes(
        &mut self,
        start: usize,
        end: usize,
    ) -> PyResult<Vec<python_highlight::CharRange>> {
        if start > end || end > self.rope.len_chars() {
            return Err(PyIndexError::new_err("range outside document"));
        }
        python_highlight::enclosing_nodes(&mut self.python_syntax, &self.rope, start, end)
    }

    fn char_to_byte(&self, index: usize) -> PyResult<usize> {
        self.rope.try_char_to_byte(index).map_err(index_error)
    }

    fn byte_to_char(&self, index: usize) -> PyResult<usize> {
        self.rope.try_byte_to_char(index).map_err(index_error)
    }

    fn char_to_line(&self, index: usize) -> PyResult<usize> {
        self.rope.try_char_to_line(index).map_err(index_error)
    }

    fn line_to_char(&self, index: usize) -> PyResult<usize> {
        self.rope.try_line_to_char(index).map_err(index_error)
    }
}

#[pymodule]
fn _rope(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Text>()?;
    module.add_function(wrap_pyfunction!(markdown::markdown_blocks, module)?)
}
