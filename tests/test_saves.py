import gzip
import hashlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'guest'))
sys.path.insert(0, str(ROOT / 'scripts'))

import saves  # noqa: E402
import ludusavi  # noqa: E402

DATA = ROOT / 'guest/data/ludusavi-paths.json.gz'


class Condense(unittest.TestCase):
    def test_only_safe_linux_paths_come_through(self):
        games = {'A': {'installDir': {'AGame': {}}, 'files': {
            '<home>/.a/saves': {'tags': ['save']},
            '<xdgData>/A/<storeUserId>/*.sav': {'tags': ['save']},
            '<xdgConfig>/A': {'tags': ['config']},
            '<base>/saves': {'tags': ['save'], 'when': [{'os': 'windows'}]},
            '<home>/Documents/A': {'tags': ['save'], 'when': [{'os': 'windows'}]},
            '<home>/Library/A': {'tags': ['save'], 'when': [{'os': 'mac'}]},
            '<winAppData>/A': {'tags': ['save']},
            '<home>/../etc': {'tags': ['save']},
            '<home>': {'tags': ['save']},
            '<xdgData>/*': {'tags': ['save']},
            '/etc/passwd': {'tags': ['save']},
            '<home>/a/<unknown>/b': {'tags': ['save']},
            '<home>/.other': {'tags': ['launch']},
        }}}
        out = ludusavi.condense(games)
        self.assertEqual(out['home'], ['.a/saves', '.config/A', '.local/share/A/*/*.sav'])
        self.assertEqual(out['games'], {'AGame': ['saves']})

    def test_the_output_is_the_same_each_time(self):
        data = {'home': ['b', 'a'], 'games': {}}
        self.assertEqual(ludusavi.pack(data), ludusavi.pack(data))


class Delivered(unittest.TestCase):
    def test_the_file_is_the_pinned_one(self):
        self.assertEqual(hashlib.sha256(DATA.read_bytes()).hexdigest(), ludusavi.OUTPUT_SHA256)
        self.assertLess(DATA.stat().st_size, 600_000)
        data = json.loads(gzip.decompress(DATA.read_bytes()))
        self.assertEqual(data['source'], {'commit': ludusavi.COMMIT, 'sha256': ludusavi.SHA256})

    def test_it_knows_games(self):
        rules = saves.load(DATA)
        self.assertTrue(rules.matches_home('.local/share/Terraria/Worlds/w.wld'))
        self.assertTrue(rules.matches_home('.minecraft/saves/World/level.dat'))
        self.assertTrue(rules.matches_game('Factorio', 'game/saves/x.zip'))
        self.assertFalse(rules.matches_game('Factorio', 'game/data/x.pak'))


class Matching(unittest.TestCase):
    def rules(self, home=(), games=None):
        return saves.Saves(list(home), games or {})

    def test_a_star_stays_within_one_folder(self):
        r = self.rules(['.a/*.sav'])
        self.assertTrue(r.matches_home('.a/x.sav'))
        self.assertFalse(r.matches_home('.a/b/x.sav'))

    def test_everything_below_a_named_folder_is_saves(self):
        self.assertTrue(self.rules(['.a/saves']).matches_home('.a/saves/one/two'))
        self.assertFalse(self.rules(['.a/saves']).matches_home('.a/savesX'))

    def test_brackets_and_shell_characters_are_plain_text(self):
        r = self.rules(['.a/[1]/$(x)?'])
        self.assertTrue(r.matches_home('.a/[1]/$(x)?'))
        self.assertFalse(r.matches_home('.a/1/x'))

    def test_prism_and_steam_folders_are_saves_without_the_list(self):
        r = self.rules()
        prism = '.var/app/org.prismlauncher.PrismLauncher/data/PrismLauncher/instances/My/minecraft'
        for path in (f'{prism}/saves/W/level.dat', f'{prism}/screenshots/a.png', f'{prism}/XaeroWorldMap/x',
                     '.local/share/PrismLauncher/instances/My/minecraft/saves/W/level.dat',
                     '.local/share/Steam/steamapps/compatdata/105600/pfx/drive_c/users/steamuser/x',
                     '.local/share/Steam/userdata/1/105600/remote/x', 'SteamLibrary/steamapps/compatdata/1/version'):
            self.assertTrue(r.matches_home(path), path)
        self.assertFalse(r.matches_home(f'{prism}/mods/a.jar'))
        # the Windows system files of Proton are not saved games
        self.assertFalse(r.matches_home('.local/share/Steam/steamapps/compatdata/1/pfx/drive_c/windows/system32/a.dll'))


if __name__ == '__main__':
    unittest.main()
