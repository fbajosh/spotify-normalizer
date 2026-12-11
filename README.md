# Spotify Normalizer

Build a local listening retrospective from Spotify Extended Streaming History. It keeps actual calendar-year listening alongside personalized first-year projections for newly discovered tracks. See [the PRD](docs/prd.md) for definitions and acceptance criteria.

## Run locally

Use Python 3.11 or newer and the DuckDB CLI on your PATH. There are no Python package dependencies. Put the exported streaming history JSON files in `raw_input/` or pass their directory explicitly.

```sh
python3 -m spotify_normalizer build --timezone America/New_York
open personal_outputs/annual_review.html
python3 -m unittest discover -s tests
```

The default reporting timezone is UTC. If you omit the target year, the pipeline uses the latest available year in the export. It derives the validation year, development start, and washout start from that year. The data coverage and run manifests show the resolved periods and the stage of the retrospective.

Use `ingest` to refresh the cleaned event dataset and inspect the identity report. Review `recording_candidates.csv` and put confirmed matches in `track_mapping.json`, using original Spotify URIs as JSON keys and the shared canonical ID as the value. Run `build` to apply them. Use `analyze` to reuse matching ingestion products, or change settings and run `build` to invalidate them automatically. The package separates ingestion, feature construction, modeling, and presentation for reuse in another interface.

## Configuration

Supply `--config personal_outputs/settings.json` to load overrides. Paths are relative to the directory where you run the command. `--input`, `--output`, `--year`, and `--timezone` override their corresponding JSON fields.

| Settings | JSON fields |
|---|---|
| File locations | `input_dir`, `output_dir`, `mapping_path` |
| Playback and calendar rules | `threshold_ms`, `timezone`, `lifecycle_days`, `gap_days`, `earliest_cutoff_day` |
| Historical partitions | `washout_start_year`, `development_start_year`, `validation_year`, `production_year` |
| Coverage | `observation_end`, `coverage_end` |
| Model and cutoff evaluation | `candidate_families`, `confidence`, `evaluation_metrics`, `min_spearman_gain`, `min_top25_gain`, `min_interval_coverage`, `max_interval_width`, `max_recent_overprediction` |

Dates for `observation_end` and `coverage_end` are ISO timestamps representing exclusive bounds. Set `coverage_end` to the end of a known complete export window when it extends beyond the last recorded playback. The default stops after the last event and labels intra-year reports as partial. Earlier validation tracks can have complete first-year outcomes even when the full validation cohort is still pending.

## Outputs

| Product | Files |
|---|---|
| Processed listening | `listening_events.csv`, `listening_events.parquet` |
| Data quality and identity | `data_quality.html`, `data_quality.json`, identity and quality CSVs |
| Track lifecycle | `track_lifecycle.parquet`, `lifecycle_features.parquet`, `lifecycle_outcomes.parquet`, `lifecycle_trackplays.parquet` |
| Fitted model | `model.json`, `normalization_multipliers.csv` |
| Listening behavior | `listening_behavior.html`, supporting CSVs |
| Development and independent validation | `validation.html`, supporting CSVs |
| Annual review | `annual_review.html`, annual ranking CSVs |

The HTML reports work offline. Tables support filtering and sorting, and full rows are available from the CSVs. `lifecycle_features.parquet` contains observed lifecycle snapshots. Use the separate outcomes file for labels. The combined lifecycle file is for retrospective analysis.

The model selects cumulative listening curves and optionally a conditional remaining-listening estimator using a chronological development split. Trackplay and duration models are selected separately. The development results record the cutoff tolerances and selection result, and the independent report compares against raw listening, linear annualization, and the empirical curve. If no cutoff meets the tolerances, the report marks the earliest permitted one as provisional.

Keep settings, fitted parameters, mappings, and exported listening data in the ignored directories. Reports and Parquet files contain personal listening history.
