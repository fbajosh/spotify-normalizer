from unittest import TestCase

from spotify_normalizer.browser import has_rank_gain_history
from spotify_normalizer.core import Config, group_tracks, normalize, timestamp, year_boundary
from spotify_normalizer.visualizations import track_history, visualization_data


class VisualizationTests(TestCase):
    def setUp(self):
        config = Config(timezone="UTC")
        rows = [
            ("2022-12-31T12:00:00Z", "Washout", 60000),
            ("2023-01-01T12:00:00Z", "Favorite", 60000),
            ("2023-01-08T12:00:00Z", "Favorite", 60000),
            ("2023-02-04T12:00:00Z", "Once", 60000),
            ("2024-01-01T12:00:00Z", "Favorite", 60000),
            ("2024-01-02T12:00:00Z", "Washout", 60000),
            ("2024-06-01T12:00:00Z", "Partial", 30000),
            ("2024-07-01T12:00:00Z", "New", 60000),
            ("2025-01-02T12:00:00Z", "Once", 60000),
        ]
        events = [normalize(dict(ts=day, spotify_track_uri=f"spotify:track:{name}", ms_played=ms,
                                 master_metadata_track_name=name), "fixture", i, config, {})[1]
                  for i, (day, name, ms) in enumerate(rows)]
        self.zone = config.zone
        self.tracks = group_tracks(events)
        self.start = year_boundary(2022, self.zone)
        self.end = year_boundary(2025, self.zone)

    def test_half_open_windows_and_active_days(self):
        data = visualization_data(self.tracks.values(), 2024, self.end, self.zone, self.start, [],
                                  [2022, 2023, 2024], {"washout": 2022})
        favorite = next(row for row in data["historical"] if row["track"] == "Favorite")
        self.assertEqual(favorite["secondPlay"], 7)
        once = next(row for row in data["historical"] if row["track"] == "Once")
        self.assertIsNone(once["secondPlay"])
        self.assertEqual(favorite["initial"], [1, 2, 2, 2])
        self.assertEqual((favorite["plays"], favorite["days"]), (2, 2))
        self.assertFalse(any(row["track"] == "New" for row in data["historical"]))
        current = next(row for row in data["calendar"] if row["track"] == "Favorite")
        self.assertEqual((current["plays"], current["days"]), (1, 1))
        artist = data["artistLoyalty"].get(2024, [])
        self.assertEqual(artist, [])

    def test_retention_population_and_playback_age_reconcile(self):
        data = visualization_data(self.tracks.values(), 2024, self.end, self.zone, self.start, [],
                                  [2022, 2023, 2024], {"washout": 2022})
        self.assertEqual(data["firstObservedThrough"], 2022)
        all_tracks, repeated = data["retention"]
        def cell(rows):
            return next(row for row in rows if row["discovery"] == 2023 and row["listening"] == 2024)
        self.assertEqual((cell(all_tracks)["size"], cell(all_tracks)["played"]), (2, 1))
        self.assertEqual((cell(repeated)["size"], cell(repeated)["played"]), (1, 1))
        january = next(row for row in data["months"] if row["month"] == "2024-01")
        self.assertEqual(january["activity"][1], [1, 60000])
        self.assertEqual(january["activity"][5], [1, 60000])
        june = next(row for row in data["months"] if row["month"] == "2024-06")
        self.assertEqual(june["activity"][5], [0, 30000])

    def test_explorer_does_not_use_plays_after_the_cutoff(self):
        track = self.tracks["spotify:track:Favorite"]
        view = track_history(track, timestamp("2023-01-08T00:00:00Z"), self.zone, [])
        self.assertEqual(view["firstYear"], [(0, 1)])
        self.assertEqual(view["lifetime"], [("2023-01", 1)])
        self.assertFalse(view["complete"])

    def test_rank_gain_requires_six_observed_qualifying_days(self):
        config = Config(timezone="UTC")
        timestamps = [f"2024-12-2{day}T12:00:00Z" for day in range(6)]
        timestamps += ["2024-12-20T13:00:00Z", "2024-12-20T14:00:00Z"]
        events = [normalize(dict(ts=stamp, spotify_track_uri="spotify:track:Example", ms_played=32000),
                            "fixture", i, config, {})[1] for i, stamp in enumerate(timestamps)]
        track = group_tracks(events)["spotify:track:Example"]
        self.assertFalse(has_rank_gain_history(track, timestamp("2024-12-25T12:00:00Z"), 365))
        self.assertTrue(has_rank_gain_history(track, timestamp("2024-12-26T00:00:00Z"), 365))
