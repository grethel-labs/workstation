"""The start page's and the cards' pure parts (guest/phone_home.py; the window itself needs a session)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'guest'))
import phone_home  # noqa: E402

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
