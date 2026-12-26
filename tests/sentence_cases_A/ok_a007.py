def f(xs: list[str], ys: list[str]) -> bool:
    ns = [len(x) for x in xs]
    ms = [len(y) for y in ys]
    return ns == ms
