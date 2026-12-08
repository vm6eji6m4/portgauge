import difflib

MIN_RATIO = 0.40
BLOCK_MIN = 50


def compare(pre, post):
    """Align two already-normalised strings; return (status, aligned_ratio, changed spans)."""
    sm = difflib.SequenceMatcher(None, pre, post, autojunk=False)
    matched = sum((m.size for m in sm.get_matching_blocks() if m.size >= 2))
    ratio = matched / len(post) if post else 0.0
    if ratio < MIN_RATIO:
        return ('unaligned', ratio, [])
    rows = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == 'equal':
            continue
        if tag == 'replace':
            kind = 'sub'
        elif tag == 'delete':
            kind = 'ins'
        else:
            kind = 'block_del' if j2 - j1 >= BLOCK_MIN else 'del'
        rows.append((j1, j2, i1, i2, kind))
    return ('ok', ratio, rows)
