def f(xs: list[str]) -> str:
    return ",".join(xs[:-1])


def g(xs: list[str]) -> str:
    return ",".join(xs[:-3])


def h(xs: list[str]) -> int:
    return len(xs[:-0])
