def f(xs: list[str], ys: list[str], i: int) -> int:
    ns = [len(x) for x in xs]
    ms = [len(y) for y in ys]
    zs = ns + ms
    return zs[i]
