"""The phone page's gesture recognition (guest/phone/ws-phone.js), played through in Node without a browser."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

PAGE = Path(__file__).resolve().parents[1] / 'guest' / 'phone' / 'ws-phone.js'
FORMAT = {'format': True}
CONTROLS = {'format': False}


def play(*events):
    """events: (type, [[x, y], ...], time, context) -> the actions of each event."""
    js = (f'const g=require({json.dumps(str(PAGE))}).gestures();'
          f'console.log(JSON.stringify({json.dumps(events)}.map(e=>g.touch(e[0],(e[1]||[]).map(p=>({{x:p[0],y:p[1]}})),e[2],e[3]||{{}}))))')
    return json.loads(subprocess.run(['node', '-e', js], capture_output=True, text=True, check=True).stdout)


def names(steps):
    return [a[0] for step in steps for a in step]


def down(x, y, t, context=FORMAT):
    return ('start', [[x, y]], t, context)


def move(x, y, t):
    return ('move', [[x, y]], t)


def up(t):
    return ('end', [], t)


def pt(x, y):
    return {'x': x, 'y': y}


@unittest.skipUnless(shutil.which('node'), 'node is not installed')
class OneFinger(unittest.TestCase):
    def test_a_tap_is_a_click_where_the_finger_was(self):
        got = play(down(10, 20, 0), move(13, 22, 30), up(80))
        self.assertEqual(got[-1], [['click', pt(10, 20), 0]])

    def test_a_second_tap_nearby_lands_on_the_first(self):
        got = play(down(100, 100, 0), up(60), down(118, 90, 200), up(260))
        self.assertEqual(got[-1], [['click', pt(100, 100), 0]])

    def test_a_later_or_far_second_tap_stays_where_it_was(self):
        for second in (down(118, 90, 900), down(200, 90, 200)):
            got = play(down(100, 100, 0), up(60), second, up(second[2] + 60))
            self.assertEqual(got[-1], [['click', pt(*second[1][0]), 0]])

    def test_a_swipe_scrolls_with_the_finger_from_where_it_started(self):
        got = play(down(100, 300, 0), move(100, 280, 20), move(90, 250, 40))
        self.assertEqual(got[1], [['scroll', pt(100, 300), 0, -20]])
        self.assertEqual(got[2], [['scroll', pt(100, 300), -10, -30]])

    def test_a_quick_release_keeps_scrolling(self):
        got = play(down(100, 300, 0), move(100, 270, 20), move(100, 240, 40), up(45))
        self.assertEqual(got[-1], [['fling', pt(100, 300), 0, -1.5]])

    def test_a_finger_that_rests_before_it_lifts_does_not_fling(self):
        got = play(down(100, 300, 0), move(100, 270, 20), move(100, 240, 40), up(300))
        self.assertEqual(got[-1], [])

    def test_a_touch_that_stops_a_fling_clicks_nothing(self):
        got = play(down(10, 10, 0, {'format': True, 'flinging': True}), up(50))
        self.assertEqual(got, [[['stop']], []])

    def test_holding_shows_a_mark_and_releasing_is_a_right_click(self):
        got = play(down(50, 60, 0), ('hold', [], 500), up(700))
        self.assertEqual(got[1], [['held', pt(50, 60)]])
        self.assertEqual(got[2], [['unheld'], ['click', pt(50, 60), 2]])

    def test_holding_then_moving_drags_with_the_button_down(self):
        got = play(down(50, 60, 0), ('hold', [], 500), move(80, 60, 550), move(90, 70, 600), up(650))
        self.assertEqual(got[2], [['unheld'], ['down', pt(50, 60)], ['drag', pt(80, 60)]])
        self.assertEqual(got[3], [['drag', pt(90, 70)]])
        self.assertEqual(got[4], [['up', pt(90, 70)]])

    def test_the_hold_timer_does_nothing_once_the_finger_moves_or_is_gone(self):
        self.assertEqual(play(down(1, 1, 0), move(40, 1, 100), ('hold', [], 500))[-1], [])
        self.assertEqual(play(down(1, 1, 0), up(50), ('hold', [], 500))[-1], [])

    def test_drag_switch_drags_at_once_and_right_switch_taps_right(self):
        got = play(down(1, 1, 0, {'format': True, 'drag': True}), move(40, 1, 50), up(90))
        self.assertEqual(names(got), ['down', 'drag', 'up'])
        got = play(down(1, 1, 0, {'format': True, 'right': True}), up(90))
        self.assertEqual(got[-1], [['click', pt(1, 1), 2]])

    def test_a_cancelled_touch_clicks_nothing_and_releases_a_drag(self):
        self.assertEqual(play(down(1, 1, 0), ('cancel', [], 50))[-1], [])
        got = play(down(1, 1, 0), ('hold', [], 500), move(40, 1, 550), ('cancel', [], 600))
        self.assertEqual(got[-1], [['up', pt(40, 1)]])

    def test_without_the_phone_format_a_swipe_pans_and_holding_right_clicks_at_once(self):
        got = play(down(100, 300, 0, CONTROLS), move(100, 280, 20), up(40))
        self.assertEqual(got[1], [['pan', 0, -20]])
        self.assertEqual(got[2], [])
        got = play(down(5, 6, 0, CONTROLS), ('hold', [], 500), up(600))
        self.assertEqual(got, [[], [['click', pt(5, 6), 2]], []])
        got = play(down(100, 300, 0, {'format': False, 'scroll': True}), move(100, 280, 20), up(25))
        self.assertEqual(names(got), ['scroll'])


def two(kind, a, b, t, context=FORMAT):
    return (kind, [a, b], t, context)


@unittest.skipUnless(shutil.which('node'), 'node is not installed')
class TwoFingers(unittest.TestCase):
    def test_a_two_finger_tap_is_a_right_click_between_them(self):
        got = play(down(100, 100, 0), two('start', [100, 100], [140, 100], 20), ('end', [[1, 1]], 80), up(90))
        self.assertEqual(got[-1], [['click', pt(120, 100), 2]])
        self.assertEqual(names(got), ['click'])

    def test_spreading_zooms_about_the_middle_and_moves_the_view(self):
        got = play(down(100, 100, 0), two('start', [100, 100], [200, 100], 10), two('move', [60, 110], [260, 110], 40), up(60))
        self.assertEqual(got[2], [['zoom', 2, pt(160, 110)], ['pan', 10, 10]])
        self.assertEqual(got[3], [['snap']])

    def test_two_fingers_move_a_zoomed_view_and_scroll_an_unzoomed_one(self):
        for zoomed, want in ((True, ['pan', 0, -40]), (False, ['scroll', pt(120, 100), 0, -40])):
            context = {'format': True, 'zoomed': zoomed}
            got = play(down(100, 100, 0, context), two('start', [100, 100], [140, 100], 10, context),
                       two('move', [100, 60], [140, 60], 40))
            self.assertEqual(got[-1], [want])

    def test_a_second_finger_ends_a_drag_and_what_is_left_of_two_fingers_does_nothing(self):
        got = play(down(1, 1, 0), ('hold', [], 500), move(40, 1, 550), two('start', [40, 1], [90, 1], 600))
        self.assertEqual(got[-1], [['up', pt(40, 1)]])
        got = play(down(100, 100, 0), two('start', [100, 100], [200, 100], 10), ('end', [[100, 100]], 30),
                   move(100, 200, 40), up(60))
        self.assertEqual(got[3], [])

    def test_a_second_finger_on_a_held_one_takes_the_mark_away(self):
        got = play(down(1, 1, 0), ('hold', [], 500), two('start', [1, 1], [90, 1], 600))
        self.assertEqual(got[-1], [['unheld']])


@unittest.skipUnless(shutil.which('node'), 'node is not installed')
class Momentum(unittest.TestCase):
    def coast(self, vx, vy):
        js = (f'const c=require({json.dumps(str(PAGE))}).coast;let v=[{vx},{vy}],d=[0,0],n=0,r;'
              'while((r=c(v[0],v[1],16))&&n<1000){d[0]+=r.dx;d[1]+=r.dy;v=[r.vx,r.vy];n++}'
              'console.log(JSON.stringify([d[0],d[1],n*16]))')
        return json.loads(subprocess.run(['node', '-e', js], capture_output=True, text=True, check=True).stdout)

    def test_momentum_runs_out_in_the_direction_of_the_swipe(self):
        dx, dy, ms = self.coast(0, -2)
        self.assertEqual(dx, 0)
        self.assertTrue(-700 < dy < -350, dy)
        self.assertTrue(500 < ms < 2000, ms)

    def test_a_slow_release_does_not_coast(self):
        self.assertEqual(self.coast(0.02, 0.02), [0, 0, 0])


@unittest.skipUnless(shutil.which('node'), 'node is not installed')
class WheelNotches(unittest.TestCase):
    """The mirrored desktop only knows wheel notches: the page counts them, one per NOTCH desktop pixels."""

    def notches(self, *moves):
        js = (f'const r=require({json.dumps(str(PAGE))}).notches(200);'
              f'console.log(JSON.stringify({json.dumps(moves)}.map(d=>r(d))))')
        return json.loads(subprocess.run(['node', '-e', js], capture_output=True, text=True, check=True).stdout)

    def test_the_first_notch_comes_after_a_bit_more_than_half_of_it(self):
        self.assertEqual(self.notches(100, 30, 100, 100), [0, 1, 0, 1])

    def test_a_long_move_is_several_notches_and_the_other_way_counts_back(self):
        self.assertEqual(self.notches(520, -520), [3, -3])

    def test_a_trembling_finger_after_a_notch_does_not_scroll_back(self):
        self.assertEqual(self.notches(130, -10, 10, -10), [1, 0, 0, 0])

    def test_a_change_of_direction_costs_one_notch_more_because_the_desktop_swallows_it(self):
        js = (f'const s=require({json.dumps(str(PAGE))}).swallowed();'
              'console.log(JSON.stringify([2,1,0,-1,-2,3].map(n=>s(n))))')
        got = json.loads(subprocess.run(['node', '-e', js], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(got, [2, 1, 0, -2, -2, 4])

@unittest.skipUnless(shutil.which('node'), 'node is not installed')
class Cursor(unittest.TestCase):
    """The pointer is shown as large as the picture it points into, its tip where it was."""

    def test_scaled_with_the_picture_around_its_tip(self):
        js = (f'const p=require({json.dumps(str(PAGE))});'
              'console.log(JSON.stringify(p.cursorFit({x:200,y:300},194,298,0.33418367346938777)))')
        got = json.loads(subprocess.run(['node', '-e', js], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(got, {'origin': '6px 2px', 'transform': 'scale(0.334)'})


if __name__ == '__main__':
    unittest.main()
