use inflection_port::*;
use serde_json::Value;
use std::io::{BufRead, Write};
fn main() {
    let stdin = std::io::stdin();
    let mut out = std::io::stdout();
    for line in stdin.lock().lines() {
        let v: Value = serde_json::from_str(&line.unwrap()).unwrap();
        let a = v["a"].as_array().unwrap();
        let s = |i: usize| a[i].as_str().unwrap().to_string();
        let r = match v["f"].as_str().unwrap() {
            "camelize" => src_inflection_py_camelize_74e3300d::camelize(s(0), a[1].as_bool().unwrap()),
            "dasherize" => src_inflection_py_dasherize_9141ea4c::dasherize(s(0)),
            "humanize" => src_inflection_py_humanize_d0f374e4::humanize(s(0)),
            "ordinal" => src_inflection_py_ordinal_709ca7df::ordinal(a[0].as_i64().unwrap()),
            "ordinalize" => src_inflection_py_ordinalize_40c4043b::ordinalize(a[0].as_i64().unwrap()),
            "parameterize" => src_inflection_py_parameterize_64135bdd::parameterize(s(0), s(1)),
            "pluralize" => src_inflection_py_pluralize_11e6aeca::pluralize(s(0)),
            "singularize" => src_inflection_py_singularize_bfbe616e::singularize(s(0)),
            "tableize" => src_inflection_py_tableize_ea0576c1::tableize(s(0)),
            "titleize" => src_inflection_py_titleize_066df9e4::titleize(s(0)),
            "transliterate" => src_inflection_py_transliterate_b4c32a44::transliterate(s(0)),
            "underscore" => src_inflection_py_underscore_4654af7a::underscore(s(0)),
            _ => panic!("unknown"),
        };
        writeln!(out, "{}", serde_json::to_string(&r).unwrap()).unwrap();
        out.flush().unwrap();
    }
}
