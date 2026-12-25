import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

GUEST = Path(__file__).resolve().parent.parent / 'guest'
sys.path.insert(0, str(GUEST))
spec = importlib.util.spec_from_file_location('phone_format', GUEST / 'phone_format.py')
phone = importlib.util.module_from_spec(spec)
spec.loader.exec_module(phone)
import phone_watch  # noqa: E402


def line(path, status=200):
    return f' 2026-01-01 [INFO] 10.0.0.1 - - "GET {path} HTTP/1.1" {status} 3'


class Sizes(unittest.TestCase):
    def test_twice_the_css_size_with_a_width_divisible_by_eight(self):
        self.assertEqual(phone.format_size(393, 660), (784, 1320))
        self.assertEqual(phone.format_size(844, 320), (1688, 640))

    def test_small_and_large_are_clamped_and_nonsense_is_refused(self):
        self.assertEqual(phone.format_size(300, 250), (640, 600))
        self.assertEqual(phone.format_size(1900, 1900), (2200, 2800))
        self.assertIsNone(phone.format_size(10, 660))
        self.assertIsNone(phone.format_size(393, 9999))

    def test_the_dock_fits_the_width(self):
        self.assertEqual(phone.dock_size(390, 9, 48), 39)
        self.assertEqual(phone.dock_size(1000, 3, 48), 48)
        self.assertEqual(phone.dock_size(320, 16, 48), 20)

    def test_top_panel_keeps_what_has_no_other_way_and_gets_a_window_menu(self):
        types = {1: 'applicationsmenu', 2: 'tasklist', 3: 'separator', 4: 'pager', 6: 'systray', 8: 'clock', 10: 'actions'}
        self.assertEqual(phone.top_ids([1, 2, 3, 4, 6, 8, 10], types, {3}, 99), [1, 99, 3, 6, 8, 10])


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
                   ('xfce4-panel', '/panels/panel-2/autohide-behavior'): '1'}
        self.size = {':0': '1920x1080'}
        self.ready = True
        self.ids = []
        plan = {'top': {'panel': 1, 'ids': [1, 2], 'menu': 9, 'added': True, 'phone': [1, 9]},
                'dock': {'panel': 2, 'size': '48', 'autohide': '1', 'launchers': 9}}
        for patch in (mock.patch.object(phone.Path, 'home', return_value=Path(tmp.name)),
                      mock.patch.dict(phone.os.environ, {'DISPLAY': ':0.0'}),
                      mock.patch.object(phone, 'screen', lambda d: ('Virtual-1', self.size[d])),
                      mock.patch.object(phone, 'set_screen', lambda d, s: self.size.__setitem__(d, s)),
                      mock.patch.object(phone, 'windows', return_value=[]),
                      mock.patch.object(phone, 'plan_panels', return_value=plan),
                      mock.patch.object(phone, 'put_ids', lambda prop, ids: self.ids.append(ids)),
                      mock.patch.object(phone, 'out', return_value=''),
                      mock.patch.object(phone, 'restart_panel'),
                      mock.patch.object(phone, 'panel_running', lambda: self.ready),
                      mock.patch.object(phone, 'session_ready', lambda: self.ready),
                      mock.patch.object(phone, 'xfconf_get', lambda c, p: self.xf.get((c, p))),
                      mock.patch.object(phone, 'xfconf_put', self.put)):
            patch.start()
            self.addCleanup(patch.stop)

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
        self.assertEqual(self.size[':0'], '784x1320')
        self.assertEqual(self.xf[('xsettings', '/Gdk/WindowScalingFactor')], '2')
        self.assertEqual(self.xf[('xfce4-panel', '/panels/panel-2/size')], '39')
        self.assertEqual(self.xf[('xfce4-panel', '/panels/panel-2/autohide-behavior')], '0')
        self.assertEqual(phone.apply((844, 320), None), 0)  # turned: the first state stays the one to go back to
        self.assertEqual(phone.restore(), 0)
        self.assertEqual(self.size[':0'], '1920x1080')
        self.assertEqual(self.xf, before)
        self.assertEqual(self.ids[-1], [1, 2])

    def test_tidy_sets_again_after_a_restart_and_stops_after_a_restore(self):
        phone.apply((393, 660), None)
        self.size[':0'] = '1920x1080'
        self.assertEqual(phone.tidy((393, 660), None), 0)
        self.assertEqual(self.size[':0'], '784x1320')
        phone.restore()
        self.assertEqual(phone.tidy((393, 660), None), phone.RESTORED_ELSEWHERE)
        self.assertEqual(self.size[':0'], '1920x1080')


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
        cases = [[393, 660], [844, 320], [300, 250], [1900, 1900], [375, 553]]
        js = (f'const p=require({json.dumps(str(GUEST / "phone" / "ws-phone.js"))});'
              f'console.log(JSON.stringify({json.dumps(cases)}.map(c=>{{const s=p.formatSize(c[0],c[1]);return [s.w,s.h]}})))')
        got = json.loads(subprocess.run(['node', '-e', js], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(got, [list(phone.format_size(*c)) for c in cases])


if __name__ == '__main__':
    unittest.main()
