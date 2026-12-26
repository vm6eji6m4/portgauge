def f(xs: list[str], ys: list[str]) -> str:
    zs = xs + ys
    return ",".join(zs)


def g(xs: list[str], ys: list[str]) -> int:
    return len(xs + ys)
