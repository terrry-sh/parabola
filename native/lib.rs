use pyo3::exceptions::PyIndexError;
use pyo3::prelude::*;
use ropey::Rope;

#[pyclass(name = "Rope", module = "parabola._rope")]
struct Text(Rope);

fn index_error(error: ropey::Error) -> PyErr {
    PyIndexError::new_err(error.to_string())
}

#[pymethods]
impl Text {
    #[new]
    fn new(text: &str) -> Self {
        Self(Rope::from_str(text))
    }

    fn __len__(&self) -> usize {
        self.0.len_chars()
    }

    fn __str__(&self) -> String {
        self.0.to_string()
    }

    fn line_count(&self) -> usize {
        self.0.len_lines()
    }

    fn line(&self, index: usize) -> PyResult<String> {
        self.0
            .get_line(index)
            .map(|line| line.to_string())
            .ok_or_else(|| PyIndexError::new_err("line outside document"))
    }

    fn slice(&self, start: usize, end: usize) -> PyResult<String> {
        self.0
            .get_slice(start..end)
            .map(|slice| slice.to_string())
            .ok_or_else(|| PyIndexError::new_err("range outside document"))
    }

    fn replace(&mut self, start: usize, end: usize, text: &str) -> PyResult<()> {
        self.0.try_remove(start..end).map_err(index_error)?;
        self.0.insert(start, text);
        Ok(())
    }

    fn char_to_byte(&self, index: usize) -> PyResult<usize> {
        self.0.try_char_to_byte(index).map_err(index_error)
    }

    fn byte_to_char(&self, index: usize) -> PyResult<usize> {
        self.0.try_byte_to_char(index).map_err(index_error)
    }

    fn char_to_line(&self, index: usize) -> PyResult<usize> {
        self.0.try_char_to_line(index).map_err(index_error)
    }

    fn line_to_char(&self, index: usize) -> PyResult<usize> {
        self.0.try_line_to_char(index).map_err(index_error)
    }
}

#[pymodule]
fn _rope(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Text>()
}
