"""Descriptive listening transitions with explicit coverage boundaries."""

from bisect import bisect_right

from .core import DAY

DORMANCY_DAYS = (90, 180, 365)


def classify_transitions(plays, end, gaps, gap_ends):
    """Yield (threshold, transition index, instant) for observed qualifying plays."""
    if not plays:
        return
    yield None, 0, plays[0]
    for index, previous in enumerate(plays):
        following = plays[index + 1] if index + 1 < len(plays) else None
        limit = following or end
        next_gap = bisect_right(gap_ends, previous)
        uncovered = gaps[next_gap][0] if next_gap < len(gaps) else end
        for days in DORMANCY_DAYS:
            due = previous + days * DAY
            if due > limit or due >= end:
                break
            if due <= uncovered:
                yield days, 1, due
            if following is not None and following <= uncovered:
                yield days, 2, following
