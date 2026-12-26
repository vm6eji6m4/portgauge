def f(xs: list[str], ys: list[str]) -> str:
    zs = xs or ys
    return ",".join(zs)
