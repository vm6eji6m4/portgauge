"""Three small functions used by the tutorial (docs/TUTORIAL.md)."""
import math


def clamp(x, lo, hi):
    return max(lo, min(x, hi))


def floor_div(a, b):
    return a // b


def hypot(a, b):
    return math.sqrt(a * a + b * b)
