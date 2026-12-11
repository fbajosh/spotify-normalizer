"""Configuration, event validation, and exact UTC lifecycle windows."""

from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

UTC = timezone.utc
DAY = timedelta(days=1)
TICK = timedelta(microseconds=1)
TRACK_URI = re.compile(r"spotify:track:[A-Za-z0-9]+")

FIELDS = {
    "track": ("master_metadata_track_name", "track_name", "trackName"),
    "artist": ("master_metadata_album_artist_name", "artist_name", "artistName"),
    "album": ("master_metadata_album_album_name", "album_name", "albumName"),
    "reason_start": ("reason_start",),
    "reason_end": ("reason_end",),
}
FLAGS = ("skipped", "shuffle", "offline", "incognito_mode")


def timestamp(value):
    if not isinstance(value, str) or len(value) < 16:
        raise ValueError("expected a playback timestamp")
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return (instant if instant.tzinfo else instant.replace(tzinfo=UTC)).astimezone(UTC)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def first_value(row, keys):
    return next((row[key] for key in keys if row.get(key) is not None), None)


def text_value(value):
    return value.strip() or None if isinstance(value, str) else None


def flag_value(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return {"true": True, "false": False}.get(value.lower())
    return None


def integer(value):
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value):
        return int(value)
    raise ValueError("expected integer")


@dataclass(frozen=True)
class Config:
    input_dir: Path = Path("raw_input")
    output_dir: Path = Path("personal_outputs")
    mapping_path: Path | None = None
    timezone: str = "UTC"
    threshold_ms: int = 30_000
    lifecycle_days: int = 365
    production_year: int | None = None
    validation_year: int | None = None
    development_start_year: int | None = None
    washout_start_year: int | None = None
    observation_end: str | None = None
    coverage_end: str | None = None
    earliest_cutoff_day: int = 15
    gap_days: int = 30
    confidence: float = 0.90
    min_spearman_gain: float = 0
    min_top25_gain: float = 0
    min_interval_coverage: float = 0.80
    max_interval_width: float | None = None
    max_recent_overprediction: float = 1.0
    candidate_families: tuple = ("linear", "log", "power", "exponential", "hybrid", "empirical", "conditional")
    evaluation_metrics: tuple = ("mae", "rmse", "median_ae", "bias", "spearman", "kendall", "top10", "top25", "top100", "rank_mae", "coverage", "interval_width", "mean_relative_error")

    def __post_init__(self):
        ZoneInfo(self.timezone)
        if not 1 <= self.earliest_cutoff_day <= 31:
            raise ValueError("earliest_cutoff_day must be a December day")
        if self.threshold_ms < 0 or self.lifecycle_days < 1 or self.gap_days < 1:
            raise ValueError("invalid duration threshold, lifecycle, or gap length")
        if not 0 < self.confidence < 1 or not 0 <= self.min_interval_coverage <= 1:
            raise ValueError("invalid confidence or coverage")
        if not self.candidate_families or set(self.candidate_families) - set(Config.__dataclass_fields__["candidate_families"].default):
            raise ValueError("invalid candidate_families")
        if set(self.evaluation_metrics) - set(Config.__dataclass_fields__["evaluation_metrics"].default):
            raise ValueError("invalid evaluation_metrics")
        source, target = self.input_dir.resolve(), self.output_dir.resolve()
        if source == target or source in target.parents or target in source.parents:
            raise ValueError("input and output directories must be separate")
        if self.mapping_path and self.mapping_path.suffix.lower() != ".json":
            raise ValueError("mapping_path must point to a JSON file")
        mapping = self.mapping.resolve()
        if source == mapping or source in mapping.parents:
            raise ValueError("the editable identity mapping must be outside the raw input directory")
        if mapping.parent == target and mapping.name in {
            "data_quality.json", "ingestion_manifest.json", "model.json", "run_manifest.json",
        }:
            raise ValueError("mapping_path conflicts with a generated output")

    @property
    def zone(self):
        return ZoneInfo(self.timezone)

    @property
    def mapping(self):
        return self.mapping_path or self.output_dir / "track_mapping.json"

    @classmethod
    def load(cls, path, overrides):
        values = json.loads(path.read_text()) if path else {}
        values.update({key: val for key, val in overrides.items() if val is not None})
        for key in ("input_dir", "output_dir", "mapping_path"):
            if values.get(key) is not None:
                values[key] = Path(values[key])
        return cls(**values)


@dataclass(frozen=True)
class Periods:
    washout_start: int
    development_start: int
    validation: int
    production: int

    @classmethod
    def resolve(cls, config, latest):
        production = config.production_year or latest.astimezone(config.zone).year
        validation = config.validation_year or production - 1
        development = config.development_start_year or validation - 2
        washout = config.washout_start_year or development - 3
        if not 1 <= washout < development < validation < production < 9999:
            raise ValueError("periods must be ordered washout, development, validation, production")
        return cls(washout, development, validation, production)

    def partition(self, discovery, earliest, selected, zone):
        day = discovery.astimezone(zone).date()
        if day < date(self.development_start, 1, 1):
            return "historical" if day.year < self.washout_start else "washout"
        if day < date(self.validation - 1, 12, earliest):
            return "development"
        cohort = reporting_cohort(day, selected)
        if cohort == self.validation:
            return "independent_validation"
        if cohort == self.production:
            return "production"
        return "reserved_or_other"



def year_boundary(year, zone):
    return datetime(year, 1, 1, tzinfo=zone).astimezone(UTC)


def reporting_cohort(day, cutoff):
    return day.year + (cutoff <= 31 and day.month == 12 and day.day >= cutoff)


def read_mapping(path):
    if not path.exists():
        return {}
    mapping = json.loads(path.read_text())
    if not isinstance(mapping, dict) or any(
        not TRACK_URI.fullmatch(uri) or not isinstance(canonical, str) or not canonical.strip()
        for uri, canonical in mapping.items()
    ):
        raise ValueError("track mapping must be a JSON object keyed by Spotify track URI")
    resolved = {}
    for uri in mapping:
        canonical = uri
        seen = set()
        while canonical in mapping and canonical != mapping[canonical]:
            if canonical in seen:
                raise ValueError("cycle in track mapping")
            seen.add(canonical)
            canonical = mapping[canonical]
        resolved[uri] = canonical
    return resolved


def normalize(row, file_name, index, config, mapping):
    if not isinstance(row, dict):
        return "invalid_record", None
    uri = first_value(row, ("spotify_track_uri", "track_uri"))
    if any(row.get(key) for key in (
        "spotify_episode_uri", "episode_name", "episode_show_name", "audiobook_uri",
        "audiobook_chapter_uri", "audiobook_title", "audiobook_chapter_title",
    )):
        return "non_music", None
    if not uri:
        return "missing_track_uri", None
    if not isinstance(uri, str) or not TRACK_URI.fullmatch(uri):
        reason = "non_music" if isinstance(uri, str) and uri.startswith(
            ("spotify:episode:", "spotify:audiobook:", "spotify:chapter:")
        ) else "invalid_track_uri"
        return reason, None
    try:
        end = timestamp(first_value(row, ("ts", "end_time", "endTime")))
    except (ValueError, OverflowError):
        return "invalid_timestamp", None
    try:
        duration = integer(first_value(row, ("ms_played", "msPlayed")))
        if duration < 0:
            raise ValueError
        start = end - timedelta(milliseconds=duration)
    except (ValueError, OverflowError):
        return "invalid_duration", None
    local = end.astimezone(config.zone)
    offline = row.get("offline_timestamp")
    try:
        offline = integer(offline) if offline is not None else None
    except ValueError:
        offline = text_value(offline)

    event = {
        "spotify_track_uri": uri,
        "canonical_track_id": mapping.get(uri, uri),
        **{name: text_value(first_value(row, aliases)) for name, aliases in FIELDS.items()},
        "playback_end_utc": end,
        "playback_start_estimated_utc": start,
        "playback_end_local": local.isoformat(),
        "reporting_date": local.date(),
        "reporting_year": local.year,
        "ms_played": duration,
        "is_trackplay": duration > config.threshold_ms,
        **{name: flag_value(row.get(name)) for name in FLAGS},
        "offline_timestamp": offline,
        "source_file": file_name,
        "source_row": index,
    }
    return "accepted", event


@dataclass
class Track:
    id: str
    events: list
    first_exposure: datetime | None = field(init=False)
    discovery: datetime | None = field(init=False)
    times: list = field(init=False)
    plays: list = field(init=False)
    duration: list = field(init=False)

    def __post_init__(self):
        self.times = [event["playback_end_utc"] for event in self.events]
        self.first_exposure = next((t for t, event in zip(self.times, self.events) if event["ms_played"] > 0), None)
        self.discovery = next((t for t, event in zip(self.times, self.events) if event["is_trackplay"]), None)
        self.plays = [0]
        self.duration = [0]
        for event in self.events:
            self.plays.append(self.plays[-1] + event["is_trackplay"])
            self.duration.append(self.duration[-1] + event["ms_played"])

    def metrics(self, start, end):
        if end <= start:
            return 0, 0
        left, right = bisect_left(self.times, start), bisect_left(self.times, end)
        return self.plays[right] - self.plays[left], self.duration[right] - self.duration[left]

    def name(self, end):
        # Metadata must also come from the observed prefix for historical reviews.
        right = bisect_left(self.times, end)
        return {
            field: next((self.events[i][field] for i in range(right - 1, -1, -1) if self.events[i][field]), None)
            for field in ("track", "artist", "album")
        }


def group_tracks(events):
    groups = defaultdict(list)
    for event in sorted(events, key=lambda row: (row["playback_end_utc"], row["source_file"], row["source_row"])):
        groups[event["canonical_track_id"]].append(event)
    return {key: Track(key, group) for key, group in groups.items()}


def gaps_between(times, days):
    times = sorted(set(times))
    return [(start + TICK, end) for start, end in zip(times, times[1:]) if end - start >= days * DAY]


def complete(track, end, days, gaps):
    anniversary = track.discovery + days * DAY
    return anniversary <= end and not any(
        start < anniversary and finish > track.discovery for start, finish in gaps
    )


def recording_candidates(events):
    def token(value):
        return re.sub(r"[^\w]+", " ", value.casefold()).strip()

    identities = defaultdict(lambda: defaultdict(Counter))
    versions = r"\b(?:live|acoustic|remix|edit|version|demo|instrumental|karaoke|mono|stereo|alternate)\b"
    for event in events:
        name, artist = event["track"], event["artist"]
        if not name or not artist:
            continue
        simplified = re.sub(r"\s*[-–(\[]\s*(?:\d{4}\s+)?remaster(?:ed)?(?:\s+\d{4})?\s*[)\]]?\s*$", "", name, flags=re.I)
        key = token(artist), token(simplified), bool(re.search(versions, simplified, re.I))
        identities[key][event["spotify_track_uri"]][(name, artist, event["album"])] += 1
    result = []
    for group in identities.values():
        if len(group) < 2:
            continue
        group_id = digest(sorted(group))[:12]
        for uri, variants in sorted(group.items()):
            (name, artist, album), _ = variants.most_common(1)[0]
            result.append(dict(candidate_id=group_id, spotify_track_uri=uri, track=name, artist=artist, album=album,
                               playback_events=sum(variants.values())))
    return result
