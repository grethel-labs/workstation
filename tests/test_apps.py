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
        self.assertEqual({k: out[k] for k in ('list', 'entries', 'changed')}, {'list': 'opstend-apps', 'entries': 2, 'changed': True})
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


POTABO = {'name': 'potabo', 'title': 'Potabo', 'users': ['carl'], 'bookmarks': [
    {'name': 'Wiki', 'url': 'https://wiki.potabo.de/'}, {'name': 'GitLab', 'children': [{'name': 'Boards', 'url': 'https://g.potabo.de/b'}]}]}
TEAM = {'name': 'team', 'groups': ['crew'], 'bookmarks': [{'name': 'Docs', 'url': 'https://docs.example.org'}]}
WITH_SETS = {'id': 'google-chrome', 'options': {'toplevel_name': 'Grethel', 'bookmarks': [{'name': 'GitHub', 'url': 'https://github.com'}],
                                               'sets': [POTABO, TEAM], 'groups': {'crew': ['anna', 'ben']}}}


class BookmarkSets(unittest.TestCase):
    def test_validation(self):
        spec = appslib.normalize(WITH_SETS, USERS)
        self.assertEqual([s['name'] for s in spec['options']['sets']], ['potabo', 'team'])
        self.assertEqual(spec['options']['sets'][0]['title'], 'Potabo')
        self.assertEqual(spec['options']['sets'][1]['title'], 'Team')
        bad = {
            'set for nobody': {'sets': [{'name': 'x-set', 'bookmarks': []}]},
            'unknown user': {'sets': [{**POTABO, 'users': ['mallory']}]},
            'script url': {'sets': [{**POTABO, 'bookmarks': [{'name': 'x', 'url': 'javascript:1'}]}]},
            'duplicate name': {'sets': [POTABO, POTABO]},
            'bad key': {'sets': [{**POTABO, 'shell': 'x'}]},
            'bad group': {'sets': [{**POTABO, 'groups': ['a b']}]},
            'groups not lists': {'groups': {'crew': 'anna'}},
        }
        for name, options in bad.items():
            with self.subTest(name), self.assertRaises(appslib.Invalid):
                appslib.normalize({'id': 'google-chrome', 'options': options}, USERS)

    def test_sets_for_user_by_name_and_group(self):
        opts = appslib.normalize(WITH_SETS, USERS)['options']
        members = {'crew': ['anna', 'ben']}
        self.assertEqual([s['name'] for s in appslib.sets_for_user(opts, 'carl', members)], ['potabo'])
        self.assertEqual([s['name'] for s in appslib.sets_for_user(opts, 'anna', members)], ['team'])
        self.assertEqual(appslib.sets_for_user(opts, 'ben', {}), [])

    def test_sets_are_not_in_the_machine_wide_policy(self):
        policy = appslib.chrome_policy(appslib.normalize(WITH_SETS, USERS)['options'], {})
        self.assertNotIn('Potabo', json.dumps(policy))
        self.assertNotIn('docs.example.org', json.dumps(policy))

    def test_merge_creates_replaces_and_keeps_the_rest(self):
        opts = appslib.normalize(WITH_SETS, USERS)['options']
        wanted = [opts['sets'][0]]
        fresh = appslib.merge_profile_bookmarks(None, wanted, {})
        bar = fresh['roots']['bookmark_bar']['children']
        self.assertEqual([c['name'] for c in bar], ['Potabo'])
        self.assertEqual(bar[0]['meta_info'], {'ws_set': 'potabo'})
        self.assertEqual(bar[0]['children'][1]['children'][0]['url'], 'https://g.potabo.de/b')
        ids = [int(n['id']) for n in self._all(fresh)]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIsNone(appslib.merge_profile_bookmarks(fresh, wanted, {}))  # nothing changed, nothing to write
        # the user's own bookmarks stay; a changed set replaces only the marked folder
        fresh['checksum'] = 'abc'
        fresh['roots']['bookmark_bar']['children'].append({'id': '999', 'name': 'Mine', 'type': 'url', 'url': 'https://mine.example'})
        changed = appslib.merge_profile_bookmarks(fresh, [{**wanted[0], 'bookmarks': [{'name': 'Wiki', 'url': 'https://w.example'}]}], {})
        names = [c['name'] for c in changed['roots']['bookmark_bar']['children']]
        self.assertEqual(sorted(names), ['Mine', 'Potabo'])
        self.assertNotIn('checksum', changed)
        self.assertEqual(len(self._all(changed)), len({n['id'] for n in self._all(changed)}))
        # a removed set takes its folder along, the user's bookmarks stay
        gone = appslib.merge_profile_bookmarks(changed, [], {})
        self.assertEqual([c['name'] for c in gone['roots']['bookmark_bar']['children']], ['Mine'])
        self.assertIsNone(appslib.merge_profile_bookmarks(gone, [], {}))

    def _all(self, doc):
        out = []
        def walk(n):
            out.append(n)
            for c in n.get('children', []):
                walk(c)
        for r in doc['roots'].values():
            walk(r)
        return out


class BitwardenExtension(unittest.TestCase):
    def policy(self, **options):
        spec = appslib.normalize({'id': 'google-chrome', 'options': options}, USERS)
        return appslib.chrome_policy(spec['options'], {})

    def test_forced_with_the_server_preset(self):
        policy = self.policy(bitwarden_server='https://vault.example.org/')
        self.assertEqual(policy['ExtensionInstallForcelist'],
                         [f'{appslib.BITWARDEN_ID};https://clients2.google.com/service/update2/crx'])
        self.assertEqual(policy['3rdparty']['extensions'][appslib.BITWARDEN_ID],
                         {'environment': {'base': 'https://vault.example.org'}})

    def test_keeps_other_extensions_and_third_party_policies(self):
        policy = self.policy(bitwarden_server='https://vault.example.org', policies={
            'ExtensionInstallForcelist': ['abc;https://example.org/u'], '3rdparty': {'extensions': {'xyz': {'a': 1}}}})
        self.assertEqual(policy['ExtensionInstallForcelist'][0], 'abc;https://example.org/u')
        self.assertEqual(len(policy['ExtensionInstallForcelist']), 2)
        self.assertEqual(policy['3rdparty']['extensions']['xyz'], {'a': 1})
        self.assertIn(appslib.BITWARDEN_ID, policy['3rdparty']['extensions'])

    def test_without_the_option_nothing_is_forced(self):
        policy = self.policy()
        self.assertNotIn('ExtensionInstallForcelist', policy)
        self.assertNotIn('3rdparty', policy)

    def test_server_must_be_https(self):
        for bad in ('http://vault.example.org', 'vault.example.org', 'https://u:p@vault.example.org', 5):
            with self.subTest(bad), self.assertRaises(appslib.Invalid):
                self.policy(bitwarden_server=bad)


class BookmarkSetsOnTheGuest(test_guest.ProvisionDryRun):
    def doc(self):
        return document(apps=[WITH_SETS])

    def bookmarks(self, user):
        path = self.root / 'home' / user / '.config/google-chrome/Default/Bookmarks'
        return json.loads(path.read_text()) if path.exists() else None

    def folders(self, user):
        doc = self.bookmarks(user)
        return sorted(c['name'] for c in doc['roots']['bookmark_bar']['children']) if doc else None

    def test_each_user_gets_only_their_sets(self):
        self.run_provision(self.doc())
        self.assertEqual(self.folders('carl'), ['Potabo'])
        self.assertEqual(self.folders('anna'), ['Team'])
        self.assertEqual(self.folders('ben'), ['Team'])
        policy = json.loads(self.read('/etc/opt/chrome/policies/managed/workstation.json'))
        self.assertNotIn('Potabo', json.dumps(policy))
        mode = (self.root / 'home/carl/.config/google-chrome/Default/Bookmarks').stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_open_chrome_is_not_touched_until_closed(self):
        import os
        os.environ['WS_GUEST_CHROME_RUNNING'] = 'carl'
        try:
            self.run_provision(self.doc())
        finally:
            del os.environ['WS_GUEST_CHROME_RUNNING']
        self.assertIsNone(self.bookmarks('carl'))
        self.assertEqual(self.folders('anna'), ['Team'])
        self.run_provision(self.doc())  # Chrome closed: the next run (or refresh) writes it
        self.assertEqual(self.folders('carl'), ['Potabo'])

    def test_refresh_fills_a_dynamic_folder_inside_a_set(self):
        dyn = {'id': 'google-chrome', 'options': {'sets': [{'name': 'apps', 'users': ['carl'], 'bookmarks': [
            {'name': 'Apps', 'source': 'opstend-apps'}]}]}}
        self.run_provision(document(apps=[dyn]))
        out = self.run_provision([{'name': 'Id', 'url': 'https://auth.grethel.org'}], 'dynamic', 'opstend-apps')
        self.assertEqual(out['profiles']['carl'], 'written')
        bar = self.bookmarks('carl')['roots']['bookmark_bar']['children'][0]
        self.assertEqual(bar['children'][0]['children'][0]['url'], 'https://auth.grethel.org')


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
        data['workstations'][0]['console_users'] = []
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
