"""D3 setup (human step, counted in INTERVENTIONS.md): graph signatures for the 12 public functions, golden input lists, target_replace marks.
Inputs are written from the docstring examples and general word lists; the original test file was NOT read for this."""
import json
import os
import subprocess
import sys

CASE = os.environ["CASE_DIR"]
env = dict(os.environ, PYTHONPATH=os.environ["PORTGAUGE_ROOT"], PYTHONIOENCODING="utf-8")
os.chdir(CASE)


def pg(*a):
    p = subprocess.run([sys.executable, "-X", "utf8", "-m", "portgauge", "--json", *a], capture_output=True, text=True, encoding="utf-8", env=env)
    if p.returncode != 0:
        sys.exit(f"portgauge {a} failed: {p.stdout[-300:]} {p.stderr[-300:]}")
    return json.loads(p.stdout) if p.stdout.strip().startswith(("{", "[")) else p.stdout


WORDS = ["", "a", "Device", "device_type", "DeviceType", "device-type", "HTTPServer", "IOError", "some_long_snake_case_name", "active_model/errors",
         "2nd part", "raiders_of_the_lost_ark", "TheManWithoutAPast", "foo bar", "foo_bar_", "_foo", "ABC", "abcDef", "ABCDef", "x1Y2",
         "snake_case_with_2_digits_42", "employee_salary", "author_id", "Message/Thread/Admin", "man_from_the_boondocks", "invoice_line_item",
         "CamelCaseWord", "mixed-Case_and-dashes", "  spaced  out  ", "UPPER_SNAKE", "already_capitalized_Word", "id", "ID", "uuid_v4"]
NOUNS = ["post", "octopus", "quiz", "ox", "oxen", "mouse", "mice", "louse", "box", "church", "child", "children", "person", "people", "man", "men", "goose", "geese",
         "foot", "feet", "analysis", "analyses", "status", "statuses", "bus", "buses", "wife", "wives", "wolf", "wolves", "city", "cities", "day", "days", "fish",
         "money", "series", "species", "news", "data", "criterion", "tomato", "tomatoes", "hive", "matrix", "matrices", "vertex", "vertices", "index", "indices",
         "movie", "movies", "shoe", "shoes", "datum", "sheep", "jeans", "equipment", "Person", "Children", "CHILD", "Man", "bias", "alias", "gas", "database",
         "sex", "move", "cow", "kine", "zombie", "mongoose", "mongooses", "", "s", "ss", "buffalo", "potato", "passerby", "passersby", "axis", "axes", "test",
         "crisis", "crises", "thesis", "theses", "quizzes", "virus", "viri", "cactus", "cacti", "life", "knife", "half", "leaf", "photo", "piano", "hero",
         "category", "address", "process", "wish", "dish", "bench", "tax", "cat", "dog_house", "employee_status", "line_item", "basis", "diagnosis",
         "synopsis", "prognosis", "parenthesis", "sadness", "Sheep", "Fish", "Series", "Species", "pasta", "rice", "information", "diabetes"]
ACCENTS = ["älämölö", "Ærøskøbing", "café", "naïve", "日本語", "ß", "Ångström", "ﬁ ligature", "x²", "①", "plain ascii", "", "Crème Brûlée", "Zażółć gęślą jaźń",
           "Ñandú", "ŁÓDŹ", "Ελληνικά", "ｆｕｌｌｗｉｄｔｈ", "e\u0301", "tab\tand\nnewline"]
NUMS = [0, 1, 2, 3, 4, 5, 9, 10, 11, 12, 13, 14, 19, 20, 21, 22, 23, 24, 30, 99, 100, 101, 102, 103, 104, 111, 112, 113, 114, 121, 122, 1000, 1001, 1011, 1012, 1013,
        -1, -2, -3, -4, -11, -12, -13, -21, -22, 123456, 9999999999]
PARAM = ["Donald E. Knuth", "Mönchengladbach \u0026 Co", "Straße nach Köln!", "  leading and trailing  ", "snake_case_Word", "Hello, World!!!", "a--b__c", "100% pure", "x", "",
         "Ünïcödé Tëxt", "Raiders of the Lost Ark", "2ND PART", "multiple   spaces", "tab\there", "foo/bar baz", "--dashes--", "__under__", "Éric's Café"]

SPEC = {
    "camelize": ([("string", "String"), ("uppercase_first_letter", "bool")], "String", [[w, t] for w in WORDS for t in (True, False)]),
    "dasherize": ([("word", "String")], "String", [[w] for w in WORDS]),
    "humanize": ([("word", "String")], "String", [[w] for w in WORDS]),
    "ordinal": ([("number", "i64")], "String", [[n] for n in NUMS]),
    "ordinalize": ([("number", "i64")], "String", [[n] for n in NUMS]),
    "parameterize": ([("string", "String"), ("separator", "String")], "String", [[w, s] for w in PARAM + ACCENTS for s in ("-", "_", "", "+")]),
    "pluralize": ([("word", "String")], "String", [[w] for w in NOUNS]),
    "singularize": ([("word", "String")], "String", [[w] for w in NOUNS]),
    "tableize": ([("word", "String")], "String", [[w] for w in WORDS + NOUNS]),
    "titleize": ([("word", "String")], "String", [[w] for w in WORDS + PARAM + ["2nd part", "1ST place", "the 3rd rock", "21st-century boy", "10th_street"]]),
    "transliterate": ([("string", "String")], "String", [[w] for w in ACCENTS + WORDS]),
    "underscore": ([("word", "String")], "String", [[w] for w in WORDS + ["HTMLParser", "getHTTPResponseCode", "ABC-DEF", "iPhone", "SQLServer2012"]]),
}

rows = {}
for line in subprocess.run([sys.executable, "-X", "utf8", "-m", "portgauge", "inventory", "todo", "functions"], capture_output=True, text=True, encoding="utf-8", env=env).stdout.splitlines():
    rid, key = line.split("\t")[0], line.split("\t")[1]
    rows[key.split("::")[1]] = (rid, key)
os.makedirs("inputs", exist_ok=True)
for fn, (params, ret, cases) in SPEC.items():
    rid, key = rows[fn]
    p = pg("paths", "--key", key)
    gp = p["graph"] if isinstance(p, dict) else None
    os.makedirs(os.path.dirname(gp), exist_ok=True)
    json.dump({"target_lang": "rust", "target_fn": fn, "params": [{"name": n, "type": t} for n, t in params], "returns": ret}, open(gp, "w", encoding="utf-8"), indent=0)
    json.dump(cases, open(f"inputs/{fn}.json", "w", encoding="utf-8"), ensure_ascii=False)
    pg("inventory", "set", "functions", rid, "target_replace=yes")
    print(fn, len(cases), "cases")
