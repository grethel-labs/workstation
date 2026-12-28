import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from workstation import cli  # noqa: E402
from workstation.network import network_options  # noqa: E402
from workstation.proxmox import PveError  # noqa: E402
from workstation.ssh import RemoteError  # noqa: E402

VENUS_ARGS = ('-display egl-headless,gl=core -device virtio-vga-gl,id=vga,bus=pcie.0,addr=0x1,'
              'blob=on,hostmem=4096M,venus=on')
GUARD = 'local:snippets/workstation-gpu-guard'


class World:
    """In-memory Proxmox, host helper and guests that record what was done."""

    def __init__(self, gtt_free=30000, fail_tls=False):
        self.vms = {}
        self.calls = []
        self.previews = {}
        self.kiosk = {'active': False, 'address': None, 'connectors': [], 'resolution': None, 'fps': None}
        self.gtt_free = gtt_free
        self.fail_tls = fail_tls
        self.guest_health = {}
        self.pair_state = 'paired'
        self.prepared = False
        self.console_resolution = {}
        self.moods = {}
        self.consoles = {}
        self.timezone = {}
        world = self

        class Pve:
            def _check(self):
                if world.fail_tls:
                    raise PveError('certificate of https://pve has fingerprint AA, expected BB; nothing was sent')

            def vm(self, vmid):
                self._check()
                v = world.vms.get(vmid)
                return None if v is None else {'status': v['status']}

            def vm_config(self, vmid):
                return dict(world.vms[vmid]['config'])

            def get(self, path, **kw):
                if path.endswith('/time'):
                    return {'timezone': 'Europe/Berlin', 'time': 0}
                return {'memory': {'available': 60000 * 1048576}}

            def create_vm(self, ws, defaults, prov):
                world.calls.append(('create_vm', ws.vmid))
                world.vms[ws.vmid] = {'status': 'stopped', 'config': {'tags': 'workstation', 'vga': 'virtio-gl,memory=256',
                                                                     'cores': ws.cores, 'memory': ws.memory_mib}}
                # Proxmox fills in a MAC for every NIC created without one.
                for key, value in network_options(ws).items():
                    if key.startswith('net') and value.startswith('virtio,'):
                        value = value.replace('virtio,', f'virtio=BC:24:11:00:{ws.vmid % 100:02d}:{key[3:]:0>2},', 1)
                    world.vms[ws.vmid]['config'][key] = value

            def start(self, vmid):
                world.calls.append(('start', vmid))
                world.vms[vmid]['status'] = 'running'

            def shutdown(self, vmid, timeout=120):
                world.calls.append(('shutdown', vmid))
                world.vms[vmid]['status'] = 'stopped'

            def set_config(self, vmid, **options):
                world.calls.append(('set_config', vmid, options))
                world.vms[vmid]['config'].update(options)

            def destroy(self, vmid):
                world.calls.append(('destroy', vmid))
                del world.vms[vmid]

        class Host:
            def facts(self):
                return {'gtt_total_mib': 61440, 'gtt_used_mib': 61440 - world.gtt_free, 'mem_available_mib': 60000,
                        'prepared': world.prepared}

            def prepare(self):
                world.calls.append(('prepare',))
                world.prepared = True
                return {}

            def gpu(self, vmid, profile, hostmem, screens):
                world.calls.append(('gpu', vmid, profile))
                conf = world.vms[vmid]['config']
                conf['hookscript'] = GUARD
                if profile == 'venus':
                    conf.update(vga='none', args=VENUS_ARGS)
                else:
                    conf.update(vga='virtio-gl,memory=256')
                    conf.pop('args', None)

            def kiosk_status(self):
                if isinstance(world.kiosk, Exception):
                    raise world.kiosk
                return dict(world.kiosk)

            def kiosk_set(self, address, connectors, resolution, fps):
                world.calls.append(('kiosk_set', address))
                world.kiosk = {'active': True, 'address': address, 'connectors': connectors, 'resolution': resolution,
                               'fps': fps}

            def kiosk_off(self):
                world.calls.append(('kiosk_off',))
                world.kiosk = dict(world.kiosk, active=False)

            def kiosk_pair(self, address, pin):
                world.calls.append(('kiosk_pair', address, len(pin)))

            def kiosk_pair_status(self, address):
                world.calls.append(('kiosk_pair_status', address))
                return world.pair_state

        class GuestFake:
            def __init__(self, ws):
                self.ws = ws

            def wait_ready(self, timeout=900):
                pass

            def provision(self, ws, prov, console_resolution='1920x1080', timezone=None):
                world.calls.append(('provision', ws.name))
                world.timezone[ws.name] = timezone
                world.console_resolution[ws.name] = console_resolution
                return {'kasm': [{'user': u.name, 'port': 8443 + i, 'fingerprint': 'AB:CD'}
                                 for i, u in enumerate(x for x in ws.users if x.browser)],
                        'sunshine': True, 'renderer': 'virgl (AMD Radeon)', 'vulkan': 'Virtio-GPU Venus (RADV)'}

            def health(self):
                h = {'renderer': 'virgl (AMD Radeon)',
                     'vulkan': 'Virtio-GPU Venus (RADV)' if self.ws.gpu.profile == 'venus' else 'llvmpipe',
                     'kasm': {u.name: {'ok': True, 'port': 8443 + i}
                              for i, u in enumerate(x for x in self.ws.users if x.browser)},
                     'sunshine': True if self.ws.stream.enabled else None, 'console': True, 'fingerprint': 'AB:CD'}
                h.update(world.guest_health.get(self.ws.name, {}))
                return h

            def forget_host_key(self):
                world.calls.append(('forget_host_key', self.ws.name))

            def sunshine_forget(self, name):
                world.calls.append(('sunshine_forget', self.ws.name, name))
                return {'forgotten': 0}

            def sunshine_accept(self, pin, name):
                world.calls.append(('sunshine_accept', self.ws.name, len(pin)))
                return {'paired': name}

            def moonlight_list(self):
                world.calls.append(('moonlight_list', self.ws.name))
                return {'console_user': 'anna', 'console_session': True, 'sunshine': True, 'clients': ['Timo Mac'],
                        'addresses': {'eth1': ['10.10.111.78/16']}}

            def set_console(self, user, force=False):
                world.consoles[self.ws.name] = user if not force else user + '!'
                return {'console': user, 'changed': True}

            def preview(self, ws, prov, console_resolution='1920x1080', timezone=None):
                out = world.previews.get(ws.name, {'ends': []})
                if isinstance(out, Exception):
                    raise out
                return out

            def keep_host_keys(self):
                world.calls.append(('keep_host_keys', self.ws.name))

            def restart_pending(self):
                world.calls.append(('restart_pending', self.ws.name))
                return {'restarted': ['workstation-kasm@ben.service'], 'failed': [], 'waiting': []}

            def set_mood(self, doc):
                world.moods[self.ws.name] = doc
                return {'mood': doc['id'], 'users': 1}

        self.pve, self.host, self.guest = Pve(), Host(), GuestFake

    def factories(self, cfg):
        return self.pve, self.host, self.guest


def run_cli(world, *args):
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main([*args, '--config', str(ROOT / 'examples/config.json'), '--format', 'json'],
                        factories=world.factories)
    return code, json.loads(out.getvalue().strip().splitlines()[-1])


class CliTest(unittest.TestCase):
    def setUp(self):
        for name in ('WS_PW_ANNA', 'WS_PW_BEN', 'WS_PW_CARLA', 'WS_PVE_TOKEN'):
            os.environ[name] = 'x-' + name

    def test_plan_changes_nothing(self):
        w = World()
        code, out = run_cli(w, 'plan')
        self.assertEqual(code, 0)
        self.assertEqual(w.calls, [])
        self.assertEqual(out['result'], 'planned')
        self.assertIn('create_vm', [s['kind'] for s in out['steps']])

    def test_apply_then_idempotent(self):
        w = World()
        code, out = run_cli(w, 'apply')
        self.assertEqual(code, 0, out)
        kinds = [c[0] for c in w.calls]
        self.assertEqual(kinds[0], 'prepare')
        self.assertEqual(kinds.count('create_vm'), 2)
        self.assertEqual([c for c in w.calls if c[0] == 'gpu'], [('gpu', 9480, 'venus'), ('gpu', 9481, 'virgl')])
        self.assertIn(('kiosk_pair', '10.0.0.80', 4), w.calls)
        self.assertIn(('sunshine_accept', 'ws-games', 4), w.calls)
        self.assertIn(('kiosk_set', '10.0.0.80'), w.calls)
        self.assertIn(('kiosk_pair_status', '10.0.0.80'), w.calls)
        self.assertEqual(w.console_resolution, {'ws-games': '1920x1080', 'ws-office': '1920x1080'})
        self.assertLess(kinds.index('provision'), kinds.index('kiosk_pair'))
        self.assertLess(kinds.index('sunshine_forget'), kinds.index('kiosk_pair'))
        self.assertLess(w.calls.index(('forget_host_key', 'ws-games')), w.calls.index(('provision', 'ws-games')))
        self.assertLess(kinds.index('create_vm'), kinds.index('forget_host_key'))
        self.assertEqual(out['workstations']['ws-games']['browser'][0]['url'], 'https://10.0.0.80:8443/')
        w.calls.clear()
        code, out = run_cli(w, 'apply')
        self.assertEqual(code, 0, out)
        self.assertEqual([c[0] for c in w.calls], ['provision', 'provision'])

    def test_budget_refuses_everything(self):
        w = World(gtt_free=5000)
        code, out = run_cli(w, 'apply')
        self.assertEqual(code, 1)
        self.assertEqual(w.calls, [])
        self.assertIn('GPU memory', out['error'])

    def test_failed_pairing(self):
        w = World()
        w.pair_state = 'failed'
        code, out = run_cli(w, 'apply')
        self.assertEqual(code, 1)
        self.assertIn('pairing', out['error'])
        self.assertNotIn(('kiosk_set', '10.0.0.80'), w.calls)

    def test_only(self):
        w = World()
        code, _ = run_cli(w, 'apply', '--only', 'ws-office')
        self.assertEqual(code, 0)
        self.assertEqual([c for c in w.calls if c[0] == 'create_vm'], [('create_vm', 9481)])
        self.assertFalse(any(c[0].startswith('kiosk') for c in w.calls))
        self.assertEqual(w.calls[0], ('prepare',))  # the guard hookscript must exist before set_gpu

    def test_destroy_needs_yes(self):
        w = World()
        run_cli(w, 'apply')
        w.calls.clear()
        code, _ = run_cli(w, 'destroy')
        self.assertEqual(code, 2)
        self.assertEqual(w.calls, [])
        code, out = run_cli(w, 'destroy', '--yes', '--only', 'ws-games')
        self.assertEqual(code, 0, out)
        self.assertEqual(w.calls, [('kiosk_off',), ('shutdown', 9480), ('destroy', 9480)])
        self.assertIn(9481, w.vms)

    def test_destroy_leaves_foreign_vm(self):
        w = World()
        w.vms[9480] = {'status': 'running', 'config': {'tags': 'database'}}
        code, out = run_cli(w, 'destroy', '--yes', '--only', 'ws-games')
        self.assertEqual(code, 1)
        self.assertIn(9480, w.vms)

    def test_status_and_health(self):
        w = World()
        run_cli(w, 'apply')
        code, out = run_cli(w, 'status')
        self.assertEqual(code, 0)
        games = out['workstations']['ws-games']
        self.assertEqual(games['vm'], 'running')
        self.assertEqual(games['profile'], 'venus')
        self.assertEqual(games['browser'], [{'user': 'ben', 'url': 'https://10.0.0.80:8443/', 'fingerprint': 'AB:CD',
                                             'ok': True}])
        self.assertTrue(out['kiosk']['active'])
        code, out = run_cli(w, 'health')
        self.assertEqual(code, 0, out)
        self.assertEqual(out['result'], 'healthy')
        w.guest_health['ws-games'] = {'vulkan': 'llvmpipe (LLVM)'}
        code, out = run_cli(w, 'health')
        self.assertEqual(code, 1)
        self.assertIn('Venus', ' '.join(out['problems']))

    def test_health_with_a_host_key_that_may_not_ask_about_the_kiosk(self):
        w = World()
        run_cli(w, 'apply')
        w.kiosk = RemoteError('this key may not run that')
        code, out = run_cli(w, 'health')
        self.assertEqual(out['kiosk'], {'error': 'this key may not run that'})
        self.assertEqual(code, 1, 'a configured kiosk that cannot be asked about is not healthy')

    def test_health_stopped_vm(self):
        w = World()
        run_cli(w, 'apply')
        w.vms[9481]['status'] = 'stopped'
        code, out = run_cli(w, 'health')
        self.assertEqual(code, 1)

    def test_tls_failure(self):
        w = World(fail_tls=True)
        code, out = run_cli(w, 'apply')
        self.assertEqual(code, 1)
        self.assertIn('fingerprint', out['error'])
        self.assertEqual(w.calls, [])

    def test_mood(self):
        w = World()
        run_cli(w, 'apply')
        code, out = run_cli(w, 'mood', '--set', 'ocean')
        self.assertEqual(code, 0)
        self.assertEqual({m['id'] for m in w.moods.values()}, {'ocean'})
        self.assertEqual(sorted(w.moods), sorted(out['workstations']))
        self.assertEqual(w.moods['ws-office']['colors'], json.loads(
            (ROOT / 'guest/moods.json').read_text())['moods']['ocean']['colors'])
        w.moods.clear()
        code, out = run_cli(w, 'mood', '--set', 'cyber', '--only', 'ws-office')
        self.assertEqual((code, list(w.moods)), (0, ['ws-office']))

    def test_console_switch(self):
        w = World()
        run_cli(w, 'apply')
        code, out = run_cli(w, 'console', '--set', 'ben')
        self.assertEqual((code, w.consoles), (0, {'ws-games': 'ben'}))  # only the workstation that lists ben
        code, out = run_cli(w, 'console', '--only', 'ws-games')
        self.assertEqual(code, 2)  # --set USER is required
        code, out = run_cli(w, 'console', '--set', 'x y')
        self.assertEqual(code, 2)
        code, out = run_cli(w, 'console', '--set', 'carla')
        self.assertEqual(code, 2)  # no workstation lets carla hold the console

    def moonlight(self, w, *args, stdin=''):
        import io as _io
        from unittest import mock
        with mock.patch.object(sys, 'stdin', _io.StringIO(stdin)):
            return run_cli(w, 'moonlight', *args)

    def test_moonlight_list(self):
        w = World()
        run_cli(w, 'apply')
        code, out = self.moonlight(w, '--only', 'ws-games', '--list')
        self.assertEqual(code, 0, out)
        self.assertEqual(out['workstations']['ws-games']['clients'], ['Timo Mac'])
        self.assertEqual(out['workstations']['ws-games']['console_user'], 'anna')

    def test_moonlight_pair_takes_the_pin_from_stdin(self):
        w = World()
        run_cli(w, 'apply')
        w.calls.clear()
        code, out = self.moonlight(w, '--only', 'ws-games', '--pair', 'Timo Mac', stdin='1234\n')
        self.assertEqual(code, 0, out)
        self.assertEqual(w.calls, [('sunshine_accept', 'ws-games', 4)])
        self.assertNotIn('1234', json.dumps(out))

    def test_moonlight_pair_refuses_a_bad_pin_or_name(self):
        w = World()
        run_cli(w, 'apply')
        w.calls.clear()
        self.assertEqual(self.moonlight(w, '--only', 'ws-games', '--pair', 'Timo Mac', stdin='12\n')[0], 2)
        self.assertEqual(self.moonlight(w, '--only', 'ws-games', '--pair', 'Mac; id', stdin='1234\n')[0], 2)
        self.assertEqual(w.calls, [])

    def test_moonlight_unpair(self):
        w = World()
        run_cli(w, 'apply')
        w.calls.clear()
        code, out = self.moonlight(w, '--only', 'ws-games', '--unpair', 'Timo Mac')
        self.assertEqual((code, w.calls), (0, [('sunshine_forget', 'ws-games', 'Timo Mac')]))

    def test_moonlight_needs_one_workstation_and_one_action(self):
        w = World()
        run_cli(w, 'apply')
        self.assertEqual(self.moonlight(w, '--list')[0], 2)  # --only is required
        self.assertEqual(self.moonlight(w, '--only', 'ws-games')[0], 2)
        self.assertEqual(self.moonlight(w, '--only', 'ws-games', '--list', '--unpair', 'x')[0], 2)
        self.assertEqual(self.moonlight(w, '--only', 'ws-office', '--list')[0], 2)  # no stream there

    def test_moonlight_error_is_shown_plainly(self):
        w = World()
        run_cli(w, 'apply')
        from workstation.ssh import RemoteError
        orig = w.factories

        def failing(cfg):
            pve, host, guest = orig(cfg)

            class G(guest):
                def moonlight_list(self):
                    raise RemoteError('guest: Sunshine is not running: console has no session')
            return pve, host, G
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(['moonlight', '--only', 'ws-games', '--list', '--config', str(ROOT / 'examples/config.json'),
                             '--format', 'json'], factories=failing)
        self.assertEqual(code, 1)
        self.assertIn('Sunshine is not running: console has no session', out.getvalue())

    def test_health_names_console_and_sunshine(self):
        w = World()
        run_cli(w, 'apply')
        w.guest_health['ws-games'] = {'console_session': False, 'sunshine': False}
        code, out = run_cli(w, 'health')
        self.assertEqual(code, 1)
        self.assertIn('ws-games: console: no session', out['problems'])
        self.assertIn('ws-games: sunshine: down', out['problems'])

    def test_restarts_lists_what_waits_and_does_it_only_when_asked_to(self):
        w = World()
        run_cli(w, 'apply')
        waiting = {'services': [{'unit': 'workstation-kasm@ben.service', 'since': '2026-12-28T03:00:00+00:00',
                                 'security': True}]}
        w.guest_health['ws-games'] = {'restarts': waiting}
        code, out = run_cli(w, 'restarts', '--only', 'ws-games')
        self.assertEqual((code, out['result'], out['workstations']['ws-games']), (0, 'listed', waiting))
        self.assertNotIn(('restart_pending', 'ws-games'), w.calls)
        code, out = run_cli(w, 'restarts', '--only', 'ws-games', '--now')
        self.assertEqual((code, out['result']), (0, 'applied'))
        self.assertIn(('restart_pending', 'ws-games'), w.calls)
        self.assertEqual(run_cli(w, 'restarts', '--now')[0], 2)  # which workstation must be said

    def test_console_force(self):
        w = World()
        run_cli(w, 'apply')
        code, out = run_cli(w, 'console', '--set', 'ben', '--force')
        self.assertEqual((code, w.consoles), (0, {'ws-games': 'ben!'}))

    def test_mirror_url_scales(self):
        from workstation.apply import browser_entries
        from workstation.config import load_config
        ws = load_config(ROOT / 'examples/config.json').workstations[1]
        out = browser_entries(ws, [{'user': 'tv', 'port': 8443, 'fingerprint': 'AB', 'mirror': True}])
        self.assertEqual(out[0]['url'], 'https://10.0.0.81:8443/?resize=scale')

    def test_guest_gets_the_host_timezone(self):
        w = World()
        run_cli(w, 'apply')
        self.assertEqual(set(w.timezone.values()), {'Europe/Berlin'})

    def test_mood_unknown_refused_before_anything(self):
        w = World()
        code, out = run_cli(w, 'mood', '--set', 'grumpy')
        self.assertEqual((code, out['result'], w.calls), (2, 'invalid_config', []))

    def test_mood_skips_stopped_vm(self):
        w = World()
        run_cli(w, 'apply')
        w.vms[9481]['status'] = 'stopped'
        code, out = run_cli(w, 'mood', '--set', 'ocean')
        self.assertEqual(code, 0)
        self.assertIn('skipped', json.dumps(out['workstations']))

    def test_unknown_only(self):
        code, out = run_cli(World(), 'status', '--only', 'nope')
        self.assertEqual(code, 2)


class NoHostChannelTest(unittest.TestCase):
    """virgl works without the host channel; drift is then repaired through the Proxmox API."""

    def test_drifted_virgl_vm_repaired_without_host_channel(self):
        from dataclasses import replace
        from workstation.apply import apply
        from workstation.config import load_config
        from workstation.plan import make_plan
        for name in ('WS_PW_ANNA', 'WS_PW_BEN', 'WS_PW_CARLA', 'WS_PVE_TOKEN'):
            os.environ[name] = 'x-' + name
        cfg = load_config(ROOT / 'examples/config.json')
        cfg = replace(cfg, workstations=[cfg.workstation('ws-office')], host_display=None,
                      proxmox=replace(cfg.proxmox, host_channel=None))
        w = World()
        w.vms[9481] = {'status': 'running', 'config': {'tags': 'workstation', 'ciupgrade': 0, 'vga': 'std', 'cores': 4, 'memory': 6144,
                                                       'net0': 'virtio=BC:24:11:12:34:57,bridge=vmbr0',
                                                       'ipconfig0': 'ip=10.0.0.81/24,gw=10.0.0.1', 'nameserver': '10.0.0.1'}}
        plan = make_plan(cfg, w.pve, None)
        self.assertEqual(plan.problems, [])
        apply(cfg, plan, w.pve, None, w.guest)
        self.assertEqual([c[:2] for c in w.calls if c[0] in ('shutdown', 'set_config', 'start')],
                         [('shutdown', 9481), ('set_config', 9481), ('start', 9481)])
        self.assertEqual(w.vms[9481]['config']['vga'], 'virtio-gl,memory=256')
        self.assertEqual(w.vms[9481]['status'], 'running')
        w.calls.clear()
        plan = make_plan(cfg, w.pve, None)
        self.assertNotIn('set_gpu', [s.kind for s in plan.steps])


if __name__ == '__main__':
    unittest.main()


class ConsoleResolutionTest(unittest.TestCase):
    def test_kiosk_workstation_gets_the_kiosk_resolution(self):
        data = json.loads((ROOT / 'examples/config.json').read_text())
        data['host_display']['resolution'] = '2560x1440'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            path.write_text(json.dumps(data))
            w = World()
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(['apply', '--config', str(path), '--format', 'json'], factories=w.factories)
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(w.console_resolution, {'ws-games': '2560x1440', 'ws-office': '1920x1080'})
