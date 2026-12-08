def covered_seconds(segments) -> float:
    """Length of time covered by the segments, counting overlaps once."""
    iv = sorted(((float(s['start']), float(s['end'])) for s in segments or [] if s.get('end') is not None and s.get('start') is not None))
    tot, cur_a, cur_b = (0.0, None, None)
    for a, b in iv:
        if cur_b is None or a > cur_b:
            if cur_b is not None:
                tot += cur_b - cur_a
            cur_a, cur_b = (a, b)
        else:
            cur_b = max(cur_b, b)
    if cur_b is not None:
        tot += cur_b - cur_a
    return tot
