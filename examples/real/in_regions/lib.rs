use pyo3::exceptions::{PyRuntimeError, PyStopIteration, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::pyclass::CompareOp;
use pyo3::types::{PyDict, PyFloat, PyList, PyString, PyTuple, PyType};

#[inline]
fn exact_float(obj: &Bound<'_, PyAny>) -> Option<f64> {
    if obj.is_exact_instance_of::<PyFloat>() {
        obj.downcast::<PyFloat>().ok().map(|f| f.value())
    } else {
        None
    }
}

#[inline]
fn check_pair<'py>(
    t: &Bound<'py, PyAny>,
    t_f64: Option<f64>,
    a: &Bound<'py, PyAny>,
    b: &Bound<'py, PyAny>,
) -> PyResult<bool> {
    if let Some(tv) = t_f64 {
        if let Some(av) = exact_float(a) {
            if !(av <= tv) {
                return Ok(false);
            }
            if let Some(bv) = exact_float(b) {
                return Ok(tv < bv);
            }
            return t.rich_compare(b, CompareOp::Lt)?.is_truthy();
        }
    }
    let le = a.rich_compare(t, CompareOp::Le)?;
    if le.is_truthy()? {
        t.rich_compare(b, CompareOp::Lt)?.is_truthy()
    } else {
        le.is_truthy()
    }
}

fn type_has_mro_iter(ty: &Bound<'_, PyType>) -> bool {
    let Ok(mro) = ty.getattr("__mro__") else {
        return false;
    };
    let Ok(iter) = mro.try_iter() else {
        return false;
    };
    for base in iter {
        let Ok(base) = base else {
            continue;
        };
        if let Ok(dict) = base.getattr("__dict__") {
            if dict.contains("__iter__").unwrap_or(false) {
                return true;
            }
        }
    }
    false
}

#[inline]
fn unpack_pair<'py>(item: &Bound<'py, PyAny>) -> PyResult<(Bound<'py, PyAny>, Bound<'py, PyAny>)> {
    if item.is_exact_instance_of::<PyTuple>() {
        let tup = item.downcast::<PyTuple>()?;
        let len = tup.len();
        return match len {
            2 => Ok((tup.get_item(0)?, tup.get_item(1)?)),
            0 | 1 => Err(PyValueError::new_err(format!(
                "not enough values to unpack (expected 2, got {})",
                len
            ))),
            _ => Err(PyValueError::new_err(
                "too many values to unpack (expected 2)",
            )),
        };
    }

    if item.is_exact_instance_of::<PyList>() {
        let list = item.downcast::<PyList>()?;
        let len = list.len();
        return match len {
            2 => Ok((list.get_item(0)?, list.get_item(1)?)),
            0 | 1 => Err(PyValueError::new_err(format!(
                "not enough values to unpack (expected 2, got {})",
                len
            ))),
            _ => Err(PyValueError::new_err(
                "too many values to unpack (expected 2)",
            )),
        };
    }

    let mut it = match item.try_iter() {
        Ok(it) => it,
        Err(err) => {
            let py = item.py();
            if err.is_instance_of::<PyTypeError>(py) && !type_has_mro_iter(&item.get_type()) {
                let msg = err.value(py).to_string();
                if let Some(type_name) = msg
                    .strip_prefix('\'')
                    .and_then(|s| s.strip_suffix("' object is not iterable"))
                {
                    return Err(PyTypeError::new_err(format!(
                        "cannot unpack non-iterable {} object",
                        type_name
                    )));
                }
            }
            return Err(err);
        }
    };

    let a = match it.next() {
        Some(v) => v?,
        None => {
            return Err(PyValueError::new_err(
                "not enough values to unpack (expected 2, got 0)",
            ))
        }
    };
    let b = match it.next() {
        Some(v) => v?,
        None => {
            return Err(PyValueError::new_err(
                "not enough values to unpack (expected 2, got 1)",
            ))
        }
    };
    if let Some(extra) = it.next() {
        let _ = extra?;
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 2)",
        ));
    }
    Ok((a, b))
}

#[inline]
fn map_genexpr_err(py: Python<'_>, err: PyErr) -> PyErr {
    if err.is_instance_of::<PyStopIteration>(py) {
        let rt = PyRuntimeError::new_err("generator raised StopIteration");
        rt.set_cause(py, Some(err));
        rt
    } else {
        err
    }
}

#[inline]
fn eval_item<'py>(
    t: &Bound<'py, PyAny>,
    t_f64: Option<f64>,
    item: &Bound<'py, PyAny>,
) -> PyResult<bool> {
    let (a, b) = unpack_pair(item)?;
    check_pair(t, t_f64, &a, &b)
}

fn format_kw_err<'py>(py: Python<'py>, fmt: &str, key: &Bound<'py, PyAny>) -> PyErr {
    match PyString::new(py, fmt).call_method1("__mod__", (key,)) {
        Ok(msg) => PyTypeError::new_err(msg.unbind()),
        Err(err) => err,
    }
}

fn bind_args<'py>(
    args: &Bound<'py, PyTuple>,
    kwargs: Option<&Bound<'py, PyDict>>,
) -> PyResult<(Bound<'py, PyAny>, Bound<'py, PyAny>)> {
    let py = args.py();
    let nargs = args.len();
    let mut t: Option<Bound<'py, PyAny>> = if nargs >= 1 {
        Some(args.get_item(0)?)
    } else {
        None
    };
    let mut regions: Option<Bound<'py, PyAny>> = if nargs >= 2 {
        Some(args.get_item(1)?)
    } else {
        None
    };

    if let Some(kw) = kwargs {
        for (k, v) in kw.iter() {
            if k.is_exact_instance_of::<PyString>() {
                let key_str = k.downcast::<PyString>()?;
                if let Ok(key) = key_str.to_cow() {
                    match key.as_ref() {
                        "t" => {
                            if t.is_some() {
                                return Err(PyTypeError::new_err(
                                    "in_regions() got multiple values for argument 't'",
                                ));
                            }
                            t = Some(v);
                            continue;
                        }
                        "regions" => {
                            if regions.is_some() {
                                return Err(PyTypeError::new_err(
                                    "in_regions() got multiple values for argument 'regions'",
                                ));
                            }
                            regions = Some(v);
                            continue;
                        }
                        _ => {
                            return Err(PyTypeError::new_err(format!(
                                "in_regions() got an unexpected keyword argument '{}'",
                                key
                            )));
                        }
                    }
                }
                return Err(format_kw_err(
                    py,
                    "in_regions() got an unexpected keyword argument '%s'",
                    &k,
                ));
            }

            if !k.is_instance_of::<PyString>() {
                return Err(PyTypeError::new_err(
                    "in_regions() keywords must be strings",
                ));
            }

            if k.eq("t")? {
                if t.is_some() {
                    return Err(format_kw_err(
                        py,
                        "in_regions() got multiple values for argument '%s'",
                        &k,
                    ));
                }
                t = Some(v);
            } else if k.eq("regions")? {
                if regions.is_some() {
                    return Err(format_kw_err(
                        py,
                        "in_regions() got multiple values for argument '%s'",
                        &k,
                    ));
                }
                regions = Some(v);
            } else {
                return Err(format_kw_err(
                    py,
                    "in_regions() got an unexpected keyword argument '%s'",
                    &k,
                ));
            }
        }
    }

    if nargs > 2 {
        return Err(PyTypeError::new_err(format!(
            "in_regions() takes 2 positional arguments but {} were given",
            nargs
        )));
    }

    match (t, regions) {
        (Some(t), Some(regions)) => Ok((t, regions)),
        (None, None) => Err(PyTypeError::new_err(
            "in_regions() missing 2 required positional arguments: 't' and 'regions'",
        )),
        (None, Some(_)) => Err(PyTypeError::new_err(
            "in_regions() missing 1 required positional argument: 't'",
        )),
        (Some(_), None) => Err(PyTypeError::new_err(
            "in_regions() missing 1 required positional argument: 'regions'",
        )),
    }
}

#[pyfunction]
#[pyo3(signature = (*args, **kwargs), text_signature = "(t, regions)")]
fn in_regions<'py>(
    args: &Bound<'py, PyTuple>,
    kwargs: Option<&Bound<'py, PyDict>>,
) -> PyResult<bool> {
    let py = args.py();
    let (t, regions) = bind_args(args, kwargs)?;
    let t_f64 = exact_float(&t);

    if regions.is_exact_instance_of::<PyList>() {
        let list = regions.downcast::<PyList>()?;
        let mut i = 0;
        while i < list.len() {
            let item = list.get_item(i)?;
            i += 1;
            if eval_item(&t, t_f64, &item).map_err(|e| map_genexpr_err(py, e))? {
                return Ok(true);
            }
        }
        return Ok(false);
    }

    if regions.is_exact_instance_of::<PyTuple>() {
        let tuple = regions.downcast::<PyTuple>()?;
        for i in 0..tuple.len() {
            let item = tuple.get_item(i)?;
            if eval_item(&t, t_f64, &item).map_err(|e| map_genexpr_err(py, e))? {
                return Ok(true);
            }
        }
        return Ok(false);
    }

    for item in regions.try_iter()? {
        let item = item?;
        if eval_item(&t, t_f64, &item).map_err(|e| map_genexpr_err(py, e))? {
            return Ok(true);
        }
    }

    Ok(false)
}

#[pymodule]
fn in_regions_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(in_regions, m)?)?;
    Ok(())
}
