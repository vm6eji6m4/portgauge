use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hasher};

use pyo3::exceptions::PyZeroDivisionError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

const MIN_RATIO: f64 = 0.40;
const BLOCK_MIN: usize = 50;

#[derive(Default)]
struct FxHasher {
    hash: u64,
}

impl Hasher for FxHasher {
    #[inline]
    fn finish(&self) -> u64 {
        self.hash
    }

    #[inline]
    fn write(&mut self, bytes: &[u8]) {
        for &b in bytes {
            self.hash = (self.hash.rotate_left(5) ^ (b as u64)).wrapping_mul(0x517cc1b727220a95);
        }
    }

    #[inline]
    fn write_u32(&mut self, i: u32) {
        self.hash = (self.hash.rotate_left(5) ^ (i as u64)).wrapping_mul(0x517cc1b727220a95);
    }
}

#[allow(clippy::too_many_arguments)]
fn find_longest_match(
    a_ranges: &[(u32, u32)],
    b_indices: &[u32],
    state: &mut [(u32, u32)],
    step: &mut u32,
    alo: usize,
    ahi: usize,
    blo: usize,
    bhi: usize,
) -> (usize, usize, usize) {
    if (*step as u64) + ((ahi - alo) as u64) + 2 >= (u32::MAX as u64) {
        state.fill((0, 0));
        *step = 1;
    }
    *step += 1;

    let mut besti = alo;
    let mut bestj = blo;
    let mut bestsize: usize = 0;
    let mut best_at_i: usize = usize::MAX;
    let blo_u32 = blo as u32;
    let bhi_u32 = bhi as u32;

    for (offset_i, &(off, end_off)) in a_ranges[alo..ahi].iter().enumerate() {
        let i = alo + offset_i;
        let prev_step = *step;
        *step += 1;
        if off == end_off {
            continue;
        }
        let slice = &b_indices[off as usize..end_off as usize];
        if slice[0] >= bhi_u32 || slice[slice.len() - 1] < blo_u32 {
            continue;
        }
        let start = if slice[0] >= blo_u32 {
            0
        } else {
            slice.partition_point(|&j| j < blo_u32)
        };
        let end = if slice[slice.len() - 1] < bhi_u32 {
            slice.len()
        } else {
            start + slice[start..].partition_point(|&j| j < bhi_u32)
        };
        if start == end {
            continue;
        }
        let cur_step = *step;
        for &j_u32 in slice[start..end].iter().rev() {
            let j = j_u32 as usize;
            let k = if j > blo {
                let prev = state[j - 1];
                if prev.0 == prev_step {
                    prev.1 as usize + 1
                } else {
                    1
                }
            } else {
                1
            };
            state[j] = (cur_step, k as u32);
            if k > bestsize {
                bestsize = k;
                besti = i + 1 - k;
                bestj = j + 1 - k;
                best_at_i = i;
            } else if k == bestsize && best_at_i == i {
                bestj = j + 1 - k;
            }
        }
    }

    (besti, bestj, bestsize)
}

type CompareRow = (usize, usize, usize, usize, &'static str);

fn compare_str(pre: &str, post: &str) -> (&'static str, f64, Vec<CompareRow>) {
    if pre.is_empty() || post.is_empty() {
        return ("unaligned", 0.0, Vec::new());
    }
    if pre == post {
        let mut chars = pre.chars();
        chars.next();
        if chars.next().is_some() {
            return ("ok", 1.0, Vec::new());
        } else {
            return ("unaligned", 0.0, Vec::new());
        }
    }

    let mut char_to_id: HashMap<u32, u32, BuildHasherDefault<FxHasher>> = HashMap::default();
    let mut counts: Vec<u32> = Vec::new();
    let mut b_ids: Vec<u32> = Vec::with_capacity(post.len() / 3 + 1);
    for c in post.chars() {
        let key = c as u32;
        let id = match char_to_id.get(&key) {
            Some(&id) => {
                counts[id as usize] += 1;
                id
            }
            None => {
                let id = counts.len() as u32;
                char_to_id.insert(key, id);
                counts.push(1);
                id
            }
        };
        b_ids.push(id);
    }
    let lb = b_ids.len();

    let mut offsets: Vec<u32> = Vec::with_capacity(counts.len() + 1);
    let mut acc: u32 = 0;
    offsets.push(0);
    for &cnt in &counts {
        acc += cnt;
        offsets.push(acc);
    }

    let mut cursor = offsets[..counts.len()].to_vec();
    let mut b_indices: Vec<u32> = vec![0; lb];
    for (j, &id) in b_ids.iter().enumerate() {
        let pos = cursor[id as usize];
        b_indices[pos as usize] = j as u32;
        cursor[id as usize] = pos + 1;
    }
    drop(b_ids);
    drop(cursor);
    drop(counts);

    let mut a_ranges: Vec<(u32, u32)> = Vec::with_capacity(pre.len() / 3 + 1);
    for c in pre.chars() {
        if let Some(&id) = char_to_id.get(&(c as u32)) {
            let idx = id as usize;
            a_ranges.push((offsets[idx], offsets[idx + 1]));
        } else {
            a_ranges.push((0, 0));
        }
    }
    let la = a_ranges.len();
    drop(char_to_id);
    drop(offsets);

    let mut state: Vec<(u32, u32)> = vec![(0, 0); lb];
    let mut step: u32 = 1;

    let mut queue: Vec<(usize, usize, usize, usize)> = vec![(0, la, 0, lb)];
    let mut matching_blocks: Vec<(usize, usize, usize)> = Vec::new();

    while let Some((alo, ahi, blo, bhi)) = queue.pop() {
        let (i, j, k) = find_longest_match(
            &a_ranges,
            &b_indices,
            &mut state,
            &mut step,
            alo,
            ahi,
            blo,
            bhi,
        );
        if k > 0 {
            matching_blocks.push((i, j, k));
            if alo < i && blo < j {
                queue.push((alo, i, blo, j));
            }
            if i + k < ahi && j + k < bhi {
                queue.push((i + k, ahi, j + k, bhi));
            }
        }
    }

    matching_blocks.sort_unstable();

    let mut i1: usize = 0;
    let mut j1: usize = 0;
    let mut k1: usize = 0;
    let mut non_adjacent: Vec<(usize, usize, usize)> =
        Vec::with_capacity(matching_blocks.len() + 1);
    for (i2, j2, k2) in matching_blocks {
        if i1 + k1 == i2 && j1 + k1 == j2 {
            k1 += k2;
        } else {
            if k1 > 0 {
                non_adjacent.push((i1, j1, k1));
            }
            i1 = i2;
            j1 = j2;
            k1 = k2;
        }
    }
    if k1 > 0 {
        non_adjacent.push((i1, j1, k1));
    }
    non_adjacent.push((la, lb, 0));

    let matched: usize = non_adjacent
        .iter()
        .filter(|&&(_, _, size)| size >= 2)
        .map(|&(_, _, size)| size)
        .sum();
    let ratio = (matched as f64) / (lb as f64);
    if ratio < MIN_RATIO {
        return ("unaligned", ratio, Vec::new());
    }

    let mut rows: Vec<CompareRow> = Vec::new();
    let mut i: usize = 0;
    let mut j: usize = 0;
    for (ai, bj, size) in non_adjacent {
        if i < ai && j < bj {
            rows.push((j, bj, i, ai, "sub"));
        } else if i < ai {
            rows.push((j, bj, i, ai, "ins"));
        } else if j < bj {
            let kind = if (bj - j) >= BLOCK_MIN {
                "block_del"
            } else {
                "del"
            };
            rows.push((j, bj, i, ai, kind));
        }
        i = ai + size;
        j = bj + size;
    }

    ("ok", ratio, rows)
}

fn compare_fallback<'py>(
    py: Python<'py>,
    pre: &Bound<'py, PyAny>,
    post: &Bound<'py, PyAny>,
) -> PyResult<(&'static str, f64, Bound<'py, PyList>)> {
    let difflib = py.import("difflib")?;
    let sm_cls = difflib.getattr("SequenceMatcher")?;
    let kwargs = PyDict::new(py);
    kwargs.set_item("autojunk", false)?;
    let sm = sm_cls.call((py.None(), pre, post), Some(&kwargs))?;

    let blocks = sm.call_method0("get_matching_blocks")?;
    let mut matched: usize = 0;
    for block in blocks.try_iter()? {
        let block = block?;
        let size: usize = block.getattr("size")?.extract()?;
        if size >= 2 {
            matched += size;
        }
    }

    let ratio: f64 = if post.is_truthy()? {
        let post_len = post.len()?;
        if post_len == 0 {
            return Err(PyZeroDivisionError::new_err("division by zero"));
        }
        (matched as f64) / (post_len as f64)
    } else {
        0.0
    };

    if ratio < MIN_RATIO {
        return Ok(("unaligned", ratio, PyList::empty(py)));
    }

    let opcodes = sm.call_method0("get_opcodes")?;
    let rows = PyList::empty(py);
    for op in opcodes.try_iter()? {
        let op = op?;
        let (tag, i1, i2, j1, j2): (String, usize, usize, usize, usize) = op.extract()?;
        if tag == "equal" {
            continue;
        }
        let kind: &'static str = if tag == "replace" {
            "sub"
        } else if tag == "delete" {
            "ins"
        } else if j2.saturating_sub(j1) >= BLOCK_MIN {
            "block_del"
        } else {
            "del"
        };
        rows.append((j1, j2, i1, i2, kind))?;
    }

    Ok(("ok", ratio, rows))
}

/// 回傳 (status, aligned_ratio, rows)。pre／post 已正規化。
#[pyfunction]
#[pyo3(signature = (pre, post))]
fn compare<'py>(
    py: Python<'py>,
    pre: &Bound<'py, PyAny>,
    post: &Bound<'py, PyAny>,
) -> PyResult<(&'static str, f64, Bound<'py, PyList>)> {
    if pre.is_exact_instance_of::<PyString>() && post.is_exact_instance_of::<PyString>() {
        if let (Ok(pre_py), Ok(post_py)) = (pre.downcast::<PyString>(), post.downcast::<PyString>())
        {
            if let (Ok(pre_s), Ok(post_s)) = (pre_py.to_cow(), post_py.to_cow()) {
                let max_len = (u32::MAX / 2) as usize;
                if pre_s.len() <= max_len && post_s.len() <= max_len {
                    let (status, ratio, rows) = compare_str(&pre_s, &post_s);
                    let py_rows = PyList::new(py, rows)?;
                    return Ok((status, ratio, py_rows));
                }
            }
        }
    }
    compare_fallback(py, pre, post)
}

#[pymodule]
fn compare_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(compare, m)?)?;
    Ok(())
}
