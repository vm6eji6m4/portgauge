"""Small shop-shelf helpers, made up for the self-test of the judge."""

LIMIT = 4096


def page(index: int, size: int) -> int:
    """which page an item is on"""
    if size == 0:
        raise ValueError("size is zero")
    return index // size


def whole(price: float) -> int:
    """price in whole coins"""
    return round(price)


def short(name: str, width: int) -> str:
    """a label of at most `width` characters"""
    if len(name) <= width:
        return name
    return name[: max(width - 1, 0)] + "~"


def same(a: str, b: str) -> bool:
    """two labels for the same thing"""
    return a.lower() == b.lower()


def count(words: list[str]) -> dict[str, int]:
    """how often each word comes, in the order first seen"""
    out: dict[str, int] = {}
    for w in words:
        out[w] = out.get(w, 0) + 1
    return out


def fee(weight: int) -> int:
    """postage"""
    if weight < 0:
        raise ValueError("negative weight")
    if weight >= LIMIT:
        return 7 + weight // 512
    return 3


def total(parts: list[int]) -> int:
    """sum of all parts"""
    s = 0
    for p in parts:
        s += p
    return s


def checksum(text: str) -> int:
    """a number for a text"""
    h = 17
    for c in text:
        h = (h * 31 + ord(c)) % 1000003
    return h


def drop_low(items: list[int], low: int) -> int:
    """takes everything below `low` out of the list itself; how many went"""
    before = len(items)
    items[:] = [x for x in items if x >= low]
    return before - len(items)
