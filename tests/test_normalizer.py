import json
from datetime import date, timedelta
from pathlib import Path
import shutil
import tempfile
import unittest

from spotify_normalizer.analysis import annual_rows, raw_rankings, split_development
from spotify_normalizer.core import (
    Config, DAY, Periods, TICK, complete, group_tracks, normalize, read_mapping,
    reporting_cohort, timestamp, year_boundary,
)
from spotify_normalizer.io import EVENT_COLUMNS, duckdb, ingest, literal, source_inventory, write_csv
from spotify_normalizer.lifecycle import build_lifecycle
from spotify_normalizer.model import Predictor, observe, ordinal

URI = "spotify:track:TrackA"
OTHER = "spotify:track:TrackB"


def row(ts, ms, uri=URI, **extra):
    return dict(ts=ts, ms_played=ms, spotify_track_uri=uri, **extra)


def tracks(rows, config=Config(), mapping=None):
    events = [normalize(record, "export.json", i, config, mapping or {})[1]
              for i, record in enumerate(rows, 1)]
    return list(group_tracks(events).values())


class EventsTest(unittest.TestCase):
    def test_threshold_skip_and_missing_metadata(self):
        events = [normalize(row("2025-01-01T00:00:00Z", ms, skipped=True), "input.json", 1, Config(), {})[1]
                  for ms in (29_999, 30_000, 30_001)]
        self.assertEqual([event["is_trackplay"] for event in events], [False, False, True])
        self.assertTrue(events[-1]["skipped"])
        self.assertIsNone(events[-1]["offline"])
        self.assertIsNone(events[-1]["track"])
        self.assertEqual(events[-1]["playback_start_estimated_utc"],
                         events[-1]["playback_end_utc"] - timedelta(milliseconds=30_001))

    def test_invalid_and_non_music(self):
        cases = [
            (row("wrong", 31_000), "invalid_timestamp"),
            (row("2025-01-01T00:00:00Z", -1), "invalid_duration"),
            (row("2025-01-01T00:00:00Z", True), "invalid_duration"),
            (row("2025-01-01T00:00:00Z", 31_000, None), "missing_track_uri"),
            (row("2025-01-01T00:00:00Z", 31_000, audiobook_uri="spotify:audiobook:A"), "non_music"),
        ]
        for record, reason in cases:
            self.assertEqual(normalize(record, "input.json", 1, Config(), {}), (reason, None))

    def test_exact_cross_file_overlap_preserves_multiplicity_and_distinct_events(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "raw"
            source.mkdir()
            a = row("2025-01-01T00:00:00Z", 31_000, ip_addr="private")
            b = row("2025-01-01T00:00:00Z", 31_001, ip_addr="private")
            (source / "export_a.json").write_text(json.dumps([a, a, b]))
            (source / "export_b.json").write_text(json.dumps([a, b]))
            cfg = Config(input_dir=source, output_dir=root / "output")
            events, report, _ = ingest(cfg, source_inventory(source), {})
            self.assertEqual(report["counts"], {"accepted": 3, "duplicate_cross_file": 2})
            self.assertEqual([event["ms_played"] for event in events], [31_000, 31_000, 31_001])
            self.assertTrue(all("ip_addr" not in event for event in events))

    def test_reconciliation_recalculates_first_exposure_and_discovery(self):
        records = [
            row("2021-01-01 12:00:00", 5_000, OTHER),
            row("2022-01-01T15:00:00Z", 50_000, URI),
            row("2025-01-01T00:00:00Z", 70_000, OTHER),
        ]
        old = {track.id: track for track in tracks(records)}
        merged, = tracks(records, mapping={URI: OTHER})
        self.assertEqual(old[OTHER].discovery.year, 2025)
        self.assertEqual(merged.discovery.year, 2022)
        self.assertEqual(merged.first_exposure.year, 2021)
        self.assertEqual(len(merged.events), 3)

    def test_mapping_cycle_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "map.json"
            path.write_text(json.dumps({URI: OTHER, OTHER: URI}))
            with self.assertRaisesRegex(ValueError, "cycle"):
                read_mapping(path)


class TimeAndRankTest(unittest.TestCase):
    def test_calendar_year_uses_local_end_and_dst_leaves_age_unchanged(self):
        cfg = Config(timezone="America/New_York")
        record = row("2025-01-01T03:00:00Z", 60_000)
        end = normalize(record, "input", 1, cfg, {})[1]
        self.assertEqual(end["reporting_year"], 2024)
        track, = tracks([row("2025-03-09T06:30:00Z", 60_000),
                         row("2025-03-09T07:30:00Z", 60_000)], cfg)
        self.assertEqual((track.times[-1] - track.discovery).total_seconds(), 3600)
        self.assertIn("-04:00", track.events[-1]["playback_end_local"])

    def test_first_year_is_half_open_across_leap_day(self):
        track, = tracks([row("2024-01-01T00:00:00Z", 35_000),
                         row("2024-12-30T23:59:59Z", 45_000),
                         row("2024-12-31T00:00:00Z", 70_000)])
        anniversary = track.discovery + 365 * DAY
        obs = observe(track, anniversary + DAY, 365)
        self.assertEqual((obs.plays, obs.duration, obs.age), (2, 80_000, 365))
        self.assertFalse(complete(track, anniversary - TICK, 365, []))
        self.assertTrue(complete(track, anniversary, 365, []))
        self.assertFalse(complete(track, anniversary, 365, [(track.discovery + DAY, track.discovery + 2 * DAY)]))

    def test_carried_forward_keeps_december_lifecycle_and_actuals(self):
        cfg = Config()
        track, = tracks([row("2025-12-20T00:00:00Z", 40_000),
                         row("2026-01-01T00:00:00Z", 50_000),
                         row("2026-12-20T00:00:00Z", 60_000)])
        self.assertEqual(reporting_cohort(date(2025, 12, 19), 20), 2025)
        self.assertEqual(reporting_cohort(date(2025, 12, 20), 20), 2026)
        self.assertEqual(reporting_cohort(date(2025, 12, 31), 32), 2025)
        model = Predictor("empirical", [[.5] * 365 + [1]] * 2, [], 365)
        partial, = annual_rows([track], 2026, 20, cfg, timestamp("2026-02-01T00:00:00Z"), [], model)
        actual, = annual_rows([track], 2026, 20, cfg, timestamp("2026-12-31T00:00:00Z"), [], model)
        self.assertEqual((partial["discovery_offset"], partial["observed_first_year_trackplays"]), (-12, 2))
        self.assertEqual(partial["projected_first_year_trackplays"], 4)
        self.assertEqual(actual["calendar_year_trackplays"], 2)
        self.assertEqual(actual["projected_first_year_trackplays"], 2)
        self.assertEqual(actual["prediction_status"], "fully observed")

    def test_duration_is_the_first_tiebreak_and_uses_unqualified_plays(self):
        cfg = Config()
        start, end = year_boundary(2025, cfg.zone), year_boundary(2026, cfg.zone)
        records = [row("2025-01-01T00:00:00Z", 60_000), row("2025-01-02T00:00:00Z", 60_000, OTHER),
                   row("2025-01-03T00:00:00Z", 1, OTHER)]
        raw, _, _ = raw_rankings(tracks(records), start, end)
        self.assertEqual([entry["canonical_track_id"] for entry in raw], [OTHER, URI])
        self.assertEqual(ordinal([(URI, (1.49, 200_000)), (OTHER, (1.50, 1))])[OTHER], 1)

    def test_observation_excludes_future_events_and_metadata(self):
        track, = tracks([row("2025-01-01T00:00:00Z", 60_000),
                         row("2025-01-03T00:00:00Z", 60_000, master_metadata_track_name="Future")])
        end = timestamp("2025-01-03T00:00:00Z")
        self.assertEqual(observe(track, end, 365).plays, 1)
        self.assertIsNone(track.name(end)["track"])

    @unittest.skipUnless(shutil.which("duckdb"), "requires DuckDB CLI")
    def test_daily_grid_distinguishes_zero_plays_and_unobserved_days(self):
        cfg = Config(lifecycle_days=5)
        track, = tracks([row("2025-01-01T00:00:00Z", 60_000),
                         row("2025-01-03T12:00:00Z", 500)])
        end = timestamp("2025-01-03T13:00:00Z")
        for event in track.events:
            event.update(first_exposure_utc=track.first_exposure, discovery_utc=track.discovery,
                         track_age_days=(event["playback_end_utc"] - track.discovery) / DAY)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            event_file = root / "events.csv"
            write_csv(event_file, track.events, EVENT_COLUMNS)
            build_lifecycle(root, event_file, [track], cfg, Periods(2020, 2023, 2025, 2026), end, [], 15)
            rows = duckdb(f"""
.mode list
.headers off
                SELECT to_json(list(struct_pack(day := lifecycle_day, plays := daily_trackplays,
                       partial := partial_day) ORDER BY lifecycle_day))
                FROM read_parquet({literal(root / 'lifecycle_features.parquet')});
            """)
        payload = rows[rows.index("[{"):rows.rindex("}]") + 2]
        self.assertEqual(json.loads(payload), [
            {"day": 0, "plays": 1, "partial": False},
            {"day": 1, "plays": 0, "partial": False},
            {"day": 2, "plays": 0, "partial": True},
        ])

    def test_late_discovery_reservation_is_disjoint(self):
        cfg = Config()
        dates = ("2023-01-01", "2023-03-01", "2023-05-01", "2023-07-01", "2023-09-01", "2023-12-14",
                 "2023-12-15", "2024-12-14", "2024-12-15", "2025-01-01")
        data = tracks([row(day + "T00:00:00Z", 31_000, f"spotify:track:Track{i}")
                       for i, day in enumerate(dates)])
        fit, calibration, development = split_development(data, Periods(2020, 2023, 2025, 2026), cfg,
                                                           timestamp("2026-12-31T00:00:00Z"), [])
        self.assertEqual({t.discovery.date().isoformat() for t in development}, {"2023-12-15", "2024-12-14"})
        self.assertFalse(set(t.id for t in fit) & set(t.id for t in calibration))
        self.assertLess(max(t.discovery for t in calibration), min(t.discovery for t in development))


if __name__ == "__main__":
    unittest.main()
