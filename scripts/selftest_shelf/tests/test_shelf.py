"""The program's own tests, as a small project has them: ordinary values, few corners. They do not reach most of the traps on purpose
(no negative page, no price ending in .5, no text outside ASCII, no large sum)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import shelf  # noqa: E402


@pytest.mark.parametrize("i,size,want", [(0, 10, 0), (9, 10, 0), (10, 10, 1), (25, 10, 2), (99, 25, 3), (7, 1, 7)])
def test_page(i, size, want):
    assert shelf.page(i, size) == want


def test_page_zero():
    with pytest.raises(ValueError, match="size is zero"):
        shelf.page(3, 0)


@pytest.mark.parametrize("p,want", [(1.2, 1), (1.8, 2), (0.0, 0), (99.99, 100), (12.0, 12)])
def test_whole(p, want):
    assert shelf.whole(p) == want


@pytest.mark.parametrize("n,w,want", [("apple", 10, "apple"), ("apple", 5, "apple"), ("pineapple", 5, "pine~"), ("fig", 1, "~"), ("", 3, "")])
def test_short(n, w, want):
    assert shelf.short(n, w) == want


@pytest.mark.parametrize("a,b,want", [("Milk", "milk", True), ("Milk", "Silk", False), ("", "", True), ("A1", "a1", True)])
def test_same(a, b, want):
    assert shelf.same(a, b) is want


def test_count():
    assert shelf.count(["b", "a", "b"]) == {"b": 2, "a": 1}
    assert shelf.count([]) == {}
    assert shelf.count(["x"] * 5 + ["y", "z", "y"]) == {"x": 5, "y": 2, "z": 1}


@pytest.mark.parametrize("w,want", [(0, 3), (1, 3), (500, 3), (5000, 16), (10000, 26)])
def test_fee(w, want):
    assert shelf.fee(w) == want


def test_fee_negative():
    with pytest.raises(ValueError, match="negative weight"):
        shelf.fee(-1)


@pytest.mark.parametrize("p,want", [([], 0), ([1, 2, 3], 6), ([10, -4], 6), (list(range(100)), 4950)])
def test_total(p, want):
    assert shelf.total(p) == want


def test_checksum():
    assert shelf.checksum("") == 17
    assert shelf.checksum("milk") != shelf.checksum("klim")
    assert 0 <= shelf.checksum("the quick brown fox " * 50) < 1000003


def test_drop_low():
    x = [5, 1, 9, 2]
    assert shelf.drop_low(x, 3) == 2
    assert x == [5, 9]
    assert shelf.drop_low(x, 0) == 0
