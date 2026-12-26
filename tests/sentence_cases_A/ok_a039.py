def f(xs: list[str]) -> str:
    ys = list(xs)
    return ",".join(ys)


def g(xs: list[str], i: int) -> int:
    ns = [len(x) for x in xs]
    ms = list(ns)
    return ms[i]
