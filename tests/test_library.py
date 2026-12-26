import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'guest'))

from test_guest import PROVISION, document  # noqa: E402
import library  # noqa: E402


class Rules(unittest.TestCase):
    def test_empty_folders_are_pointed_at_the_library(self):
        env, podman, notes = library.settings('anna', hf=False, ollama=False, podman=None, before={})
        self.assertEqual(env, {'HF_HUB_CACHE': '/library/anna/huggingface/hub', 'OLLAMA_MODELS': '/library/anna/ollama/models'})
        self.assertNotIn('HF_HOME', env)  # the token stays in the home
        self.assertIn('graphroot = "/library/anna/containers/storage"', podman['storage.conf'])
        # volumes of containers are changing data: they stay in the home
        self.assertIn('volume_path = "/home/anna/.local/share/containers/storage/volumes"', podman['containers.conf'])

    def test_what_is_already_there_stays_and_is_said(self):
        env, podman, notes = library.settings('anna', hf=True, ollama=True, podman='data', before={})
        self.assertEqual((env, podman), ({}, {}))
        self.assertEqual(sorted(notes), ['huggingface', 'ollama', 'podman'])
        self.assertTrue(all(n.startswith('stays') for n in notes.values()))

    def test_once_pointed_it_stays_pointed(self):
        before = {'HF_HUB_CACHE': '/library/anna/huggingface/hub'}
        env, _, _ = library.settings('anna', hf=True, ollama=True, podman='ours', before=before)
        self.assertEqual(env, before)

    def test_own_podman_settings_are_left_alone(self):
        _, podman, notes = library.settings('anna', hf=False, ollama=False, podman='theirs', before={})
        self.assertEqual(podman, {})
        self.assertIn('own settings', notes['podman'])


class Guest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'root'
        self.log = Path(self.tmp.name) / 'commands.log'

    def tearDown(self):
        self.tmp.cleanup()

    def apply(self, **over):
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        p = subprocess.run([sys.executable, str(PROVISION), 'apply'], input=json.dumps(document(**over)),
                           capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout.strip().splitlines()[-1])

    def file(self, path):
        return (self.root / path).read_text()

    def test_settings_reach_shells_services_and_browser_sessions(self):
        out = self.apply(volumes=['library'])
        self.assertIn('HF_HUB_CACHE=/library/anna/huggingface/hub', self.file('etc/workstation/library/anna.env'))
        self.assertIn('/etc/workstation/library/', self.file('etc/profile.d/workstation-library.sh'))
        self.assertTrue(os.access(self.root / 'etc/systemd/user-environment-generators/60-workstation-library', os.X_OK))
        self.assertIn('EnvironmentFile=-/etc/workstation/library/%i.env',
                      self.file('etc/systemd/system/workstation-kasm@.service'))
        self.assertIn('graphroot', self.file('home/anna/.config/containers/storage.conf'))
        self.assertIn('library', out['library']['anna']['huggingface'])

    def test_data_that_is_there_is_not_hidden(self):
        (self.root / 'home/anna/.cache/huggingface/hub/models--x').mkdir(parents=True)
        (self.root / 'home/anna/.local/share/containers/storage/volumes').mkdir(parents=True)
        (self.root / 'home/anna/.ollama').mkdir(parents=True)
        (self.root / 'home/anna/.ollama/models').symlink_to('/tmp')
        out = self.apply(volumes=['library'])
        self.assertFalse((self.root / 'etc/workstation/library/anna.env').read_text().strip())
        self.assertFalse((self.root / 'home/anna/.config/containers/storage.conf').exists())
        self.assertEqual({k: v.split()[0] for k, v in out['library']['anna'].items()},
                         {'huggingface': 'stays', 'ollama': 'stays', 'podman': 'stays'})

    def test_a_second_apply_keeps_the_choice(self):
        self.apply(volumes=['library'])
        (self.root / 'home/anna/.cache/huggingface/hub/models--x').mkdir(parents=True)
        self.apply(volumes=['library'])
        self.assertIn('HF_HUB_CACHE', self.file('etc/workstation/library/anna.env'))

    def test_a_library_taken_out_of_the_configuration_keeps_working_while_its_disk_is_there(self):
        self.apply(volumes=['library'])
        # the disk is attached still (a plan never detaches); the dry run has no lsblk, the marker says it was set up
        out = self.apply()
        self.assertIn('library', out)
        self.assertIn('still attached', out['library_note'])
        self.assertIn('HF_HUB_CACHE', self.file('etc/workstation/library/anna.env'))
        self.assertIn('EnvironmentFile=-/etc/workstation/library/%i.env',
                      self.file('etc/systemd/system/workstation-kasm@.service'))

    def test_without_library_no_setting_is_written(self):
        out = self.apply()
        self.assertNotIn('library', out)
        self.assertFalse((self.root / 'etc/profile.d/workstation-library.sh').exists())
        self.assertFalse((self.root / 'etc/systemd/user-environment-generators').exists())
        self.assertNotIn('library', self.file('etc/systemd/system/workstation-kasm@.service'))


if __name__ == '__main__':
    unittest.main()
