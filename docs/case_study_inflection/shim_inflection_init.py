"""Test bridge (D3): same public API as the original `inflection`, but every call goes to the Rust port via a persistent process."""
import json, subprocess, os
_P = None
def _call(f, *a):
    global _P
    if _P is None:
        _P = subprocess.Popen([os.environ["BRIDGE_EXE"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    _P.stdin.write(json.dumps({"f": f, "a": list(a)}, ensure_ascii=False) + "\n"); _P.stdin.flush()
    line = _P.stdout.readline()
    if not line:
        raise RuntimeError("rust bridge died on " + f + repr(a))
    return json.loads(line)
def camelize(string, uppercase_first_letter=True): return _call("camelize", string, bool(uppercase_first_letter))
def dasherize(word): return _call("dasherize", word)
def humanize(word): return _call("humanize", word)
def ordinal(number): return _call("ordinal", int(number))
def ordinalize(number): return _call("ordinalize", int(number))
def parameterize(string, separator="-"): return _call("parameterize", string, separator)
def pluralize(word): return _call("pluralize", word)
def singularize(word): return _call("singularize", word)
def tableize(word): return _call("tableize", word)
def titleize(word): return _call("titleize", word)
def transliterate(string): return _call("transliterate", string)
def underscore(word): return _call("underscore", word)
# test-parametrisation data only (the tests iterate it); copied from the original module
import importlib.util as _u
_s = _u.spec_from_file_location("_orig", os.environ["ORIG_INFLECTION"]); _m = _u.module_from_spec(_s); _s.loader.exec_module(_m)
UNCOUNTABLES = _m.UNCOUNTABLES
