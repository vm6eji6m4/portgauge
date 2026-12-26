def f(k: int, xs: list[str]) -> bool:
    ns = [len(x) for x in xs]
    return k not in ns
