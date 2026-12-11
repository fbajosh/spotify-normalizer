from unittest import TestCase

from spotify_normalizer.core import DAY, timestamp
from spotify_normalizer.exploratory import classify_transitions


class TransitionTests(TestCase):
    def test_dormancy_and_return_repeat_at_each_threshold(self):
        initial = timestamp("2024-01-01T00:00:00Z")
        plays = [initial, initial + 90 * DAY, initial + 200 * DAY]
        end = initial + 300 * DAY
        transitions = list(classify_transitions(plays, end, [], []))
        self.assertEqual([kind for days, kind, _ in transitions if days == 90], [1, 2, 1, 2, 1])
        self.assertFalse(any(days == 180 for days, _, _ in transitions))

    def test_gap_after_observed_dormancy_blocks_the_rediscovery_label(self):
        initial = timestamp("2024-01-01T00:00:00Z")
        returning = initial + 200 * DAY
        gaps = [(initial + 100 * DAY, initial + 170 * DAY)]
        transitions = list(classify_transitions([initial, returning], returning + DAY, gaps, [gaps[0][1]]))
        self.assertEqual(transitions, [(None, 0, initial), (90, 1, initial + 90 * DAY)])
