"""Distribution and model diagnostics derived from local listening history."""

from collections import defaultdict
from datetime import timedelta
from math import ceil
from statistics import mean

from .core import DAY, TICK
from .model import observe, ordinal

EVALUATION_WINDOWS = (1, 3, 7, 14, 21, 30, 45, 60, 90, 180, 270, 365)
SCATTER_WINDOWS = {7, 14, 30, 60, 90, 180}
SCATTER_LIMIT = 400
HOUR = timedelta(hours=1)


def concentration(values):
    ordered = sorted(value for value in values if value > 0)
    n = len(ordered)
    if not n:
        return None
    total = sum(ordered)
    stride = max(1, ceil(n / 200))
    cumulative = 0
    curve = [[0, 0]]
    for index, value in enumerate(ordered, 1):
        cumulative += value
        if index % stride == 0 or index == n:
            curve.append([100 * index / n, 100 * cumulative / total])
    return dict(
        n=n, curve=curve,
        gini=(2 * sum(i * value for i, value in enumerate(ordered, 1)) / total - n - 1) / n,
        top1=sum(ordered[-ceil(n / 100):]) / total,
        top10=sum(ordered[-ceil(n / 10):]) / total,
    )


def concentration_by_year(tracks, artists):
    result = {}
    for period in set(tracks) | set(artists):
        result[period] = {
            kind: [concentration(value[index] for value in entities.get(period, {}).values()) for index in range(2)]
            for kind, entities in (("track", tracks), ("artist", artists))
        }
    return result


def observed_intervals(start, end, gaps):
    cursor = start
    for gap_start, gap_end in gaps:
        if gap_start >= end:
            break
        if gap_end <= cursor:
            continue
        if gap_start > cursor:
            yield cursor, gap_start
        cursor = max(cursor, gap_end)
    if cursor < end:
        yield cursor, end


def clock_occurrences(start, end, zone, gaps):
    """Count calendar hours that intersect observed time, including repeated DST hours."""
    counts = defaultdict(int)
    previous = None
    for cursor, finish in observed_intervals(start, end, gaps):
        while cursor < finish:
            local = cursor.astimezone(zone)
            offset = local.utcoffset()
            occurrence = (local.date(), local.hour, offset)
            if occurrence != previous:
                counts[(local.year, local.weekday() * 24 + local.hour)] += 1
                previous = occurrence
            subhour = timedelta(minutes=local.minute, seconds=local.second, microseconds=local.microsecond)
            boundary = min(finish, cursor + HOUR - subhour)
            # A transition inside an hour can create a partial or repeated local hour.
            if (boundary - TICK).astimezone(zone).utcoffset() != offset:
                left, right = cursor, boundary
                while right - left > TICK:
                    middle = left + (right - left) // 2
                    if middle.astimezone(zone).utcoffset() == offset:
                        left = middle
                    else:
                        right = middle
                boundary = right
            cursor = boundary
    return counts


def clock_by_year(clock, start, end, zone, gaps):
    occurrences = clock_occurrences(start, end, zone, gaps)
    years = sorted({year for year, _ in occurrences} | {year for year, _ in clock})
    return {year: [clock.get((year, cell), [0, 0, 0]) + [occurrences[year, cell]] for cell in range(168)]
            for year in years}


def model_diagnostics(tracks, predictors, days, evaluating=None):
    """Compare fixed models against fully observed first-year outcomes."""
    if not tracks:
        return None
    outcomes = {track.id: track.metrics(track.discovery, track.discovery + days * DAY) for track in tracks}
    actual_ranks = ordinal(outcomes.items())
    # Keep actual top tracks and an evenly spaced identifier sample for the scatter.
    top = {track_id for track_id, rank in actual_ranks.items() if rank <= 100}
    remaining = sorted(set(actual_ranks) - top)
    slots = min(len(remaining), SCATTER_LIMIT - len(top))
    sampled = top | {remaining[i * len(remaining) // slots] for i in range(slots)}
    metadata = {track.id: track.name(track.discovery + TICK) for track in tracks if track.id in sampled}
    summaries, scatter = {}, {}
    n = len(tracks)
    windows = [age for age in EVALUATION_WINDOWS if age <= days]
    for index, age in enumerate(windows, 1):
        if evaluating:
            evaluating(index, len(windows))
        observations = [observe(track, track.discovery + age * DAY, days) for track in tracks]
        estimates = [[model.predict(obs) for obs in observations] for model in predictors]
        ranges = [[model.bounds(obs, p)[0] for obs, p in zip(observations, series)]
                  for model, series in zip(predictors, estimates)]
        rows = []
        for series, intervals in zip(estimates, ranges):
            ranks = ordinal((obs.track_id, p) for obs, p in zip(observations, series))
            errors = [p[0] - outcomes[obs.track_id][0] for obs, p in zip(observations, series)]
            measured = [lo <= outcomes[obs.track_id][0] <= hi for obs, (lo, hi) in zip(observations, intervals) if lo is not None]
            rows.append(dict(n=n, mae=mean(map(abs, errors)), bias=mean(errors),
                             spearman=1 - 6 * sum((rank - ranks[key]) ** 2 for key, rank in actual_ranks.items())
                             / (n * (n * n - 1)) if n > 1 else None,
                             top100=sum(rank <= 100 and ranks[key] <= 100 for key, rank in actual_ranks.items()) / min(n, 100),
                             coverage=mean(measured) if measured else None))
        summaries[age] = rows
        if age in SCATTER_WINDOWS:
            scatter[age] = [
                [obs.track_id, obs.plays, outcomes[obs.track_id][0],
                 *[[series[i][0], *intervals[i]] for series, intervals in zip(estimates[:2], ranges[:2])]]
                for i, obs in enumerate(observations) if obs.track_id in sampled
            ]
    return dict(metadata=metadata, summaries=summaries, scatter=scatter)
