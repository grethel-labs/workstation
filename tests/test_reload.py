"""Fetching left out files again after a restore: the person's own rights, fixed hosts, a checked file or none."""
import contextlib
import hashlib
import http.client
import io
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'guest'))

import reload  # noqa: E402

BODY = b'weights of a public model' * 100


def source(body=BODY, url='https://huggingface.co/org/net/resolve/main/m.bin', kind='huggingface'):
    return [kind, url, 'sha256', hashlib.sha256(body).hexdigest()]


class Net:
    def __init__(self, body=BODY, error=None):
        self.body, self.error, self.asked = body, error, []

    def __call__(self, kind, url):
        self.asked.append(url)
        if self.error:
            raise self.error
        return io.BytesIO(self.body)


class Fetch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.home = f'{tmp.name}/home/anna'
        os.makedirs(self.home)
        self.path = f'{self.home}/hub/blobs/m'

    def fetch(self, net=None, path=None, size=len(BODY), src=None, old=None):
        return reload.fetch({'roots': [self.home], 'files': [[path or self.path, size, src or source(), old]]},
                            get=net or Net())

    def why(self, out):
        return out['failed'][0][1]

    def left(self):
        return sorted(os.listdir(os.path.dirname(self.path)))

    def test_a_missing_file_is_fetched_checked_and_put_in_place(self):
        out = self.fetch()
        self.assertEqual((out['loaded'], out['bytes'], out['already_there'], out['failed']), (1, len(BODY), 0, []))
        self.assertEqual(Path(self.path).read_bytes(), BODY)
        self.assertEqual(self.left(), ['m'])

    def test_what_does_not_match_the_point_is_not_put_in_place(self):
        for body in (BODY[:-1] + b'x', BODY[:-1], BODY + b'x'):
            out = self.fetch(Net(body))
            self.assertEqual(self.why(out), reload.DIFFERENT, len(body))
            self.assertEqual(self.left(), [])

    def test_a_source_that_does_not_offer_it_any_more_is_named(self):
        for error, why in ((reload.Unavailable(reload.GONE), reload.GONE), (OSError('down'), reload.UNREACHABLE)):
            out = self.fetch(Net(error=error))
            self.assertEqual((out['failed'], self.left()), ([[self.path, why]], []))

    def test_what_a_killed_run_left_half_loaded_goes_with_the_next_one(self):
        class Killed(io.BytesIO):
            def read(self, n=-1):
                raise KeyboardInterrupt  # nothing below gets to tidy up, as with SIGKILL
        with mock.patch.object(reload.os, 'unlink'):  # ... and neither does the finally
            with self.assertRaises(KeyboardInterrupt):
                self.fetch(lambda kind, url: Killed())
        self.assertEqual(len(self.left()), 1)
        self.fetch()
        self.assertEqual(self.left(), ['m'])

    def test_a_broken_http_answer_costs_only_that_file(self):
        other = f'{self.home}/hub/blobs/n'

        def get(kind, url):
            if url.endswith('broken'):
                raise http.client.IncompleteRead(b'half')
            return io.BytesIO(BODY)
        out = reload.fetch({'roots': [self.home], 'files': [
            [self.path, len(BODY), source(url='https://huggingface.co/broken'), None],
            [other, len(BODY), source(), None]]}, get=get)
        self.assertEqual((out['loaded'], out['failed']), (1, [[self.path, reload.UNREACHABLE]]))
        self.assertEqual(self.left(), ['n'])

    def test_what_lies_there_is_never_overwritten(self):
        os.makedirs(os.path.dirname(self.path))
        Path(self.path).write_bytes(b'mine')
        net = Net()
        self.assertEqual(self.why(self.fetch(net)), reload.IN_THE_WAY)
        self.assertEqual((Path(self.path).read_bytes(), net.asked), (b'mine', []))
        Path(self.path).write_bytes(BODY)
        out = self.fetch(net)
        self.assertEqual((out['already_there'], out['loaded'], net.asked), (1, 0, []))

    def test_the_copy_kept_beside_the_restored_folder_saves_the_download(self):
        old = f'{self.tmp}/home/anna.before-restore-1/hub/blobs/m'
        os.makedirs(os.path.dirname(old))
        Path(old).write_bytes(BODY)
        net = Net()
        out = self.fetch(net, old=old)
        self.assertEqual((out['loaded'], net.asked), (1, []))
        self.assertTrue(os.path.samefile(old, self.path))

    def test_a_changed_old_copy_is_not_taken(self):
        old = f'{self.tmp}/old'
        Path(old).write_bytes(BODY[:-1] + b'x')
        net = Net()
        self.fetch(net, old=old)
        self.assertEqual((len(net.asked), Path(self.path).read_bytes()), (1, BODY))

    def test_no_link_is_followed_on_the_way(self):
        outside = f'{self.tmp}/outside'
        os.makedirs(outside)
        os.symlink(outside, f'{self.home}/hub')
        self.assertEqual(self.why(self.fetch()), reload.IN_THE_WAY)
        self.assertEqual(os.listdir(outside), [])

    def test_only_paths_below_the_own_folders_and_allowed_addresses(self):
        net = Net()
        for path, src in ((f'{self.tmp}/home/ben/m', None), (f'{self.home}/../ben/m', None),
                          (None, source(url='https://example.org/m')), (None, source(url='http://huggingface.co/m'))):
            out = self.fetch(net, path=path, src=src)
            self.assertEqual(self.why(out), reload.REFUSED, (path, src))
        self.assertEqual(net.asked, [])

    def test_no_room_is_said_before_anything_is_fetched(self):
        net = Net()
        self.assertEqual(self.why(self.fetch(net, size=1 << 60)), reload.NO_ROOM)
        self.assertEqual(net.asked, [])


class Redirect(unittest.TestCase):
    def follow(self, to, kind='ollama'):
        request = urllib.request.Request('https://registry.ollama.ai/v2/library/t/blobs/sha256:x')
        return reload.Redirects(kind).redirect_request(request, None, 307, 'moved', {}, to)

    def test_only_to_the_listed_hosts(self):
        self.assertIsNotNone(self.follow('https://dd20bb891979d25aebc8bec07b2b3bbc.r2.cloudflarestorage.com/a?sig=1'))
        self.assertIsNotNone(self.follow('https://us.aws.cdn.hf.co/x?sig=1', 'huggingface'))
        for to in ('https://other.r2.cloudflarestorage.com/a', 'http://registry.ollama.ai/a', 'https://evilhf.co/a'):
            with self.assertRaises(reload.Unavailable):
                self.follow(to)


class Runtime(unittest.TestCase):
    """Podman needs the person's runtime directory, which is only there while they are signed in."""

    def run_it(self, there: bool, came: bool = False):
        calls = []

        def run(argv, **kw):
            calls.append(argv[1:])
            return subprocess.CompletedProcess(argv, 0 if came else 3)
        with tempfile.TemporaryDirectory() as base:
            if there:
                os.mkdir(f'{base}/1001')
            with reload.runtime_dir(1001, run=run, base=base) as alone:
                pass
        return alone, calls

    def test_it_is_made_and_taken_away_again_when_nobody_is_signed_in(self):
        self.assertEqual(self.run_it(there=False), (True, [
            ['start', 'user-runtime-dir@1001.service'], ['is-active', '--quiet', 'user@1001.service'],
            ['stop', 'user-runtime-dir@1001.service']]))

    def test_one_that_is_there_is_left_alone(self):
        self.assertEqual(self.run_it(there=True), (False, []))

    def test_it_stays_when_the_person_signed_in_meanwhile(self):
        self.assertNotIn(['stop', 'user-runtime-dir@1001.service'], self.run_it(there=False, came=True)[1])


class Collect(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = tmp.name
        for d in ('home/anna', 'home/ben', 'library/shared/hub', 'workspace'):
            os.makedirs(f'{self.base}/{d}')

    def test_every_person_fetches_their_own_files_and_answers_are_checked(self):
        anna, ben = f'{self.base}/home/anna/m', f'{self.base}/home/ben/m'
        seen = []

        def spawn(who, request):
            seen.append((who['name'], [f[0] for f in request['files']]))
            if who['name'] == 'ben':
                return {'loaded': 1, 'bytes': 1, 'already_there': 0, 'failed': [['/etc/shadow', 'free text']]}
            return {'loaded': 1, 'bytes': 7, 'already_there': 0, 'failed': []}
        out = reload.collect({'files': [[anna, 7, source(), None], [ben, 1, source(), None],
                                        ['/etc/x', 1, source(), None]]}, spawn=spawn, base=self.base)
        self.assertEqual(sorted(seen), [('anna', [anna]), ('ben', [ben])])
        self.assertEqual((out['loaded'], out['bytes'], out['failed']['count']), (1, 7, 2))
        self.assertEqual(sorted(out['failed']['files']), [['/etc/x', reload.REFUSED], [ben, reload.BROKE]])

    def test_programs_are_installed_by_the_person_and_their_answer_is_checked(self):
        program = ['app/org.x.Y/x86_64/stable', 'flathub', 'a' * 64]
        seen = []

        def spawn(who, request):
            seen.append((who['name'], request['home'], request['programs'], request['files']))
            return {'loaded': 0, 'bytes': 0, 'already_there': 0, 'failed': [],
                    'programs': {'installed': [program[0]], 'there': 0, 'newer': [program[0]], 'failed': []}}
        out = reload.collect({'files': [], 'programs': {'anna': [program], 'nobody': [program]}}, spawn=spawn,
                             base=self.base)
        self.assertEqual(seen, [('anna', f'{self.base}/home/anna', [program], [])])
        self.assertEqual(out['programs'], {'installed': ['anna: ' + program[0]], 'there': 0,
                                           'newer': ['anna: ' + program[0]],
                                           'failed': [['nobody: ' + program[0], reload.REFUSED]]})

    def test_a_program_answer_with_other_names_counts_for_nothing(self):
        program = ['app/org.x.Y/x86_64/stable', 'flathub', 'a' * 64]
        out = reload.collect({'files': [], 'programs': {'anna': [program]}}, base=self.base, spawn=lambda who, request: {
            'loaded': 0, 'bytes': 0, 'already_there': 0, 'failed': [],
            'programs': {'installed': ['free text'], 'there': 0, 'newer': [], 'failed': []}})
        self.assertEqual(out['programs']['failed'], [['anna: ' + program[0], reload.BROKE]])

    def test_images_are_pulled_by_the_person_who_has_the_store_and_their_answer_is_checked(self):
        os.makedirs(f'{self.base}/library/anna')
        store = f'{self.base}/library/anna/containers/storage'
        image = [store, 'docker.io/library/alpine', '3', 'sha256:' + 'e' * 64]
        other = [f'{self.base}/library/ben/containers/storage', *image[1:]]  # not below anything of anna's
        seen = []

        def spawn(who, request):
            seen.append((who['name'], request['images']))
            return {'loaded': 0, 'bytes': 0, 'already_there': 0, 'failed': [],
                    'images': {'pulled': ['docker.io/library/alpine:3'], 'there': 0, 'failed': []}}
        @contextlib.contextmanager
        def runtime(uid):
            seen.append(('runtime', uid))
            yield True
        out = reload.collect({'files': [], 'images': {'anna': [image, other]}}, spawn=spawn, base=self.base,
                             runtime=runtime)
        self.assertEqual(seen, [('runtime', os.getuid()), ('anna', [image])])
        self.assertEqual(out['images'], {'pulled': ['anna: docker.io/library/alpine:3'], 'there': 0,
                                         'failed': [['anna: docker.io/library/alpine:3', reload.REFUSED]]})
        out = reload.collect({'files': [], 'images': {'anna': [image]}}, base=self.base, runtime=runtime, spawn=lambda who, request: {
            'loaded': 0, 'bytes': 0, 'already_there': 0, 'failed': [],
            'images': {'pulled': ['free text'], 'there': 0, 'failed': []}})
        self.assertEqual(out['images']['failed'], [['anna: docker.io/library/alpine:3', reload.BROKE]])

    def test_a_shared_folder_is_filled_by_the_one_who_owns_it(self):
        seen = []

        def spawn(who, request):
            seen.append((who['uid'], who['name']))
            return {'loaded': 1, 'bytes': 1, 'already_there': 0, 'failed': []}
        reload.collect({'files': [[f'{self.base}/library/shared/hub/blobs/m', 1, source(), None]]},
                       spawn=spawn, base=self.base)
        owner = os.stat(f'{self.base}/library/shared/hub').st_uid
        self.assertEqual(seen[0][0], owner or 65534)


if __name__ == '__main__':
    unittest.main()
