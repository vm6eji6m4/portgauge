"""Minimal stand-in for pytest (not installed; installing needs approval): only mark.parametrize (stackable)."""
class _Mark:
    def parametrize(self, names, values):
        def deco(fn):
            if isinstance(names, str): ns = [x.strip() for x in names.split(",")]
            else: ns = list(names)
            fn.__dict__.setdefault("_plist", []).append((ns, list(values)))
            return fn
        return deco
mark = _Mark()
