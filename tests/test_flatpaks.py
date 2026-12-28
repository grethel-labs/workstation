"""Flatpak programs a person installed for themselves: which settings may be kept, and installing again."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'guest'))

import flatpaks  # noqa: E402

CONFIG = '''[core]
repo_version=1
mode=bare-user-only
min-free-space-size=500MB

[remote "flathub"]
url=https://dl.flathub.org/repo/
xa.title=Flathub
gpg-verify=true
gpg-verify-summary=true
xa.comment=Central repository of Flatpak applications
xa.description=Central repository of Flatpak applications
xa.icon=https://dl.flathub.org/repo/logo.svg
xa.homepage=https://flathub.org/
url-is-set=true
'''
REF, OLD, NEW = 'app/org.x.Y/x86_64/stable', 'a' * 64, 'b' * 64


class Settings(unittest.TestCase):
    def test_what_flatpak_writes_for_flathub_is_harmless(self):
        self.assertIsNone(flatpaks.unsafe(CONFIG))

    def test_an_address_with_a_secret_in_it(self):
        for url in ('https://me:pw@host/repo', 'https://host/repo?token=x', 'https://token@host/repo'):
            self.assertEqual(flatpaks.unsafe(CONFIG.replace('https://dl.flathub.org/repo/\n', url + '\n', 1)),
                             flatpaks.SECRET_ADDRESS, url)
        self.assertEqual(flatpaks.unsafe(CONFIG.replace('logo.svg', 'logo.svg?key=x')), flatpaks.SECRET_ADDRESS)

    def test_only_what_is_known_to_be_harmless_passes(self):
        for more in ('proxy=http://p:1\n', 'http-headers=Authorization\n', 'xa.authenticator-name=org.x\n',
                     'tls-client-key-path=/k\n', 'something-new=1\n', 'url=https://twice/\n'):
            self.assertEqual(flatpaks.unsafe(CONFIG + more), flatpaks.UNKNOWN_ENTRY, more)
        self.assertEqual(flatpaks.unsafe(CONFIG + '[other]\nx=1\n'), flatpaks.UNKNOWN_ENTRY)
        self.assertEqual(flatpaks.unsafe('not a config'), flatpaks.UNREADABLE)

    def test_a_remote_without_signature_check_is_not_installed_from(self):
        self.assertEqual(flatpaks.verified(CONFIG), {'flathub'})
        self.assertEqual(flatpaks.verified(CONFIG.replace('gpg-verify=true\n', 'gpg-verify=false\n')), set())


class Fake:
    """flatpak: what is installed, and the calls made."""

    def __init__(self, installed=None, fail=(), store=None, empty=False):
        self.installed, self.fail, self.calls = dict(installed or {}), fail, []
        self.store, self.empty = store, empty  # empty: success is claimed and nothing is there

    def __call__(self, argv):
        self.calls.append(argv[1:])
        ref = argv[-1]
        if argv[1] == 'info':
            return (0, self.installed[ref] + '\n') if ref in self.installed else (1, '')
        if argv[1] == 'install':
            if 'install' in self.fail:
                return 1, ''
            self.installed[ref] = NEW
            if not self.empty:
                deploy = f'{self.store}/{ref}/active'
                os.makedirs(deploy, exist_ok=True)
                Path(f'{deploy}/metadata').write_text('x')
        if argv[1] == 'update':
            if 'update' in self.fail:
                return 1, ''
            self.installed[ref] = next(a for a in argv if a.startswith('--commit=')).split('=')[1]
        return 0, ''


class Reinstall(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name
        self.store = f'{self.home}/.local/share/flatpak'
        self.put('.local/share/flatpak/repo/config', CONFIG)
        self.put('.var/app/org.x.Y/data/keep', 'mine')

    def put(self, rel, content=''):
        path = f'{self.home}/{rel}'
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).write_text(content)

    def skeleton(self):
        """What a restore leaves of the store: folders and links, no files."""
        deploy = f'{self.store}/app/org.x.Y/x86_64/stable'
        os.makedirs(f'{deploy}/{OLD}/files')
        os.symlink(OLD, f'{deploy}/active')
        os.makedirs(f'{self.store}/repo/objects/ab')
        os.symlink('nowhere', f'{self.store}/repo/objects/ab/c.file')

    def run_it(self, fake, programs=((REF, 'flathub', OLD),)):
        fake.store = self.store
        return flatpaks.reinstall(self.home, [list(x) for x in programs], run=fake)

    def test_the_leftovers_go_and_the_recorded_version_is_installed(self):
        self.skeleton()
        fake = Fake()
        out = self.run_it(fake)
        self.assertEqual((out['installed'], out['newer'], out['failed']), ([REF], [], []))
        self.assertFalse(os.path.lexists(f'{self.store}/app/org.x.Y/x86_64/stable/{OLD}'))
        self.assertEqual(os.listdir(f'{self.store}/repo/objects'), [])
        self.assertTrue(os.path.isdir(f'{self.store}/repo/refs/remotes'))
        self.assertEqual(Path(f'{self.store}/repo/config').read_text(), CONFIG)
        self.assertEqual(Path(f'{self.home}/.var/app/org.x.Y/data/keep').read_text(), 'mine')
        self.assertEqual(fake.installed[REF], OLD)

    def test_a_working_installation_is_never_removed_or_changed(self):
        self.put(f'.local/share/flatpak/{REF}/active/metadata', 'x')
        self.put('.local/share/flatpak/repo/objects/ab/kept.file', 'x')
        fake = Fake({REF: NEW})
        out = self.run_it(fake)
        self.assertEqual((out['there'], out['installed'], fake.calls), (1, [], []))
        self.assertTrue(os.path.exists(f'{self.store}/repo/objects/ab/kept.file'))

    def installed(self, ref=REF, commit=NEW):
        """A program as flatpak lays it out, with the links it makes beside the folders."""
        kind, name, arch, branch = ref.split('/')
        self.put(f'.local/share/flatpak/{ref}/{commit}/metadata', 'x')
        self.put(f'.local/share/flatpak/{ref}/{commit}/files/bin', 'x')
        os.symlink(commit, f'{self.store}/{ref}/active')
        os.symlink(f'{arch}/{branch}', f'{self.store}/{kind}/{name}/current')

    def test_the_link_to_the_current_branch_is_never_taken_for_a_leftover(self):
        self.installed()
        self.installed('app/org.z.Z/x86_64/stable')
        before = sorted((folder, sorted(dirs), sorted(files)) for folder, dirs, files in os.walk(self.store))
        out = self.run_it(Fake())
        self.assertEqual((out['there'], out['installed']), (1, []))
        self.assertEqual(sorted((f, sorted(d), sorted(n)) for f, d, n in os.walk(self.store)), before)

    def test_nothing_reached_through_a_link_is_removed(self):
        self.installed('app/org.z.Z/x86_64/stable')
        os.makedirs(f'{self.home}/precious/x86_64/stable')
        os.symlink(f'{self.home}/precious', f'{self.store}/app/org.linked')
        self.run_it(Fake())
        self.assertTrue(os.path.isdir(f'{self.home}/precious/x86_64/stable'))

    def test_nothing_that_holds_a_file_is_ever_removed(self):
        for rel in ('app/org.half/x86_64/stable/c/files/data', 'repo/objects/ab/object.file'):
            self.put(f'.local/share/flatpak/{rel}', 'x')
            self.run_it(Fake())
            self.assertTrue(os.path.isfile(f'{self.store}/{rel}'), rel)
            __import__('shutil').rmtree(self.store)
            self.put('.local/share/flatpak/repo/config', CONFIG)

    def test_a_store_with_linked_folders_is_left_alone(self):
        os.makedirs(f'{self.home}/elsewhere')
        os.symlink(f'{self.home}/elsewhere', f'{self.store}/app')
        fake = Fake()
        self.assertEqual(self.run_it(fake)['failed'], [[REF, flatpaks.SETTINGS]])
        self.assertEqual((fake.calls, os.path.islink(f'{self.store}/app')), ([], True))

    def test_beside_something_installed_only_the_empty_leftovers_go(self):
        self.skeleton()
        self.put('.local/share/flatpak/app/org.z.Z/x86_64/stable/active/metadata', 'x')
        out = self.run_it(Fake())
        self.assertEqual(out['installed'], [REF])
        self.assertTrue(os.path.exists(f'{self.store}/app/org.z.Z/x86_64/stable/active/metadata'))
        self.assertFalse(os.path.exists(f'{self.store}/app/org.x.Y/x86_64/stable/{OLD}'))

    def test_success_without_program_files_is_a_failure(self):
        out = self.run_it(Fake(empty=True))
        self.assertEqual((out['installed'], out['failed']), ([], [[REF, flatpaks.FAILED]]))

    def test_a_vanished_version_keeps_the_newest_and_says_so(self):
        out = self.run_it(Fake(fail=('update',)))
        self.assertEqual((out['installed'], out['newer'], out['failed']), ([REF], [REF], []))

    def test_what_cannot_be_installed_is_named(self):
        out = self.run_it(Fake(fail=('install',)))
        self.assertEqual(out['failed'], [[REF, flatpaks.FAILED]])

    def test_unsafe_settings_another_remote_or_a_linked_store_install_nothing(self):
        fake = Fake()
        out = self.run_it(fake, programs=[(REF, 'elsewhere', OLD)])
        self.assertEqual(out['failed'], [[REF, flatpaks.SETTINGS]])
        self.put('.local/share/flatpak/repo/config', CONFIG + 'proxy=x\n')
        self.assertEqual(self.run_it(fake)['failed'], [[REF, flatpaks.SETTINGS]])
        os.rename(self.store, f'{self.home}/real')
        os.symlink(f'{self.home}/real', self.store)
        self.put('real/repo/config', CONFIG)
        self.assertEqual(self.run_it(fake)['failed'], [[REF, flatpaks.SETTINGS]])
        self.assertEqual(fake.calls, [])

    def test_a_name_that_is_no_program_is_refused(self):
        fake = Fake()
        out = self.run_it(fake, programs=[('--system', 'flathub', OLD), ('runtime/a/b/c', 'flathub', OLD)])
        self.assertEqual([w for _, w in out['failed']], [flatpaks.SETTINGS] * 2)
        self.assertEqual(fake.calls, [])


if __name__ == '__main__':
    unittest.main()
