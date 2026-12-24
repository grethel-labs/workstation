import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load():
    spec = importlib.util.spec_from_file_location('console_watch', ROOT / 'guest/console_watch.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ConsoleWatchTest(unittest.TestCase):
    def setUp(self):
        self.mod = load()

    def test_a_closing_session_does_not_count(self):
        listing = '214 1001 anna seat0 53515 user - no -\n9 1002 ben - 1 user - no -\n'
        self.assertFalse(self.mod.has_session(listing, 'anna', lambda sid: 'closing'))
        self.assertTrue(self.mod.has_session(listing, 'anna', lambda sid: 'active'))
        self.assertFalse(self.mod.has_session(listing, 'ben', lambda sid: 'active'))  # no seat: a browser session

    def test_session_present_resets(self):
        self.assertEqual(self.mod.decide(True, True, 500, 1), (False, 0))

    def test_missing_session_restarts_on_the_second_look(self):
        self.assertEqual(self.mod.decide(False, True, 500, 0), (False, 1))
        self.assertEqual(self.mod.decide(False, True, 500, 1), (True, 0))

    def test_fresh_lightdm_is_left_alone(self):
        # lightdm is still logging the person in: no restart in the first 45 seconds
        self.assertEqual(self.mod.decide(False, True, 20, 5), (False, 0))

    def test_a_switch_in_progress_is_left_alone(self):
        self.assertEqual(self.mod.decide(False, True, 500, 1, locked=True), (False, 1))

    def test_stopped_lightdm_is_not_started_by_the_watchdog(self):
        self.assertEqual(self.mod.decide(False, False, 500, 5), (False, 0))


if __name__ == '__main__':
    unittest.main()
