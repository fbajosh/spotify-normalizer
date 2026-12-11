"""Command-line entry point for the offline normalization pipeline."""

import argparse
from dataclasses import asdict
from datetime import datetime
import fcntl
import json
from pathlib import Path
import sys

from . import __version__
from .analysis import annual_rows, choose_model, cutoff_label, raw_rankings, validation_products
from .behavior import behavior_products
from .core import Config, Periods, UTC, complete as lifecycle_complete, digest, group_tracks, read_mapping, timestamp, year_boundary
from .io import (
    EVENT_COLUMNS, csv_source, duckdb, ingest, load_events, output_directory, parquet_sql, publish,
    quality_products, report, source_inventory, table, write_csv, write_json,
)
from .lifecycle import build_lifecycle


def run(config, stage):
    root = config.output_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("another pipeline run is using this output directory") from error
        run_locked(config, stage, root)


def run_locked(config, stage, root):
    mapping = read_mapping(config.mapping)
    inventory = source_inventory(config.input_dir)
    if not inventory:
        raise ValueError(f"no JSON files found in {config.input_dir}")
    sources = {p.name: p.read_text() for p in sorted(Path(__file__).parent.glob("*.py"))}
    code_version = digest(sources)
    ingestion_code = digest({name: sources[name] for name in ("__main__.py", "core.py", "io.py", "presentation.py")})
    ingest_key = digest(dict(inputs=[entry for _, entry in inventory], mapping=mapping, code=ingestion_code,
                             timezone=config.timezone, threshold_ms=config.threshold_ms, gap_days=config.gap_days))
    marker = root / "ingestion_manifest.json"
    event_file = root / "listening_events.csv"
    quality_file = root / "data_quality.json"
    cache_hit = (marker.exists() and event_file.exists() and quality_file.exists()
                 and (root / "listening_events.parquet").exists()
                 and json.loads(marker.read_text()).get("fingerprint") == ingest_key)
    if stage == "analyze" and not cache_hit:
        raise ValueError("the input or ingest settings changed; run the ingest stage or use build")
    if not cache_hit or stage == "ingest":
        print("Reading and validating source exports", flush=True)
        events, summary, candidates = ingest(config, inventory, mapping)
        with output_directory(root) as temp_name:
            temp = Path(temp_name)
            write_csv(temp / event_file.name, events, EVENT_COLUMNS)
            duckdb("SET TimeZone='UTC';" + parquet_sql(
                f"SELECT * FROM {csv_source(temp / event_file.name, EVENT_COLUMNS)}",
                temp / "listening_events.parquet",
            ))
            quality_products(temp, summary, candidates)
            write_json(temp / marker.name, {"fingerprint": ingest_key})
            publish(temp, root, marker.name)
        config.mapping.parent.mkdir(parents=True, exist_ok=True)
        if not config.mapping.exists():
            try:
                with config.mapping.open("x", encoding="utf-8") as handle:
                    handle.write("{}\n")
            except FileExistsError:
                pass
    if stage == "ingest":
        return

    print("Constructing lifecycle observations and historical splits", flush=True)
    quality = json.loads(quality_file.read_text())
    source_end = timestamp(quality["coverage_end_exclusive_utc"])
    confirmed_end = timestamp(config.coverage_end) if config.coverage_end else source_end
    if confirmed_end < source_end:
        raise ValueError("coverage_end cannot be earlier than the latest recorded event")
    periods = Periods.resolve(config, source_end)
    year_start = year_boundary(periods.production, config.zone)
    calendar_end = year_boundary(periods.production + 1, config.zone)
    requested_end = timestamp(config.observation_end) if config.observation_end else calendar_end
    observation_end = min(calendar_end, confirmed_end, requested_end)
    gaps = [(timestamp(row["start"]), timestamp(row["end"])) for row in quality["potential_gaps"]]
    tracks = list(group_tracks(load_events(event_file)).values())
    discovered = [track for track in tracks if track.discovery]
    print("Fitting listening curves and evaluating discovery cutoffs", flush=True)
    model, baselines, cutoff, rationale, development, cutoffs, training, calibration, curves = choose_model(
        discovered, periods, config, observation_end, gaps)
    print("Running the independent retrospective and writing reports", flush=True)
    validation, predictions, monthly, eligible, complete = validation_products(
        discovered, periods, config, confirmed_end, gaps, cutoff, model, baselines)
    review = annual_rows(tracks, periods.production, cutoff, config, observation_end, gaps, model)
    raw, artists, albums = raw_rankings(tracks, year_start, observation_end)
    resolved_config = json.loads(json.dumps(asdict(config), default=str))
    model_version = digest(dict(ingestion=ingest_key, model=model.serialize() if model else None,
                                cutoff=cutoff, config=resolved_config, periods=asdict(periods)))[:16]
    for row in review:
        row["model_version"] = model_version if row["model"] else None

    behavior_tracks = [
        t for t in discovered
        if periods.partition(t.discovery, config.earliest_cutoff_day, cutoff, config.zone) == "development"
        and lifecycle_complete(t, observation_end, config.lifecycle_days, gaps)
    ]
    with output_directory(root) as temp_name:
        temp = Path(temp_name)
        build_lifecycle(temp, event_file, tracks, config, periods, confirmed_end, gaps, cutoff)
        behavior_products(temp, behavior_tracks, curves, config, tracks, year_start, observation_end, development)
        annual_products(temp, review, raw, artists, albums, year_start, observation_end, calendar_end, periods,
                        config, cutoff, rationale, model_version)
        validation_report(temp, validation, predictions, monthly, eligible, complete, periods,
                          config, development, cutoffs, rationale, model)
        write_model(temp, model, model_version, cutoff, rationale, eligible, complete, training, calibration,
                    validation, config, periods)
        write_json(temp / "run_manifest.json", dict(
            version=__version__, model_version=model_version, source_code_sha256=code_version,
            created_at_utc=datetime.now(UTC), source_files=[entry for _, entry in inventory],
            configuration=resolved_config, mapping_sha256=digest(mapping), periods=asdict(periods),
            accepted_events=quality["counts"].get("accepted", 0), coverage_end_utc=confirmed_end,
            production_observation_end_utc=observation_end, python=sys.version.split()[0],
            duckdb=duckdb(".mode list\n.headers off\nSELECT version();"),
            validation=[row for row in validation if row["window"] == "annual"],
        ))
        publish(temp, root, "run_manifest.json")
    print(f"Reports written to {root}", flush=True)


def annual_products(root, review, raw, artists, albums, year_start, end, calendar_end, periods, config,
                    cutoff, rationale, version):
    normalized = [row for row in review if row["normalized_rank"]]
    discoveries = sorted(review, key=lambda row: row["raw_calendar_rank"])
    disadv = sorted(normalized, key=lambda row: (-row["calendar_rank_displacement"],
                                                 -row["projected_first_year_ms"], row["canonical_track_id"]))
    improved = sorted(normalized, key=lambda row: (-row["normalization_rank_displacement"],
                                                   -row["projected_first_year_ms"], row["canonical_track_id"]))
    sustained = [row for row in raw if row["discovery_utc"] and row["discovery_utc"] < year_start]
    sets = [
        ("Calendar-year tracks", "annual_tracks", raw),
        ("Calendar-year discoveries", "annual_discoveries_raw", discoveries),
        ("Normalized discoveries", "annual_review", review),
        ("Biggest gains over calendar-year rank", "annual_calendar_disadvantage", disadv),
        ("Biggest gains over observed lifecycle rank", "annual_normalization_gains", improved),
        ("Sustained listening", "annual_sustained_tracks", sustained),
        ("Artists", "annual_artists", artists), ("Albums", "annual_albums", albums),
    ]
    for _, filename, rows in sets:
        write_csv(root / f"{filename}.csv", rows)
    local_end = end.astimezone(config.zone)
    status = "Partial" if end < calendar_end else "Full-year"
    report(root / "annual_review.html", f"{periods.production} listening review", [
        f"{status} review using playback endings before {local_end.isoformat()} ({config.timezone}).",
        f"{sum(row['trackplays'] for row in raw):,} calendar-year trackplays across {len(raw):,} tracks with listening activity. "
        f"{len(review):,} discoveries in the reporting cohort. A trackplay requires more than {config.threshold_ms / 1000:g} seconds.",
        f"Discovery cutoff: {cutoff_label(cutoff)}. {rationale} Model version {version}.",
        "Calendar-year tables show actual listening. Normalized discoveries show expected or observed first-year outcomes. "
        "Carry-forward discoveries retain their December listening in the original lifecycle.",
    ], [table(title, rows) for title, _, rows in sets])


def validation_report(root, validation, predictions, monthly, eligible, complete, periods, config,
                      development, cutoffs, rationale, model):
    always = {"model", "window", "intensity", "n"}

    def configured(row):
        return {key: value for key, value in row.items() if key in always or
                key.removeprefix("plays_").removeprefix("duration_") in config.evaluation_metrics}

    annual = [row for row in validation if row["window"] == "annual" and row["intensity"] == "all"]
    for filename, rows in (
        ("validation_metrics", list(map(configured, validation))),
        ("validation_predictions", predictions), ("validation_monthly_bias", monthly),
        ("development_model_comparison", list(map(configured, development))),
        ("development_cutoffs", cutoffs),
    ):
        write_csv(root / f"{filename}.csv", rows)
    baseline_rows = [row for row in annual if model and row["model"] != model.name]
    chosen = next((row for row in annual if model and row["model"] == model.name), None)
    conclusions = []
    if chosen and "spearman" in chosen:
        for baseline in baseline_rows:
            if "spearman" in baseline:
                conclusions.append(f"Against {baseline['model']}, the selected model changed Spearman by "
                                   f"{chosen['spearman'] - baseline['spearman']:+.3f} and top-25 overlap by "
                                   f"{100 * (chosen['top25'] - baseline['top25']):+.0f} percentage points.")
    report(root / "validation.html", "Model validation", [
        f"The independent {periods.validation} cohort has complete, gap-free first-year outcomes for "
        f"{complete:,} of {eligible:,} eligible discoveries. "
        + ("Results remain provisional until all eligible outcomes are observable." if complete < eligible else ""),
        rationale,
        "Cutoff development reserves all potentially overlapping late-year validation tracks. The cohort comparison uses eligible development tracks and tests short observation windows by truncating their timelines.",
        "Rank correlations use the published ordinal ranks, including the duration and track-ID tie rules. "
        "Prediction intervals are calibrated from historical residuals by age and initial listening behavior.",
        *conclusions,
    ], [table("Independent annual retrospective", map(configured, annual)),
        table("Discovery-month bias", monthly),
        table("Predicted and actual first-year rankings", predictions),
        table("Observation window and initial intensity", map(configured, validation), limit=900),
        table("Development cutoff comparison", cutoffs),
        table("Development model comparison", (configured(row) for row in development if row["window"] == "annual"))])


def write_model(root, model, version, cutoff, rationale, eligible, complete, training, calibration, validation,
                config, periods):
    write_json(root / "model.json", dict(
        version=version, cutoff=cutoff_label(cutoff), cutoff_day=cutoff, decision=rationale,
        model=model.serialize() if model else None, threshold_ms=config.threshold_ms, timezone=config.timezone,
        confidence=config.confidence, lifecycle_days=config.lifecycle_days, partitions=asdict(periods),
        fit_tracks=len(training), calibration_tracks=len(calibration),
        training_discovery_utc=[min(t.discovery for t in training), max(t.discovery for t in training)] if training else None,
        validation_eligible=eligible, validation_complete=complete,
        validation=[row for row in validation if row["window"] == "annual"],
        feature_definitions={"age": "Elapsed UTC days since first qualifying play",
                             "trackplays": "Qualifying events inside the observed lifecycle prefix",
                             "milliseconds": "All music duration inside the observed lifecycle prefix",
                             "last_play_age": "Elapsed time since latest qualifying play in observed prefix"},
        regularization="Conditional remaining listening is shrunk toward the empirical curve using development-tuned prior sample strength.",
        uncertainty="Equal-tailed signed residual quantiles by age and listening behavior, with age-only and pooled fallbacks.",
    ))
    (root / "model_specification.md").write_text(
        f"# Listening model {version}\n\n"
        f"{rationale}\n\n"
        f"Trackplay model: {model.plays.name if model else 'unavailable'}. "
        f"Duration model: {model.duration.name if model else 'unavailable'}.\n\n"
        f"The fit uses {len(training):,} tracks. Interval calibration uses a later, disjoint sample "
        f"of {len(calibration):,} tracks. The independent annual retrospective has first-year outcomes "
        f"for {complete:,} of {eligible:,} eligible discoveries.\n\n"
        "Each curve starts with listening observed at the qualifying discovery timestamp and reaches 1 "
        "at the exact lifecycle horizon. A curve-based projection divides the observed count or duration "
        "by its cumulative fraction. The conditional model estimates remaining listening from historic "
        "tracks in the same age, initial-play-count and recency bands. It shrinks this estimate toward "
        "the empirical curve according to the band's sample size and the tuned prior strength.\n\n"
        f"Intervals target {config.confidence:.0%} coverage using empirical signed residual quantiles "
        "by age, early plays and recency. Sparse bands use age-only or pooled quantiles. Bounds "
        "cannot fall below observed totals. Fully observed outcomes replace projections. "
        "See model.json for parameters and validation.html for achieved coverage.\n",
        encoding="utf-8",
    )
    write_csv(root / "normalization_multipliers.csv", (
        dict(day=day, trackplay_curve_fraction=model.plays.fraction(0, day),
             trackplay_curve_multiplier=1 / model.plays.fraction(0, day),
             duration_curve_fraction=model.duration.fraction(1, day),
             duration_curve_multiplier=1 / model.duration.fraction(1, day))
        for day in range(1, config.lifecycle_days + 1) if model
    ), ["day", "trackplay_curve_fraction", "trackplay_curve_multiplier", "duration_curve_fraction", "duration_curve_multiplier"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("build", "ingest", "analyze"), nargs="?", default="build")
    parser.add_argument("--config", type=Path, help="JSON configuration with paths relative to the working directory")
    parser.add_argument("--input", type=Path, dest="input_dir")
    parser.add_argument("--output", type=Path, dest="output_dir")
    parser.add_argument("--year", type=int, dest="production_year")
    parser.add_argument("--timezone", help="IANA reporting timezone, such as America/New_York")
    args = vars(parser.parse_args())
    stage, config_path = args.pop("stage"), args.pop("config")
    try:
        run(Config.load(config_path, args), stage)
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(1, f"spotify-normalizer: {error}\n")


if __name__ == "__main__":
    main()
