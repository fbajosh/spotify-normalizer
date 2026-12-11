"""Fit listening curves and evaluate historical predictions without future inputs."""

from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
from math import expm1, log1p, sqrt
from statistics import mean, median

from .core import DAY, TICK

SHAPES = {
    "linear": (1,),
    "log": (0.01, 0.03, 0.1, 0.3, 1, 3, 10, 30),
    "power": (0.05, 0.1, 0.2, 0.35, 0.5, 0.7, 1),
    "exponential": (0.005, 0.01, 0.03, 0.1, 0.3, 1, 3),
    "hybrid": (0.005, 0.01, 0.03, 0.1, 0.3, 1, 3),
}


def shape(family, t, rate):
    if family == "log":
        return log1p(rate * t)
    if family == "power":
        return t ** rate
    if family in ("exponential", "hybrid"):
        return -expm1(-rate * t)
    return t


def curve(family, rate, weight, observed):
    days = len(observed) - 1
    if family in ("empirical", "conditional"):
        return observed
    baseline = observed[0]
    return [baseline + (1 - baseline) * (
        weight * shape(family, day, rate) / shape(family, days, rate) + (1 - weight) * day / days
    ) for day in range(days + 1)]


def percentile(values, fraction):
    index = fraction * (len(values) - 1)
    low = int(index)
    return values[low] + (values[min(low + 1, len(values) - 1)] - values[low]) * (index - low)


def age_group(age):
    return bisect_left((1, 3, 7, 14, 30, 60, 90, 180, 270), age)


@dataclass(frozen=True)
class Observation:
    track_id: str
    age: float
    plays: int
    duration: int
    last_play_age: float

    @property
    def group(self):
        return (age_group(self.age), bisect_left((1, 2, 4, 8), self.plays),
                self.last_play_age >= max(1, self.age / 2))


def observe(track, end, days):
    end = min(end, track.discovery + days * DAY)
    start = bisect_left(track.times, track.discovery)
    stop = bisect_left(track.times, end)
    last = next((track.times[i] for i in range(stop - 1, start - 1, -1)
                 if track.events[i]["is_trackplay"]), track.discovery)
    plays, duration = track.metrics(track.discovery, end)
    return Observation(track.id, (end - track.discovery) / DAY, plays, duration, (end - last) / DAY)


def counts(obs):
    return obs.plays, obs.duration


def snapshots(track, days):
    for day in (0.25, 0.5, 0.75, *windows(days)):
        yield observe(track, track.discovery + day * DAY, days)


def windows(days):
    return sorted(set(range(1, min(days, 30) + 1)) | {day for day in (45, 60, 90, 120, 180, 270, days) if day <= days})


@dataclass
class Predictor:
    family: str
    fractions: list
    parameters: list
    days: int
    strength: int = 0
    groups: dict | None = None
    intervals: dict | None = None

    @property
    def name(self):
        return f"conditional_{self.strength}" if self.strength else self.family

    def fraction(self, metric, age):
        lower = int(age)
        upper = min(lower + 1, self.days)
        values = self.fractions[metric]
        return values[lower] + (values[upper] - values[lower]) * (age - lower)

    def predict(self, obs):
        actual = counts(obs)
        if obs.age >= self.days or self.family == "raw":
            return actual
        if self.family == "linear_baseline":
            return tuple(value * self.days / max(obs.age, 1) for value in actual)
        remaining = tuple(value / self.fraction(i, obs.age) - value for i, value in enumerate(actual))
        if self.groups and (group := self.groups.get(obs.group)):
            n, plays, duration = group
            weight = n / (n + self.strength)
            remaining = tuple(weight * avg + (1 - weight) * base for avg, base in zip((plays, duration), remaining))
        return tuple(value + max(0, rest) for value, rest in zip(actual, remaining))

    def bounds(self, obs, prediction):
        actual = counts(obs)
        if obs.age >= self.days:
            return tuple((value, value) for value in actual)
        if not self.intervals:
            return ((None, None), (None, None))
        bounds = self.intervals.get(str(obs.group)) or self.intervals.get(str(age_group(obs.age))) or self.intervals["all"]
        return tuple(
            (max(value, estimate + low), max(value, estimate + high))
            for value, estimate, (low, high) in zip(actual, prediction, bounds)
        )

    def serialize(self):
        return {
            "family": self.family, "name": self.name, "lifecycle_days": self.days,
            "fractions": dict(zip(("trackplays", "milliseconds"), self.fractions)),
            "parameters": self.parameters, "conditional_prior_strength": self.strength,
            "conditional_remaining_means": [
                {"group": list(group), "samples": stats[0], "plays": stats[1], "milliseconds": stats[2]}
                for group, stats in sorted((self.groups or {}).items())
            ],
            "prediction_intervals": self.intervals,
        }


@dataclass
class MetricModels:
    plays: Predictor
    duration: Predictor

    @property
    def name(self):
        return f"{self.plays.name} / {self.duration.name}"

    def predict(self, obs):
        return self.plays.predict(obs)[0], self.duration.predict(obs)[1]

    def bounds(self, obs, prediction):
        return self.plays.bounds(obs, prediction)[0], self.duration.bounds(obs, prediction)[1]

    def serialize(self):
        return {"name": self.name, "trackplays": self.plays.serialize(),
                "milliseconds": self.duration.serialize()}


def fit(tracks, config):
    days = config.lifecycle_days
    totals = [0, 0]
    weighted = [[0] * (days + 1) for _ in range(2)]
    unweighted = [[0.0] * (days + 1) for _ in range(2)]
    remaining = defaultdict(lambda: [0, 0, 0])
    for track in tracks:
        discovery = track.discovery
        outcome = track.metrics(discovery, discovery + days * DAY)
        for metric, total in enumerate(outcome):
            totals[metric] += total
        for day in range(days + 1):
            end = discovery + day * DAY if day else discovery + TICK
            for metric, value in enumerate(track.metrics(discovery, end)):
                weighted[metric][day] += value
                unweighted[metric][day] += value / outcome[metric]
        # Sample each age/intensity bucket once per track for conditional means.
        groups = defaultdict(list)
        for obs in snapshots(track, days):
            if obs.age < days:
                groups[obs.group].append(tuple(final - current for final, current in zip(outcome, counts(obs))))
        for key, samples in groups.items():
            remaining[key][0] += 1
            remaining[key][1] += mean(pair[0] for pair in samples)
            remaining[key][2] += mean(pair[1] for pair in samples)
    means = {key: (n, plays / n, ms / n) for key, (n, plays, ms) in remaining.items()}
    empirical = [[value / total for value in series] for series, total in zip(weighted, totals)]
    typical = [[value / len(tracks) for value in series] for series in unweighted]
    models = []
    for family in config.candidate_families:
        if family in ("empirical", "conditional"):
            strengths = (10, 50, 200) if family == "conditional" else (0,)
            models.extend(Predictor(family, empirical, [], days, strength, means if strength else None)
                          for strength in strengths)
            continue
        fractions, parameters = [], []
        for target in empirical:
            best = min(
                ((sum((a - b) ** 2 for a, b in zip(target, estimate)), rate, weight, estimate)
                 for rate in SHAPES[family] for weight in ((0.25, 0.5, 0.75, 0.9) if family == "hybrid" else (1,))
                 for estimate in (curve(family, rate, weight, target),)),
                key=lambda option: option[0],
            )
            fractions.append(best[3])
            parameters.append({"rate": best[1], "shape_weight": best[2], "curve_squared_error": best[0]})
        models.append(Predictor(family, fractions, parameters, days))
    return models, empirical, typical


def evaluation_rows(tracks, end, days):
    rows = []
    for track in tracks:
        if track.discovery >= end:
            continue
        outcome = track.metrics(track.discovery, track.discovery + days * DAY)
        rows.append((observe(track, end, days), outcome))
    return rows


def calibrate(model, tracks, confidence):
    buckets = defaultdict(list)
    for track in tracks:
        start = track.discovery
        outcome = track.metrics(start, start + model.days * DAY)
        groups = defaultdict(list)
        for obs in snapshots(track, model.days):
            if obs.age >= model.days:
                continue
            residual = tuple(actual - estimate for actual, estimate in zip(outcome, model.predict(obs)))
            groups[str(obs.group)].append(residual)
            groups[str(age_group(obs.age))].append(residual)
            groups["all"].append(residual)
        for key, pairs in groups.items():
            buckets[key].extend(pairs)
    tail = (1 - confidence) / 2
    model.intervals = {
        key: [(percentile(series, tail), percentile(series, 1 - tail))
              for series in (sorted(column) for column in zip(*pairs))]
        for key, pairs in buckets.items() if len(pairs) >= 50 or key == "all"
    }


def rank_key(values, track_id):
    return -values[0], -values[1], track_id


def ordinal(entries):
    return {key: position for position, (key, _) in enumerate(
        sorted(entries, key=lambda pair: rank_key(pair[1], pair[0])), start=1
    )}


def kendall(permutation):
    size = len(permutation)
    tree = [0] * (size + 1)
    inversions = 0
    for position, rank in enumerate(permutation):
        index, before = rank, 0
        while index:
            before += tree[index]
            index -= index & -index
        inversions += position - before
        while rank <= size:
            tree[rank] += 1
            rank += rank & -rank
    return 1 - 4 * inversions / (size * (size - 1))


def score(rows, model):
    if not rows:
        return {"n": 0}
    n = len(rows)
    predictions = [(obs, actual, model.predict(obs)) for obs, actual in rows]
    actual_ranks = ordinal((obs.track_id, actual) for obs, actual, _ in predictions)
    estimated_ranks = ordinal((obs.track_id, estimate) for obs, _, estimate in predictions)
    differences = [actual_ranks[key] - estimated_ranks[key] for key in actual_ranks]
    result = dict(n=n, rank_mae=mean(map(abs, differences)))
    if n > 1:
        result["spearman"] = 1 - 6 * sum(d * d for d in differences) / (n * (n * n - 1))
        result["kendall"] = kendall([estimated_ranks[key] for key in actual_ranks])
    for top in (10, 25, 100):
        result[f"top{top}"] = sum(actual_ranks[key] <= top and estimated_ranks[key] <= top
                                 for key in actual_ranks) / min(n, top)
    for i, label in enumerate(("plays", "duration")):
        errors = [estimate[i] - actual[i] for _, actual, estimate in predictions]
        relative = [(estimate[i] - actual[i]) / actual[i] for _, actual, estimate in predictions]
        intervals = [(actual[i], *model.bounds(obs, estimate)[i]) for obs, actual, estimate in predictions]
        measured = [(actual, low, high) for actual, low, high in intervals if low is not None]
        for key, stat in {
            "mae": mean(map(abs, errors)), "rmse": sqrt(mean(e * e for e in errors)),
            "median_ae": median(map(abs, errors)), "bias": mean(errors),
            "mean_relative_error": mean(relative),
            "coverage": mean(low <= actual <= high for actual, low, high in measured) if measured else None,
            "interval_width": mean(high - low for _, low, high in measured) if measured else None,
        }.items():
            result[f"{label}_{key}"] = stat
    return result
