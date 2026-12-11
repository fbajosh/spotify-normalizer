"""Report analytics over observed playback windows. Raw events remain in the worker."""

from bisect import bisect_left
from collections import defaultdict
from datetime import date, timedelta

from .advanced import clock_by_year, concentration_by_year
from .core import DAY, complete, year_boundary
from .exploratory import DORMANCY_DAYS, classify_transitions

INITIAL_WINDOWS = (7, 14, 30, 60)


def events_before(track, end, start=None):
    left = bisect_left(track.times, start) if start else 0
    return track.events[left:bisect_left(track.times, end)]


def point_identity(track, end, zone):
    name = track.name(end)
    return dict(id=track.id, track=name["track"], artist=name["artist"],
                discovery=track.discovery.astimezone(zone).date())


def discovery_points(rows, by_id, end, zone):
    return [
        dict(**point_identity(by_id[row["canonical_track_id"]], end, zone),
             observed=row["observed_first_year_trackplays"],
             estimate=row["projected_first_year_trackplays"], multiplier=row["trackplay_multiplier"],
             age=row["track_age_days"], rank=row["normalized_rank"])
        for row in rows if row["projected_first_year_trackplays"] is not None
    ]


def active_window(events):
    plays = [event for event in events if event["is_trackplay"]]
    if not plays:
        return None
    return dict(plays=len(plays), days=len({e["reporting_date"] for e in plays}),
                first=plays[0]["reporting_date"], last=plays[-1]["reporting_date"])


def month_start(day):
    return date(day.year, day.month, 1)


def next_month(day):
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1)


def visualization_data(tracks, year, end, zone, coverage_start, gaps, full_years, plans):
    start = year_boundary(year, zone)
    last_date = (end - timedelta(microseconds=1)).astimezone(zone).date()
    first_date = coverage_start.astimezone(zone).date()
    washout = plans["washout"]
    first_observed_through = washout if washout is not None else first_date.year
    months = defaultdict(lambda: [[0, 0] for _ in range(6)])
    cohorts = [defaultdict(int), defaultdict(int)]
    retention = [defaultdict(lambda: [0, 0, 0]), defaultdict(lambda: [0, 0, 0])]
    historical, calendar = [], []
    track_activity, artist_activity = defaultdict(dict), defaultdict(lambda: defaultdict(lambda: [0, 0]))
    clock = defaultdict(lambda: [0, 0, 0])
    artist_tracks, artist_days = defaultdict(set), defaultdict(set)
    gaps_end = [finish for _, finish in gaps]
    discoveries = defaultdict(int)
    transitions = {days: defaultdict(lambda: [0, 0]) for days in DORMANCY_DAYS}
    for track in tracks:
        events = events_before(track, end)
        if not events:
            continue
        discovery = track.discovery if track.discovery and track.discovery < end else None
        year_discovered = discovery.astimezone(zone).year if discovery else None
        yearly = defaultdict(lambda: [0, 0])
        discovery_seen = False
        play_times = []
        for event in events:
            timestamp = event["playback_end_utc"]
            age = (timestamp - discovery) / DAY if discovery else -1
            age_category = min(4, int(age // 365)) if age >= 0 and year_discovered > first_observed_through else 5
            values = months[month_start(event["reporting_date"])][age_category]
            values[0] += event["is_trackplay"]
            values[1] += event["ms_played"]
            year_values = yearly[event["reporting_year"]]
            year_values[0] += event["is_trackplay"]
            year_values[1] += event["ms_played"]
            weekday = event["reporting_date"].weekday()
            hour = int(event["playback_end_local"][11:13])
            clock_cell = clock[event["reporting_year"], weekday * 24 + hour]
            clock_cell[0] += event["is_trackplay"]
            clock_cell[1] += event["ms_played"]
            if event["is_trackplay"] and not discovery_seen:
                clock_cell[2] += 1
                discovery_seen = True
            if event["is_trackplay"]:
                play_times.append(timestamp)
            if event["artist"]:
                for period in (event["reporting_year"], "all"):
                    artist_values = artist_activity[period][event["artist"]]
                    artist_values[0] += event["is_trackplay"]
                    artist_values[1] += event["ms_played"]
                    if event["is_trackplay"]:
                        key = period, event["artist"]
                        artist_tracks[key].add(track.id)
                        artist_days[key].add(event["reporting_date"])
        for period, values in yearly.items():
            track_activity[period][track.id] = values
        track_activity["all"][track.id] = [sum(p[0] for p in yearly.values()), sum(p[1] for p in yearly.values())]
        if not discovery:
            continue
        for days, kind, instant in classify_transitions(play_times, end, gaps, gaps_end):
            month = month_start(instant.astimezone(zone).date())
            if kind:
                transitions[days][month][kind - 1] += 1
            else:
                discoveries[month] += 1
        identity = point_identity(track, end, zone)
        current = active_window(events_before(track, end, start))
        if current:
            calendar.append(dict(**identity, **current))
        repeated = sum(stats[0] for stats in yearly.values()) >= 2
        for population in range(1 + repeated):
            cohorts[population][year_discovered] += 1
            for listening_year, (plays, duration) in yearly.items():
                if listening_year < year_discovered:
                    continue
                bucket = retention[population][year_discovered, listening_year]
                bucket[0] += plays > 0
                bucket[1] += plays
                bucket[2] += duration
        if complete(track, end, 365, gaps):
            first_year = events_before(track, discovery + 365 * DAY, discovery)
            amounts = [track.metrics(discovery, discovery + window * DAY)[0] for window in INITIAL_WINDOWS]
            last = next(event["playback_end_utc"] for event in reversed(first_year) if event["is_trackplay"])
            second = ((play_times[1] - discovery) / DAY
                      if len(play_times) > 1 and play_times[1] < discovery + 365 * DAY else None)
            historical.append(dict(**identity, **active_window(first_year), initial=amounts,
                                   span=(last - discovery) / DAY, secondPlay=second))

    periods = []
    month = month_start(first_date)
    gap_dates = [(a.astimezone(zone).date(), (b - timedelta(microseconds=1)).astimezone(zone).date()) for a, b in gaps]
    while month <= last_date:
        finish = next_month(month)
        incomplete = month < first_date or finish - timedelta(days=1) > last_date or any(
            a < finish and b >= month for a, b in gap_dates
        )
        activity = months.get(month, None if incomplete else [[0, 0] for _ in range(6)])
        periods.append(dict(month=month.isoformat()[:7], activity=activity, incomplete=incomplete,
                            discoveries=discoveries[month], transitions=[transitions[days].get(month, [0, 0])
                                                                         for days in DORMANCY_DAYS]))
        month = finish
    return dict(historical=historical, calendar=calendar, months=periods,
                years=list(range(first_date.year, year + 1)), completeYears=full_years,
                firstObservedThrough=first_observed_through,
                concentration=concentration_by_year(track_activity, artist_activity),
                clock=clock_by_year(clock, coverage_start, end, zone, gaps),
                artistLoyalty={
                    period: [
                        [artist, plays, duration, len(artist_tracks[period, artist]), len(artist_days[period, artist])]
                        for artist, (plays, duration) in stats.items() if plays
                    ] for period, stats in artist_activity.items()
                },
                retention=[
                    [dict(discovery=discovery_year, listening=listening_year, size=size,
                          played=retention[i].get((discovery_year, listening_year), (0, 0, 0))[0],
                          plays=retention[i].get((discovery_year, listening_year), (0, 0, 0))[1],
                          duration=retention[i].get((discovery_year, listening_year), (0, 0, 0))[2])
                     for discovery_year, size in sorted(cohorts[i].items())
                     for listening_year in range(discovery_year, year + 1)]
                    for i in range(2)
                ])


def track_history(track, end, zone, gaps):
    discovery = track.discovery
    year_end = min(end, discovery + 365 * DAY)
    first_year = defaultdict(int)
    lifetime = defaultdict(int)
    last_play = None
    active_days = set()
    for event in events_before(track, end, discovery):
        if not event["is_trackplay"]:
            continue
        last_play = event["reporting_date"]
        lifetime[month_start(last_play).isoformat()[:7]] += 1
        if event["playback_end_utc"] < year_end:
            first_year[int((event["playback_end_utc"] - discovery) / DAY)] += 1
            active_days.add(last_play)
    plays, duration = track.metrics(discovery, year_end)
    return dict(
        **track.name(end), discovery=discovery.astimezone(zone).date(),
        firstExposure=track.first_exposure.astimezone(zone).date(), lastPlay=last_play,
        through=(end - timedelta(microseconds=1)).astimezone(zone).date(),
        plays=plays, duration=duration, activeDays=len(active_days),
        age=min(365, max(0, (year_end - discovery) / DAY)),
        complete=complete(track, end, 365, gaps),
        firstYear=list(first_year.items()), lifetime=list(sorted(lifetime.items())),
        gaps=[dict(start=a.astimezone(zone).date(), end=b.astimezone(zone).date(),
                   ageStart=max(0, (a - discovery) / DAY), ageEnd=min(365, (b - discovery) / DAY))
              for a, b in gaps if a < end and discovery < b],
    )
