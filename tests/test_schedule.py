"""`backup --due`: what a timer runs. When a point is due, when it waits, and who is told."""
import json
import tempfile
import time
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from workstation import schedule
from workstation.config import SecretRef

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)


def stamp(t: datetime) -> str:
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def station(**plan):
    return SimpleNamespace(name='ws-a', backup_schedule={'at': '03:00', 'max_age_days': 3, 'retention': False, 'restore_test': False, **plan})


class Schedule(unittest.TestCase):
    def setUp(self):
        zone = unittest.mock.patch.dict('os.environ', {'TZ': 'UTC'})  # `at` is local time
        zone.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(zone.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.calls, self.sent = [], []
        self.busy = False
        self.tested = {'result': 'ok'}
        self.outcome = {'result': 'complete', 'scheduled_points': 1, 'over_rules': 0, 'repository_bytes': 100}

    def last(self, **record):
        (self.state / 'backup-ws-a.json').write_text(json.dumps(record))

    def backup(self):
        self.calls.append('backup')
        if isinstance(self.outcome, Exception):
            self.last(result='failed', time=stamp(self.now), last_complete=self.before())
            raise self.outcome
        done = self.outcome['result'] == 'complete'
        self.last(result=self.outcome['result'], time=stamp(self.now),
                  last_complete=stamp(self.now) if done else self.before())
        return dict(self.outcome)

    def before(self):
        path = self.state / 'backup-ws-a.json'
        return json.loads(path.read_text()).get('last_complete') if path.exists() else None

    def is_busy(self):
        if isinstance(self.busy, Exception):
            raise self.busy
        return self.busy

    def tick(self, now=NOW, ws=None):
        self.now = now

        def upkeep(kind, result):
            def call():
                self.calls.append(kind)
                return result
            return call
        return schedule.tick(ws or station(), self.state, now=now, backup=self.backup, busy=self.is_busy,
                             retention=upkeep('retention', {'removed': 0}), check=upkeep('check', {'result': 'ok'}),
                             restore_test=upkeep('restore test', self.tested),
                             post=lambda url, body: self.sent.append((url, body)))

    def test_due_once_the_time_of_day_has_passed_since_the_last_complete_point(self):
        for last, due in ((NOW.replace(hour=2), True), (NOW.replace(hour=4), False),
                          (NOW - timedelta(days=1, hours=1), True)):
            self.calls.clear()
            self.last(result='complete', time=stamp(last), last_complete=stamp(last))
            out = self.tick()
            self.assertEqual(self.calls == ['backup'], due, f'{last} {out}')

    def test_before_the_time_of_day_yesterdays_point_counts(self):
        last = NOW.replace(day=9, hour=4)
        self.last(result='complete', time=stamp(last), last_complete=stamp(last))
        self.assertEqual(self.tick(NOW.replace(hour=2))['backup'], 'not due')

    def test_never_backed_up_is_due_even_while_in_use(self):
        self.busy = True
        out = self.tick()
        self.assertEqual(out['backup'], 'complete')
        self.assertTrue(out['while_in_use'])

    def test_after_a_failure_four_hours_pass_before_the_next_try(self):
        old = stamp(NOW - timedelta(days=1))
        for result in ('failed', 'incomplete', 'unfinished'):
            self.calls.clear()
            self.last(result=result, time=stamp(NOW - timedelta(hours=3)), last_complete=old)
            self.assertEqual(self.tick()['backup'], 'waiting after a failure')
            self.last(result=result, time=stamp(NOW - timedelta(hours=4)), last_complete=old)
            self.assertEqual(self.tick()['backup'], 'complete')

    def test_waits_while_someone_streams_but_not_longer_than_36_hours(self):
        self.busy = True
        self.last(result='complete', last_complete=stamp(NOW - timedelta(hours=35)))
        self.assertEqual(self.tick()['backup'], 'deferred: in use')
        self.assertEqual(self.calls, [])
        self.last(result='complete', last_complete=stamp(NOW - timedelta(hours=37)))
        out = self.tick()
        self.assertEqual(out['backup'], 'complete')
        self.assertTrue(out['while_in_use'])

    def test_a_stream_that_cannot_be_asked_about_does_not_put_the_backup_off(self):
        self.busy = RuntimeError('guest does not answer')
        self.last(result='complete', last_complete=stamp(NOW - timedelta(hours=20)))
        out = self.tick()
        self.assertEqual(out['backup'], 'complete')
        self.assertNotIn('while_in_use', out)

    def test_a_failing_backup_is_reported_not_raised(self):
        self.outcome = RuntimeError('no room in the pool')
        out = self.tick()
        self.assertEqual((out['backup'], out['failed']), ('failed', ['backup: no room in the pool']))

    def test_retention_only_when_switched_on_with_seven_points_and_once_a_week(self):
        self.outcome['scheduled_points'] = 7
        self.tick()
        self.assertNotIn('retention', self.calls)
        on = station(retention=True)
        self.outcome['scheduled_points'] = 6
        self.tick(NOW + timedelta(days=1), on)
        self.assertNotIn('retention', self.calls)
        self.outcome['scheduled_points'] = 7
        for day in (2, 3, 9):
            self.tick(NOW + timedelta(days=day), on)
        self.assertEqual(self.calls.count('retention'), 2)  # day 2 and day 9

    def test_check_after_three_good_points_and_once_a_month(self):
        self.outcome['scheduled_points'] = 2
        self.tick()
        self.assertNotIn('check', self.calls)
        self.outcome['scheduled_points'] = 3
        for day in (1, 2, 31):
            self.tick(NOW + timedelta(days=day))
        self.assertEqual(self.calls.count('check'), 2)

    def test_a_restore_test_once_a_week_and_never_in_the_run_that_removes_points(self):
        ws = station(restore_test=True, retention=True)
        self.outcome['scheduled_points'] = 7
        self.tick(ws=ws)
        self.assertEqual([c for c in self.calls if c != 'backup'], ['retention', 'check'])
        for day in (1, 2, 8):
            self.calls.clear()
            self.tick(NOW + timedelta(days=day), ws)
            self.assertEqual('restore test' in self.calls, day == 1, day)  # day 8 removes points again
        self.calls.clear()
        self.tick(NOW + timedelta(days=9), ws)
        self.assertIn('restore test', self.calls)

    def test_a_failed_restore_test_is_reported_and_health_misses_a_passed_one(self):
        ws = station(restore_test=True)
        self.tested = {'result': 'failed', 'error': '1 did not check out: sqlite: /home/anna/app.db'}
        out = self.tick(ws=ws)
        self.assertIn('app.db', ' '.join(out['failed']))
        (self.state / 'test-ws-a.json').write_text(json.dumps({'result': 'failed', 'error': 'boom', 'passed': None}))
        self.assertIn('the last restore test failed: boom', ' '.join(schedule.problems(ws, self.state, NOW)))
        (self.state / 'test-ws-a.json').write_text(json.dumps({'result': 'ok', 'passed': stamp(NOW)}))
        self.last(result='complete', last_complete=stamp(NOW + timedelta(days=15)))
        self.tested = {'result': 'ok'}
        self.tick(NOW + timedelta(days=15, minutes=1), station(restore_test=False))
        later = schedule.problems(ws, self.state, NOW + timedelta(days=15, minutes=2))
        self.assertIn('no restore test passed for 15 days', ' '.join(later))
        self.assertEqual(schedule.problems(station(), self.state, NOW + timedelta(days=15, minutes=2)), [])

    def test_overdue_is_told_once_a_day_and_recovery_once(self):
        hook = station(webhook=SecretRef('env', 'WS_TEST_HOOK'))
        with unittest.mock.patch.dict('os.environ', {'WS_TEST_HOOK': 'https://hook.example/secret-part'}):
            self.last(result='complete', last_complete=stamp(NOW - timedelta(days=4)))
            self.outcome = RuntimeError('/home/anna/notes: unreadable at 10.0.0.5')
            out = self.tick(ws=hook)
            self.assertEqual(out['overdue_days'], 4)
            self.tick(NOW + timedelta(hours=5), hook)
            self.assertEqual(len(self.sent), 1)
            self.assertEqual(self.sent[0], ('https://hook.example/secret-part',
                                            {'service': 'workstation', 'workstation': 'ws-a', 'state': 'overdue',
                                             'days': 4}))
            self.tick(NOW + timedelta(hours=25), hook)
            self.assertEqual(len(self.sent), 2)
            self.outcome = {'result': 'complete', 'scheduled_points': 1}
            self.tick(NOW + timedelta(hours=30), hook)
            self.tick(NOW + timedelta(hours=55), hook)
            self.assertEqual([b['state'] for _, b in self.sent], ['overdue', 'overdue', 'ok'])

    def test_never_backed_up_is_overdue_counted_from_the_first_run_of_the_timer(self):
        self.outcome = RuntimeError('no')
        self.assertNotIn('overdue_days', self.tick())
        self.assertEqual(self.tick(NOW + timedelta(days=3, hours=1))['overdue_days'], 3)

    def test_a_webhook_that_fails_is_tried_again_and_its_address_is_not_repeated(self):
        hook = station(webhook=SecretRef('env', 'WS_TEST_HOOK'))
        self.last(result='complete', last_complete=stamp(NOW - timedelta(days=4)))
        self.outcome = RuntimeError('no')

        def refuse(url, body):
            raise OSError(f'cannot reach {url}')
        with unittest.mock.patch.dict('os.environ', {'WS_TEST_HOOK': 'https://hook.example/secret-part'}):
            self.now = NOW
            out = schedule.tick(hook, self.state, now=NOW, backup=self.backup, busy=self.is_busy,
                                retention=None, check=None, restore_test=None, post=refuse)
            self.assertNotIn('secret-part', json.dumps(out))
            self.assertIn('webhook', ' '.join(out['failed']))
            self.tick(NOW + timedelta(hours=1), hook)
            self.assertEqual(len(self.sent), 1)

    def test_health_names_overdue_a_silent_timer_and_growth_with_retention_off(self):
        ws = station()
        self.assertIn('never run', ' '.join(schedule.problems(ws, self.state, NOW)))
        self.last(result='complete', last_complete=stamp(NOW))
        self.tick(ws=ws)
        self.assertEqual(schedule.problems(ws, self.state, NOW), [])
        later = ' '.join(schedule.problems(ws, self.state, NOW + timedelta(days=4)))
        self.assertIn('no complete backup for 4 days', later)
        self.assertIn('timer has not run', later)

    def test_health_names_points_far_above_the_rules_or_a_grown_repository(self):
        ws = station()
        self.outcome.update(repository_bytes=2 ** 30)
        self.tick(ws=ws)
        self.outcome.update(repository_bytes=3 * 2 ** 30, over_rules=0)
        self.tick(NOW + timedelta(days=1), ws)
        grown = schedule.problems(ws, self.state, NOW + timedelta(days=1))
        self.assertEqual(len(grown), 1)
        self.assertIn('backup.schedule.retention', grown[0])
        self.assertEqual(schedule.problems(station(retention=True), self.state, NOW + timedelta(days=1)), [])
        self.outcome.update(repository_bytes=2 ** 30, over_rules=14)
        self.tick(NOW + timedelta(days=2), ws)
        self.assertIn('14 points', schedule.problems(ws, self.state, NOW + timedelta(days=2))[0])


if __name__ == '__main__':
    unittest.main()
