import copy
import json
import sys
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from workstation.config import ConfigError, parse_config  # noqa: E402

EXAMPLE = json.loads((ROOT / 'examples/config.json').read_text())
READER = {'vmid': 9700, 'bridge': 'vmbr0', 'ip': '192.0.2.90/24', 'gateway': '192.0.2.1', 'dns': ['192.0.2.53']}
BAO = {'url': 'https://bao.example', 'tls_ca': '/etc/ssl/ca.pem', 'token': {'ref': 'env:BAO_TOKEN'}}


def config(repository=None, reader=READER, bao=False):
    d = copy.deepcopy(EXAMPLE)
    if reader is not None:
        d['backup_reader'] = dict(reader)
    if bao:
        d['openbao'] = BAO
    if repository is not None:
        d['workstations'][0]['backup'] = {'repository': repository}
    return d


def repo(url='rest:https://backup.example/ws', **more):
    return {'url': url, 'password': {'ref': 'env:WS_REPO_PW'}, **more}


class ScheduleConfigTest(unittest.TestCase):
    def parsed(self, schedule, repository=True):
        data = config(repo() if repository else None)
        data['workstations'][0].setdefault('backup', {})['schedule'] = schedule
        with mock.patch.dict('os.environ', {'WS_REPO_PW': 'pw'}):
            return parse_config(data).workstations[0].backup_schedule

    def test_the_defaults(self):
        self.assertEqual(self.parsed({}), {'at': '03:00', 'max_age_days': 3, 'retention': False, 'restore_test': True})
        with mock.patch.dict('os.environ', {'WS_REPO_PW': 'pw'}):
            self.assertIsNone(parse_config(config(repo())).workstations[0].backup_schedule)

    def test_values_and_the_webhook_as_a_reference(self):
        got = self.parsed({'at': '23:30', 'max_age_days': 1, 'retention': True, 'webhook': {'ref': 'env:HOOK'}})
        self.assertEqual((got['at'], got['max_age_days'], got['retention'], got['webhook'].value),
                         ('23:30', 1, True, 'HOOK'))

    def test_what_is_refused(self):
        for bad in ({'at': '24:00'}, {'at': '3:00'}, {'max_age_days': 0}, {'retention': 'yes'}, {'restore_test': 1},
                    {'webhook': 'https://hook.example/x'}, {'every': 1}):
            with self.assertRaises(ConfigError, msg=bad):
                self.parsed(bad)
        with self.assertRaises(ConfigError):
            self.parsed({}, repository=False)


class RepositoryConfigTest(unittest.TestCase):
    def test_a_workstation_with_a_second_card_on_dhcp(self):
        data = config(repo())
        data['workstations'][0].pop('network', None)
        data['workstations'][0]['interfaces'] = [
            {'name': 'mgmt', 'bridge': 'vmbr0', 'ip': '10.0.0.80/24', 'gateway': '10.0.0.1', 'dns': ['1.1.1.1']},
            {'name': 'lan', 'bridge': 'vmbr1', 'dhcp': True}]
        with mock.patch.dict('os.environ', {'WS_REPO_PW': 'pw'}):
            self.assertIsNone(parse_config(data).workstations[0].interfaces[1].ip)

    def parsed(self, *a, **kw):
        return parse_config(config(*a, **kw))

    def test_without_a_repository_nothing_is_set(self):
        cfg = parse_config(copy.deepcopy(EXAMPLE))
        self.assertIsNone(cfg.backup_reader)
        self.assertIsNone(cfg.workstations[0].repository)

    def test_addresses_of_the_four_kinds_and_their_targets(self):
        key = {'ssh_key': {'ref': 'file:/k'}, 'known_host': 'backup.example ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKfake'}
        cases = [
            (repo('rest:https://backup.example:8000/ws'), [('backup.example', 8000)]),
            (repo('s3:https://s3.example/bucket/ws'), [('s3.example', 443)]),
            (repo('sftp:ws@backup.example:/srv/ws', **key), [('backup.example', 22)]),
            (repo('sftp://ws@backup.example:2222//srv/ws', **key), [('backup.example', 2222)]),
            (repo('rclone:cloud:ws', rclone_config={'ref': 'file:/r'}, allow=['0.0.0.0/0:443']), [('0.0.0.0/0', 443)]),
        ]
        for value, targets in cases:
            with self.subTest(value['url']):
                self.assertEqual(self.parsed(value).workstations[0].repository.targets, targets)

    def test_refused_addresses(self):
        for url in ('rest:http://backup.example/ws', 'rest:https://user:pw@backup.example/ws', '/srv/local',
                    'sftp:-oProxyCommand=x@host:/a', 's3:s3.example/bucket', 'b2:bucket', 'rest:https://backup.example/a b'):
            with self.subTest(url), self.assertRaises(ConfigError):
                self.parsed(repo(url))

    def test_sftp_needs_key_and_pinned_host_key_and_rclone_its_file_and_targets(self):
        for value in (repo('sftp:ws@backup.example:/srv/ws'), repo('rclone:cloud:ws', allow=['0.0.0.0/0:443']),
                      repo('rclone:cloud:ws', rclone_config={'ref': 'file:/r'})):
            with self.subTest(value['url']), self.assertRaises(ConfigError):
                self.parsed(value)

    def test_password_defaults_to_openbao_and_is_required_without_it(self):
        value = {'url': 'rest:https://backup.example/ws'}
        cfg = self.parsed(value, bao=True)
        name = cfg.workstations[0].name
        self.assertEqual(cfg.workstations[0].repository.password.value,
                         f'opstend/apps/workstation/{name}/backup#password')
        with self.assertRaises(ConfigError):
            self.parsed(value)

    def test_credentials_are_references_with_known_names(self):
        ok = self.parsed(repo(env={'RESTIC_REST_PASSWORD': {'ref': 'env:X'}})).workstations[0].repository
        self.assertEqual(list(ok.env), ['RESTIC_REST_PASSWORD'])
        for env in ({'LD_PRELOAD': {'ref': 'env:X'}}, {'RESTIC_REST_PASSWORD': 'plain'}):
            with self.subTest(env), self.assertRaises(ConfigError):
                self.parsed(repo(env=env))

    def test_an_own_certificate_authority_for_https_and_rclone_only(self):
        ca = {'ca_cert': {'ref': 'file:/ca.pem'}}
        for value in (repo(**ca), repo('s3:https://s3.example/b/ws', **ca),
                      repo('rclone:cloud:ws', rclone_config={'ref': 'file:/r'}, allow=['0.0.0.0/0:443'], **ca)):
            with self.subTest(value['url']):
                self.assertEqual(self.parsed(value).workstations[0].repository.ca_cert.value, '/ca.pem')
        key = {'ssh_key': {'ref': 'file:/k'}, 'known_host': 'backup.example ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKfake'}
        with self.assertRaises(ConfigError):
            self.parsed(repo('sftp:ws@backup.example:/srv/ws', **key, **ca))

    def test_a_repository_needs_the_reader(self):
        with self.assertRaises(ConfigError):
            self.parsed(repo(), reader=None)

    def test_the_reader_has_its_own_vmid_and_address(self):
        ws = EXAMPLE['workstations'][0]
        for clash in ({'vmid': ws['vmid']}, {'vmid': ws['vmid'] + 100000}):
            with self.subTest(clash), self.assertRaises(ConfigError):
                self.parsed(repo(), reader={**READER, **clash})
        address = parse_config(copy.deepcopy(EXAMPLE)).workstations[0].address
        with self.assertRaises(ConfigError):
            self.parsed(repo(), reader={**READER, 'ip': address + '/24'})


if __name__ == '__main__':
    unittest.main()
