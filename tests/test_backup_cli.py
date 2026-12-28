"""bin/service backup --dry-run: configuration, the call into the guest and the answer."""
import copy
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from workstation import cli  # noqa: E402
from workstation.config import ConfigError  # noqa: E402
from workstation.guest import stocktake_request  # noqa: E402
from test_config import EXAMPLE, load_dict  # noqa: E402
from test_cli import World  # noqa: E402

REPORT = {'people': {
    'anna': {'totals': {'backup': [3 * 1024 ** 3, 120], 'excluded': [10, 1], 'loadable': [2 * 1024 ** 3, 3], 'cache': [0, 0]},
             'large': [{'path': '/home/anna/Videos/raw', 'bytes': 6 * 1024 ** 3}],
             'listed': [{'kind': 'ollama', 'name': 'llama:latest', 'evidence': 'checked', 'bytes': 2 * 1024 ** 3, 'files': 3}],
             'named': [{'path': '/home/anna/tmp', 'bytes': 10, 'files': 1}], 'unreadable': 2, 'truncated': False},
    'ben': {'error': 'no usable answer, all of it is backed up: x'}},
    'shared': {'totals': {'backup': [1, 1], 'excluded': [0, 0], 'loadable': [0, 0], 'cache': [0, 0]},
               'large': [], 'listed': [], 'named': [], 'unreadable': 0, 'truncated': False},
    'not_looked_at': ['/home/elsewhere']}


def with_backup(**backup):
    data = copy.deepcopy(EXAMPLE)
    data['workstations'][0]['backup'] = backup
    return data


class Config(unittest.TestCase):
    def test_paths_on_the_data_disks(self):
        ws = load_dict(with_backup(exclude=['/home/anna/tmp'], always=['/library/anna/own'])).workstations[0]
        self.assertEqual((ws.backup_exclude, ws.backup_always), (['/home/anna/tmp'], ['/library/anna/own']))
        self.assertEqual(load_dict(EXAMPLE).workstations[0].backup_exclude, [])

    def test_other_paths_are_refused(self):
        for bad in ('/etc', 'home/anna', '/home', '/home/anna/../ben', '/home/anna/', '/homework/x', '/home/a\nb', ''):
            with self.assertRaises(ConfigError, msg=repr(bad)):
                load_dict(with_backup(exclude=[bad]))
        with self.assertRaises(ConfigError):
            load_dict(with_backup(extra=[]))

    def test_the_schema_describes_it(self):
        props = json.loads((ROOT / 'config/schema.json').read_text())['properties']['workstations']['items']['properties']
        self.assertEqual(set(props['backup']['properties']), {'exclude', 'always', 'repository', 'retention', 'schedule'})

    def test_the_request_names_the_mods_of_the_configuration_and_no_secret(self):
        data = with_backup(exclude=['/home/anna/tmp'])
        data['workstations'][0]['apps'] = [{'id': 'minecraft', 'options': {'instances': [
            {'name': 'A', 'minecraft': '1.21', 'loader': 'fabric', 'loader_version': '0.16',
             'mods': [{'url': 'https://example.org/m.jar', 'sha256': 'a' * 64}]}]}}]
        request = stocktake_request(load_dict(data).workstations[0])
        self.assertEqual(request['exclude'], ['/home/anna/tmp'])
        self.assertEqual(request['mods'], [{'filename': 'm.jar', 'sha256': 'a' * 64, 'url': 'https://example.org/m.jar'}])
        self.assertNotIn('password', json.dumps(request))


class Cli(unittest.TestCase):
    def setUp(self):
        for name in ('WS_PW_ANNA', 'WS_PW_BEN', 'WS_PW_CARLA', 'WS_PVE_TOKEN'):
            os.environ[name] = 'x-' + name
        self.world = World()

    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main([*args, '--config', str(ROOT / 'examples/config.json')], factories=self.world.factories)
        return code, out.getvalue()

    def test_reload_only_replaces_nothing_so_it_needs_no_yes_and_goes_alone(self):
        only = ('restore', '--only', 'ws-games', '--what', 'all', '--reload-only')
        self.assertNotIn('--yes', self.run_cli(*only)[1])
        for more in (('--undo',), ('--beside',)):
            code, out = self.run_cli(*only, *more)
            self.assertEqual(code, 2)
            self.assertIn('--reload-only goes', out)

    def fake_guest(self):
        asked = []
        real = self.world.guest

        def guest(ws):
            g = real(ws)
            g.stocktake = lambda request: asked.append(ws.name) or REPORT
            return g
        self.world.guest = guest
        return asked

    def test_without_dry_run_backup_needs_a_repository(self):
        code, out = self.run_cli('backup', '--format', 'json')
        self.assertEqual((code, json.loads(out)['result']), (2, 'invalid_config'))

    def test_dry_run_reports_each_running_workstation_and_changes_nothing(self):
        self.run_cli('apply', '--format', 'json')
        self.world.calls.clear()
        asked = self.fake_guest()
        code, out = self.run_cli('backup', '--dry-run', '--only', 'ws-games', '--format', 'json')
        self.assertEqual(code, 0, out)
        data = json.loads(out)
        self.assertEqual(data['result'], 'dry_run')
        self.assertEqual(data['workstations']['ws-games'], REPORT)
        self.assertEqual((asked, self.world.calls), (['ws-games'], []))

    def test_dry_run_as_text(self):
        self.run_cli('apply', '--format', 'json')
        self.fake_guest()
        code, out = self.run_cli('backup', '--dry-run', '--only', 'ws-games')
        for wanted in ('anna', 'backed up 3.0 GiB', 'left out', 'llama:latest', 'Videos/raw', '/home/anna/tmp',
                       'could not be read: 2', 'shared folders', 'no usable answer',
                       '/home/elsewhere'):
            self.assertIn(wanted, out)

    def test_names_with_control_characters_or_no_valid_text_are_shown_escaped(self):
        self.run_cli('apply', '--format', 'json')
        report = copy.deepcopy(REPORT)
        report['people']['anna']['large'] = [{'path': '/home/anna/\x1b[2Jevil', 'bytes': 6 * 1024 ** 3},
                                             {'path': '/home/anna/bad\udcff', 'bytes': 6 * 1024 ** 3}]
        real = self.world.guest

        def guest(ws):
            g = real(ws)
            g.stocktake = lambda request: report
            return g
        self.world.guest = guest
        for form in ('human', 'json'):
            raw = io.BytesIO()
            out = io.TextIOWrapper(raw, encoding='utf-8', errors='strict')  # like a terminal
            with redirect_stdout(out):
                code = cli.main(['backup', '--dry-run', '--only', 'ws-games', '--format', form,
                                 '--config', str(ROOT / 'examples/config.json')], factories=self.world.factories)
                out.flush()
            text = raw.getvalue().decode()
            self.assertEqual(code, 0)
            self.assertNotIn('\x1b', text)
            self.assertIn('evil', text)
            self.assertIn('udcff', text)

    def test_a_stopped_workstation_is_said_not_started(self):
        asked = self.fake_guest()
        code, out = self.run_cli('backup', '--dry-run', '--only', 'ws-games', '--format', 'json')
        self.assertEqual(code, 1)
        self.assertEqual((asked, self.world.calls), ([], []))


if __name__ == '__main__':
    unittest.main()
