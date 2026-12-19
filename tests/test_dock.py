import importlib.util
import os
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location('dock', Path(__file__).resolve().parent.parent / 'guest' / 'dock.py')
dock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dock)

FILES = ['google-chrome.desktop']


class NoDesktopSession(unittest.TestCase):
    """A user without a running Xfce session (for example after the console moved to someone else)."""

    def run_main(self, environ):
        calls = []

        def fake_run(argv, **kw):
            calls.append(argv)
            return mock.Mock(returncode=0, stdout='')

        with mock.patch.object(dock, 'session_bus', return_value=None), \
                mock.patch.object(dock, 'add', return_value=FILES) as add, \
                mock.patch.object(dock.subprocess, 'run', side_effect=fake_run), \
                mock.patch.dict(os.environ, environ, clear=True):
            code = dock.main(['dock.py', 'add', *FILES])
        return code, calls, add

    def test_starts_one_private_bus(self):
        code, calls, add = self.run_main({})
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:2], ['dbus-run-session', '--'])
        add.assert_not_called()

    def test_inside_the_private_bus_it_uses_that_bus_and_does_not_start_another(self):
        code, calls, add = self.run_main({dock.PRIVATE_BUS: '1', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/tmp/x'})
        self.assertEqual(code, 0)
        self.assertFalse([c for c in calls if c[:1] == ['dbus-run-session']])
        add.assert_called_once()
        self.assertEqual(add.call_args.args[1]['DBUS_SESSION_BUS_ADDRESS'], 'unix:path=/tmp/x')

    def test_private_bus_without_an_address_gives_up(self):
        code, calls, add = self.run_main({dock.PRIVATE_BUS: '1'})
        self.assertNotEqual(code, 0)
        self.assertFalse([c for c in calls if c[:1] == ['dbus-run-session']])
        add.assert_not_called()


if __name__ == '__main__':
    unittest.main()
