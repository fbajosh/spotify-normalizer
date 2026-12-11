"""Browser entry point. The worker supplies selected files from its in-memory filesystem."""

from bisect import bisect_left
from calendar import monthrange
from collections import Counter
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from itertools import islice
from pathlib import Path
from zipfile import ZipFile
import json

from . import __version__
from .advanced import model_diagnostics
from .analysis import annual_rows, choose_model, cutoff_label, in_cohort, raw_rankings, split_development
from .core import DAY, Config, Periods, complete, digest, group_tracks, read_mapping, reporting_cohort, year_boundary
from .io import ingest_sources
from .model import Predictor, evaluation_rows, score
from .visualizations import discovery_points, track_history, visualization_data

MAX_BYTES = 256 * 1024 * 1024
MAX_FILES = 512
TOP_LIMIT = 100
RANK_GAIN_LIMIT = 10
RANK_GAIN_MIN_DAYS = 6


def reporting_plan(year, full_years):
    earlier = [candidate for candidate in full_years if candidate < year]
    return dict(washout=earlier[0] if earlier else None,
                training=earlier[1:-1], validation=earlier[-1] if len(earlier) > 1 else None,
                personalized=year in full_years and len(earlier) >= 3)


def history_sources(files):
    """Yield JSON bytes without extracting archive paths onto the filesystem."""
    entries = size = 0
    total_input = sum(Path(file["path"]).stat().st_size for file in files)
    if len(files) > MAX_FILES or total_input > MAX_BYTES:
        raise ValueError("The selected history exceeds the browser import limit.")
    for index, file in enumerate(files):
        path = Path(file["path"])
        if file["name"].lower().endswith(".zip"):
            with ZipFile(path) as archive:
                members = [entry for entry in archive.infolist()
                           if not entry.is_dir() and entry.filename.lower().endswith(".json")
                           and not entry.filename.startswith("__MACOSX/")]
                entries += len(members)
                size += sum(entry.file_size for entry in members)
                if entries > MAX_FILES or size > MAX_BYTES:
                    raise ValueError("The extracted history exceeds the browser import limit.")
                for i, member in enumerate(sorted(members, key=lambda item: item.filename)):
                    with archive.open(member) as stream:
                        data = stream.read(member.file_size + 1)
                    if len(data) != member.file_size:
                        raise ValueError("A ZIP entry has an invalid size.")
                    yield data, {"file": f"{index:04}/{i:04}", "sha256": sha256(data).hexdigest()}
        else:
            entries += 1
            size += path.stat().st_size
            if entries > MAX_FILES or size > MAX_BYTES:
                raise ValueError("The selected history exceeds the browser import limit.")
            data = path.read_bytes()
            yield data, {"file": f"{index:04}", "sha256": sha256(data).hexdigest()}


class BrowserSession:
    def __init__(self, files, timezone, progress, mapping_path=None):
        self.config = Config(timezone=timezone)
        progress("Validating and cleaning playback events")
        mapping = read_mapping(Path(mapping_path)) if mapping_path else {}
        events, quality, _ = ingest_sources(self.config, history_sources(files), mapping, browser=True)
        progress("Identifying tracks and discovery dates")
        self.tracks = list(group_tracks(events).values())
        self.discovered = [t for t in self.tracks if t.discovery]
        self.start = quality["coverage_start_utc"]
        self.end = quality["coverage_end_exclusive_utc"]
        self.gaps = [(g["start"], g["end"]) for g in quality["potential_gaps"]]
        zone = self.config.zone
        years = sorted({event["reporting_year"] for event in events if event["is_trackplay"]}, reverse=True)
        self.years = years
        first_day = self.start.astimezone(zone).date()
        last_day = (self.end - datetime.resolution).astimezone(zone).date()
        covered_years = list(range(first_day.year, last_day.year + 1))
        full_years = [year for year in covered_years if year in years
                      and first_day <= date(year, 1, 1) and last_day >= date(year, 12, 31)
                      and not any(start < year_boundary(year + 1, zone) and end > year_boundary(year, zone)
                                  for start, end in self.gaps)]
        self.plans = {year: reporting_plan(year, full_years) for year in years}
        self.default_year = full_years[-1] if full_years else years[0] if years else None
        self.summary = dict(
            filesImported=sum(entry["status"] == "processed" for entry in quality["files"]),
            ignoredFiles=sum(entry["status"] != "processed" for entry in quality["files"]),
            coverageStart=self.start, coverageEnd=self.end,
            playbackEvents=len(events), qualifyingTrackplays=sum(e["is_trackplay"] for e in events),
            uniqueTracks=len(self.tracks), years=years, defaultYear=self.default_year,
            coveredYears=covered_years, fullYears=full_years, reportingPlans=self.plans,
            duplicateEvents=quality["counts"].get("duplicate_cross_file", 0),
            coverageGaps=len(self.gaps),
        )

    def normalize(self, year, progress):
        if year not in self.years:
            raise ValueError("Select a reporting year with qualifying trackplays.")
        config = self.config
        zone = config.zone
        plan = self.plans[year]
        start = year_boundary(year, zone)
        calendar_end = year_boundary(year + 1, zone)
        observation_end = min(self.end, calendar_end)
        early_date = date(year, 11, 15)
        early_boundary = datetime.combine(early_date + timedelta(days=1), time.min, zone)
        early_end = min(self.end, early_boundary)
        model, curves, cutoff = None, [], 32
        reason = "Personalized normalization requires four full years for washout, training, validation, and reporting."
        if plan["personalized"]:
            periods = Periods(plan["washout"], plan["training"][0], plan["validation"], year)
            model_gaps = self.gaps + [
                (year_boundary(candidate, zone), year_boundary(candidate + 1, zone))
                for candidate in self.summary["coveredYears"]
                if candidate < year and candidate not in self.summary["fullYears"]
            ]
            model, baselines, cutoff, reason, _, cutoffs, _, _, curves = choose_model(
                self.discovered, periods, config, early_end, model_gaps, plan["training"], progress
            )
        validation = None
        diagnostics = None
        benchmarks = []
        if cutoff != 32:
            cutoff_date = date(year, 12, cutoff).isoformat()
        else:
            cutoff_date = date(year + 1, 1, 1).isoformat()
        status = "linear"
        warnings = [reason]
        if model:
            progress("Validating the model against historical discoveries")
            validation_end = year_boundary(periods.validation + 1, zone)
            cohort = [t for t in in_cohort(self.discovered, periods.validation, cutoff, zone)
                      if t.discovery < validation_end]
            observed = [t for t in cohort if complete(t, observation_end, config.lifecycle_days, model_gaps)]
            holdout = evaluation_rows(observed, validation_end, config.lifecycle_days)
            selected = score(holdout, model)
            raw = score(holdout, Predictor("raw", [], [], config.lifecycle_days))
            linear = next(predictor for predictor in baselines if predictor.name == "linear_baseline")
            empirical = next(predictor for predictor in baselines if predictor.name == "empirical")
            benchmarks = [
                {"method": method, "correlation": metrics.get("spearman"), "top25": metrics.get("top25")}
                for method, metrics in (("Personalized", selected), ("Raw plays", raw),
                                        ("Linear", score(holdout, linear)), ("Empirical", score(holdout, empirical)))
            ]
            validation = {"observed": len(observed), "eligible": len(cohort),
                          "rankCorrelation": selected.get("spearman"), "rawRankCorrelation": raw.get("spearman"),
                          "trackplayCoverage": selected.get("plays_coverage"), "intervalTarget": config.confidence,
                          "year": periods.validation}
            passed = (len(observed) > 1 and len(observed) == len(cohort)
                      and selected.get("spearman", 0) >= raw.get("spearman", 0) + config.min_spearman_gain
                      and selected.get("top25", 0) >= raw.get("top25", 0) + config.min_top25_gain
                      and (selected.get("plays_coverage") or 0) >= config.min_interval_coverage
                      and any(row["meets_tolerances"] for row in cutoffs))
            status = "validated" if passed else "provisional"
            if not passed:
                warnings.append("The historical validation is incomplete or did not meet the engine’s accuracy targets.")
            _, _, development = split_development(self.discovered, periods, config, early_end, model_gaps, plan["training"])
            predictors = [model, linear, next(predictor for predictor in baselines if predictor.name == "raw")]
            diagnostics = dict(
                validation=model_diagnostics(observed, predictors, config.lifecycle_days,
                    lambda i, count: progress(f"Measuring validation accuracy ({i} of {count})")),
                development=model_diagnostics(development, predictors, config.lifecycle_days,
                    lambda i, count: progress(f"Measuring development accuracy ({i} of {count})")),
                minimumDays=32 - cutoff, provisionalCutoff=not any(row["meets_tolerances"] for row in cutoffs),
            )
        if year not in self.summary["fullYears"]:
            warnings.append("The selected year is incomplete in this export.")
            if status == "validated":
                status = "provisional"
        progress("Ranking discoveries")
        if status == "linear":
            model = Predictor("linear_baseline", [], [], config.lifecycle_days)
            warnings.append("First-year estimates use the observed daily play rate projected over 365 days.")
        review = annual_rows(self.tracks, year, cutoff, config, observation_end, self.gaps, model)
        by_id = {track.id: track for track in self.tracks}
        ranked = [row for row in review if row["normalized_rank"]][:TOP_LIMIT] if model else []
        if model and not ranked:
            warnings.append("No discoveries have enough observed data to rank for this year.")
        rows = [dict(row, spotify_track_uri=representative_uri(by_id[row["canonical_track_id"]], observation_end))
                for row in ranked]
        raw, artists, albums = raw_rankings(self.tracks, start, observation_end)
        progress("Comparing rankings at both cutoffs")
        early_raw, early_review = raw, review
        if early_end != observation_end:
            early_raw, _, _ = raw_rankings(self.tracks, start, early_end)
            early_review = annual_rows(self.tracks, year, cutoff, config, early_end, self.gaps, model)
        ranking_comparison = self.compare_rankings(year, cutoff, start, early_date, early_end, observation_end,
                                                    early_raw, early_review, raw, review, model, status)
        dashboard = self.listening_summary(year, observation_end, raw, artists, albums, curves)
        dashboard["previousYearMetrics"] = self.previous_year_metrics(year, observation_end, cutoff)
        dashboard["benchmarks"] = benchmarks
        dashboard["carriedDiscoveries"] = sum(row["discovery_offset"] < 0 for row in review)
        dashboard["rankedDiscoveries"] = sum(row["normalized_rank"] is not None for row in review) if model else 0
        dashboard["rankGainMinDays"] = RANK_GAIN_MIN_DAYS
        candidates = sorted(
            (row for row in review if (row["normalization_rank_displacement"] or 0) > 0),
            key=lambda row: (-row["normalization_rank_displacement"], row["normalized_rank"]),
        )
        gains = (
            dict(track=row["track"], artist=row["artist"], rank=row["normalized_rank"],
                 gain=row["normalization_rank_displacement"], spotify_track_uri=representative_uri(track, observation_end))
            for row in candidates
            if has_rank_gain_history(track := by_id[row["canonical_track_id"]], observation_end, config.lifecycle_days)
        )
        dashboard["rankGains"] = list(islice(gains, RANK_GAIN_LIMIT))
        progress("Summarizing listening patterns")
        visualizations = visualization_data(self.tracks, year, observation_end, zone, self.start,
                                            self.gaps, self.summary["fullYears"], plan)
        visualizations["bias"] = {
            "nov": discovery_points(early_review, by_id, early_end, zone),
            "annual": discovery_points(review, by_id, observation_end, zone),
        }
        visualizations["diagnostics"] = diagnostics
        self.explorer_windows = {
            "nov": (early_end, early_raw, early_review),
            "annual": (observation_end, raw, review),
        }
        return dict(
            reportingYear=year, timezone=config.timezone, observationCutoff=observation_end,
            observedThrough=(observation_end - datetime.resolution).astimezone(zone).date(),
            discoveryCutoff=cutoff_date, discoveryCutoffLabel=cutoff_label(cutoff),
            engineVersion=__version__, modelVersion=digest(model.serialize())[:16] if model else None,
            validationStatus=status, validation=validation, warnings=warnings, visualizations=visualizations,
            eligibleDiscoveries=len(review),
            deferredDiscoveries=sum(t.discovery < observation_end
                                    and t.discovery.astimezone(zone).date().isoformat() >= cutoff_date
                                    for t in self.discovered),
            tracks=rows, rawTracks=[
                dict(row, spotify_track_uri=representative_uri(by_id[row["canonical_track_id"]], observation_end))
                for row in raw[:TOP_LIMIT]
            ] if not rows else [], dashboard=dashboard, rankingComparison=ranking_comparison,
        )

    def explore_track(self, track_id, cutoff):
        end, raw, normalized = self.explorer_windows[cutoff]
        track = next((track for track in self.discovered if track.id == track_id
                      and track.discovery < end), None)
        if track is None:
            return None
        estimates = next((row for row in normalized if row["canonical_track_id"] == track_id), {})
        observed = next((row for row in raw if row["canonical_track_id"] == track_id), {})
        return dict(
            **track_history(track, end, self.config.zone, self.gaps),
            spotifyUri=representative_uri(track, end), rawRank=observed.get("rank"),
            normalizedRank=estimates.get("normalized_rank"), estimate=estimates.get("projected_first_year_trackplays"),
            lower=estimates.get("lower_trackplays"), upper=estimates.get("upper_trackplays"),
        )


    def compare_rankings(self, year, cutoff, start, early_date, early_end, end, early_raw, early_review,
                         annual_raw, annual_review, model, validation_status):
        zone = self.config.zone
        tracks = {track.id: track for track in self.tracks}
        annual_date = date(year, 12, 31)
        sets = {
            "RAW_NOV": ("actual", early_date, early_end, early_raw, early_review),
            "RAW_DEC": ("actual", annual_date, end, annual_raw, annual_review),
            "NORM_NOV": ("normalized", early_date, early_end, early_raw, early_review),
            "NORM_DEC": ("normalized", annual_date, end, annual_raw, annual_review),
        }
        comparisons = {}
        wanted = set()

        for key, (method, target, limit, raw, normalized) in sets.items():
            actual = {row["canonical_track_id"]: row for row in raw}
            cohort = {row["canonical_track_id"]: row for row in normalized}
            is_normalized = method == "normalized"
            candidates = ((row for row in normalized if model and row["normalized_rank"] is not None)
                          if is_normalized else (row for row in raw if row["trackplays"] > 0))
            records = []
            for row in islice(candidates, TOP_LIMIT):
                track_id = row["canonical_track_id"]
                track = tracks[track_id]
                discovery = track.discovery if track.discovery and track.discovery < limit else None
                records.append(dict(
                    id=track_id, spotifyUri=representative_uri(track, limit), track=row["track"], artist=row["artist"],
                    discovery=discovery, rank=row["normalized_rank"] if is_normalized else row["rank"],
                    score=row["projected_first_year_trackplays"] if is_normalized else row["trackplays"],
                    secondaryScore=row["projected_first_year_ms"] if is_normalized else row["total_ms_played"],
                    actualPlays=actual.get(track_id, {}).get("trackplays", 0),
                    multiplier=row.get("trackplay_multiplier"),
                    eligibility=row.get("prediction_status", "eligible") if is_normalized else "eligible",
                ))
                wanted.add(track_id)
            last_day = (limit - datetime.resolution).astimezone(zone).date()
            incomplete = last_day < target
            provisional = (incomplete or self.start.astimezone(zone).date() > start.astimezone(zone).date()
                           or any(gap_start < limit and gap_end > start for gap_start, gap_end in self.gaps)
                           or (is_normalized and validation_status != "validated"))
            comparisons[key] = dict(method=method, target=target, observedThrough=last_day,
                                    cutoff=limit, incomplete=incomplete, provisional=provisional,
                                    unavailable=is_normalized and not model, tracks=records, states={})
        for key, (method, _, limit, raw, normalized) in sets.items():
            ranked = {row["id"] for row in comparisons[key]["tracks"]}
            actual = {row["canonical_track_id"] for row in raw if row["trackplays"] > 0}
            cohort = {row["canonical_track_id"]: row for row in normalized}
            states = comparisons[key]["states"]
            for track_id in wanted - ranked:
                track = tracks[track_id]
                row = cohort.get(track_id)
                if method == "actual":
                    state = "Outside the top 100" if track_id in actual else "No qualifying plays in this window"
                elif not model:
                    state = "Model unavailable"
                elif not track.discovery or track.discovery >= limit:
                    state = "Not discovered by this cutoff"
                elif row and row["normalized_rank"] is not None:
                    state = "Outside the top 100"
                elif row:
                    state = "Coverage gap" if row["prediction_status"] == "coverage gap" else "Insufficient history"
                else:
                    local_date = track.discovery.astimezone(zone).date()
                    if local_date.year == year and cutoff <= 31 and (local_date.month, local_date.day) >= (12, cutoff):
                        state = "Deferred to next year's cohort"
                    else:
                        state = "Outside this year's discovery cohort"
                states[track_id] = state
        return comparisons


    def previous_year_metrics(self, year, observed_until, cutoff):
        zone = self.config.zone
        previous = year - 1
        if previous < 1:
            return None
        start = year_boundary(previous, zone)
        current_start = year_boundary(year, zone)
        last = (observed_until - datetime.resolution).astimezone(zone).date()
        last_previous = date(previous, last.month, min(last.day, monthrange(previous, last.month)[1]))
        end = datetime.combine(last_previous + timedelta(days=1), time.min, zone)
        if self.start.astimezone(zone).date() > date(previous, 1, 1) or any(
            gap_start < finish and gap_end > begin
            for begin, finish in ((start, end), (current_start, observed_until))
            for gap_start, gap_end in self.gaps
        ):
            return None
        plays = duration = returning = discoveries = 0
        for track in self.tracks:
            count, milliseconds = track.metrics(start, end)
            plays += count
            duration += milliseconds
            if track.discovery and track.discovery < end:
                if track.discovery < start:
                    returning += count
                discoveries += reporting_cohort(track.discovery.astimezone(zone).date(), cutoff) == previous
        return dict(year=previous, calendarTrackplays=plays, listeningMs=duration,
                    returningTrackplays=returning, eligibleDiscoveries=discoveries)

    def listening_summary(self, year, observed_until, raw, artists, albums, curves):
        zone = self.config.zone
        coverage_start = self.start.astimezone(zone).date()
        first_month = coverage_start.month if coverage_start.year == year else 1
        # The exclusive cutoff may be exactly the first midnight of the next month.
        last_month = (observed_until - datetime.resolution).astimezone(zone).month
        monthly = {month: dict(month=month, plays=0, discoveries=0)
                   for month in range(first_month, last_month + 1)}
        year_start = year_boundary(year, zone)
        previous_listening = 0
        for track in self.tracks:
            if track.discovery and year_start <= track.discovery < observed_until:
                month = track.discovery.astimezone(zone).month
                monthly[month]["discoveries"] += 1
            begin = bisect_left(track.times, year_start)
            stop = bisect_left(track.times, observed_until)
            for event in islice(track.events, begin, stop):
                if event["is_trackplay"]:
                    month = event["reporting_date"].month
                    monthly[month]["plays"] += 1
                    previous_listening += bool(track.discovery and track.discovery < year_start)
        lifecycle = []
        if curves:
            weighted, typical = curves
            days = self.config.lifecycle_days
            for day in sorted({0, days, *(d for d in range(7, days, 7))}):
                lifecycle.append(dict(day=day, playWeighted=weighted[0][day], trackWeighted=typical[0][day]))
        return dict(
            calendarTrackplays=sum(row["trackplays"] for row in raw),
            listeningMs=sum(row["total_ms_played"] for row in raw),
            returningTrackplays=previous_listening,
            coverageStart=coverage_start,
            monthly=list(monthly.values()), artists=artists[:8], albums=albums[:8], lifecycle=lifecycle,
            importSummary=self.summary,
        )


def has_rank_gain_history(track, end, lifecycle_days):
    start = bisect_left(track.times, track.discovery)
    stop = bisect_left(track.times, min(end, track.discovery + lifecycle_days * DAY))
    days = set()
    for event in islice(track.events, start, stop):
        if event["is_trackplay"]:
            days.add(event["reporting_date"])
            if len(days) >= RANK_GAIN_MIN_DAYS:
                return True
    return False


def representative_uri(track, end):
    counts = Counter(event["spotify_track_uri"] for event in track.events
                     if event["is_trackplay"] and event["playback_end_utc"] < end)
    return min(counts, key=lambda uri: (-counts[uri], uri), default=None)


def encode(message):
    return json.dumps(message, default=str, allow_nan=False, ensure_ascii=False)
