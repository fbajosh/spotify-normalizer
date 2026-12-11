from datetime import datetime, timedelta, timezone
from unittest import TestCase
from zoneinfo import ZoneInfo

from spotify_normalizer.advanced import clock_occurrences, concentration, model_diagnostics
from spotify_normalizer.core import Config, group_tracks, normalize
from spotify_normalizer.model import Predictor, observe, score


class AdvancedAnalyticsTests(TestCase):
    def test_lorenz_and_gini_use_the_same_positive_population(self):
        result = concentration([0, 1, 3])
        self.assertEqual(result["curve"], [[0, 0], [50, 25], [100, 100]])
        self.assertEqual((result["n"], result["gini"], result["top10"]), (2, .25, .75))
        self.assertEqual(concentration([5, 5, 5])["gini"], 0)

    def test_clock_denominator_handles_dst_and_coverage_gaps(self):
        zone = ZoneInfo("America/New_York")
        spring = clock_occurrences(datetime(2024, 3, 10, 5, tzinfo=timezone.utc),
                                   datetime(2024, 3, 10, 9, tzinfo=timezone.utc), zone, [])
        self.assertEqual(spring[2024, 6 * 24 + 2], 0)
        self.assertEqual(sum(spring.values()), 4)
        fall = clock_occurrences(datetime(2024, 11, 3, 4, tzinfo=timezone.utc),
                                 datetime(2024, 11, 3, 9, tzinfo=timezone.utc), zone, [])
        self.assertEqual(fall[2024, 6 * 24 + 1], 2)
        self.assertEqual(sum(fall.values()), 5)
        gap = [(datetime(2024, 11, 3, 5, tzinfo=timezone.utc), datetime(2024, 11, 3, 7, tzinfo=timezone.utc))]
        masked = clock_occurrences(datetime(2024, 11, 3, 4, tzinfo=timezone.utc),
                                   datetime(2024, 11, 3, 9, tzinfo=timezone.utc), zone, gap)
        self.assertEqual(masked[2024, 6 * 24 + 1], 0)
        self.assertEqual(sum(masked.values()), 3)

    def test_simulated_predictions_match_the_core_score(self):
        config = Config()
        events = []
        for index, (track, day) in enumerate([("A", 1), ("B", 2), ("B", 20)]):
            _, event = normalize(dict(ts=f"2024-01-{day:02}T12:00:00Z", ms_played=32000,
                                      spotify_track_uri=f"spotify:track:{track}"), "fixture", index, config, {})
            events.append(event)
        tracks = list(group_tracks(events).values())
        days = 365
        raw = Predictor("raw", [], [], days)
        linear = Predictor("linear_baseline", [], [], days)
        diagnostics = model_diagnostics(tracks, [raw, linear, raw], days)
        evaluation = [(observe(track, track.discovery + timedelta(days=7), days),
                       track.metrics(track.discovery, track.discovery + timedelta(days=days))) for track in tracks]
        expected = score(evaluation, linear)
        actual = diagnostics["summaries"][7][1]
        for chart_metric, core_metric in [("mae", "plays_mae"), ("bias", "plays_bias"),
                                         ("spearman", "spearman"), ("top100", "top100"), ("coverage", "plays_coverage")]:
            self.assertEqual(actual[chart_metric], expected[core_metric])
        self.assertEqual([row[1] for row in diagnostics["scatter"][7]], [1, 1])
