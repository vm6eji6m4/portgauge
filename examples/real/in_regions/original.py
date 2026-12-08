def in_regions(t: float, regions) -> bool:
    """Is t inside one of the half-open [start, end) regions?"""
    return any((a <= t < b for a, b in regions))
