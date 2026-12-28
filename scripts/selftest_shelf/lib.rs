// The correct conversion of shelf.py used by scripts/selftest_judge.py, which also makes the broken versions out of it.
use pyo3::exceptions::{PyOverflowError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

fn fail(e: String) -> PyErr {
    match e.split_once(": ") {
        Some(("ValueError", m)) => PyValueError::new_err(m.to_string()),
        Some(("OverflowError", m)) => PyOverflowError::new_err(m.to_string()),
        Some((_, m)) => PyTypeError::new_err(m.to_string()),
        None => PyTypeError::new_err(e),
    }
}

#[pyfunction]
fn page<'py>(py: Python<'py>, index: Bound<'py, PyAny>, size: Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    match (index.extract::<i128>(), size.extract::<i128>()) {
        (Ok(i), Ok(s)) if i != i128::MIN => Ok(logic::page(i, s).map_err(fail)?.into_pyobject(py)?.into_any()),
        _ if size.eq(0)? => Err(PyValueError::new_err("size is zero")),
        _ => py.import("operator")?.getattr("floordiv")?.call1((index, size)), // beyond 128 bits
    }
}

#[pyfunction]
fn whole<'py>(py: Python<'py>, price: f64) -> PyResult<Bound<'py, PyAny>> {
    let digits = logic::whole(price).map_err(fail)?;
    py.import("builtins")?.getattr("int")?.call1((digits,))
}

#[pyfunction]
fn short(name: String, width: &Bound<'_, PyAny>) -> PyResult<String> {
    match width.extract::<i128>() {
        Ok(w) => Ok(logic::short(&name, w)),
        Err(_) if width.gt(0)? => Ok(name),
        Err(_) => Ok(logic::short(&name, -1)),
    }
}

#[pyfunction]
fn same(a: String, b: String) -> bool {
    logic::same(&a, &b)
}

#[pyfunction]
fn count<'py>(py: Python<'py>, words: Vec<String>) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    for (k, n) in logic::count(&words) {
        d.set_item(k, n)?;
    }
    Ok(d)
}

#[pyfunction]
fn fee<'py>(py: Python<'py>, weight: Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    if let Ok(w) = weight.extract::<i128>() {
        return Ok(logic::fee(w).map_err(fail)?.into_pyobject(py)?.into_any());
    }
    if weight.lt(0)? {
        return Err(PyValueError::new_err("negative weight"));
    }
    py.import("operator")?.getattr("floordiv")?.call1((weight, 512))?.add(7)
}

#[pyfunction]
fn total<'py>(py: Python<'py>, parts: Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    if let Ok(list) = parts.extract::<Vec<i128>>() {
        if list.iter().try_fold(0_i128, |s, p| s.checked_add(*p)).is_some() {
            return Ok(logic::total(&list).into_pyobject(py)?.into_any());
        }
    }
    py.import("builtins")?.getattr("sum")?.call1((parts,))
}

#[pyfunction]
fn checksum(text: String) -> i64 {
    logic::checksum(&text)
}

#[pyfunction]
fn drop_low(items: &Bound<'_, PyList>, low: &Bound<'_, PyAny>) -> PyResult<i64> {
    if let (Ok(mut list), Ok(low)) = (items.extract::<Vec<i128>>(), low.extract::<i128>()) {
        let gone = logic::drop_low(&mut list, low);
        items.set_slice(0, items.len(), PyList::new(items.py(), list)?.as_any())?;
        return Ok(gone);
    }
    let kept = PyList::empty(items.py());
    for x in items.iter() {
        if x.ge(low)? {
            kept.append(x)?;
        }
    }
    let gone = items.len() - kept.len();
    items.set_slice(0, items.len(), kept.as_any())?;
    Ok(gone as i64)
}

#[pymodule]
fn pg_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(page, m)?)?;
    m.add_function(wrap_pyfunction!(whole, m)?)?;
    m.add_function(wrap_pyfunction!(short, m)?)?;
    m.add_function(wrap_pyfunction!(same, m)?)?;
    m.add_function(wrap_pyfunction!(count, m)?)?;
    m.add_function(wrap_pyfunction!(fee, m)?)?;
    m.add_function(wrap_pyfunction!(total, m)?)?;
    m.add_function(wrap_pyfunction!(checksum, m)?)?;
    m.add_function(wrap_pyfunction!(drop_low, m)?)?;
    Ok(())
}

pub mod logic {
    pub fn page(index: i128, size: i128) -> Result<i128, String> {
        if size == 0 {
            return Err("ValueError: size is zero".to_string());
        }
        let q = index / size;
        let q = if index % size != 0 && (index < 0) != (size < 0) { q - 1 } else { q };
        Ok(q)
    }

    /// digits of the rounded number
    pub fn whole(price: f64) -> Result<String, String> {
        if price.is_nan() {
            return Err("ValueError: cannot convert float NaN to integer".to_string());
        }
        if price.is_infinite() {
            return Err("OverflowError: cannot convert float infinity to integer".to_string());
        }
        let digits = format!("{:.0}", price.round_ties_even());
        Ok(if digits == "-0" { "0".to_string() } else { digits })
    }

    pub fn short(name: &str, width: i128) -> String {
        let length = name.chars().count() as i128;
        if length <= width {
            return name.to_string();
        }
        let keep = width.saturating_sub(1).max(0) as usize;
        let mut out: String = name.chars().take(keep).collect();
        out.push('~');
        out
    }

    pub fn same(a: &str, b: &str) -> bool {
        a.to_lowercase() == b.to_lowercase()
    }

    pub fn count(words: &[String]) -> Vec<(String, i64)> {
        let mut out: Vec<(String, i64)> = Vec::new();
        for w in words {
            match out.iter_mut().find(|(k, _)| k == w) {
                Some((_, n)) => *n += 1,
                None => out.push((w.clone(), 1)),
            }
        }
        out // in the order first seen
    }

    pub fn fee(weight: i128) -> Result<i128, String> {
        if weight < 0 {
            return Err("ValueError: negative weight".to_string());
        }
        if weight >= 4096 {
            return Ok(7 + weight / 512);
        }
        Ok(3)
    }

    pub fn total(parts: &[i128]) -> i128 {
        parts.iter().sum()
    }

    pub fn checksum(text: &str) -> i64 {
        let mut h: i64 = 17;
        for c in text.chars() {
            h = (h * 31 + i64::from(u32::from(c))) % 1_000_003;
        }
        h // the checksum
    }

    pub fn drop_low(items: &mut Vec<i128>, low: i128) -> i64 {
        let before = items.len();
        items.retain(|x| *x >= low);
        (before - items.len()) as i64
    }
}
