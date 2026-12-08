use std::cmp::Ordering;

use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList, PyString, PyTuple, PyType};

#[inline]
fn to_float<'py>(
    val: &Bound<'py, PyAny>,
    float_type: &Bound<'py, PyType>,
) -> PyResult<(f64, Option<Bound<'py, PyAny>>)> {
    if val.is_exact_instance_of::<PyFloat>() {
        let f = val.extract::<f64>()?;
        if f.is_nan() {
            return Ok((f, Some(val.clone())));
        }
        return Ok((f, None));
    }
    if val.is_exact_instance_of::<PyInt>() {
        let f = val.extract::<f64>()?;
        return Ok((f, None));
    }
    let obj = float_type.call1((val,))?;
    let f = obj.extract::<f64>()?;
    if f.is_nan() {
        Ok((f, Some(obj)))
    } else {
        Ok((f, None))
    }
}

#[pyfunction]
#[pyo3(signature = (*args, **kwargs), text_signature = "(segments)")]
fn covered_seconds<'py>(
    py: Python<'py>,
    args: &Bound<'py, PyTuple>,
    kwargs: Option<&Bound<'py, PyDict>>,
) -> PyResult<f64> {
    let nargs = args.len();
    let segments = if let Some(kw) = kwargs.filter(|kw| !kw.is_empty()) {
        let segments_key = PyString::intern(py, "segments");
        let mut seg: Option<Bound<'py, PyAny>> = if nargs >= 1 {
            Some(args.get_item(0)?)
        } else {
            None
        };
        for (k, v) in kw.iter() {
            if !k.is_instance_of::<PyString>() {
                return Err(PyTypeError::new_err("keywords must be strings"));
            }
            if k.eq(&segments_key)? {
                if seg.is_some() {
                    return Err(PyTypeError::new_err(
                        "covered_seconds() got multiple values for argument 'segments'",
                    ));
                }
                seg = Some(v);
            } else {
                let s = k.str()?;
                if let Ok(ks) = s.extract::<String>() {
                    return Err(PyTypeError::new_err(format!(
                        "covered_seconds() got an unexpected keyword argument '{ks}'"
                    )));
                }
                let msg = PyString::new(
                    py,
                    "covered_seconds() got an unexpected keyword argument '",
                )
                .as_any()
                .add(&s)?
                .add("'")?;
                let err_val = py.get_type::<PyTypeError>().call1((msg,))?;
                return Err(PyErr::from_value(err_val));
            }
        }
        if nargs > 1 {
            return Err(PyTypeError::new_err(format!(
                "covered_seconds() takes 1 positional argument but {nargs} were given"
            )));
        }
        match seg {
            Some(s) => s,
            None => {
                return Err(PyTypeError::new_err(
                    "covered_seconds() missing 1 required positional argument: 'segments'",
                ));
            }
        }
    } else if nargs == 1 {
        args.get_item(0)?
    } else if nargs == 0 {
        return Err(PyTypeError::new_err(
            "covered_seconds() missing 1 required positional argument: 'segments'",
        ));
    } else {
        return Err(PyTypeError::new_err(format!(
            "covered_seconds() takes 1 positional argument but {nargs} were given"
        )));
    };

    if !segments.is_truthy()? {
        return Ok(0.0);
    }

    let end_key = PyString::intern(py, "end");
    let start_key = PyString::intern(py, "start");
    let get_key = PyString::intern(py, "get");
    let float_type = py.get_type::<PyFloat>();

    let initial_cap = if let Ok(list) = segments.downcast_exact::<PyList>() {
        list.len()
    } else if let Ok(tuple) = segments.downcast_exact::<PyTuple>() {
        tuple.len()
    } else {
        0
    };

    let mut iv: Vec<(f64, f64)> = Vec::with_capacity(initial_cap);
    let mut nan_list: Option<Bound<'py, PyList>> = None;

    for item in segments.try_iter()? {
        let s = item?;
        let (a, a_obj, b, b_obj) = if let Ok(d) = s.downcast_exact::<PyDict>() {
            let end_val = match d.get_item(&end_key)? {
                Some(v) if !v.is_none() => v,
                _ => continue,
            };
            let start_val = match d.get_item(&start_key)? {
                Some(v) if !v.is_none() => v,
                _ => continue,
            };
            let start_is_pure = start_val.is_exact_instance_of::<PyFloat>()
                || start_val.is_exact_instance_of::<PyInt>();
            let (a, a_obj) = to_float(&start_val, &float_type)?;
            let end_val = if start_is_pure {
                end_val
            } else {
                s.get_item(&end_key)?
            };
            let (b, b_obj) = to_float(&end_val, &float_type)?;
            (a, a_obj, b, b_obj)
        } else {
            let end_check = s.call_method1(&get_key, (&end_key,))?;
            if end_check.is_none() {
                continue;
            }
            let start_check = s.call_method1(&get_key, (&start_key,))?;
            if start_check.is_none() {
                continue;
            }
            let start_val = s.get_item(&start_key)?;
            let (a, a_obj) = to_float(&start_val, &float_type)?;
            let end_val = s.get_item(&end_key)?;
            let (b, b_obj) = to_float(&end_val, &float_type)?;
            (a, a_obj, b, b_obj)
        };

        if nan_list.is_none() && (a.is_nan() || b.is_nan()) {
            let list = PyList::empty(py);
            for (pa, pb) in iv.drain(..) {
                let tup = PyTuple::new(py, [PyFloat::new(py, pa), PyFloat::new(py, pb)])?;
                list.append(tup)?;
            }
            nan_list = Some(list);
        }

        if let Some(ref list) = nan_list {
            let a_py = match a_obj {
                Some(obj) => obj,
                None => PyFloat::new(py, a).into_any(),
            };
            let b_py = match b_obj {
                Some(obj) => obj,
                None => PyFloat::new(py, b).into_any(),
            };
            let tup = PyTuple::new(py, [a_py, b_py])?;
            list.append(tup)?;
        } else {
            iv.push((a, b));
        }
    }

    if let Some(list) = nan_list {
        list.sort()?;
        iv.reserve(list.len());
        for tup in list.iter() {
            let (a, b): (f64, f64) = tup.extract()?;
            iv.push((a, b));
        }
    } else {
        iv.sort_by(|&(a1, b1), &(a2, b2)| {
            a1.partial_cmp(&a2)
                .unwrap_or(Ordering::Equal)
                .then_with(|| b1.partial_cmp(&b2).unwrap_or(Ordering::Equal))
        });
    }

    let mut tot: f64 = 0.0;
    let mut cur_a: f64 = 0.0;
    let mut cur_b: Option<f64> = None;

    for (a, b) in iv {
        match cur_b {
            None => {
                cur_a = a;
                cur_b = Some(b);
            }
            Some(cb) if a > cb => {
                tot += cb - cur_a;
                cur_a = a;
                cur_b = Some(b);
            }
            Some(cb) => {
                if b > cb {
                    cur_b = Some(b);
                }
            }
        }
    }

    if let Some(cb) = cur_b {
        tot += cb - cur_a;
    }

    Ok(tot)
}

#[pymodule]
fn covered_seconds_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(covered_seconds, m)?)?;
    Ok(())
}
