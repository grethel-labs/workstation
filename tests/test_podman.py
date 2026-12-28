"""Pulling the images again that a backup left out, as the person who has the store."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'guest'))

import podman  # noqa: E402

STORE = '/library/anna/containers/storage'
DIGEST = 'sha256:' + 'e' * 64
ALPINE = [STORE, 'docker.io/library/alpine', '3', DIGEST]


class Fake:
    def __init__(self, root=STORE, present=(), fail=()):
        self.root, self.present, self.fail, self.calls = root, set(present), set(fail), []

    def __call__(self, argv):
        self.calls.append(argv)
        if argv[1] == 'info':
            return (127, '') if self.root is None else (0, self.root + '\n')
        if argv[1:3] == ['image', 'exists']:
            return (0 if argv[3] in self.present else 1), ''
        if argv[1] == 'pull':
            authfile = Path(argv[argv.index('--authfile') + 1])
            self.signed_in = authfile.read_text()
            return (125, '') if argv[-1] in self.fail else (0, 'a' * 64 + '\n')
        return 0, ''

    def did(self, verb):
        return [a for a in self.calls if a[1] == verb]


class Pull(unittest.TestCase):
    def test_an_image_is_pulled_by_its_digest_without_sign_in_and_gets_its_tag_back(self):
        run = Fake()
        out = podman.pull([ALPINE], run=run)
        self.assertEqual(out, {'pulled': ['docker.io/library/alpine:3'], 'there': 0, 'failed': []})
        self.assertEqual(run.did('pull')[0][-1], f'docker.io/library/alpine@{DIGEST}')
        self.assertEqual(run.signed_in, '{}')
        self.assertEqual(run.did('tag'), [['podman', 'tag', 'a' * 64, 'docker.io/library/alpine:3']])

    def test_for_a_person_who_is_not_signed_in_nothing_of_podman_stays_running(self):
        run = Fake()
        podman.pull([ALPINE], run=run, alone=True)
        self.assertEqual(run.calls[-1], ['podman', 'system', 'migrate'])
        run = Fake()
        podman.pull([ALPINE], run=run)
        self.assertEqual(run.did('system'), [])

    def test_an_image_that_is_there_is_left_as_it_is(self):
        run = Fake(present=['docker.io/library/alpine:3'])
        self.assertEqual(podman.pull([ALPINE], run=run), {'pulled': [], 'there': 1, 'failed': []})
        self.assertEqual(run.did('pull') + run.did('tag'), [])

    def test_an_image_known_by_digest_only_gets_no_tag(self):
        run = Fake()
        out = podman.pull([[STORE, 'quay.io/a/b', '', DIGEST]], run=run)
        self.assertEqual(out['pulled'], [f'quay.io/a/b@{DIGEST}'])
        self.assertEqual(run.did('tag'), [])

    def test_what_cannot_be_pulled_is_named_and_the_rest_goes_on(self):
        run = Fake(fail=[f'docker.io/library/alpine@{DIGEST}'])
        out = podman.pull([ALPINE, [STORE, 'ghcr.io/a/b', '1', DIGEST]], run=run)
        self.assertEqual(out['pulled'], ['ghcr.io/a/b:1'])
        self.assertEqual(out['failed'], [['docker.io/library/alpine:3', podman.FAILED]])

    def test_without_podman_or_with_another_store_nothing_is_pulled(self):
        for root, why in ((None, podman.NOT_HERE), ('/home/anna/elsewhere', podman.OTHER_STORE)):
            run = Fake(root=root)
            self.assertEqual(podman.pull([ALPINE], run=run)['failed'], [['docker.io/library/alpine:3', why]])
            self.assertEqual(run.did('pull'), [])

    def test_only_the_three_public_registries_and_well_formed_names_are_asked(self):
        run = Fake()
        bad = [[STORE, 'registry.example/a', '1', DIGEST], [STORE, 'docker.io/a', '-x', DIGEST],
               [STORE, 'docker.io/a', '1', 'sha256:short'], [STORE, '--help', '', DIGEST]]
        out = podman.pull(bad, run=run)
        self.assertEqual([why for _, why in out['failed']], [podman.REFUSED] * 4)
        self.assertEqual(run.did('pull'), [])


class Named(unittest.TestCase):
    def test_a_name_of_a_public_registry_is_split(self):
        self.assertEqual(podman.parse('docker.io/library/alpine:3'), ('docker.io/library/alpine', '3'))
        self.assertEqual(podman.parse(f'ghcr.io/a/b@{DIGEST}'), ('ghcr.io/a/b', ''))
        self.assertIsNone(podman.parse('localhost/mine:latest'))


if __name__ == '__main__':
    unittest.main()
