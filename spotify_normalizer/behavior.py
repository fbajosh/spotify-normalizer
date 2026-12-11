"""Empirical listening summaries and sensitivity checks."""

from bisect import bisect_left
from collections import defaultdict
from statistics import mean, median

from .core import DAY
from .io import report, table, write_csv
from .model import percentile
from .presentation import curve_chart


def behavior_products(root, training, curves, config, tracks, year_start, year_end, results):
    days = config.lifecycle_days
    per_track = []
    sampled = defaultdict(list)
    for track in training:
        start = track.discovery
        end = start + days * DAY
        plays, ms = track.metrics(start, end)
        first = bisect_left(track.times, start)
        stop = bisect_left(track.times, end)
        qualified = [track.times[i] for i in range(first, stop) if track.events[i]["is_trackplay"]]
        milestones = {
            fraction: (qualified[next(i for i in range(plays) if i + 1 >= plays * fraction)] - start) / DAY
            for fraction in (0.25, 0.50, 0.75, 0.90)
        }
        known_skips = [track.events[i]["skipped"] for i in range(first, stop) if track.events[i]["skipped"] is not None]
        qualified_ms = sum(track.events[i]["ms_played"] for i in range(first, stop) if track.events[i]["is_trackplay"])
        remaining = track.metrics(start + min(30, days) * DAY, end)[0]
        per_track.append(dict(
            canonical_track_id=track.id, discovery_year=start.astimezone(config.zone).year,
            first_year_trackplays=plays, first_year_ms=ms, first_year_qualified_ms=qualified_ms,
            first_year_playback_events=stop - first, mean_trackplay_ms=qualified_ms / plays,
            qualification_rate=plays / (stop - first), skip_rate=mean(known_skips) if known_skips else None,
            first_week_trackplays=track.metrics(start, start + min(7, days) * DAY)[0],
            plays_after_day_30=remaining, exposure_to_discovery_days=(start - track.first_exposure) / DAY,
            **{f"days_to_{int(frac * 100)}pct": value for frac, value in milestones.items()},
        ))
        for day in sorted({min(day, days) for day in (1, 3, 7, 14, 21, 30, 60, 90, 180, 270, days)}):
            observed = track.metrics(start, start + day * DAY)
            sampled[day].append((observed[0] / plays, observed[1] / ms, plays, ms))
    intervals = []
    for day, values in sorted(sampled.items()):
        play, duration, totals, ms_totals = map(list, zip(*values))
        distribution = dict(day=day, tracks=len(values))
        for label, series, weights in (("trackplays", play, totals), ("duration", duration, ms_totals)):
            series_sorted = sorted(series)
            distribution.update({f"{label}_mean": mean(series), f"{label}_median": median(series),
                                 f"{label}_p10": percentile(series_sorted, .10), f"{label}_p25": percentile(series_sorted, .25),
                                 f"{label}_p75": percentile(series_sorted, .75), f"{label}_p90": percentile(series_sorted, .90),
                                 f"{label}_weighted": sum(f * w for f, w in zip(series, weights)) / sum(weights)})
        intervals.append(distribution)
    cohorts = defaultdict(list)
    for row in per_track:
        cohorts[row["discovery_year"]].append(row)
    cohort_rows = [dict(discovery_year=year, tracks=len(rows),
                        median_first_year_trackplays=median(row["first_year_trackplays"] for row in rows),
                        share_with_plays_after_day_30=mean(bool(row["plays_after_day_30"]) for row in rows),
                        median_exposure_to_discovery_days=median(row["exposure_to_discovery_days"] for row in rows))
                   for year, rows in sorted(cohorts.items())]
    intensity = defaultdict(list)
    for row in per_track:
        intensity[row["first_week_trackplays"]].append(row)
    intensity_summary = [dict(first_week_trackplays=plays, tracks=len(rows),
                              median_first_year_trackplays=median(row["first_year_trackplays"] for row in rows),
                              share_with_plays_after_day_30=mean(bool(row["plays_after_day_30"]) for row in rows))
                         for plays, rows in sorted(intensity.items())]
    sensitivity = threshold_sensitivity(tracks, training, year_start, year_end, config)
    candidate = [row for row in results if row["window"] == "annual"]
    daily = []
    if curves:
        weighted, typical = curves
        for day in range(days + 1):
            row = dict(day=day)
            for name, series in zip(("play_weighted", "duration_weighted", "typical_play", "typical_duration"), weighted + typical):
                row[f"{name}_cumulative"] = series[day]
                row[f"{name}_daily_share"] = series[day] - (series[day - 1] if day else 0)
            daily.append(row)
    write_csv(root / "behavior_daily_curves.csv", daily)
    write_csv(root / "behavior_windows.csv", intervals)
    write_csv(root / "behavior_tracks.csv", per_track)
    write_csv(root / "behavior_initial_intensity.csv", intensity_summary)
    write_csv(root / "threshold_sensitivity.csv", sensitivity)
    chart = []
    if curves:
        chart.append(curve_chart("Empirical cumulative listening", dict(zip(
            ("Play-weighted trackplays", "Duration-weighted milliseconds", "Typical trackplay curve",
             "Typical duration curve"), weighted + typical))))
    if training:
        most_played = sorted(training, key=lambda t: (-t.metrics(t.discovery, t.discovery + days * DAY)[0], t.id))[:12]
        individual = {}
        for track in most_played:
            start = track.discovery
            end = start + days * DAY
            label = track.name(end)
            name = " · ".join(piece for piece in (label["track"], label["artist"], track.id) if piece)
            plays, _ = track.metrics(start, end)
            individual[name] = [track.metrics(start, start + day * DAY)[0] / plays for day in range(days + 1)]
        chart.append(curve_chart("Individual trackplay lifecycles", individual))
    report(root / "listening_behavior.html", "Listening behavior", [
        "The aggregate chart shows the model fitting sample. Distributions, retention and initial intensity cover the complete development tracks. The individual chart shows the highest-played tracks in that sample.",
        "The candidate comparison evaluates fitted predictions on a separate chronological development split. The threshold analysis is diagnostic and leaves the configured production threshold unchanged.",
    ], [*chart, table("Listening windows and distributions", intervals), table("Cohort behavior", cohort_rows),
        table("Relationship between early and first-year listening", intensity_summary),
        table("Time to listening milestones and initial intensity", per_track),
        table("Trackplay threshold sensitivity", sensitivity), table("Candidate models", candidate)])


def threshold_sensitivity(tracks, training, start, end, config):
    baseline = set()
    scores = []
    for threshold in sorted({15_000, 30_000, 60_000, config.threshold_ms}):
        ranked = []
        for track in tracks:
            values = [event["ms_played"] for event in track.events if start <= event["playback_end_utc"] < end]
            if values:
                ranked.append((sum(value > threshold for value in values), sum(values), track.id))
        ranked.sort(key=lambda row: (-row[0], -row[1], row[2]))
        top = {key for plays, _, key in ranked[:25] if plays}
        if threshold == config.threshold_ms:
            baseline = top
        shares = []
        for track in training:
            moments = [event["playback_end_utc"] for event in track.events if event["ms_played"] > threshold]
            if not moments:
                continue
            first = moments[0]
            if first > track.discovery:
                continue
            horizon = first + config.lifecycle_days * DAY
            total = sum(instant < horizon for instant in moments)
            shares.append(sum(instant < min(horizon, first + 7 * DAY) for instant in moments) / total)
        scores.append((threshold, top, sum(row[0] for row in ranked), shares))
    return [dict(threshold_ms=threshold, calendar_trackplays=count, top25_overlap=len(top & baseline),
                 development_track_count=len(shares), mean_first_week_fraction=mean(shares) if shares else None)
            for threshold, top, count, shares in scores]
