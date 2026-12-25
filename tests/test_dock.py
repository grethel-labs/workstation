import importlib.util
import os
import tempfile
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


class Panel:
    """A dock as one xfconfd holds it: the launcher ids of panel 2 and their desktop files."""

    def __init__(self, items):
        self.ids = list(items)
        self.items = dict(items)

    def xq(self, *args, env):
        if args == ('-lv',):
            return '/panels/panel-2/plugin-ids  <<UNSUPPORTED>>\n' + ''.join(
                f'/plugins/plugin-{i}  launcher\n' for i in self.ids)
        prop = args[args.index('-p') + 1]
        if '--create' in args:
            i = int(prop.split('plugin-')[1].split('/')[0])
            if prop.endswith('/items'):
                self.items[i] = args[args.index('-s') + 1]
            return ''
        if prop.endswith('plugin-ids'):
            if '-s' in args:
                self.ids = [int(args[n + 1]) for n, a in enumerate(args) if a == '-s']
            return ''.join(f'{i}\n' for i in self.ids)
        return f'Value is an array with 1 items:\n\n{self.items[int(prop.split("plugin-")[1].split("/")[0])]}\n'


class DockOfASession(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        apps = self.home / 'apps'
        apps.mkdir()
        for name in ('a.desktop', 'b.desktop'):
            (apps / name).write_text(name)
        self.sessions = 1
        for patch in (mock.patch.object(dock, 'DIRS', (str(apps),)),
                      mock.patch.object(dock.Path, 'home', return_value=self.home),
                      mock.patch.object(dock, 'session_pids', lambda: ['1'] * self.sessions),
                      mock.patch.object(dock.subprocess, 'run', return_value=mock.Mock(returncode=0, stdout=''))):
            patch.start()
            self.addCleanup(patch.stop)

    def launcher(self, i, name):
        return self.home / '.config/xfce4/panel' / f'launcher-{i}' / name

    def use(self, panel):
        patch = mock.patch.object(dock, 'xq', panel.xq)
        patch.start()
        self.addCleanup(patch.stop)

    def place(self, i, name):
        self.launcher(i, name).parent.mkdir(parents=True)
        self.launcher(i, name).write_text(name)

    def test_another_session_keeps_its_launcher_files(self):
        self.sessions = 2
        self.place(5, 'a.desktop')
        self.use(Panel({5: 'a.desktop'}))
        dock.sync(['a.desktop', 'b.desktop'], {})
        self.assertTrue(self.launcher(5, 'a.desktop').is_file())  # the other panel still shows launcher 5

    def test_the_only_session_leaves_no_old_launchers(self):
        self.place(5, 'a.desktop')
        self.use(Panel({5: 'a.desktop'}))
        dock.sync(['b.desktop'], {})
        self.assertFalse(self.launcher(5, 'a.desktop').exists())

    def test_heal_rebuilds_a_dock_whose_files_are_gone(self):
        panel = Panel({5: 'a.desktop'})
        self.use(panel)
        self.assertEqual(dock.heal(['a.desktop', 'b.desktop'], {}), ['a.desktop', 'b.desktop'])
        self.assertTrue(all(self.launcher(i, panel.items[i]).is_file() for i in panel.ids))

    def test_heal_rebuilds_a_launcher_the_panel_has_emptied(self):
        panel = Panel({5: ''})
        self.use(panel)
        self.assertEqual(dock.heal(['a.desktop'], {}), ['a.desktop'])

    def test_heal_leaves_a_whole_dock_as_the_person_arranged_it(self):
        self.place(5, 'b.desktop')
        panel = Panel({5: 'b.desktop'})
        self.use(panel)
        self.assertEqual(dock.heal(['a.desktop'], {}), [])
        self.assertEqual(panel.ids, [5])


class SessionBus(unittest.TestCase):
    def bus(self, environ, sessions):
        with mock.patch.object(dock, 'session_pids', lambda: list(sessions)), \
                mock.patch.object(dock, 'environ_of', lambda pid: sessions[pid]), \
                mock.patch.dict(os.environ, environ, clear=True):
            return dock.session_bus()

    SESSIONS = {'10': {'DISPLAY': ':10', 'DBUS_SESSION_BUS_ADDRESS': 'own'},
                '20': {'DISPLAY': ':0', 'DBUS_SESSION_BUS_ADDRESS': 'console'}}

    def test_a_caller_inside_a_session_keeps_its_own_bus(self):
        self.assertEqual(self.bus({'DISPLAY': ':10', 'DBUS_SESSION_BUS_ADDRESS': 'own'}, self.SESSIONS), 'own')
        self.assertEqual(self.bus({'DISPLAY': ':0', 'DBUS_SESSION_BUS_ADDRESS': 'console'}, self.SESSIONS), 'console')

    def test_from_outside_the_console_comes_first(self):
        self.assertEqual(self.bus({}, self.SESSIONS), 'console')


if __name__ == '__main__':
    unittest.main()
