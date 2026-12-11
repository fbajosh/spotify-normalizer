"""Chronological splits, cutoff selection, and annual ranking products."""

from collections import defaultdict
from datetime import date, datetime
from statistics import mean

from .core import DAY, complete, reporting_cohort, year_boundary
from .model import MetricModels, Predictor, calibrate, counts, evaluation_rows, fit, observe, ordinal, score, snapshots


def discovery_day(track, zone):
    return track.discovery.astimezone(zone).date()


def in_cohort(tracks, year, cutoff, zone):
    return [track for track in tracks if reporting_cohort(discovery_day(track, zone), cutoff) == year]


def cutoff_label(cutoff):
    return f"December {cutoff}" if cutoff <= 31 else "January 1"


def split_development(tracks, periods, config, available_end, gaps, training_years=None):
    # Reserve the entire candidate cohort of the final development year for model selection.
    selection_year = max(training_years) if training_years else periods.validation - 1
    selection_start = datetime(selection_year - 1, 12, config.earliest_cutoff_day,
                               tzinfo=config.zone)
    selection_end = datetime(selection_year, 12, config.earliest_cutoff_day,
                             tzinfo=config.zone)
    available = [t for t in tracks if complete(t, available_end, config.lifecycle_days, gaps)]
    if training_years:
        available = [t for t in available if discovery_day(t, config.zone).year in training_years]
    if training_years and len(training_years) == 1:
        available.sort(key=lambda track: (track.discovery, track.id))
        if len(available) < 6:
            return [], [], []
        selection_start = available[len(available) * 2 // 3].discovery
        selection_end = year_boundary(selection_year + 1, config.zone)
    training = [t for t in available if periods.development_start <= discovery_day(t, config.zone).year
                and t.discovery < selection_start]
    selection = [t for t in available if selection_start <= t.discovery < selection_end]
    if len(selection) < 2 or len(training) < 4:
        return [], [], []
    training.sort(key=lambda track: (track.discovery, track.id))
    split = len(training) * 2 // 3
    boundary = training[split].discovery
    return [t for t in training if t.discovery < boundary], [t for t in training if t.discovery >= boundary], selection


def choose_model(tracks, periods, config, model_end, gaps, training_years=None, progress=None):
    progress = progress or (lambda _: None)
    zone, days = config.zone, config.lifecycle_days
    progress("Selecting tracks for training, calibration, and evaluation")
    train, calibration, selection = split_development(tracks, periods, config, model_end, gaps, training_years)
    raw = Predictor("raw", [], [], days)
    linear = Predictor("linear_baseline", [], [], days)
    if len(train) < 2 or len(calibration) < 2:
        explanation = "Insufficient complete tracks for chronological fitting, calibration, and development evaluation."
        return None, [raw, linear], 32, explanation, [], [], [], [], []
    progress(f"Fitting listening curves on {len(train):,} training tracks")
    models, empirical, typical = fit(train, config)
    empirical_model = Predictor("empirical", empirical, [], days)
    calibration_models = [*models, raw, linear, empirical_model]
    for index, model in enumerate(calibration_models, 1):
        progress(f"Calibrating prediction ranges ({index} of {len(calibration_models)})")
        calibrate(model, calibration, config.confidence)
    year = max(training_years) if training_years else periods.validation - 1
    obs_end = year_boundary(year + 1, zone)
    # Include late current-year discoveries for cutoff selection only if they cannot
    # be members of the independent validation cohort under any permissible cutoff.
    progress(f"Preparing evaluation windows for {len(selection):,} tracks")
    end_to_end = evaluation_rows(selection, obs_end, days)
    window_rows = defaultdict(list)
    for track in selection:
        actual = track.metrics(track.discovery, track.discovery + days * DAY)
        for obs in snapshots(track, days):
            window_rows[obs.age].append((obs, actual))
    model_results = []
    scoring_models = [*models, raw, linear]
    for index, model in enumerate(scoring_models, 1):
        progress(f"Scoring candidate models ({index} of {len(scoring_models)})")
        for daytime, rows in [("annual", end_to_end), *window_rows.items()]:
            model_results.append(dict(model=model.name, window=daytime, **score(rows, model)))

    def aggregate(model):
        result = [row for row in model_results if row["model"] == model.name]
        annual, *windows = result
        return (*ordering(annual),
                mean(row.get("top25", 0) for row in windows),
                mean(row.get("spearman", 0) for row in windows))

    def duration_error(model):
        results = [row for row in model_results if row["model"] == model.name]
        annual, *by_window = results
        return annual["duration_mae"], mean(row["duration_mae"] for row in by_window)

    progress("Selecting the models for trackplays and listening duration")
    play_model = max(models, key=aggregate)
    duration_model = min(models, key=duration_error)
    selected = MetricModels(play_model, duration_model)
    model_results.extend(dict(model=selected.name, window=daytime, **score(rows, selected))
                         for daytime, rows in [("annual", end_to_end), *window_rows.items()])
    cutoff_rows = []
    passing = []
    candidates = range(config.earliest_cutoff_day, 33)
    common = {t.id for t in selection if all(
        reporting_cohort(discovery_day(t, zone), cutoff) == year for cutoff in candidates
    )}
    for index, cutoff in enumerate(candidates, 1):
        progress(f"Checking discovery cutoffs ({index} of {len(candidates)})")
        cohort = in_cohort(selection, year, cutoff, zone)
        eligible = {t.id for t in cohort}
        calendar = [t for t in selection if discovery_day(t, zone).year == year]
        deferred = [t for t in calendar if t.id not in eligible]
        calendar_plays = sum(t.metrics(year_boundary(year, zone), obs_end)[0] for t in calendar)
        deferred_plays = sum(t.metrics(year_boundary(year, zone), obs_end)[0] for t in deferred)
        rows = [(obs, actual) for obs, actual in end_to_end if obs.track_id in eligible]
        near = {obs.track_id for obs, _ in rows if obs.age <= 31}
        recent = [(obs, actual) for obs, actual in rows if obs.track_id in near]
        results = score(rows, selected)
        baseline = score(rows, raw)
        recent_score = score(recent, selected)
        all_recent = [(obs, actual) for obs, actual in end_to_end if obs.age <= 31]
        common_score = score([(obs, actual) for obs, actual in rows if obs.track_id in common], selected)
        recent_bias = recent_score.get("plays_mean_relative_error")
        gain = results.get("spearman", 0) - baseline.get("spearman", 0)
        top_gain = results.get("top25", 0) - baseline.get("top25", 0)
        meets = (len(rows) >= 2 and gain >= config.min_spearman_gain and top_gain >= config.min_top25_gain
                 and (results.get("plays_coverage") or 0) >= config.min_interval_coverage
                 and (config.max_interval_width is None or
                      (results.get("plays_interval_width") or 0) <= config.max_interval_width)
                 and (recent_bias is None or recent_bias <= config.max_recent_overprediction))
        # December dates withheld from model development must never be used to
        # establish reliability for observation ages shorter than we can evaluate.
        minimum_age = 32 - cutoff
        supported = any(obs.age <= max(1, minimum_age + 1) for obs, _ in all_recent)
        # Use short artificial windows on development tracks to cover reserved dates.
        short_window = min(minimum_age or 0.25, days)
        short_score = score(window_rows[short_window], selected)
        short_base = score(window_rows[short_window], raw)
        short_supported = (short_score.get("n", 0) >= 2
                           and short_score.get("spearman", 0) - short_base.get("spearman", 0) >= config.min_spearman_gain
                           and short_score.get("top25", 0) - short_base.get("top25", 0) >= config.min_top25_gain
                           and (short_score.get("plays_coverage") or 0) >= config.min_interval_coverage
                           and (short_score.get("plays_mean_relative_error") or 0) <= config.max_recent_overprediction
                           and (config.max_interval_width is None or
                                (short_score.get("plays_interval_width") or 0) <= config.max_interval_width))
        eligible_for_cutoff = meets and short_supported
        if eligible_for_cutoff:
            passing.append(cutoff)
        cutoff_rows.append(dict(
            cutoff=cutoff_label(cutoff), cutoff_day=cutoff,
            meets_tolerances=eligible_for_cutoff, minimum_full_observation_days=minimum_age,
            empirical_near_cutoff_support=supported, simulated_window_support=short_supported,
            simulated_window_days=short_window, simulated_window_coverage=short_score.get("plays_coverage"),
            reporting_cohort_tracks=len(rows),
            calendar_discoveries_included=len(calendar) - len(deferred),
            calendar_discoveries_included_share=(len(calendar) - len(deferred)) / len(calendar) if calendar else None,
            excluded_calendar_trackplays=deferred_plays,
            excluded_calendar_trackplay_share=deferred_plays / calendar_plays if calendar_plays else None,
            common_tracks=common_score["n"], common_spearman=common_score.get("spearman"),
            near_cutoff_tracks=recent_score["n"], near_cutoff_relative_bias=recent_bias,
            spearman_gain=gain, top25_gain=top_gain, **results,
        ))
    cutoff = max(passing) if passing else config.earliest_cutoff_day
    explanation = (f"{cutoff_label(cutoff)} was the latest cutoff that met the development tolerances."
                   if passing else
                   f"No evaluated cutoff met the development tolerances. {cutoff_label(cutoff)} is a provisional cutoff.")
    baselines = [raw, linear, empirical_model]
    return selected, baselines, cutoff, explanation, model_results, cutoff_rows, train, calibration, [empirical, typical]


def ordering(row):
    return row.get("top25", 0), row.get("spearman", 0), -row.get("plays_mae", float("inf"))


def validation_products(tracks, periods, config, data_end, gaps, cutoff, selected, baselines):
    year = periods.validation
    end = year_boundary(year + 1, config.zone)
    eligible = [t for t in in_cohort(tracks, year, cutoff, config.zone) if t.discovery < min(end, data_end)]
    outcomes = [t for t in eligible if complete(t, data_end, config.lifecycle_days, gaps)]
    if not selected:
        return [], [], [], len(eligible), len(outcomes)
    models = [selected, *baselines]
    annual = evaluation_rows(outcomes, end, config.lifecycle_days)
    windows = defaultdict(list)
    for track in outcomes:
        actual = track.metrics(track.discovery, track.discovery + config.lifecycle_days * DAY)
        for obs in snapshots(track, config.lifecycle_days):
            windows[obs.age, "all"].append((obs, actual))
            windows[obs.age, f"{obs.group[1]}"].append((obs, actual))
    scores = []
    for model in models:
        scores.append(dict(model=model.name, window="annual", intensity="all", **score(annual, model)))
        for (window, intensity), rows in sorted(windows.items()):
            scores.append(dict(model=model.name, window=window, intensity=intensity, **score(rows, model)))
    predictions = []
    actual_rank = ordinal((obs.track_id, actual) for obs, actual in annual)
    estimated_rank = ordinal((obs.track_id, selected.predict(obs)) for obs, _ in annual)
    observed_rank = ordinal((obs.track_id, counts(obs)) for obs, _ in annual)
    by_id = {track.id: track for track in eligible}
    for obs, actual in annual:
        track = by_id[obs.track_id]
        predicted = selected.predict(obs)
        intervals = selected.bounds(obs, predicted)
        predictions.append(dict(
            canonical_track_id=obs.track_id, **track.name(end), discovery_month=discovery_day(track, config.zone).month,
            age_days=obs.age, observed_plays=obs.plays, observed_ms=obs.duration, actual_plays=actual[0],
            actual_ms=actual[1], predicted_plays=predicted[0], predicted_ms=predicted[1],
            lower_plays=intervals[0][0], upper_plays=intervals[0][1],
            lower_ms=intervals[1][0], upper_ms=intervals[1][1],
            raw_rank=observed_rank[obs.track_id], predicted_rank=estimated_rank[obs.track_id],
            actual_rank=actual_rank[obs.track_id], play_error=predicted[0] - actual[0],
        ))
    by_month = defaultdict(list)
    for row in predictions:
        by_month[row["discovery_month"]].append(row)
    monthly = [dict(month=month, tracks=len(rows), mean_play_error=mean(row["play_error"] for row in rows),
                    mean_raw_play_error=mean(row["observed_plays"] - row["actual_plays"] for row in rows),
                    predicted_top25=sum(row["predicted_rank"] <= 25 for row in rows),
                    actual_top25=sum(row["actual_rank"] <= 25 for row in rows),
                    raw_top25=sum(row["raw_rank"] <= 25 for row in rows))
               for month, rows in sorted(by_month.items())]
    return scores, sorted(predictions, key=lambda row: row["predicted_rank"]), monthly, len(eligible), len(outcomes)


def raw_rankings(tracks, start, end):
    track_rows, artists, albums = [], defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
    for track in tracks:
        plays, duration = track.metrics(start, end)
        if not (plays or duration):
            continue
        label = track.name(end)
        track_rows.append(dict(canonical_track_id=track.id, **label, trackplays=plays, total_ms_played=duration,
                               discovery_utc=track.discovery if track.discovery and track.discovery < end else None))
        for event in track.events:
            if start <= event["playback_end_utc"] < end:
                if event["artist"]:
                    stats = artists[(event["artist"],)]
                    stats[0] += event["is_trackplay"]
                    stats[1] += event["ms_played"]
                if event["album"]:
                    stats = albums[(event["artist"] or "", event["album"])]
                    stats[0] += event["is_trackplay"]
                    stats[1] += event["ms_played"]
    ordered = sorted(track_rows, key=lambda row: (-row["trackplays"], -row["total_ms_played"], row["canonical_track_id"]))
    for rank, row in enumerate(ordered, 1):
        row["rank"] = rank
    return ordered, aggregate_rank(artists, ("artist",)), aggregate_rank(albums, ("artist", "album"))


def aggregate_rank(stats, fields):
    return [dict(zip(fields, key), trackplays=plays, total_ms_played=duration, rank=rank)
            for rank, (key, (plays, duration)) in enumerate(
                sorted(stats.items(), key=lambda item: (-item[1][0], -item[1][1], item[0])), 1)]


def annual_rows(tracks, year, cutoff, config, end, gaps, model):
    zone, days = config.zone, config.lifecycle_days
    start = year_boundary(year, zone)
    cohort = in_cohort([t for t in tracks if t.discovery and t.discovery < end], year, cutoff, zone)
    rows = []
    for track in cohort:
        discovery = discovery_day(track, zone)
        obs = observe(track, end, days)
        observed = counts(obs)
        actual = complete(track, end, days, gaps)
        gap = any(start_gap < min(end, track.discovery + days * DAY) and stop_gap > track.discovery
                  for start_gap, stop_gap in gaps)
        prediction = observed if actual else model.predict(obs) if model and not gap else (None, None)
        if actual:
            interval = tuple((value, value) for value in observed)
        elif gap or model is None:
            interval = ((None, None), (None, None))
        else:
            interval = model.bounds(obs, prediction)
        raw = track.metrics(start, end)
        rows.append(dict(
            canonical_track_id=track.id, **track.name(end),
            first_exposure_date=track.first_exposure.astimezone(zone).date(), discovery_date=discovery,
            discovery_utc=track.discovery, reporting_cohort=year, discovery_offset=(discovery - date(year, 1, 1)).days,
            track_age_days=obs.age, calendar_year_trackplays=raw[0], calendar_year_ms=raw[1],
            observed_first_year_trackplays=observed[0], observed_first_year_ms=observed[1],
            trackplay_multiplier=prediction[0] / observed[0] if prediction[0] is not None else None,
            duration_multiplier=prediction[1] / observed[1] if prediction[1] is not None else None,
            projected_first_year_trackplays=prediction[0], projected_first_year_ms=prediction[1],
            lower_trackplays=interval[0][0], upper_trackplays=interval[0][1],
            lower_ms=interval[1][0], upper_ms=interval[1][1],
            prediction_status=("fully observed" if actual else "coverage gap" if gap else
                               "projected, under six hours observed" if model and obs.age < 0.25 else
                               "projected" if model else "model unavailable"),
            model=model.name if model and prediction[0] is not None and not actual else None,
        ))
    ranking_fields = (
        ("raw_calendar_rank", "calendar_year_trackplays", "calendar_year_ms"),
        ("raw_lifecycle_rank", "observed_first_year_trackplays", "observed_first_year_ms"),
        ("normalized_rank", "projected_first_year_trackplays", "projected_first_year_ms"),
    )
    for rank_field, plays, milliseconds in ranking_fields:
        ranks = ordinal((row["canonical_track_id"], (row[plays], row[milliseconds]))
                        for row in rows if row[plays] is not None)
        for row in rows:
            row[rank_field] = ranks.get(row["canonical_track_id"])
    for row in rows:
        rank = row["normalized_rank"]
        row["normalization_rank_displacement"] = row["raw_lifecycle_rank"] - rank if rank else None
        row["calendar_rank_displacement"] = row["raw_calendar_rank"] - rank if rank else None
    return sorted(rows, key=lambda row: (row["normalized_rank"] or float("inf"), row["raw_lifecycle_rank"]))
