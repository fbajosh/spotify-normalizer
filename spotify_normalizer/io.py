"""Local data products, ingestion diagnostics, and Parquet export."""

from collections import Counter, defaultdict
import csv
from datetime import datetime
from hashlib import sha256
from html import escape
from itertools import islice
import json
from pathlib import Path
import tempfile

from .core import DAY, FLAGS, TICK, UTC, digest, group_tracks, normalize, recording_candidates, timestamp

EVENT_COLUMNS = {
    "spotify_track_uri": "VARCHAR", "canonical_track_id": "VARCHAR", "track": "VARCHAR",
    "artist": "VARCHAR", "album": "VARCHAR", "reason_start": "VARCHAR", "reason_end": "VARCHAR",
    "playback_end_utc": "TIMESTAMPTZ", "playback_start_estimated_utc": "TIMESTAMPTZ",
    "playback_end_local": "VARCHAR", "reporting_date": "DATE", "reporting_year": "INTEGER",
    "ms_played": "BIGINT", "is_trackplay": "BOOLEAN", **dict.fromkeys(FLAGS, "BOOLEAN"),
    "offline_timestamp": "VARCHAR", "source_file": "VARCHAR", "source_row": "BIGINT",
    "first_exposure_utc": "TIMESTAMPTZ", "discovery_utc": "TIMESTAMPTZ", "track_age_days": "DOUBLE",
}


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True, default=str, allow_nan=False) + "\n", encoding="utf-8")


def write_csv(path, rows, fields=None):
    if fields is None:
        fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8", newline="") as handle:
        if fields:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)


def literal(value):
    return "'" + str(value).replace("'", "''").replace("\x00", "") + "'"


def csv_source(path, columns):
    schema = ", ".join(f"{literal(key)}: {literal(kind)}" for key, kind in columns.items())
    return f"read_csv({literal(path)}, header=true, columns={{{schema}}}, delim=',')"


def parquet_sql(query, path):
    return f"COPY ({query}) TO {literal(path)} (FORMAT PARQUET, COMPRESSION ZSTD);"


def duckdb(sql):
    import shutil
    import subprocess

    binary = shutil.which("duckdb")
    if not binary:
        raise ValueError("install the DuckDB CLI and put duckdb on PATH")
    result = subprocess.run([binary, "-batch", "-bail", "-init", "/dev/null"], input=sql, text=True, capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.strip() or "DuckDB export failed")
    return result.stdout.strip()


def source_inventory(input_dir):
    paths = sorted(input_dir.rglob("*.json"))
    return [(path, {"file": path.relative_to(input_dir).as_posix(),
                    "sha256": sha256(path.read_bytes()).hexdigest(),
                    "bytes": path.stat().st_size}) for path in paths]


def ingest(config, inventory, mapping):
    def checked_sources():
        for path, manifest in inventory:
            data = path.read_bytes()
            if sha256(data).hexdigest() != manifest["sha256"]:
                raise ValueError(f"source changed during ingestion: {manifest['file']}")
            yield data, manifest

    return ingest_sources(config, checked_sources(), mapping)


def ingest_sources(config, sources, mapping, *, browser=False):
    raw_seen = Counter()
    source_times = set()
    events = []
    totals = Counter()
    missing = Counter()
    reasons = defaultdict(Counter)
    offline_deltas = []
    files = []
    for data, manifest in sources:
        entry = dict(manifest)
        files.append(entry)
        try:
            records = json.loads(data)
        except (ValueError, UnicodeError):
            entry["status"] = "malformed_json"
            continue
        if not isinstance(records, list) or (
            records and not any(isinstance(row, dict) and
                                {"ts", "end_time", "endTime"}.intersection(row) and
                                {"ms_played", "msPlayed"}.intersection(row) for row in records)
        ):
            entry["status"] = "incompatible_schema"
            continue
        current = Counter()
        outcomes = Counter()
        schema = defaultdict(Counter)
        file_times = []
        for index, row in enumerate(records, 1):
            if isinstance(row, dict):
                for key, value in row.items():
                    schema[key][type(value).__name__] += 1
                try:
                    instant = timestamp(next((row[key] for key in ("ts", "end_time", "endTime") if row.get(key)), None))
                except (ValueError, OverflowError):
                    pass
                else:
                    file_times.append(instant)
                    source_times.add(instant)
            status, event = normalize(row, entry["file"], index, config, mapping)
            if event is not None:
                signature = digest(row)
                current[signature] += 1
                if current[signature] <= raw_seen[signature]:
                    status = "duplicate_cross_file"
                else:
                    events.append(event)
                    for key in (*FLAGS, "track", "artist", "album", "reason_start", "reason_end", "offline_timestamp"):
                        if event[key] is None:
                            missing[key] += 1
                    for field in ("reason_start", "reason_end", *FLAGS):
                        reasons[field][str(event[field])] += 1
                    offline = event["offline_timestamp"]
                    if type(offline) is int and offline > 0:
                        try:
                            seconds = offline / 1000 if offline >= 100_000_000_000 else offline
                            delta = (event["playback_end_utc"] - datetime.fromtimestamp(seconds, UTC)).total_seconds()
                        except (ValueError, OverflowError, OSError):
                            pass
                        else:
                            offline_deltas.append(delta)
            outcomes[status] += 1
        raw_seen |= current
        totals.update(outcomes)
        entry.update(status="processed", rows=len(records), outcomes=dict(outcomes),
                     first_timestamp=min(file_times, default=None), last_timestamp=max(file_times, default=None),
                     fields={key: dict(counts) for key, counts in schema.items()})
    if not events:
        raise ValueError("no valid music events found in compatible Spotify JSON files")
    from .core import gaps_between
    gaps = gaps_between(source_times, config.gap_days)
    coverage = (min(source_times), max(source_times) + TICK)
    offline_deltas.sort()
    summary = {
        "files": files, "counts": dict(totals), "missing_fields": dict(missing),
        "behavioral_values": {key: dict(counts) for key, counts in reasons.items()},
        "coverage_start_utc": coverage[0], "coverage_end_exclusive_utc": coverage[1],
        "potential_gaps": [{"start": start, "end": end, "days": (end - start) / DAY} for start, end in gaps],
        "offline_timestamp": {
            "numeric_values": len(offline_deltas),
            "differing_by_over_one_day": sum(abs(delta) > 86400 for delta in offline_deltas),
            "median_end_minus_offline_seconds": offline_deltas[len(offline_deltas) // 2] if offline_deltas else None,
        },
        "mapping_entries": mapping,
        "mapping_impact": mapping_impact(events, mapping, config.threshold_ms),
    }
    if browser:
        return events, summary, []
    tracks = group_tracks(events)
    for track in tracks.values():
        for event in track.events:
            event["first_exposure_utc"] = track.first_exposure
            event["discovery_utc"] = track.discovery
            event["track_age_days"] = (event["playback_end_utc"] - track.discovery) / DAY if track.discovery else None
    return events, summary, recording_candidates(events)


def mapping_impact(events, mapping, threshold):
    affected = set(mapping.values()) | set(mapping)
    by_uri, by_canonical = {}, {}
    plays, canonical_plays = Counter(), Counter()
    for event in events:
        canonical, uri = event["canonical_track_id"], event["spotify_track_uri"]
        if canonical not in affected or event["ms_played"] <= threshold:
            continue
        instant = event["playback_end_utc"]
        by_uri[uri] = min(by_uri.get(uri, instant), instant)
        by_canonical[canonical] = min(by_canonical.get(canonical, instant), instant)
        plays[uri] += 1
        canonical_plays[canonical] += 1
    return [dict(uri=uri, canonical_id=canonical, original_discovery=by_uri.get(uri),
                 reconciled_discovery=by_canonical.get(canonical), original_plays=plays[uri],
                 reconciled_trackplays=canonical_plays[canonical])
            for uri, canonical in sorted(mapping.items())]


def load_events(path):
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            for key in ("playback_end_utc", "playback_start_estimated_utc", "discovery_utc", "first_exposure_utc"):
                row[key] = timestamp(row[key]) if row[key] else None
            for key in ("reporting_year", "source_row", "ms_played"):
                row[key] = int(row[key])
            for key in (*FLAGS, "is_trackplay"):
                row[key] = {"True": True, "False": False, "": None}[row[key]]
            yield row


def output_directory(root):
    root.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(prefix=".build-", dir=root)


def publish(temp, root, last):
    for path in sorted(temp.iterdir(), key=lambda path: (path.name == last, path.name)):
        path.replace(root / path.name)


def table(title, rows, limit=400):
    sample = list(islice(rows, limit + 1))
    title = escape(title)
    if not sample:
        return f"<section><h2>{title}</h2><p>No rows available.</p></section>"
    fields = list(dict.fromkeys(key for row in sample for key in row))

    def cell(value):
        if value is None:
            return ""
        if isinstance(value, float):
            return f'<span data-number="{value}">{value:,.3f}</span>'
        if isinstance(value, int):
            return f'<span data-number="{value}">{value:,}</span>'
        return escape(str(value))

    heads = "".join(f'<th scope="col"><button type="button">{escape(key.replace("_", " ").capitalize())}</button></th>' for key in fields)
    body = "".join("<tr>" + "".join(f"<td>{cell(row.get(key))}</td>" for key in fields) + "</tr>" for row in sample[:limit])
    note = f"<p>Showing {limit:,} rows. The accompanying CSV contains the full dataset.</p>" if len(sample) > limit else ""
    return (f'<section><h2>{title}</h2>{note}<label>Filter rows <input type="search"></label>'
            f'<div class="scroll"><table><thead><tr>{heads}</tr></thead><tbody>{body}</tbody></table></div></section>')


def report(path, title, intro, sections):
    from .presentation import page
    path.write_text(page(title, intro, sections), encoding="utf-8")


def quality_products(root, summary, candidates):
    write_json(root / "data_quality.json", summary)
    counts = [dict(result=key, events=value) for key, value in sorted(summary["counts"].items())]
    inventory = [{key: value for key, value in entry.items() if key not in ("fields", "outcomes")}
                 for entry in summary["files"]]
    write_csv(root / "data_quality_counts.csv", counts)
    write_csv(root / "recording_candidates.csv", candidates,
              ["candidate_id", "spotify_track_uri", "track", "artist", "album", "playback_events"])
    write_csv(root / "mapping_impact.csv", summary["mapping_impact"],
              ["uri", "canonical_id", "original_discovery", "reconciled_discovery", "original_plays", "reconciled_trackplays"])
    schemas = [dict(file=entry["file"], field=key, type=kind, count=count)
               for entry in summary["files"] for key, types in entry.get("fields", {}).items()
               for kind, count in types.items()]
    behavior = [dict(field=field, value=value, events=count)
                for field, values in summary["behavioral_values"].items() for value, count in values.items()]
    missing = [dict(field=field, missing_events=count) for field, count in sorted(summary["missing_fields"].items())]
    report(root / "data_quality.html", "Data quality and track identity", [
        f"Source coverage runs from {summary['coverage_start_utc']} through {summary['coverage_end_exclusive_utc']} (exclusive).",
        "The importer preserves the maximum multiplicity of exact records found in any one file. Potential coverage gaps indicate extended periods without export records. Recording candidates require review before any merge.",
        "Playback-end timestamps drive every reporting and lifecycle calculation. Offline timestamp comparisons are diagnostic.",
    ], [
        table("Ingestion results", counts), table("Source files", inventory),
        table("Potential gaps", summary["potential_gaps"]),
        table("Missing values among accepted events", missing), table("Field types by input file", schemas),
        table("Behavioral metadata", behavior),
        table("Offline timestamps", [summary["offline_timestamp"]]), table("Candidate recording matches", candidates),
        table("Confirmed mappings and discovery changes", summary["mapping_impact"]),
    ])
