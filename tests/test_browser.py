from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile
import json

from spotify_normalizer.browser import BrowserSession, reporting_plan

URI = "spotify:track:Example"
EVENTS = [
    {"ts": "2024-01-01T03:00:00Z", "ms_played": 30_000, "spotify_track_uri": URI},
    {"ts": "2024-01-01T03:02:00Z", "ms_played": 30_001, "spotify_track_uri": URI},
    {"ts": "2024-02-01T10:00:00Z", "ms_played": 35_000, "spotify_track_uri": URI},
]


class BrowserTests(TestCase):
    def test_json_and_zip_have_identical_playback_results(self):
        with TemporaryDirectory() as folder:
            raw = Path(folder, "data.json")
            raw.write_text(json.dumps(EVENTS))
            archive = Path(folder, "export.zip")
            with ZipFile(archive, "w", ZIP_DEFLATED) as zip_file:
                zip_file.writestr("../history/export.json", raw.read_bytes())
                zip_file.writestr("readme.pdf", "ignored")
            outcomes = []
            for paths in ([raw], [archive], [raw, archive]):
                stages = []
                session = BrowserSession([dict(name=p.name, path=str(p)) for p in paths],
                                         "America/New_York", stages.append)
                outcomes.append(session.normalize(2024, stages.append))
                self.assertEqual(session.summary["playbackEvents"], 3)
                self.assertEqual(session.summary["qualifyingTrackplays"], 2)
                self.assertEqual(session.summary["years"], [2024, 2023])
                self.assertIn("Ranking discoveries", stages)
            self.assertEqual(outcomes[0], outcomes[1])
            for result in outcomes:
                self.assertEqual(result["dashboard"]["calendarTrackplays"], 1)
                self.assertEqual(result["dashboard"]["monthly"], [{"month": 1, "plays": 0, "discoveries": 0},
                                                                  {"month": 2, "plays": 1, "discoveries": 0}])
                self.assertEqual(result["dashboard"]["returningTrackplays"], 1)
                for key in ("RAW_NOV", "NORM_NOV"):
                    snapshot = result["rankingComparison"][key]
                    self.assertEqual(snapshot["target"].isoformat(), "2024-11-15")
                    self.assertTrue(snapshot["incomplete"])
            self.assertEqual(outcomes[2]["dashboard"]["importSummary"]["duplicateEvents"], 3)
            for result in outcomes:
                del result["dashboard"]["importSummary"]
            self.assertEqual(outcomes[0], outcomes[2])
            self.assertEqual(outcomes[0]["validationStatus"], "linear")
            self.assertEqual(outcomes[0]["tracks"], [])
            self.assertEqual(outcomes[0]["rawTracks"][0]["trackplays"], 1)

    def test_year_assignments_follow_reporting_year_and_complete_coverage(self):
        complete = list(range(2015, 2026))
        self.assertEqual(reporting_plan(2025, complete),
                         dict(washout=2015, training=list(range(2016, 2024)), validation=2024, personalized=True))
        self.assertEqual(reporting_plan(2024, complete)["validation"], 2023)
        self.assertEqual(reporting_plan(2025, [2022, 2023, 2024, 2025]),
                         dict(washout=2022, training=[2023], validation=2024, personalized=True))
        self.assertEqual(reporting_plan(2025, [2024, 2025]),
                         dict(washout=2024, training=[], validation=None, personalized=False))

    def test_rejects_expanded_archive_over_limit(self):
        with TemporaryDirectory() as folder:
            archive = Path(folder, "export.zip")
            with ZipFile(archive, "w", ZIP_DEFLATED) as zip_file:
                zip_file.writestr("export.json", " " * 10000)
            with patch("spotify_normalizer.browser.MAX_BYTES", 4096):
                with self.assertRaisesRegex(ValueError, "import limit"):
                    BrowserSession([dict(name=archive.name, path=str(archive))], "UTC", lambda _: None)
