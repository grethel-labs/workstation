"""The reader VM: its life, its seal, how restic runs in it, and how its tools are pinned."""
import bz2
import copy
import hashlib
import io
import json
import os
import signal
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'reader'))

import run as runscript  # noqa: E402  (reader/run.py)
from listening import listen_for_stop  # noqa: E402
from test_backup_repo import config, repo  # noqa: E402
from workstation import reader, tools  # noqa: E402
from workstation.config import parse_config  # noqa: E402
from workstation.ssh import RemoteError  # noqa: E402


class FakePve:
    """Just what the reader asks of Proxmox."""

    def __init__(self, vms=None):
        self.cfg = type('C', (), {'node': 'n1'})()
        self.vms = vms or {}  # vmid -> {'status': ..., 'config': {...}}
        self.calls = []
        self.next_disk = 0

    def vm(self, vmid):
        return {'status': self.vms[vmid]['status']} if vmid in self.vms else None

    def vm_config(self, vmid):
        return dict(self.vms[vmid]['config'])

    def _volume(self, vmid, value):
        if 'cloudinit' in value:
            return value
        self.next_disk += 1
        return f'local-lvm:vm-{vmid}-disk-{self.next_disk},size=8G'

    def create(self, **data):
        vmid = data.pop('vmid')
        self.calls.append(('create', vmid, sorted(data)))
        conf = dict(data)
        for slot in ('scsi0', 'scsi1'):
            if slot in conf:
                conf[slot] = self._volume(vmid, conf[slot])
        self.vms[vmid] = {'status': 'stopped', 'config': conf}

    def set_config(self, vmid, **options):
        self.calls.append(('set', vmid, dict(options)))
        conf = self.vms[vmid]['config']
        for key in options.pop('delete', '').split(','):
            if key.startswith('scsi') and key in conf:
                slot = next(f'unused{i}' for i in range(8) if f'unused{i}' not in conf)
                conf[slot] = conf.pop(key).split(',')[0]
            elif key:
                conf.pop(key, None)
        for key, value in options.items():
            conf[key] = self._volume(vmid, value) if key.startswith('scsi') and key != 'scsihw' else value

    def resize_disk(self, vmid, slot, size):
        self.calls.append(('resize', vmid, slot, size))

    def start(self, vmid):
        self.calls.append(('start', vmid))
        self.vms[vmid]['status'] = 'running'

    def shutdown(self, vmid, timeout=0):
        self.calls.append(('shutdown', vmid))
        self.vms[vmid]['status'] = 'stopped'


class FakeRunner:
    def __init__(self, answers=None):
        self.commands = []  # (argv, stdin)
        self.answers = answers or {}

    def run(self, command, stdin=None, timeout=0):
        self.commands.append((command, stdin))
        line = ' '.join(command)
        for key, value in self.answers.items():
            if key in line:
                if isinstance(value, Exception):
                    raise value
                return value(stdin) if callable(value) else value
        return ''

    def copy(self, local, remote, timeout=0):
        self.commands.append((['copy', str(local), remote], None))

    def forget_host_key(self):
        self.commands.append((['forget'], None))


def setup(**repository):
    cfg = parse_config(config(repo(**repository)))
    return cfg, cfg.workstations[0].repository


LSBLK = json.dumps({'blockdevices': [{'path': '/dev/sda', 'serial': 'drive-scsi0'}, {'path': '/dev/sdb', 'serial': 'ws-cache'}]})


class SealTest(unittest.TestCase):
    def test_only_the_repository_the_dns_server_and_ssh_from_the_caller(self):
        rules = reader.nft_rules([('192.0.2.7', 8000), ('0.0.0.0/0', 443)], ['192.0.2.53'], '198.51.100.0/24')
        self.assertIn('type filter hook input priority 0; policy drop;', rules)
        self.assertIn('type filter hook output priority 0; policy drop;', rules)
        self.assertIn('type filter hook forward priority 0; policy drop;', rules)
        self.assertIn('ip saddr 198.51.100.0/24 tcp dport 22 accept', rules)
        self.assertIn('ip daddr 192.0.2.7 tcp dport 8000 accept', rules)
        self.assertIn('ip daddr 0.0.0.0/0 tcp dport 443 accept', rules)
        self.assertIn('ip daddr 192.0.2.53 udp dport 53 accept', rules)
        self.assertEqual(rules.count(' accept'), 9)  # lo and established both ways, ssh, two targets, dns by udp and tcp
        self.assertNotIn('icmp', rules)

    def test_ipv6_targets_use_ip6(self):
        rules = reader.nft_rules([('2001:db8::7', 22)], ['192.0.2.53'], '198.51.100.0/24')
        self.assertIn('ip6 daddr 2001:db8::7 tcp dport 22 accept', rules)


class LifeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg, self.repository = setup()
        self.runner = FakeRunner({'getent': '192.0.2.7 STREAM backup.example\n192.0.2.7 DGRAM\n', 'lsblk': LSBLK})
        self.pve = FakePve()
        self.runner.answers['authorized_keys'] = lambda stdin: self.keys(self.pve)

    def keys(self, pve):
        return urllib.parse.unquote(pve.vms[self.cfg.backup_reader.vmid]['config']['sshkeys'])

    def session(self, pve=None):
        if pve is not None:
            self.runner.answers['authorized_keys'] = lambda stdin: self.keys(pve)
        return reader.session(self.cfg, self.pve if pve is None else pve, self.repository, self.runner,
                              Path(self.tmp.name), tools_fetch=lambda names, cache: {n: Path(self.tmp.name) / n for n in names})

    def test_a_new_reader_is_made_sealed_used_and_left_without_a_system(self):
        vmid = self.cfg.backup_reader.vmid
        with self.session():
            self.assertEqual(self.pve.vms[vmid]['status'], 'running')
        conf = self.pve.vms[vmid]['config']
        self.assertEqual(self.pve.vms[vmid]['status'], 'stopped')
        self.assertNotIn('scsi0', conf)
        self.assertFalse([k for k in conf if k.startswith('unused')])
        self.assertIn('scsi1', conf)
        self.assertEqual(conf['tags'], 'ws-reader')
        self.assertEqual(conf['ciupgrade'], 0)
        lines = [' '.join(c) for c, _ in self.runner.commands]
        seal = next(i for i, x in enumerate(lines) if 'nft -f -' in x)
        self.assertLess(lines.index('forget'), seal)

    def test_sigterm_during_the_cleanup_still_leaves_the_reader_without_a_system(self):
        vmid = self.cfg.backup_reader.vmid
        real = self.pve.shutdown

        def shutdown(vmid, timeout=0):
            os.kill(os.getpid(), signal.SIGTERM)
            real(vmid)
        self.pve.shutdown = shutdown
        listen_for_stop(self)
        with self.assertRaises(SystemExit):
            with self.session():
                pass
        self.assertEqual(self.pve.vms[vmid]['status'], 'stopped')
        self.assertNotIn('scsi0', self.pve.vms[vmid]['config'])

    def test_the_cache_disk_stays_and_the_old_system_disk_goes(self):
        vmid = self.cfg.backup_reader.vmid
        pve = FakePve({vmid: {'status': 'stopped', 'config': {
            'tags': 'ws-reader', 'scsi0': 'local-lvm:vm-9700-disk-90,size=8G', 'scsi1': 'local-lvm:vm-9700-disk-91,serial=ws-cache',
            'unused0': 'local-lvm:vm-9700-disk-92'}}})
        with self.session(pve):
            conf = pve.vms[vmid]['config']
            self.assertNotIn('disk-90', conf['scsi0'])
        conf = pve.vms[vmid]['config']
        self.assertIn('disk-91', conf['scsi1'])
        self.assertEqual(conf['unused0'], 'local-lvm:vm-9700-disk-92')  # not ours to delete
        self.assertFalse([k for k in conf if k.startswith('unused') and conf[k].endswith('disk-90')])

    def test_a_vm_that_is_not_a_reader_is_never_touched(self):
        vmid = self.cfg.backup_reader.vmid
        pve = FakePve({vmid: {'status': 'running', 'config': {'tags': 'workstation', 'scsi0': 'local-lvm:x'}}})
        with self.assertRaises(reader.ReaderError):
            with self.session(pve):
                pass
        self.assertEqual(pve.calls, [])

    def test_a_reader_left_running_is_stopped_first(self):
        vmid = self.cfg.backup_reader.vmid
        pve = FakePve({vmid: {'status': 'running', 'config': {'tags': 'ws-reader'}}})
        with self.session(pve):
            pass
        self.assertEqual(pve.calls[0], ('shutdown', vmid))

    def test_leftovers_are_cleared_while_the_reader_is_off_and_ours(self):
        vmid = self.cfg.backup_reader.vmid
        pve = FakePve({vmid: {'status': 'running', 'config': {'tags': 'ws-reader'}}})
        self.runner.answers['authorized_keys'] = lambda stdin: self.keys(pve)
        seen = []
        with reader.session(self.cfg, pve, self.repository, self.runner, Path(self.tmp.name),
                            tools_fetch=lambda names, cache: {},
                            leftovers=lambda: seen.append((pve.vms[vmid]['status'], [c[0] for c in pve.calls]))):
            pass
        self.assertEqual(seen, [('stopped', ['shutdown'])])

    def test_a_running_reader_of_another_caller_is_left_alone(self):
        vmid = self.cfg.backup_reader.vmid
        pve = FakePve({vmid: {'status': 'running', 'config': {'tags': 'ws-reader', 'description': 'owner 0123456789abcdef\n'}}})
        with self.assertRaisesRegex(reader.ReaderError, 'another caller'):
            with self.session(pve):
                pass
        self.assertEqual(pve.calls, [])

    def test_the_reader_names_its_caller_and_the_same_caller_takes_it_over(self):
        vmid = self.cfg.backup_reader.vmid
        with self.session():
            written = self.pve.vms[vmid]['config']['description']
        self.assertEqual(written, f'owner {reader.owner(Path(self.tmp.name))}')
        self.pve.vms[vmid]['status'] = 'running'
        with self.session():
            pass

    def test_both_programs_are_installed_and_the_point_is_prepared_with_them(self):
        self.runner.answers['point.py'] = lambda stdin: '{"files": 1}' if stdin else ''
        with self.session() as session:
            self.assertEqual(session.prepare_point({'disks': ['home']}), {'files': 1})
        lines = [' '.join(c) for c, _ in self.runner.commands]
        self.assertTrue([x for x in lines if x.endswith('/tmp/point.py ' + reader.POINT)])

    def test_an_own_certificate_authority_reaches_restic_and_rclone(self):
        sent = {}
        self.runner.answers['run.py'] = lambda stdin: sent.update(json.loads(stdin or '{}')) or '{"code": 0}'
        with tempfile.NamedTemporaryFile('w') as ca:
            ca.write('CA')
            ca.flush()
            with mock.patch.dict(os.environ, {'WS_REPO_PW': 'pw'}):
                cfg, repository = setup(ca_cert={'ref': f'file:{ca.name}'})
                reader.Session(self.runner, repository, 'ws-reader-' + '0' * 32).restic(['snapshots'], 'pw')
                self.assertEqual(sent['args'], ['--cacert', '{dir}/ca.pem', 'snapshots'])
                self.assertEqual(sent['files'], {'ca.pem': 'CA'})
                cfg, repository = setup(url='rclone:cloud:ws', rclone_config={'ref': f'file:{ca.name}'},
                                        allow=['0.0.0.0/0:443'], ca_cert={'ref': f'file:{ca.name}'})
                reader.Session(self.runner, repository, 'ws-reader-' + '0' * 32).restic(['snapshots'], 'pw')
                self.assertEqual(sent['env']['RCLONE_CA_CERT'], '{dir}/ca.pem')

    def test_a_second_run_at_the_same_time_is_refused(self):
        with self.session():
            with self.assertRaises(reader.ReaderError):
                with self.session():
                    pass

    def test_the_reader_is_cleared_also_when_the_work_fails(self):
        with self.assertRaises(RuntimeError):
            with self.session():
                raise RuntimeError('boom')
        conf = self.pve.vms[self.cfg.backup_reader.vmid]['config']
        self.assertNotIn('scsi0', conf)

    def test_the_cache_disk_is_found_by_its_serial_and_formatted_only_when_new(self):
        with self.session():
            pass
        self.assertNotIn('mkfs', str(self.runner.commands))
        self.assertIn('/dev/sdb', next(c for c, _ in self.runner.commands if 'mount' in c))
        self.runner.commands.clear()
        self.runner.answers['blkid'] = RemoteError('no file system')
        with self.session():
            pass
        self.assertIn('/dev/sdb', next(c for c, _ in self.runner.commands if 'mkfs.ext4' in c))

    def test_a_machine_that_only_took_the_address_gets_nothing(self):
        self.runner.answers['authorized_keys'] = 'ssh-ed25519 AAAA somebody-else\n'
        with self.assertRaises(reader.ReaderError):
            with self.session():
                self.fail('no session with an impostor')
        self.assertFalse([c for c, stdin in self.runner.commands if stdin or c[0] == 'copy'])

    def test_a_start_that_fails_is_the_error_and_the_system_disk_still_goes(self):
        def start(vmid):
            raise RuntimeError('start failed')

        def shutdown(vmid, timeout=0):
            raise AssertionError('a stopped VM is not shut down')
        self.pve.start, self.pve.shutdown = start, shutdown
        with self.assertRaisesRegex(RuntimeError, 'start failed'):
            with self.session():
                pass
        self.assertNotIn('scsi0', self.pve.vms[self.cfg.backup_reader.vmid]['config'])

    def test_secrets_travel_on_stdin_only(self):
        os.environ.update(WS_REPO_PW='pw-SECRET', WS_KEY='key-SECRET')
        self.addCleanup(os.environ.pop, 'WS_REPO_PW')
        self.addCleanup(os.environ.pop, 'WS_KEY')
        self.cfg, self.repository = setup(env={'RESTIC_REST_PASSWORD': {'ref': 'env:WS_KEY'}})
        self.runner.answers['run.py'] = json.dumps({'code': 0, 'stdout': '[]', 'stderr': ''})
        with self.session() as s:
            self.assertEqual(s.restic(['snapshots', '--json'], 'pw-SECRET')['code'], 0)
        self.assertNotIn('SECRET', ' '.join(' '.join(c) for c, _ in self.runner.commands))
        doc = json.loads(next(stdin for c, stdin in self.runner.commands if 'python3' in c))
        self.assertEqual(doc['env']['RESTIC_PASSWORD'], 'pw-SECRET')
        self.assertEqual(doc['env']['RESTIC_REST_PASSWORD'], 'key-SECRET')
        self.assertEqual(doc['env']['RESTIC_REPOSITORY'], 'rest:https://backup.example/ws')


class RunScriptTest(unittest.TestCase):
    def test_files_are_private_placed_for_the_call_and_gone_after(self):
        seen = {}

        def fake(argv, env, **kw):
            path = env['RCLONE_CONFIG']
            seen.update(argv=argv, path=path, mode=os.stat(path).st_mode & 0o777, text=Path(path).read_text(),
                        args=env.get('X'))
            return type('P', (), {'returncode': 10, 'stdout': 'out', 'stderr': 'e' * 9000})()

        with tempfile.TemporaryDirectory() as tmp:
            answer = runscript.run({'env': {'RCLONE_CONFIG': '{dir}/rclone.conf'}, 'files': {'rclone.conf': '[c]\n'},
                                    'args': ['snapshots', '-o', 'sftp.args=-i {dir}/key']}, base=tmp, call=fake)
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertEqual((answer['code'], answer['stdout'], seen['mode'], seen['text']), (10, 'out', 0o600, '[c]\n'))
        self.assertEqual(len(answer['stderr']), 2000)
        self.assertEqual(seen['argv'][0], '/usr/local/bin/restic')
        self.assertEqual(seen['argv'][-1], f'sftp.args=-i {os.path.dirname(seen["path"])}/key')

    def test_file_names_cannot_leave_the_folder(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
            runscript.run({'env': {}, 'files': {'../x': 'y'}, 'args': []}, base=tmp, call=None)


class ToolsTest(unittest.TestCase):
    def test_a_tool_is_unpacked_only_when_its_checksum_fits(self):
        packed = bz2.compress(b'binary')
        pin = {'url': 'https://example/restic.bz2', 'sha256': hashlib.sha256(packed).hexdigest(), 'unpack': 'bz2'}
        with tempfile.TemporaryDirectory() as tmp:
            got = tools.fetch(['restic'], Path(tmp), pins={'restic': pin}, open_url=lambda url: io.BytesIO(packed))
            self.assertEqual(got['restic'].read_bytes(), b'binary')
            again = tools.fetch(['restic'], Path(tmp), pins={'restic': pin}, open_url=None)  # kept, not loaded again
            self.assertEqual(again, got)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RemoteError):
                tools.fetch(['restic'], Path(tmp), pins={'restic': pin}, open_url=lambda url: io.BytesIO(packed + b'x'))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_pins(self):
        for name, pin in tools.PINS.items():
            with self.subTest(name):
                self.assertRegex(pin['sha256'], '^[0-9a-f]{64}$')
                self.assertTrue(pin['url'].startswith('https://github.com/'))


if __name__ == '__main__':
    unittest.main()
