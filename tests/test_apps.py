import copy
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'guest'))

import apps as appslib  # noqa: E402
from test_config import EXAMPLE, load_dict  # noqa: E402
import test_guest  # noqa: E402
from workstation import opstend  # noqa: E402
from workstation.config import BookmarkSource, ConfigError, SecretRef  # noqa: E402

CHROME = {'id': 'google-chrome', 'options': {'toplevel_name': 'Grethel', 'bookmarks': [
    {'name': 'GitHub', 'url': 'https://github.com'},
    {'name': 'OpsTend Apps', 'source': 'opstend-apps'},
    {'name': 'Potabo', 'children': []}]}}
USERS = ['anna', 'ben', 'carl']


class AppsValidation(unittest.TestCase):
    def test_catalog_entries_normalize(self):
        specs = appslib.validate([CHROME, {'id': 'discord'}, {'id': 'vscode'}, {'id': 'minecraft'}], USERS)
        self.assertEqual([s['id'] for s in specs], ['google-chrome', 'discord', 'vscode', 'minecraft'])
        self.assertEqual(specs[0]['users'], USERS)
        self.assertEqual(specs[3]['options'], {'memory_mib': 6144, 'instances': []})
        self.assertEqual(specs[0]['dock'], 'google-chrome.desktop')
        self.assertEqual(specs[1]['flatpak'], ['com.discordapp.Discord'])

    def test_custom_app_and_steps(self):
        spec = appslib.normalize({'id': 'my-tool', 'apt': ['htop'], 'users': ['ben'], 'setup': [
            {'run': ['/usr/bin/touch', '/tmp/x']}, {'run': ['git', 'config', '--global', 'user.name', 'B'], 'as': 'user',
                                                    'when': 'always', 'timeout': 30}]}, USERS)
        self.assertEqual(spec['setup'][0], {'run': ['/usr/bin/touch', '/tmp/x'], 'as': 'root', 'when': 'change', 'timeout': 600})
        self.assertEqual(spec['users'], ['ben'])

    def test_rejects(self):
        bad = {
            'unknown key': {'id': 'x-app', 'shell': 'rm -rf /'},
            'catalog app cannot add packages': {'id': 'discord', 'apt': ['htop']},
            'shell string step': {'id': 'x-app', 'setup': [{'run': 'echo hi'}]},
            'relative path command': {'id': 'x-app', 'setup': [{'run': ['bin/tool']}]},
            'bad step key': {'id': 'x-app', 'setup': [{'run': ['true'], 'sudo': True}]},
            'bad as': {'id': 'x-app', 'setup': [{'run': ['true'], 'as': 'wsadmin'}]},
            'timeout too long': {'id': 'x-app', 'setup': [{'run': ['true'], 'timeout': 99999}]},
            'user not on this workstation': {'id': 'x-app', 'users': ['mallory']},
            'bad apt name': {'id': 'x-app', 'apt': ['a b']},
            'http deb': {'id': 'x-app', 'deb': {'url': 'http://example.org/a.deb', 'sha256': '0' * 64, 'package': 'a'}},
            'deb without checksum': {'id': 'x-app', 'deb': {'url': 'https://example.org/a.deb', 'package': 'abc'}},
            'repo key without checksum': {'id': 'x-app', 'apt': ['abc'], 'apt_repo': {
                'name': 'r', 'key_url': 'https://e.org/k', 'uri': 'https://e.org/', 'suite': 'stable', 'components': 'main'}},
            'options on an app without options': {'id': 'discord', 'options': {'a': 1}},
            'bookmark with javascript': {'id': 'google-chrome', 'options': {'bookmarks': [{'name': 'x', 'url': 'javascript:alert(1)'}]}},
            'bookmark with two kinds': {'id': 'google-chrome', 'options': {'bookmarks': [{'name': 'x', 'url': 'https://a.org', 'children': []}]}},
            'policy that overrides bookmarks': {'id': 'google-chrome', 'options': {'policies': {'ManagedBookmarks': []}}},
            'memory too small': {'id': 'minecraft', 'options': {'memory_mib': 10}},
            'bad id': {'id': 'Bad Id'},
        }
        for name, entry in bad.items():
            with self.subTest(name), self.assertRaises(appslib.Invalid):
                appslib.normalize(entry, USERS)

    def test_duplicate_ids_rejected(self):
        with self.assertRaises(appslib.Invalid):
            appslib.validate([{'id': 'discord'}, {'id': 'discord'}], USERS)

    def test_chrome_policy_merges_dynamic_list(self):
        options = appslib.normalize(CHROME, USERS)['options']
        dyn = {'opstend-apps': [{'name': 'Identity', 'url': 'https://auth.grethel.org'}]}
        policy = appslib.chrome_policy(options, dyn)
        self.assertTrue(policy['BookmarkBarEnabled'])
        managed = policy['ManagedBookmarks']
        self.assertEqual(managed[0], {'toplevel_name': 'Grethel'})
        self.assertEqual(managed[2], {'name': 'OpsTend Apps', 'children': dyn['opstend-apps']})
        self.assertEqual(managed[3], {'name': 'Potabo', 'children': []})
        self.assertEqual(appslib.chrome_policy(options, {})['ManagedBookmarks'][2]['children'], [])


document = test_guest.document


class AppsOnTheGuest(test_guest.ProvisionDryRun):
    def doc(self, apps=None):
        return document(apps=[CHROME, {'id': 'discord'}, {'id': 'minecraft', 'users': ['ben'], 'options': {'memory_mib': 8192}},
                              {'id': 'my-tool', 'apt': ['htop'], 'setup': [
                                  {'run': ['/usr/local/bin/root-setup']},
                                  {'run': ['tool-init', '--quiet'], 'as': 'user'}]}] if apps is None else apps)

    def test_installs_and_sets_up(self):
        self.run_provision(self.doc())
        argv = [c['argv'] for c in self.commands()]
        install = next(a for a in argv if a[:2] == ['apt-get', 'install'] and 'xfce4' in a)
        self.assertIn('google-chrome-stable', install)
        self.assertIn('htop', install)
        self.assertIn('flatpak', install)
        flat = next(a for a in argv if a[:2] == ['flatpak', 'install'])
        self.assertIn('com.discordapp.Discord', flat)
        self.assertIn('org.prismlauncher.PrismLauncher', flat)
        self.assertLess(argv.index(['apt-get', 'update', '-q']), argv.index(install))
        sources = self.read('/etc/apt/sources.list.d/ws-google-chrome.list')
        self.assertIn('signed-by=/usr/share/keyrings/ws-google-chrome.asc', sources)
        self.assertIn(['download', 'https://dl.google.com/linux/linux_signing_key.pub',
                       '/usr/share/keyrings/ws-google-chrome.asc'], argv)
        policy = json.loads(self.read('/etc/opt/chrome/policies/managed/workstation.json'))
        self.assertTrue(policy['BookmarkBarEnabled'])
        self.assertEqual(policy['ManagedBookmarks'][0], {'toplevel_name': 'Grethel'})
        self.assertEqual(policy['ManagedBookmarks'][2]['children'], [])
        # setup steps: root once, per-user for every user of the app, in the order of the document
        self.assertIn(['/usr/local/bin/root-setup'], argv)
        for user in USERS:
            self.assertIn(['runuser', '-u', user, '--', 'env', f'HOME=/home/{user}', 'WS_APP=my-tool', f'WS_USER={user}',
                           'tool-init', '--quiet'], argv)
        self.assertLess(argv.index(['/usr/local/bin/root-setup']),
                        next(i for i, a in enumerate(argv) if 'tool-init' in a))
        # the Chrome default-browser step runs for each user
        self.assertEqual(sum('xdg-settings' in a for a in argv), 3)
        self.assertEqual(sum(any('First Run' in x for x in a) for a in argv), 3)

    def test_prism_defaults_only_for_its_users(self):
        self.run_provision(self.doc())
        cfg = self.read('/home/ben/.var/app/org.prismlauncher.PrismLauncher/data/PrismLauncher/prismlauncher.cfg')
        self.assertIn('MaxMemAlloc=8192', cfg)
        self.assertIn('AutomaticJavaDownload=true', cfg)
        self.assertFalse(self.exists('/home/anna/.var/app/org.prismlauncher.PrismLauncher/data/PrismLauncher/prismlauncher.cfg'))

    def test_prism_config_keeps_other_settings(self):
        import provision
        out = provision.ini_set('[General]\nLanguage=de\nMaxMemAlloc=1\n[Other]\nMaxMemAlloc=5\n', 'General',
                                {'MaxMemAlloc': '8192', 'MinMemAlloc': '1024'})
        self.assertEqual(out, '[General]\nLanguage=de\nMaxMemAlloc=8192\nMinMemAlloc=1024\n[Other]\nMaxMemAlloc=5\n')

    def test_second_apply_changes_nothing_and_skips_change_steps(self):
        doc = self.doc()
        self.run_provision(doc)
        first = self.snapshot()
        self.log.unlink()
        self.run_provision(doc)
        self.assertEqual(self.snapshot(), first)
        argv = [c['argv'] for c in self.commands()]
        self.assertNotIn(['/usr/local/bin/root-setup'], argv)
        self.assertFalse(any('xdg-settings' in a for a in argv))

    def test_always_steps_and_changed_definition_run_again(self):
        always = [{'id': 'my-tool', 'setup': [{'run': ['refresh'], 'when': 'always'}, {'run': ['once']}]}]
        self.run_provision(self.doc(always))
        self.log.unlink()
        self.run_provision(self.doc(always))
        argv = [c['argv'] for c in self.commands()]
        self.assertIn(['refresh'], argv)
        self.assertNotIn(['once'], argv)
        changed = [{'id': 'my-tool', 'setup': [{'run': ['refresh'], 'when': 'always'}, {'run': ['once', '--v2']}]}]
        self.log.unlink()
        self.run_provision(self.doc(changed))
        self.assertIn(['once', '--v2'], [c['argv'] for c in self.commands()])

    def test_invalid_apps_are_refused_before_anything_runs(self):
        import os
        import subprocess
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        proc = subprocess.run([sys.executable, str(ROOT / 'guest/provision.py'), 'apply'], capture_output=True, text=True, env=env,
                              input=json.dumps(document(apps=[{'id': 'x-app', 'setup': [{'run': 'rm -rf /'}]}])))
        self.assertEqual(proc.returncode, 2)
        self.assertIn('invalid input', proc.stdout)
        self.assertFalse(self.log.exists())

    def test_browser_sessions_get_a_runtime_dir_for_flatpak(self):
        self.run_provision(document())
        self.assertIn('XDG_RUNTIME_DIR="/run/user/$(id -u)"', self.read('/home/ben/.vnc/xstartup'))
        argv = [c['argv'] for c in self.commands()]
        self.assertIn(['loginctl', 'enable-linger', 'ben'], argv)

    def test_dynamic_list_rewrites_the_policy(self):
        self.run_provision(self.doc())
        items = [{'name': 'Identity', 'url': 'https://auth.grethel.org'}, {'name': 'OpsTend', 'url': 'https://opstend.grethel.org'}]
        out = self.run_provision(items, 'dynamic', 'opstend-apps')
        self.assertEqual(out, {'list': 'opstend-apps', 'entries': 2, 'changed': True})
        policy = json.loads(self.read('/etc/opt/chrome/policies/managed/workstation.json'))
        self.assertEqual(policy['ManagedBookmarks'][2]['children'], items)
        self.assertFalse(self.run_provision(items, 'dynamic', 'opstend-apps')['changed'])
        self.run_provision(self.doc())  # an apply keeps the stored list
        policy = json.loads(self.read('/etc/opt/chrome/policies/managed/workstation.json'))
        self.assertEqual(policy['ManagedBookmarks'][2]['children'], items)

    def test_dynamic_list_rejects_script_urls(self):
        import os
        import subprocess
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1')
        proc = subprocess.run([sys.executable, str(ROOT / 'guest/provision.py'), 'dynamic', 'opstend-apps'], capture_output=True,
                              text=True, env=env, input=json.dumps([{'name': 'x', 'url': 'javascript:alert(1)'}]))
        self.assertEqual(proc.returncode, 2)

SHA = 'ab' * 32
INSTANCE = {'name': 'Eternity Craft', 'minecraft': '26.4', 'loader': 'fabric', 'loader_version': '0.20.1',
            'server': 'eternitycraft.de', 'shader': 'Pack.zip',
            'mods': [{'url': 'https://cdn.modrinth.com/data/x/versions/y/sodium%2B1.jar', 'sha256': SHA},
                     {'path': '/usr/local/share/workstation/files/club.jar', 'sha256': 'cd' * 32}],
            'shaderpacks': [{'url': 'https://cdn.modrinth.com/data/x/versions/y/Pack.zip', 'sha256': 'ef' * 32}]}


class MinecraftInstances(test_guest.ProvisionDryRun):
    def doc(self, inst=INSTANCE):
        users = [{'name': 'anna', 'password': 'pw-anna-123', 'console': True, 'browser': False},
                 {'name': 'ben', 'password': 'pw-ben-456', 'console': False, 'browser': True}]
        return document(users=users, apps=[{'id': 'minecraft', 'users': ['ben'], 'options': {'instances': [inst]}}])

    def test_instance_files_and_mods(self):
        self.run_provision(self.doc())
        base = '/home/ben/.var/app/org.prismlauncher.PrismLauncher/data/PrismLauncher/instances/eternity-craft'
        cfg = self.read(f'{base}/instance.cfg')
        self.assertIn('JoinServerOnLaunchAddress=eternitycraft.de', cfg)
        self.assertIn('name=Eternity Craft', cfg)
        pack = json.loads(self.read(f'{base}/mmc-pack.json'))
        self.assertEqual([c['uid'] for c in pack['components']],
                         ['net.minecraft', 'net.fabricmc.intermediary', 'net.fabricmc.fabric-loader'])
        self.assertEqual(pack['components'][2]['version'], '0.20.1')
        self.assertEqual(self.read(f'{base}/minecraft/config/iris.properties'), 'enableShaders=true\nshaderPack=Pack.zip\n')
        argv = [c['argv'] for c in self.commands()]
        self.assertIn(['download', INSTANCE['mods'][0]['url'], f'/var/cache/workstation/files/{SHA}'], argv)
        self.assertIn(['runuser', '-u', 'ben', '--', 'install', '-D', '-m', '0644', f'/var/cache/workstation/files/{SHA}',
                       f'{base}/minecraft/mods/sodium+1.jar'], argv)
        self.assertIn(['runuser', '-u', 'ben', '--', 'install', '-D', '-m', '0644', '/usr/local/share/workstation/files/club.jar',
                       f'{base}/minecraft/mods/club.jar'], argv)
        self.assertFalse(self.exists('/home/anna/.var/app/org.prismlauncher.PrismLauncher/data/PrismLauncher/instances'))

    def test_existing_instance_keeps_its_settings(self):
        self.run_provision(self.doc())
        cfg = '/home/ben/.var/app/org.prismlauncher.PrismLauncher/data/PrismLauncher/instances/eternity-craft/instance.cfg'
        (self.root / cfg.lstrip('/')).write_text('[General]\nname=Mine\n')
        self.run_provision(self.doc())
        self.assertEqual(self.read(cfg), '[General]\nname=Mine\n')

    def test_rejects_bad_instances(self):
        bad = {
            'mod without checksum': dict(INSTANCE, mods=[{'url': 'https://e.org/a.jar'}]),
            'mod from outside the files dir': dict(INSTANCE, mods=[{'path': '/etc/passwd', 'sha256': SHA}]),
            'path traversal': dict(INSTANCE, mods=[{'path': '/usr/local/share/workstation/files/../../x.jar', 'sha256': SHA}]),
            'http mod': dict(INSTANCE, mods=[{'url': 'http://e.org/a.jar', 'sha256': SHA}]),
            'not a jar': dict(INSTANCE, mods=[{'url': 'https://e.org/a.sh', 'sha256': SHA}]),
            'shader not in packs': dict(INSTANCE, shader='Other.zip'),
            'unknown loader': dict(INSTANCE, loader='forge'),
            'bad server': dict(INSTANCE, server='a b;c'),
        }
        for name, inst in bad.items():
            with self.subTest(name), self.assertRaises(appslib.Invalid):
                appslib.normalize({'id': 'minecraft', 'options': {'instances': [inst]}}, ['ben'])


class Dock(test_guest.ProvisionDryRun):
    def test_dock_launchers_and_store(self):
        home = self.root / 'home/ben/.config/xfce4'
        home.mkdir(parents=True)
        self.run_provision(document(apps=[{'id': 'google-chrome'}, {'id': 'discord', 'dock': False}, {'id': 'vscode'},
                                          {'id': 'app-store'}]))
        argv = [c['argv'] for c in self.commands()]
        dock = [a for a in argv if 'dock.py' in ' '.join(a) and a[:3] == ['runuser', '-u', 'ben']]
        self.assertEqual(len(dock), 1)
        self.assertEqual(dock[0][-3:], ['google-chrome.desktop', 'com.visualstudio.code.desktop', 'org.gnome.Software.desktop'])
        self.assertIn('gnome-software', next(a for a in argv if a[:2] == ['apt-get', 'install'] and 'xfce4' in a))
        self.assertIn(['flatpak', 'remote-add', '--system', '--if-not-exists', 'flathub', '/var/cache/workstation/flathub.flatpakrepo'], argv)
        self.assertTrue(self.exists('/usr/local/lib/workstation/dock.py'))


class AppsConfig(unittest.TestCase):
    def config(self, apps=None, sources=None):
        data = copy.deepcopy(EXAMPLE)
        data['workstations'][0]['apps'] = [CHROME] if apps is None else apps
        if sources is not None:
            data['bookmark_sources'] = sources
        return data

    SOURCE = {'opstend-apps': {'kind': 'opstend-publications', 'url': 'https://10.10.1.3:8443', 'username': 'reader',
                               'tls_fingerprint': 'AA:' * 31 + 'AA', 'password': {'ref': 'file:/tmp/pw'}}}

    def test_apps_and_sources_load(self):
        data = self.config(sources=self.SOURCE)
        data['workstations'][0]['users'] = [{'name': 'anna', 'password': {'ref': 'file:/tmp/p'}, 'console': True}]
        cfg = load_dict(data)
        self.assertEqual(cfg.workstations[0].apps[0]['id'], 'google-chrome')
        self.assertEqual(cfg.bookmark_sources['opstend-apps'].username, 'reader')
        self.assertNotIn('hunter2', repr(cfg.bookmark_sources['opstend-apps']))

    def test_unknown_source_is_refused(self):
        with self.assertRaises(ConfigError) as ctx:
            load_dict(self.config())
        self.assertIn('opstend-apps', str(ctx.exception))

    def test_bad_app_is_refused(self):
        with self.assertRaises(ConfigError):
            load_dict(self.config([{'id': 'x-app', 'setup': [{'run': 'echo'}]}]))

    def test_source_needs_pinned_certificate_and_https(self):
        for key, value in (('url', 'http://10.10.1.3:8443'), ('tls_fingerprint', 'nope')):
            src = copy.deepcopy(self.SOURCE)
            src['opstend-apps'][key] = value
            with self.subTest(key), self.assertRaises(ConfigError):
                load_dict(self.config(sources=src))


class OpstendList(unittest.TestCase):
    def test_live_http_publications_only_sorted(self):
        pubs = [{'workload_name': 'Zeta', 'url': 'https://z.example.org', 'state': 'live', 'protocol': 'http'},
                {'workload_name': 'Alpha', 'url': 'https://a.example.org', 'state': 'live', 'protocol': 'http'},
                {'workload_name': 'Down', 'url': 'https://d.example.org', 'state': 'pending', 'protocol': 'http'},
                {'workload_name': 'Ssh', 'url': 'https://s.example.org', 'state': 'live', 'protocol': 'tcp'},
                {'hostname': 'h.example.org', 'url': 'https://h.example.org', 'state': 'live'},
                {'workload_name': 'host-linux:cn-0001', 'hostname': 'i.example.org', 'url': 'https://i.example.org', 'state': 'live'},
                {'workload_name': 'Dup', 'url': 'https://a.example.org', 'state': 'live', 'protocol': 'http'}]
        src = BookmarkSource('https://10.10.1.3:8443', 'AA', 'reader', SecretRef('env', 'X'))
        calls = []

        def fake(opener, s, method, path, body=None, csrf=None):
            calls.append((method, path, body))
            return pubs if path == '/api/publications' else {'csrf': 'tok'}
        with mock.patch.object(opstend, '_opener'), mock.patch.object(opstend, '_call', fake), \
                mock.patch.dict('os.environ', {'X': 'secret-pw'}):
            out = opstend.apps_list(src)
        self.assertEqual([e['name'] for e in out], ['Alpha', 'h.example.org', 'i.example.org', 'Zeta'])
        self.assertEqual(calls[1], ('POST', '/api/session', {'username': 'reader', 'password': 'secret-pw'}))


if __name__ == '__main__':
    unittest.main()
