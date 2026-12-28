"""Which points stay, what is removed only when asked, and the check of the repository."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from test_backup_repo import config, repo  # noqa: E402
from workstation import apply as ops, cli, retention  # noqa: E402
from workstation.config import ConfigError, parse_config  # noqa: E402

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)


def point(short, days, *tags, added=None):
    when = (NOW - timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%S.123456789Z')
    tags = list(tags) or ['complete', 'scheduled']
    return {'id': short, 'time': when, 'tags': tags, 'complete': 'complete' in tags,
            **({'added_bytes': added} if added is not None else {})}


def removed(points, keep=retention.KEEP, now=NOW):
    return [d['id'] for d in retention.decide(points, now, keep) if not d['keep']]


class RulesTest(unittest.TestCase):
    def test_days_weeks_and_months_that_have_points(self):
        daily = [point(f'd{n:03}', n) for n in range(300)]
        kept = [d for d in retention.decide(daily, NOW, retention.KEEP) if d['keep']]
        self.assertEqual({f'd{n:03}' for n in range(7)} - {d['id'] for d in kept}, set())
        self.assertTrue(len(kept) <= 7 + 4 + 6)
        self.assertEqual(len({d['time'][:7] for d in kept}), 6)

    def test_a_machine_unused_for_a_year_loses_nothing_by_that(self):
        self.assertEqual(removed([point('a', 400), point('b', 401), point('c', 402)]), [])

    def test_points_made_by_hand_stay(self):
        self.assertEqual(removed([point(f'h{n}', n, 'complete') for n in range(100)]), [])

    def test_the_two_newest_complete_points_stay_whatever_the_numbers_say(self):
        nothing = {'daily': 0, 'weekly': 0, 'monthly': 0}
        self.assertEqual(removed([point('a', 3), point('b', 2), point('c', 1)], nothing), ['a'])

    def test_the_last_complete_point_stays_even_as_a_safety_point(self):
        only = [point('a', 90, 'complete', 'before-restore'), point('b', 60, 'complete', 'before-restore')]
        self.assertEqual(removed(only), ['a'])

    def test_a_safety_point_stays_thirty_days(self):
        points = [point('s1', 31, 'complete', 'before-restore'), point('s2', 29, 'complete', 'before-restore'), point('n', 0)]
        self.assertEqual(removed(points), ['s1'])

    def test_an_unfinished_point_needs_thirty_days_and_two_newer_complete_ones(self):
        dead = [point('old', 40, 'incomplete', 'scheduled'), point('dead', 40, 'pending', 'scheduled'),
                point('young', 10, 'incomplete', 'scheduled')]
        self.assertEqual(removed(dead + [point('a', 1)]), [])
        self.assertEqual(sorted(removed(dead + [point('a', 1), point('b', 2)])), ['dead', 'old'])

    def test_an_unfinished_point_never_takes_the_place_of_a_day(self):
        points = [point('good', 1, 'complete', 'scheduled'), point('bad', 0.9, 'incomplete', 'scheduled')]
        self.assertEqual(removed(points, {'daily': 1, 'weekly': 0, 'monthly': 0}), [])

    def test_a_clock_that_cannot_be_right_removes_nothing(self):
        points = [point('a', 0)]
        self.assertIsNone(retention.clock_problem(points, NOW, NOW, None))
        self.assertIn('future', retention.clock_problem([point('f', -2)], NOW, NOW, None))
        self.assertIn('differ', retention.clock_problem(points, NOW, NOW + timedelta(days=3), None))
        self.assertIn('back', retention.clock_problem(points, NOW, NOW, (NOW + timedelta(days=2)).isoformat()))


class Session:
    def __init__(self, points, check_code=0):
        self.points, self.check_code, self.calls = points, check_code, []

    def now(self):
        return NOW.timestamp()

    def restic(self, args, password, timeout=0, **kw):
        self.calls.append(args)
        if args[0] == 'snapshots':
            out = json.dumps([{'short_id': p['id'], 'time': p['time'], 'tags': p['tags'], 'hostname': 'ws-games',
                               'summary': {'data_added': p.get('added_bytes', 0)}} for p in self.points])
            return {'code': 0, 'stdout': out, 'stderr': ''}
        code = self.check_code if args[0] == 'check' else 0
        return {'code': code, 'stdout': '', 'stderr': getattr(self, 'stderr', 'pack 1234 is damaged') if code else ''}


class Run(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        env = mock.patch.dict('os.environ', {'WS_REPO_PW': 'pw'})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = parse_config(config(repo()))
        self.ws = self.cfg.workstations[0]
        self.session = Session([point('old', 400, 'complete', 'before-restore'), point('hand', 9, 'complete', added=7),
                                point('a', 2), point('b', 1)])
        self.clock = mock.patch.object(retention, '_now', lambda: NOW)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    @contextlib.contextmanager
    def open(self, cfg, pve, ws, state, leftovers=None):
        yield self.session

    def retain(self, apply=False):
        return retention.run(self.cfg, None, self.ws, self.state, apply=apply, open_session=self.open)

    def check(self):
        return retention.check(self.cfg, None, self.ws, self.state, open_session=self.open)

    def verbs(self):
        return [c[0] for c in self.session.calls]

    def test_without_yes_it_only_says_what_it_would_do(self):
        out = self.retain()
        self.assertEqual((out['remove'], out['removed']), (['old'], 0))
        self.assertEqual(out['by_hand'], {'points': 1, 'added_bytes': 7})
        self.assertEqual(self.verbs(), ['snapshots'])
        self.assertTrue(all(p['why'] for p in out['points']))

    def test_with_yes_exactly_the_listed_points_go_and_then_it_prunes(self):
        out = self.retain(apply=True)
        self.assertEqual(out['removed'], 1)
        self.assertEqual(self.session.calls[1:], [['unlock'], ['forget', 'old'], ['prune']])

    def test_with_nothing_to_forget_it_still_prunes_what_an_interrupted_run_left(self):
        self.session.points = self.session.points[1:]
        self.retain(apply=True)
        self.assertEqual(self.verbs(), ['snapshots', 'unlock', 'prune'])

    def test_a_clock_problem_removes_nothing(self):
        self.session.points.append(point('future', -3))
        out = self.retain(apply=True)
        self.assertIn('future', out['refused'])
        self.assertEqual(self.verbs(), ['snapshots'])

    def test_each_check_reads_the_part_that_waited_longest(self):
        parts = []
        for _ in range(13):
            parts.append(self.check()['part'])
        self.assertEqual(parts, [*range(1, 13), 1])
        self.assertIn(['check', '--read-data-subset=1/12'], self.session.calls)

    def test_a_damaged_repository_is_named_until_that_part_passes_and_blocks_removing(self):
        self.session.check_code = 1
        self.assertEqual(self.check()['result'], 'damaged')
        self.assertIn('damaged', self.retain(apply=True)['refused'])
        self.assertNotIn('forget', self.verbs())
        cfg = ops.scoped(self.cfg, self.ws.name)[0]
        st = ops.status(cfg, mock.Mock(**{'vm.return_value': None}), None, None, False, state=self.state)
        self.assertTrue([p for p in ops.health_problems(cfg, st) if 'damaged' in p])
        self.session.check_code = 0
        self.assertEqual(self.check()['part'], 1)  # the same one again
        self.assertNotIn('refused', self.retain())

    def test_the_finding_is_said_with_the_lines_that_name_it(self):
        self.session.check_code = 1
        self.session.stderr = 'Pack ID does not match, want aa, got bb\nfor help see the guide\n  restic repair packs aa\n' \
            'Fatal: repository contains errors\n'
        self.assertEqual(self.check()['error'], 'Pack ID does not match, want aa, got bb; Fatal: repository contains errors')

    def test_a_check_that_could_not_run_is_no_finding(self):
        self.session.check_code = 11  # the repository is locked by another run
        self.assertEqual(self.check()['result'], 'failed')
        self.assertNotIn('refused', self.retain())
        self.session.check_code = 0
        self.assertEqual(self.check()['part'], 1)


class ConfigTest(unittest.TestCase):
    def parsed(self, value):
        d = config(repo())
        d['workstations'][0]['backup']['retention'] = value
        with mock.patch.dict('os.environ', {'WS_REPO_PW': 'pw'}):
            return parse_config(d).workstations[0].backup_retention

    def test_numbers_can_be_changed_one_by_one(self):
        self.assertEqual(self.parsed({'daily': 14}), {'daily': 14, 'weekly': 4, 'monthly': 6})
        for value in ({'daily': -1}, {'daily': '7'}, {'yearly': 1}, {'daily': True}):
            with self.subTest(value), self.assertRaises(ConfigError):
                self.parsed(value)


class CliTest(unittest.TestCase):
    def run_cli(self, *argv):
        with tempfile.NamedTemporaryFile('w', suffix='.json') as f:
            json.dump(config(repo()), f)
            f.flush()
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch.dict('os.environ', {'WS_REPO_PW': 'pw'}), \
                    mock.patch('workstation.retention.run', lambda *a, apply, **kw: {'applied': apply}), \
                    mock.patch('workstation.retention.check', lambda *a, **kw: {'result': 'damaged', 'part': 1}):
                code = cli.main([*argv, '--config', f.name, '--format', 'json'],
                                factories=lambda cfg: (None, mock.Mock(), lambda ws: None))
        return code, json.loads(out.getvalue())

    def test_only_a_backup_from_a_schedule_is_marked_as_one(self):
        for argv, tags in ((['backup'], ()), (['backup', '--scheduled'], ('scheduled',))):
            seen = []
            with tempfile.NamedTemporaryFile('w', suffix='.json') as f:
                json.dump(config(repo()), f)
                f.flush()
                with contextlib.redirect_stdout(io.StringIO()), mock.patch.dict('os.environ', {'WS_REPO_PW': 'pw'}), \
                        mock.patch('workstation.backup.run',
                                   lambda *a, **kw: seen.append(kw.get('tags', ())) or {'result': 'complete'}):
                    cli.main([*argv, '--config', f.name, '--format', 'json'],
                             factories=lambda cfg: (None, mock.Mock(), lambda ws: None))
            self.assertEqual(seen, [tags])

    def test_retention_deletes_only_with_yes_and_a_damaged_check_fails(self):
        for argv, applied in ((('retention',), False), (('retention', '--yes'), True)):
            code, out = self.run_cli(*argv)
            self.assertEqual((code, list(out['workstations'].values())[0]['applied']), (0, applied))
        code, out = self.run_cli('check')
        self.assertEqual((code, out['result']), (1, 'failed'))


if __name__ == '__main__':
    unittest.main()
