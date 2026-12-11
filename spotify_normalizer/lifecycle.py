"""Persist observed daily lifecycle features and independent outcome labels."""

from .core import DAY, complete
from .io import EVENT_COLUMNS, csv_source, duckdb, parquet_sql, write_csv


def build_lifecycle(root, event_file, tracks, config, periods, coverage_end, gaps, cutoff):
    days = config.lifecycle_days
    track_csv = root / ".lifecycle_tracks.csv"
    gap_csv = root / ".lifecycle_gaps.csv"
    track_schema = {
        "canonical_track_id": "VARCHAR", "first_exposure": "TIMESTAMPTZ",
        "discovery": "TIMESTAMPTZ", "observed_until": "TIMESTAMPTZ", "dataset_partition": "VARCHAR",
        "complete": "BOOLEAN", "first_year_trackplays": "BIGINT", "first_year_ms": "BIGINT",
    }
    gap_schema = {"gap_start": "TIMESTAMPTZ", "gap_end": "TIMESTAMPTZ"}

    def metadata():
        for track in tracks:
            if not track.discovery or track.discovery >= coverage_end:
                continue
            observed_until = min(coverage_end, track.discovery + days * DAY)
            fully = complete(track, coverage_end, days, gaps)
            plays, ms = track.metrics(track.discovery, observed_until) if fully else (None, None)
            yield dict(canonical_track_id=track.id, first_exposure=track.first_exposure,
                       discovery=track.discovery, observed_until=observed_until,
                       dataset_partition=periods.partition(track.discovery, config.earliest_cutoff_day, cutoff, config.zone),
                       complete=fully, first_year_trackplays=plays, first_year_ms=ms)

    write_csv(track_csv, metadata(), track_schema)
    write_csv(gap_csv, (dict(gap_start=start, gap_end=end) for start, end in gaps), gap_schema)
    features = """
        WITH daily AS (
          SELECT canonical_track_id, floor(track_age_days)::INTEGER AS lifecycle_day,
                 count(*) AS daily_playback_events, sum(is_trackplay::INTEGER) AS daily_trackplays,
                 sum(ms_played) AS daily_ms_played,
                 sum(CASE WHEN is_trackplay THEN ms_played ELSE 0 END) AS daily_qualified_ms,
                 count(skipped) AS daily_known_skip_events, count(*) FILTER (WHERE skipped) AS daily_skipped_events,
                 max(playback_end_utc) FILTER (WHERE is_trackplay) AS latest_play
          FROM events
          JOIN tracks USING (canonical_track_id)
          WHERE track_age_days >= 0 AND playback_end_utc < observed_until
          GROUP BY 1, 2
        ),
        local_days AS (
          SELECT canonical_track_id, min(floor(track_age_days))::INTEGER AS first_day
          FROM events JOIN tracks USING(canonical_track_id)
          WHERE is_trackplay AND track_age_days >= 0 AND playback_end_utc < observed_until
          GROUP BY canonical_track_id, reporting_date
        ),
        listening_days AS (
          SELECT canonical_track_id, first_day, count(*) AS new_listening_days
          FROM local_days GROUP BY 1, 2
        ),
        grid AS (
          SELECT canonical_track_id, first_exposure, discovery, dataset_partition, lifecycle_day::INTEGER AS lifecycle_day,
                 discovery + lifecycle_day * INTERVAL '24 hours' AS lifecycle_day_start,
                 least(observed_until, discovery + (lifecycle_day + 1) * INTERVAL '24 hours') AS lifecycle_day_end
          FROM tracks, LATERAL range(ceil(epoch(observed_until - discovery) / 86400)::BIGINT) AS age(lifecycle_day)
        ),
        observed AS (
          SELECT grid.*,
                 EXISTS (SELECT 1 FROM gaps
                         WHERE gap_start < lifecycle_day_end AND gap_end > lifecycle_day_start) AS possible_coverage_gap,
                 epoch(lifecycle_day_end - lifecycle_day_start) < 86400 AS partial_day,
                 coalesce(daily_playback_events, 0) AS daily_playback_events,
                 coalesce(daily_trackplays, 0) AS daily_trackplays,
                 coalesce(daily_ms_played, 0) AS daily_ms_played,
                 coalesce(daily_qualified_ms, 0) AS daily_qualified_ms,
                 coalesce(daily_known_skip_events, 0) AS daily_known_skip_events,
                 coalesce(daily_skipped_events, 0) AS daily_skipped_events,
                 coalesce(new_listening_days, 0) AS new_listening_days,
                 latest_play
          FROM grid LEFT JOIN daily USING(canonical_track_id, lifecycle_day)
          LEFT JOIN listening_days ON grid.canonical_track_id = listening_days.canonical_track_id
              AND grid.lifecycle_day = listening_days.first_day
        )
        SELECT canonical_track_id, first_exposure, discovery, dataset_partition, lifecycle_day,
               lifecycle_day_start, lifecycle_day_end, possible_coverage_gap, partial_day,
               CASE WHEN NOT possible_coverage_gap OR daily_playback_events > 0 THEN daily_playback_events END AS daily_playback_events,
               CASE WHEN NOT possible_coverage_gap OR daily_playback_events > 0 THEN daily_trackplays END AS daily_trackplays,
               CASE WHEN NOT possible_coverage_gap OR daily_playback_events > 0 THEN daily_ms_played END AS daily_ms_played,
               daily_qualified_ms, daily_known_skip_events, daily_skipped_events,
               sum(daily_trackplays) OVER lifecycle AS cumulative_trackplays,
               sum(daily_ms_played) OVER lifecycle AS cumulative_ms_played,
               sum(new_listening_days) OVER lifecycle AS cumulative_distinct_listening_days,
               sum(daily_trackplays) OVER lifecycle / nullif(sum(daily_playback_events) OVER lifecycle, 0) AS qualification_rate,
               sum(daily_skipped_events) OVER lifecycle / nullif(sum(daily_known_skip_events) OVER lifecycle, 0) AS skip_rate,
               epoch(lifecycle_day_end - max(latest_play) OVER lifecycle) / 86400 AS days_since_last_play
        FROM observed
        WINDOW lifecycle AS (PARTITION BY canonical_track_id ORDER BY lifecycle_day)
    """
    script = f"""
        SET TimeZone='UTC';
        CREATE VIEW events AS SELECT * FROM {csv_source(event_file, EVENT_COLUMNS)};
        CREATE VIEW tracks AS SELECT * FROM {csv_source(track_csv, track_schema)};
        CREATE TEMP TABLE gaps AS SELECT * FROM {csv_source(gap_csv, gap_schema)};
        CREATE TEMP TABLE features AS {features};
    """
    script += parquet_sql("SELECT * FROM features ORDER BY canonical_track_id, lifecycle_day", root / "lifecycle_features.parquet")
    script += parquet_sql("SELECT canonical_track_id, dataset_partition, complete AS observation_complete, first_year_trackplays, first_year_ms FROM tracks ORDER BY canonical_track_id", root / "lifecycle_outcomes.parquet")
    script += parquet_sql("""
        SELECT features.*, tracks.complete AS observation_complete, first_year_trackplays, first_year_ms,
               cumulative_trackplays / nullif(first_year_trackplays, 0) AS proportion_of_first_year_trackplays,
               cumulative_ms_played / nullif(first_year_ms, 0) AS proportion_of_first_year_ms
        FROM features JOIN tracks USING (canonical_track_id)
        ORDER BY canonical_track_id, lifecycle_day
    """, root / "track_lifecycle.parquet")
    script += parquet_sql("""
        SELECT canonical_track_id, playback_end_utc,
               epoch(playback_end_utc - lag(playback_end_utc) OVER
                   (PARTITION BY canonical_track_id ORDER BY playback_end_utc, source_file, source_row)) / 86400 AS inter_play_days,
               reason_start, reason_end, skipped, shuffle, offline
        FROM events JOIN tracks USING (canonical_track_id)
        WHERE is_trackplay AND track_age_days >= 0 AND playback_end_utc < observed_until
        ORDER BY canonical_track_id, playback_end_utc
    """, root / "lifecycle_trackplays.parquet")
    duckdb(script)
    track_csv.unlink()
    gap_csv.unlink()
