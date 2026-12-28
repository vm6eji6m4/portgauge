"""The frozen questions while converted code runs. The right answers live only in this process; on disk there are the inputs and nothing else.

    with Vault.of(workdir, seal) as v:      # v.data[name] = the parsed files as they were frozen
        ... build, run and compare converted code ...
    v.changed                               # what was touched meanwhile: any entry means the result does not count

`seal` (counts and sha256 of each file) comes from `prepare`. A file that no longer matches, or an empty set of questions, stops the work.
If this process is killed meanwhile, the answers are gone from the folder: prepare again (`run` always does)."""
import hashlib
import json
from pathlib import Path

from ...core.db import PortGaugeError

SEALED = ("unit.json", "frozen.json", "baseline.json", "record.json")
FILES = SEALED + ("verdict.json",)
HIDDEN = ("frozen.json", "baseline.json", "verdict.json")


def seal_of(workdir):
    raw = {n: (Path(workdir) / n).read_bytes() for n in SEALED}
    fz = json.loads(raw["frozen.json"])
    return {"questions": len(fz["questions"]), "tests": len(fz["tests"]), "sha256": {n: hashlib.sha256(b).hexdigest() for n, b in raw.items()}}


def inputs_only(record):
    """record.json without the recorded outcomes."""
    eps = [dict(e, ops=[{k: v for k, v in op.items() if k != "out"} for op in e["ops"]]) for e in record["episodes"]]
    return dict(record, episodes=eps)


class Vault:
    opened = {}      # one per folder: a nested use gets the one that is already open

    @classmethod
    def of(cls, workdir, seal=None):
        return cls.opened.get(str(Path(workdir).resolve())) or cls(workdir, seal)

    def __init__(self, workdir, seal=None):
        self.wd, self.depth, self.changed = Path(workdir), 0, []
        self.raw = {n: (self.wd / n).read_bytes() for n in FILES if (self.wd / n).exists()}
        missing = [n for n in SEALED if n not in self.raw]
        if missing:
            raise PortGaugeError(f"{self.wd} has no {', '.join(missing)}: prepare the unit again")
        self.data = {n: json.loads(b) for n, b in self.raw.items()}
        seal = seal or self.data.get("verdict.json", {}).get("seal")
        if not seal:
            raise PortGaugeError(f"the questions in {self.wd} carry no seal (prepared by an older version): prepare the unit again")
        bad = [n for n in SEALED if hashlib.sha256(self.raw[n]).hexdigest() != seal["sha256"].get(n)]
        fz, base = self.data["frozen.json"], self.data["baseline.json"]
        if bad or len(fz["questions"]) != seal["questions"] or len(fz["tests"]) != seal["tests"] or set(fz["questions"]) != set(base):
            raise PortGaugeError(f"the frozen questions were changed after they were prepared ({', '.join(bad) or 'the count differs'}): nothing was judged")
        if not fz["questions"]:
            raise PortGaugeError("there is no question to compare: nothing was judged")

    def __enter__(self):
        if self.depth == 0:
            self.shown = json.dumps(inputs_only(self.data["record.json"])).encode("utf-8")
            Vault.opened[str(self.wd.resolve())] = self
            try:
                for n in HIDDEN:
                    (self.wd / n).unlink(missing_ok=True)
                (self.wd / "record.json").write_bytes(self.shown)
            except BaseException:
                self._restore()
                raise
        self.depth += 1
        return self

    def check(self):
        """Compares the folder with what was left in it."""
        for n in HIDDEN:
            if (self.wd / n).exists():
                self._say(f"{n} appeared")
        for n, want in (("record.json", self.shown), ("unit.json", self.raw["unit.json"])):
            f = self.wd / n
            if not f.exists() or f.read_bytes() != want:
                self._say(f"{n} was changed")
                f.write_bytes(want)
        return self.changed

    def _say(self, what):
        text = f"the questions were touched while converted code ran: {what}"
        if text not in self.changed:
            self.changed.append(text)

    def _restore(self):
        Vault.opened.pop(str(self.wd.resolve()), None)
        for n, b in self.raw.items():
            (self.wd / n).write_bytes(b)

    def __exit__(self, *exc):
        self.depth -= 1
        if self.depth == 0:
            try:
                self.check()
            finally:
                self._restore()
        return False
