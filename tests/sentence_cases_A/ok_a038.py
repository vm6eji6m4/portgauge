def f(xs: list[str], n: int, i: int) -> int:
    ns = [len(x) for x in xs]
    ms = ns * n
    return ms[i]
