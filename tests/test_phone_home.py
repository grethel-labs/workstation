"""The start page's and the cards' pure parts (guest/phone_home.py; the window itself needs a session)."""
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'guest'))
import phone_home  # noqa: E402
import provision  # noqa: E402

LISTING = """\
/panels                            [1,2]
/panels/panel-1/plugin-ids         [1,6]
/panels/panel-2/plugin-ids         [11,21,19]
/plugins/plugin-1                  applicationsmenu
/plugins/plugin-6                  systray
/plugins/plugin-11                 showdesktop
/plugins/plugin-19                 launcher
/plugins/plugin-19/items           [xfce4-terminal.desktop]
/plugins/plugin-21                 launcher
/plugins/plugin-21/items           [google-chrome.desktop]
"""


class LogOut(unittest.TestCase):
    """The button ends this session only: Xfce's own dialog would also offer to shut the workstation down for
    everyone."""

    def answer(self, ok):
        gtk = mock.MagicMock()
        dialog = gtk.MessageDialog.return_value
        handlers = {}
        dialog.connect.side_effect = lambda signal, handler: handlers.__setitem__(signal, handler)
        with mock.patch.object(phone_home.subprocess, 'Popen') as popen:
            phone_home.ask_log_out(gtk, None, lambda de, en: en)
            popen.assert_not_called()  # a tap alone ends nothing
            handlers['response'](dialog, gtk.ResponseType.OK if ok else gtk.ResponseType.CANCEL)
        dialog.destroy.assert_called_once()
        return popen.call_args_list

    def test_confirmed_it_logs_out_without_the_session_dialog(self):
        self.assertEqual(self.answer(True), [mock.call(['xfce4-session-logout', '--logout'])])

    def test_cancelled_nothing_happens(self):
        self.assertEqual(self.answer(False), [])


class BrowserDesktopAfterLogOut(unittest.TestCase):
    """The browser's X server stays when its session ends: without a new session it shows nothing for good."""

    def test_a_new_session_follows_the_one_that_ended_and_takes_the_old_start_page_with_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'log'
            fakes = {'dbus-launch': f'echo session >> {log}', 'pkill': f'echo "pkill $*" >> {log}',
                     # the second pause ends the test: the script itself never ends
                     'sleep': f'[ "$(grep -c session {log})" -ge 2 ] && kill $PPID; exit 0'}
            for name, body in fakes.items():
                fake = Path(tmp) / name
                fake.write_text(f'#!/bin/sh\n{body}\n')
                fake.chmod(0o755)
            subprocess.run(['sh', '-c', provision.XSTARTUP], timeout=20, check=False,
                           env={'PATH': f'{tmp}:/usr/bin:/bin', 'DISPLAY': ':11'})
            ran = log.read_text().splitlines()
        self.assertEqual(ran[0], 'session')
        self.assertIn('phone_home\\.py :11( |$)', ran[1])
        self.assertEqual(ran[2], 'session')


class Parts(unittest.TestCase):
    def test_the_tiles_are_the_docks_launchers_in_its_order(self):
        self.assertEqual(phone_home.dock_launchers(LISTING), [('21', 'google-chrome.desktop'), ('19', 'xfce4-terminal.desktop')])

    def test_a_window_finds_its_program(self):
        apps = {'com.visualstudio.code.desktop': ('Code', 'VS Code'), 'google-chrome.desktop': ('', 'Chrome'),
                'thunar.desktop': ('', 'Files')}
        self.assertEqual(phone_home.app_of('code.Code', apps), 'com.visualstudio.code.desktop')
        self.assertEqual(phone_home.app_of('google-chrome.Google-chrome', apps), 'google-chrome.desktop')
        self.assertEqual(phone_home.app_of('Thunar.Thunar', apps), 'thunar.desktop')
        self.assertIsNone(phone_home.app_of('unknown.Unknown', apps))

    def test_cards_are_programs_and_dialogs_with_their_titles(self):
        listing = ('0x1 -1 xfce4-panel.Xfce4-panel host xfce4-panel\n'
                   '0x2  0 code.Code             host readme - Visual Studio Code\n'
                   '0x3  0 phone_home.py.Phone_home.py host ws-phone-cards\n')
        self.assertEqual(phone_home.open_windows(listing), [('0x2', 'code.Code', 'readme - Visual Studio Code')])

    def test_two_tiles_upright_six_across(self):
        self.assertEqual((phone_home.columns(540), phone_home.columns(1001)), (2, 6))


if __name__ == '__main__':
    unittest.main()
