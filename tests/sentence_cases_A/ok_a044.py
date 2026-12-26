def f(xs: list[str]) -> int:
    ns = [len(x) for x in xs]
    ms = ns[:-1]
    return len(ms)


def g(xs: list[str], i: int) -> int:
    ns = [len(x) for x in xs]
    ms = ns[:-2]
    return ms[i]
