import copy
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import os
import unittest
from pathlib import Path
from unittest import mock

GUEST = Path(__file__).resolve().parent.parent / 'guest'
sys.path.insert(0, str(GUEST))
spec = importlib.util.spec_from_file_location('phone_format', GUEST / 'phone_format.py')
phone = importlib.util.module_from_spec(spec)
spec.loader.exec_module(phone)
import phone_watch  # noqa: E402
import desktop_watch  # noqa: E402


def line(path, status=200):
    return f' 2026-01-01 [INFO] 10.0.0.1 - - "GET {path} HTTP/1.1" {status} 3'


import test_guest  # noqa: E402


class Sizes(unittest.TestCase):
    def test_a_narrow_phone_gets_a_desktop_the_programs_fit_into_in_its_own_shape(self):
        for css in ((390, 591), (393, 660), (844, 268)):
            w, h = phone.format_size(*css)
            self.assertGreaterEqual(w // 2, phone.MIN_WIDTH, css)
            self.assertGreaterEqual(h // 2, phone.MIN_HEIGHT, css)
            self.assertAlmostEqual(w / h, css[0] / css[1], delta=0.02)
            self.assertEqual(w % 8, 0)
        self.assertEqual(phone.format_size(390, 591), (1080, 1638))

    def test_a_large_enough_screen_stays_twice_the_css_size(self):
        self.assertEqual(phone.format_size(800, 600), (1600, 1200))

    def test_a_program_that_needs_more_makes_it_grow_up_to_the_limit(self):
        w, h = phone.format_size(390, 591, (700, 0))
        self.assertEqual(w, 1400)
        self.assertAlmostEqual(w / h, 390 / 591, delta=0.02)
        w, h = phone.format_size(390, 591, (5000, 0))
        self.assertLessEqual(w, 2800)
        self.assertLessEqual(h, 2800)

    def test_a_window_minimum_in_device_pixels_becomes_the_logical_need(self):
        hints = 'WM_NORMAL_HINTS(WM_SIZE_HINTS):\n\t\tprogram specified minimum size: 1400 by 541\n'
        with mock.patch.object(phone, 'windows', return_value=['0x1']), mock.patch.object(phone, 'out', return_value=hints):
            self.assertEqual(phone.window_need(), [700, 271 + phone.PANELS])

    def test_small_and_large_are_clamped_and_nonsense_is_refused(self):
        self.assertEqual(phone.format_size(300, 250), (1080, 900))
        self.assertEqual(phone.format_size(1900, 1900), (2800, 2800))
        self.assertIsNone(phone.format_size(10, 660))
        self.assertIsNone(phone.format_size(393, 9999))

    def test_top_panel_keeps_what_has_no_other_way_and_gets_a_window_menu(self):
        types = {1: 'applicationsmenu', 2: 'tasklist', 3: 'separator', 4: 'pager', 6: 'systray', 8: 'clock', 10: 'actions'}
        self.assertEqual(phone.top_ids([1, 2, 3, 4, 6, 8, 10], types, {3}, 99), [1, 99, 3, 6, 8, 10])


class OwnProcesses(unittest.TestCase):
    """The start page and what is started from it never belong to the desktop watch: its restart kills all
    that does."""

    def setUp(self):
        for patch in (mock.patch.object(phone, 'out', return_value=''),
                      mock.patch.dict(phone.os.environ, {'DISPLAY': ':11', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/tmp/s'})):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_start_page_is_a_service_of_the_persons_manager(self):
        manager = {'XDG_RUNTIME_DIR': '/run/user/1', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/run/user/1/bus'}
        with mock.patch.object(phone, 'manager_env', return_value=manager), \
                mock.patch.object(phone.subprocess, 'run') as run, mock.patch.object(phone.subprocess, 'Popen') as popen:
            run.return_value.returncode = 0
            phone.start_home(':11')
        argv = run.call_args.args[0]
        self.assertEqual(argv[:2], ['systemd-run', '--user'])
        self.assertIn('--unit=ws-phone-home-11', argv)
        self.assertEqual(run.call_args.kwargs['env']['XDG_RUNTIME_DIR'], '/run/user/1')
        popen.assert_not_called()

    def test_without_a_manager_there_is_no_start_page_and_it_says_so(self):
        with mock.patch.object(phone, 'manager_env', return_value=None), \
                mock.patch.object(phone.subprocess, 'run') as run, mock.patch.object(phone.subprocess, 'Popen') as popen, \
                mock.patch.object(phone.sys, 'stderr') as err:
            phone.start_home(':11')
        run.assert_not_called()
        popen.assert_not_called()
        self.assertIn('start page did not start', ''.join(c.args[0] for c in err.write.call_args_list))

    def test_a_program_gets_a_scope_of_its_own_and_keeps_the_sessions_bus(self):
        manager = {'XDG_RUNTIME_DIR': '/run/user/1', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/run/user/1/bus'}
        with mock.patch.object(phone, 'manager_env', return_value=manager):
            argv = phone.program_command(['gio', 'launch', '/a.desktop'])
        self.assertIn('--scope', argv)
        self.assertEqual(argv[-4:], ['DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/s', 'gio', 'launch', '/a.desktop'][-4:])

    def test_the_windows_key_without_a_start_page_goes_to_the_next_window(self):
        asked = []

        def out(argv):
            asked.append(argv)
            return '_NET_ACTIVE_WINDOW(WINDOW): window id # 0x1, 0x0' if '_NET_ACTIVE_WINDOW' in argv else ''

        with mock.patch.object(phone, 'out', out), mock.patch.object(phone, 'windows', return_value=['0x00000001', '0x00000002']):
            phone.cards()
        self.assertEqual(asked[-1], ['wmctrl', '-i', '-a', '0x00000002'])


class StartPagePackages(unittest.TestCase):
    """The start page draws with GTK; without an animated theme nothing else installs that."""
    setUp = test_guest.ProvisionDryRun.setUp
    tearDown = test_guest.ProvisionDryRun.tearDown
    run_provision = test_guest.ProvisionDryRun.run_provision
    commands = test_guest.ProvisionDryRun.commands

    def installed(self, phone_mode):
        doc = test_guest.document()
        doc['browser']['phone'] = phone_mode
        self.run_provision(doc)
        return [a for c in self.commands() if c['argv'][:2] == ['apt-get', 'install'] for a in c['argv']]

    def test_the_phone_format_brings_what_its_start_page_needs(self):
        for package in ('python3-gi', 'python3-gi-cairo', 'gir1.2-gtk-3.0'):
            self.assertIn(package, self.installed('format'))

    def test_without_the_format_it_is_not_installed(self):
        self.assertNotIn('gir1.2-gtk-3.0', self.installed('controls'))


class HomeKey(unittest.TestCase):
    def test_home_leads_to_the_start_page_and_from_there_back(self):
        self.assertEqual(phone.home_steps(False, True), ['on'])
        self.assertEqual(phone.home_steps(True, True), ['off', 'on'])  # a program opened from the start page
        self.assertEqual(phone.home_steps(True, False), ['off'])


class Requests(unittest.TestCase):
    def test_a_phone_and_a_computer(self):
        self.assertEqual(phone.parse_request(line('/ws-format/393x660-1798200000000', 404)), (393, 660))
        self.assertEqual(phone.parse_request(line('/ws-format/desktop-1', 404)), 'desktop')

    def test_everything_else_is_ignored(self):
        for path in ('/ws-format/', '/ws-format/393', '/ws-format/393x660;reboot', '/ws-format/-1x660', '/ws-format/99999x660',
                     '/ws-format/1x1', '/x/ws-format/desktop', '/index.html'):
            self.assertIsNone(phone.parse_request(line(path, 404)), path)
        self.assertIsNone(phone.parse_request(line('/ws-format/desktop', 401)))


class SetAndRestore(unittest.TestCase):
    """The person's own settings come back exactly."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.xf = {('xfce4-panel', '/panels/panel-2/size'): '48', ('xfwm4', '/general/theme'): 'Default',
                   ('xsettings', '/Gtk/CursorThemeSize'): '32',
                   ('xfce4-panel', '/panels/panel-2/autohide-behavior'): '1',
                   ('xfwm4', '/general/titleless_maximize'): 'false'}
        self.homes = []  # the start page's process: 'start' / 'stop'
        self.later = []  # panel settings to be said again
        self.size = {':0': '1920x1080'}
        self.ready = True
        self.ids = []
        plan = {'top': {'panel': 1, 'ids': [1, 2], 'menu': 9, 'added': True, 'phone': [1, 9]},
                'dock': {'panel': 2, 'size': '48', 'autohide': '1'}}
        self.xf[('xfce4-panel', '/panels/panel-1/size')] = '28'
        for patch in (mock.patch.object(phone.Path, 'home', return_value=Path(tmp.name)),
                      mock.patch.dict(phone.os.environ, {'DISPLAY': ':0.0'}),
                      mock.patch.object(phone, 'screen', lambda d: ('Virtual-1', self.size[d])),
                      mock.patch.object(phone, 'set_screen', lambda d, s: self.size.__setitem__(d, s)),
                      mock.patch.object(phone, 'windows', return_value=[]),
                      mock.patch.object(phone, 'plan_panels', side_effect=lambda: copy.deepcopy(plan)),
                      mock.patch.object(phone, 'put_ids', lambda prop, ids: self.ids.append(ids)),
                      mock.patch.object(phone, 'out', return_value=''),
                      mock.patch.object(phone, 'restart_panel'),
                      mock.patch.object(phone, 'start_home', self.start_home),
                      mock.patch.object(phone, 'stop_home', lambda d: self.homes.append('stop')),
                      mock.patch.object(phone, 'put_panels_later', lambda sizes: self.later.append(sizes)),
                      mock.patch.object(phone.time, 'sleep'),
                      mock.patch.object(phone, 'panel_running', lambda: self.ready),
                      mock.patch.object(phone, 'session_ready', lambda: self.ready),
                      mock.patch.object(phone, 'xfconf_get', lambda c, p: self.xf.get((c, p))),
                      mock.patch.object(phone, 'xfconf_put', self.put)):
            patch.start()
            self.addCleanup(patch.stop)

    def start_home(self, display, quiet=False):
        self.homes.append('start')
        return True

    def put(self, channel, prop, kind, value):
        if value is None:
            self.xf.pop((channel, prop), None)
        else:
            self.xf[(channel, prop)] = value

    def test_a_session_still_starting_is_left_for_the_next_look(self):
        self.ready = False
        self.assertEqual(phone.apply((393, 660), None), 1)
        self.assertEqual(self.size[':0'], '1920x1080')

    def test_set_then_turn_then_restore(self):
        before = dict(self.xf)
        self.assertEqual(phone.apply((393, 660), None), 0)
        self.assertEqual(self.size[':0'], '1080x1814')
        self.assertEqual(self.xf[('xsettings', '/Gdk/WindowScalingFactor')], '2')
        # programs fill the picture: no title bar, the panel hides under them; the dock is left alone
        self.assertEqual(self.xf[('xfwm4', '/general/titleless_maximize')], 'true')
        self.assertEqual(self.xf[('xfce4-panel', '/panels/panel-1/autohide-behavior')], '1')
        self.assertEqual(self.xf[('xfce4-panel', '/panels/panel-2/autohide-behavior')], '1')
        self.xf[('xfce4-panel', '/panels/panel-2/size')] = '49'  # a panel restart moved it
        self.assertEqual(self.homes, ['start'])
        self.assertEqual(phone.apply((844, 320), None), 0)  # turned: the first state stays the one to go back to
        self.assertEqual(phone.restore(), 0)
        self.assertEqual(self.size[':0'], '1920x1080')
        self.assertEqual(self.xf, before)
        self.assertEqual(self.ids[-1], [1, 2])
        self.assertEqual(self.homes, ['start', 'start', 'stop'])

    def test_a_phone_back_at_once_does_not_take_shifted_panel_sizes_for_the_persons_own(self):
        before = dict(self.xf)
        phone.apply((393, 660), None)
        phone.restore()
        self.xf[('xfce4-panel', '/panels/panel-2/size')] = '49'  # the restarting panel wrote it, not yet said again
        phone.apply((393, 660), None)  # the phone is back within the few seconds
        phone.restore()
        self.assertEqual(self.xf, before)

    def test_sizes_the_person_changed_later_stay(self):
        phone.apply((393, 660), None)
        phone.restore()
        pending = phone.pending_panels(':0')
        os.utime(pending, (0, 0))  # long ago: whoever should have said them again is gone
        self.xf[('xfce4-panel', '/panels/panel-1/size')] = '40'
        phone.apply((393, 660), None)
        phone.restore()
        self.assertEqual(self.xf[('xfce4-panel', '/panels/panel-1/size')], '40')

    def test_a_start_page_that_cannot_start_is_reported_once(self):
        said = []

        def fails(display, quiet=False):
            said.append(not quiet)
            return False

        with mock.patch.object(phone, 'start_home', fails):
            phone.apply((393, 660), None)
            for _ in range(3):
                phone.tidy((393, 660), None)
        self.assertEqual(said, [True, False, False, False])

    def test_panel_sizes_are_said_again_later_without_waiting(self):
        phone.apply((393, 660), None)
        phone.restore()
        self.assertIn([2, 'size', '48'], self.later[-1])
        self.xf[('xfce4-panel', '/panels/panel-2/size')] = '49'
        with mock.patch.object(phone, 'locked', lambda: phone.contextlib.nullcontext()):
            phone.panels_again(self.later[-1])
        self.assertEqual(self.xf[('xfce4-panel', '/panels/panel-2/size')], '48')

    def test_a_state_saved_before_an_update_still_leads_all_the_way_back(self):
        before = dict(self.xf)
        phone.save(phone.state_file(':0'), {
            'before': {}, 'close_key': None, 'size': '1920x1080', 'mirror': None, 'windows': [], 'seen': [], 'dialogs': {},
            'panel': {'top': {'panel': 1, 'ids': [1, 2], 'menu': 9, 'added': True, 'phone': [1, 9]}},
            'xsettings': {p: self.xf.get(('xsettings', p)) for p in phone.XSETTINGS}, 'wm_theme': 'Default'})
        phone.apply((393, 660), None)
        phone.restore()
        self.assertEqual(self.xf, before)

    def test_the_start_page_is_stopped_before_anything_else_is_put_back(self):
        phone.apply((393, 660), None)
        with mock.patch.object(phone, 'stop_home', side_effect=lambda d: self.assertEqual(self.size[':0'], '1080x1814')) as stop:
            phone.restore()
        stop.assert_called_once()

    def test_a_set_that_dies_after_maximizing_leaves_nothing_maximized_behind(self):
        asked = []

        def out(argv):
            if '-b' in argv:
                asked.append(argv[-2:])
                if argv[-1].startswith('add,'):
                    raise KeyboardInterrupt  # as if killed right here
            return ''

        with mock.patch.object(phone, 'windows', lambda dialog=False: [] if dialog else ['0x7']), \
                mock.patch.object(phone, 'out', out):
            with self.assertRaises(KeyboardInterrupt):
                phone.apply((393, 660), None)
            phone.restore()
        self.assertEqual(asked[-1], ['-b', f'remove,{phone.MAXIMIZED}'])

    def test_the_default_cursor_size_reaches_running_programs_too(self):
        """Programs take a size only when it is above 0: back to the default 0, they would keep the phone's."""
        for before in ('0', None):
            with self.subTest(before=before):
                if before is None:
                    self.xf.pop(('xsettings', '/Gtk/CursorThemeSize'), None)
                else:
                    self.xf[('xsettings', '/Gtk/CursorThemeSize')] = before
                phone.apply((393, 660), None)
                written = []
                with mock.patch.object(phone, 'xfconf_put',
                                       lambda c, p, k, v: (written.append((p, v)), self.put(c, p, k, v))):
                    phone.restore()
                self.assertEqual([v for p, v in written if p == '/Gtk/CursorThemeSize'], ['24', before])
                self.assertEqual(self.xf.get(('xsettings', '/Gtk/CursorThemeSize')), before)

    def test_tidy_sets_again_after_a_restart_and_stops_after_a_restore(self):
        phone.apply((393, 660), None)
        self.size[':0'] = '1920x1080'
        self.assertEqual(phone.tidy((393, 660), None), 0)
        self.assertEqual(self.size[':0'], '1080x1814')
        phone.restore()
        self.assertEqual(phone.tidy((393, 660), None), phone.RESTORED_ELSEWHERE)
        self.assertEqual(self.size[':0'], '1920x1080')


class GrowAndMaximize(SetAndRestore):
    def test_a_new_program_that_needs_more_grows_once_without_restarting_the_panel(self):
        phone.apply((393, 660), None)
        phone.restart_panel.reset_mock()
        with mock.patch.object(phone, 'window_need', return_value=[700, 0]):
            phone.tidy((393, 660), None)
        grown = self.size[':0']
        self.assertEqual(grown.split('x')[0], '1400')
        phone.tidy((393, 660), None)  # the program is gone: no way back until the next set
        self.assertEqual(self.size[':0'], grown)
        phone.restart_panel.assert_not_called()

    def test_an_unchanged_look_writes_nothing(self):
        phone.apply((393, 660), None)
        path = phone.state_file(':0')
        with mock.patch.object(phone.os, 'replace') as replace:
            phone.tidy((393, 660), None)
        replace.assert_not_called()
        self.assertTrue(path.exists())

    def test_a_dialog_sticking_out_is_moved_in_and_put_back(self):
        listed = '0x9  0 644 209 620 660 host Setup\n'
        moved = []

        def out(argv):
            if argv[:2] == ['wmctrl', '-lG']:
                return listed
            if '-e' in argv:
                moved.append(argv[-1])
            return ''

        with mock.patch.object(phone, 'windows', lambda dialog=False: ['0x9'] if dialog else []), \
                mock.patch.object(phone, 'out', out):
            phone.apply((393, 660), None)
            self.assertEqual(moved[0], '0,460,209,-1,-1')
            moved.clear()
            phone.restore()
        self.assertEqual(moved[0], '0,644,209,-1,-1')

    def test_a_window_is_asked_until_it_is_maximized_then_left_alone(self):
        state = {'windows': [], 'seen': []}
        with mock.patch.object(phone, 'windows', return_value=['0x1']), mock.patch.object(phone, 'out') as out:
            out.return_value = ''
            phone.maximize(state, phone.state_file(':0'))
            self.assertEqual((state['windows'], state['seen']), (['0x1'], []))
            out.return_value = '_NET_WM_STATE_MAXIMIZED_VERT'
            phone.maximize(state, phone.state_file(':0'))
            out.reset_mock()
            out.return_value = ''  # the person made it small again
            phone.maximize(state, phone.state_file(':0'))
        self.assertEqual((state['windows'], state['seen']), (['0x1'], ['0x1']))
        out.assert_not_called()


class WindowsGoBack(SetAndRestore):
    """Back at the computer every window has a computer's place and size again."""

    def setUp(self):
        super().setUp()
        self.wm = {}  # window -> [x, y, width, height]
        self.max = set()

        def out(argv):
            if argv[:2] == ['wmctrl', '-lG']:
                return ''.join(f'{w}  0 {" ".join(map(str, g))} host t\n' for w, g in self.wm.items())
            if argv[:1] == ['xprop'] and '_NET_WM_STATE' in argv:
                return '_NET_WM_STATE_MAXIMIZED_VERT' if argv[2] in self.max else ''
            if argv[:2] == ['xprop', '-root']:
                return '_NET_WORKAREA(CARDINAL) = 0, 30, 1920, 990, 0, 30, 1920, 990\n'
            if '-b' in argv:
                (self.max.add if argv[-1].startswith('add,') else self.max.discard)(argv[3])
            if '-e' in argv:
                asked = [int(v) for v in argv[-1].split(',')][1:]
                self.wm[argv[3]] = [n if n >= 0 or i < 2 else o
                                    for i, (n, o) in enumerate(zip(asked, self.wm[argv[3]]))]
            return ''

        for patch in (mock.patch.object(phone, 'out', out),
                      mock.patch.object(phone, 'windows', lambda dialog=False: [] if dialog else list(self.wm))):
            patch.start()
            self.addCleanup(patch.stop)

    def phone_shapes(self):
        for window in self.max:
            self.wm[window] = [0, 56, 1080, 1470]  # what stays of a window when the maximizing is taken away

    def test_a_window_from_before_gets_its_old_place_and_size(self):
        self.wm['0x1'] = [300, 200, 900, 600]
        phone.apply((393, 660), None)
        self.phone_shapes()
        phone.restore()
        self.assertEqual(self.wm['0x1'], [300, 200, 900, 600])

    def test_a_window_maximized_before_stays_maximized(self):
        self.wm['0x1'] = [0, 30, 1920, 990]
        self.max.add('0x1')
        phone.apply((393, 660), None)
        phone.restore()
        self.assertIn('0x1', self.max)

    def test_windows_opened_on_the_phone_get_two_thirds_of_the_work_area_in_the_middle(self):
        phone.apply((393, 660), None)
        self.wm.update({'0x2': [0, 56, 1080, 1470], '0x3': [0, 56, 800, 900]})
        phone.tidy((393, 660), None)
        self.phone_shapes()
        phone.restore()
        self.assertEqual(self.max, set())
        self.assertEqual(self.wm['0x2'], [320, 195, 1280, 660])
        self.assertEqual(self.wm['0x3'], [352, 227, 1280, 660])  # the next one a little further: both title bars show

    def test_a_window_the_person_made_small_on_the_phone_and_that_sticks_out_is_placed_too(self):
        phone.apply((393, 660), None)
        self.wm['0x2'] = [258, 631, 800, 700]
        phone.restore()
        self.assertEqual(self.wm['0x2'], [320, 195, 1280, 660])

    def test_a_new_window_that_was_never_maximized_and_fits_is_left_alone(self):
        phone.apply((393, 660), None)
        self.wm['0x2'] = [100, 100, 300, 200]
        phone.restore()
        self.assertEqual(self.wm['0x2'], [100, 100, 300, 200])


class CloseKey(SetAndRestore):
    """"Close" on the phone closes the program window in front, never the desktop."""

    def test_the_key_is_there_only_in_the_phones_shape_and_the_persons_own_comes_back(self):
        key = ('xfce4-keyboard-shortcuts', phone.CLOSE_KEY)
        phone.apply((393, 660), None)
        self.assertTrue(self.xf[key].endswith('phone_format.py close'))
        phone.restore()
        self.assertNotIn(key, self.xf)
        self.xf[key] = 'mine'
        phone.apply((393, 660), None)
        phone.apply((844, 320), None)
        phone.restore()
        self.assertEqual(self.xf[key], 'mine')

    def closed(self, active, kind):
        asked = []

        def out(argv):
            if argv[:2] == ['xprop', '-root']:
                return f'_NET_ACTIVE_WINDOW(WINDOW): window id # {active}, 0x0\n'
            if argv[:1] == ['xprop']:
                return f'_NET_WM_WINDOW_TYPE(ATOM) = {kind}\n'
            asked.append(argv)
            return ''

        with mock.patch.object(phone, 'out', out):
            self.assertEqual(phone.main(['phone_format.py', 'close']), 0)
        return asked

    def test_only_a_program_window_or_a_dialog_is_closed(self):
        for kind in ('_NET_WM_WINDOW_TYPE_NORMAL', '_NET_WM_WINDOW_TYPE_DIALOG'):
            self.assertEqual(self.closed('0x22', kind), [['wmctrl', '-i', '-c', '0x22']])
        self.assertEqual(self.closed('0x14', '_NET_WM_WINDOW_TYPE_DESKTOP'), [])
        self.assertEqual(self.closed('0xc0', '_NET_WM_WINDOW_TYPE_DOCK'), [])
        self.assertEqual(self.closed('0x0', ''), [])


class Run(unittest.TestCase):
    def test_runs_as_the_person_without_a_login_session_in_the_journal(self):
        with mock.patch.object(phone_watch.subprocess, 'run') as run, \
                mock.patch.object(phone_watch, 'primary_group', return_value=1000), \
                mock.patch.object(phone_watch.provision, 'home', return_value='/home/anna'):
            run.return_value.returncode = 0
            phone_watch.Watcher.run(None, 'anna', {'DISPLAY': ':0'}, 'restore')
        argv = run.call_args[0][0]
        self.assertEqual(argv[:6], ['setpriv', '--reuid=anna', '--regid=1000', '--init-groups', '--inh-caps=-all', '--'])
        self.assertIn('USER=anna', argv)


class Watch(unittest.TestCase):
    def setUp(self):
        self.holder, self.busy, self.ran = 'anna', False, []
        self.state = False
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patch in (mock.patch.object(phone_watch, 'REQUESTS', f'{tmp.name}/r.json'),
                      mock.patch.object(phone_watch, 'console_holder', lambda: self.holder),
                      mock.patch.object(phone_watch, 'mirrored', lambda n: None if n == 'guest' else ':10'),
                      mock.patch.object(phone_watch, 'own_display', lambda n: ':11'),
                      mock.patch.object(phone_watch.provision, 'sunshine_busy', lambda: self.busy),
                      mock.patch.object(phone_watch.provision, 'session_envs',
                                        lambda n: [{'DISPLAY': ':11' if n == 'guest' else ':0.0'}]),
                      mock.patch.object(phone_watch.Watcher, 'has_state', lambda s, n, d: self.state)):
            patch.start()
            self.addCleanup(patch.stop)
        self.w = phone_watch.Watcher()
        self.w.run = lambda name, env, *args: self.ran.append((name, *args)) or 0

    def test_the_console_holder_changes_the_console_once(self):
        self.w.tick(['anna'], [('anna', (393, 660))])
        self.w.tick(['anna'], [])
        self.assertEqual([r for r in self.ran if r[1] == 'set'], [('anna', 'set', '393', '660', '--mirror', ':10')])

    def test_who_does_not_hold_the_console_changes_nothing_there(self):
        self.w.tick(['ben'], [('ben', (393, 660))])
        self.assertEqual(self.ran, [])

    def test_an_own_session_changes_only_itself(self):
        self.w.tick(['guest'], [('guest', (393, 660))])
        self.assertEqual(self.ran, [('guest', 'set', '393', '660')])

    def test_a_streamed_console_is_left_alone_for_good(self):
        self.busy = True
        self.w.tick(['anna'], [('anna', (393, 660))])
        self.busy = False
        self.w.tick(['anna'], [])
        self.assertEqual(self.ran, [])

    def test_a_computer_restores(self):
        self.state = True
        self.w.tick(['anna'], [('anna', 'desktop')])
        self.assertEqual(self.ran, [('anna', 'restore')])


PAGE = """
const fs=require('fs'),vm=require('vm');const asked=[];
const el=()=>({style:{setProperty(){}},dataset:{},classList:{add(){},toggle(){},remove(){}},appendChild(){},setAttribute(){},
  addEventListener(){},querySelector(){return null},offsetHeight:52});
const ctx={window:{wsPhoneMode:'format',matchMedia:()=>({matches:PHONE}),addEventListener(){},localStorage:{getItem:()=>null,setItem(){}}},
  screen:{width:393,height:852},innerWidth:393,innerHeight:660,navigator:{language:'de'},location:{href:'https://x/'},
  history:{replaceState(){}},URL,Date,setInterval(){},setTimeout(){},clearTimeout(){},getComputedStyle:()=>({paddingBottom:'4px'}),
  fetch:u=>{asked.push(u.replace(/-[0-9]+$/,''));return{catch(){}}},
  document:{readyState:'complete',documentElement:el(),head:el(),body:el(),createElement:el,getElementById:el,addEventListener(){}}};
vm.createContext(ctx);vm.runInContext(fs.readFileSync(SCRIPT,'utf8'),ctx);console.log(JSON.stringify(asked));
"""


@unittest.skipUnless(shutil.which('node'), 'node is not installed')
class Restarted(unittest.TestCase):
    """A computer that signs in while the watcher is dead still gets its desktop back."""

    def test_what_was_asked_meanwhile_is_read_old_logins_are_not(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        log = Path(tmp.name) / 'web.log'
        log.write_text(line('/ws-format/393x660-1') + '\n')
        ticks = []

        class Phones:
            def tick(self, names, wishes):
                ticks.append((names, wishes))

        def scan(offsets, names):
            at = offsets.get(log, log.stat().st_size)
            offsets[log] = log.stat().st_size
            return [('anna', text) for text in log.read_text()[at:].splitlines()]

        with mock.patch.object(desktop_watch, 'OFFSETS', f'{tmp.name}/offsets.json'), \
                mock.patch.object(desktop_watch, 'scan', scan):
            desktop_watch.start(Phones(), ['anna'])
            self.assertEqual(ticks, [])
            with open(log, 'a') as handle:
                handle.write(line('/ws-format/desktop-2') + '\n')
            desktop_watch.start(Phones(), ['anna'])
        self.assertEqual(ticks, [(['anna'], [('anna', 'desktop')])])


class PageRequests(unittest.TestCase):
    """The page script itself, on a stand-in for the browser."""

    def asked(self, is_phone):
        js = PAGE.replace('PHONE', json.dumps(is_phone)).replace('SCRIPT', json.dumps(str(GUEST / 'phone' / 'ws-phone.js')))
        return json.loads(subprocess.run(['node', '-e', js], capture_output=True, text=True, check=True).stdout)

    def test_a_phone_asks_for_its_shape_and_a_computer_for_the_normal_desktop(self):
        self.assertEqual(self.asked(True), ['./ws-format/393x604'])
        self.assertEqual(self.asked(False), ['./ws-format/desktop'])


@unittest.skipUnless(shutil.which('node'), 'node is not installed')
class PageArithmetic(unittest.TestCase):
    def test_the_page_computes_the_same_size_as_the_workstation(self):
        cases = [[393, 660], [844, 320], [300, 250], [1900, 1900], [375, 553], [390, 591], [844, 268]]
        js = (f'const p=require({json.dumps(str(GUEST / "phone" / "ws-phone.js"))});'
              f'console.log(JSON.stringify({json.dumps(cases)}.map(c=>{{const s=p.formatSize(c[0],c[1]);return [s.w,s.h]}})))')
        got = json.loads(subprocess.run(['node', '-e', js], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(got, [list(phone.format_size(*c)) for c in cases])

    def test_a_grown_desktop_of_the_same_shape_counts_and_another_shape_does_not(self):
        css = {'w': 390, 'h': 591}
        canvases = [phone.format_size(390, 591), phone.format_size(390, 591, (700, 0)), (1920, 1080), (780, 1182)]
        js = (f'const p=require({json.dumps(str(GUEST / "phone" / "ws-phone.js"))});'
              f'console.log(JSON.stringify({json.dumps(canvases)}.map(c=>p.formatActive({{width:c[0],height:c[1]}},{json.dumps(css)}))))')
        got = json.loads(subprocess.run(['node', '-e', js], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(got, [True, True, False, False])


if __name__ == '__main__':
    unittest.main()
