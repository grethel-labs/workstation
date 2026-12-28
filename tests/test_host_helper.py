import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'host/workstation-host'
GUARD = ROOT / 'host/workstation-gpu-guard'
PACKAGES = ('virgl-server', 'mesa-vulkan-drivers', 'cage', 'seatd', 'libopengl0', 'libva-drm2', 'libva-x11-2',
            'libva-wayland2', 'mesa-va-drivers', 'squashfs-tools', 'virt-viewer', 'gstreamer1.0-alsa',
            'gstreamer1.0-plugins-base', 'gstreamer1.0-plugins-good')
VENUS_ARGS = ('-display egl-headless,gl=core -device virtio-vga-gl,id=vga,bus=pcie.0,addr=0x1,'
              'blob=on,hostmem=4096M,venus=on')

STUB = textwrap.dedent('''\
    #!/bin/sh
    printf '%s\\n' "$(basename "$0") $*" >> "$WS_STUB_LOG"
    case "$(basename "$0")" in
      curl)
        while [ $# -gt 0 ]; do if [ "$1" = "-o" ]; then printf 'fake-appimage' > "$2"; fi; shift; done ;;
      pvesh) printf '{"content":"iso,backup,vztmpl,import","path":"/var/lib/vz"}' ;;
      dpkg-query) if [ -n "$WS_STUB_DPKG" ] && [ -f "$WS_STUB_DPKG" ]; then cat "$WS_STUB_DPKG"; else printf 'cage 0.2.0-2\\nseatd 0.9.1-1\\n'; fi ;;
      systemctl)
        case "$1" in
          is-active) echo active ;;
          show) cat "$WS_STUB_SHOW" 2>/dev/null ;;
        esac ;;
    esac
    exit 0
''')
STUBS = ('qm', 'pvesh', 'apt-get', 'systemctl', 'systemd-run', 'useradd', 'curl', 'unsquashfs', 'logger',
         'dpkg-query', 'id', 'install', 'chgrp', 'chmod')
SPICE_ARGS = ('-device virtio-vga-gl,id=vga,bus=pcie.0,addr=0x1,blob=on,hostmem=2048M,venus=on,xres=3840,yres=2160 '
              '-spice unix=on,addr=/run/workstation/spice-9480.sock,disable-ticketing=on,gl=on,'
              'rendernode=/dev/dri/renderD128')


class HostEnv:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'root'
        self.bin = Path(self.tmp.name) / 'bin'
        self.log = Path(self.tmp.name) / 'calls.log'
        self.show = Path(self.tmp.name) / 'show.txt'
        self.bin.mkdir()
        for name in STUBS:
            p = self.bin / name
            p.write_text(STUB)
            p.chmod(p.stat().st_mode | stat.S_IEXEC)
        # fake sysfs / proc / pve config
        drm = self.root / 'sys/class/drm'
        (drm / 'card1/device').mkdir(parents=True)
        (drm / 'renderD128').mkdir(parents=True)
        (drm / 'renderD128/device').symlink_to(drm / 'card1/device')
        self.set_gtt(total=61 * 1024, used=30 * 1024)
        for conn, status in (('HDMI-A-1', 'connected'), ('DP-1', 'disconnected')):
            (drm / f'card1-{conn}').mkdir()
            (drm / f'card1-{conn}/status').write_text(status + '\n')
        self.set_mem_available(50 * 1024)
        (self.root / 'etc/pve/qemu-server').mkdir(parents=True)
        self.vm(9480, tags='workstation', memory=8192)
        self.vm(9481, tags='other;workstation', memory=4096)
        self.vm(9482, tags='database', memory=4096)

    def set_gtt(self, total, used):
        dev = self.root / 'sys/class/drm/card1/device'
        (dev / 'mem_info_gtt_total').write_text(str(total * 1024 * 1024) + '\n')
        (dev / 'mem_info_gtt_used').write_text(str(used * 1024 * 1024) + '\n')

    def set_mem_available(self, mib):
        (self.root / 'proc').mkdir(exist_ok=True)
        (self.root / 'proc/meminfo').write_text(f'MemTotal: 125000000 kB\nMemAvailable: {mib * 1024} kB\n')

    def vm(self, vmid, tags, memory, args=None):
        lines = [f'memory: {memory}', f'tags: {tags}', 'vga: virtio-gl,memory=256']
        if args:
            lines.append(f'args: {args}')
        lines += ['', '[snap1]', 'memory: 999999']
        (self.root / f'etc/pve/qemu-server/{vmid}.conf').write_text('\n'.join(lines) + '\n')

    def env(self):
        e = dict(os.environ)
        e.update(PATH=f'{self.bin}:{os.environ["PATH"]}', WS_HOST_ROOT=str(self.root), WS_STUB_LOG=str(self.log),
                 WS_STUB_SHOW=str(self.show), WS_STUB_DPKG=str(Path(self.tmp.name) / 'dpkg.txt'))
        return e

    def helper(self, command):
        e = self.env()
        e['SSH_ORIGINAL_COMMAND'] = command
        return subprocess.run([sys.executable, str(HELPER)], capture_output=True, text=True, env=e)

    def limited(self, only, command):
        """As sshd runs a forced command `workstation-host --only VERBS`."""
        e = self.env()
        if command is None:
            e.pop('SSH_ORIGINAL_COMMAND', None)
        else:
            e['SSH_ORIGINAL_COMMAND'] = command
        return subprocess.run([sys.executable, str(HELPER), '--only', only], capture_output=True, text=True, env=e)

    def guard(self, vmid, phase):
        return subprocess.run([sys.executable, str(GUARD), str(vmid), phase], capture_output=True, text=True,
                              env=self.env())

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def close(self):
        self.tmp.cleanup()


class HelperTest(unittest.TestCase):
    def setUp(self):
        self.h = HostEnv()

    def tearDown(self):
        self.h.close()

    def test_a_key_limited_to_some_verbs_runs_only_those(self):
        only = 'facts,snap-attach,snap-detach,snap-recover'
        self.assertEqual(self.h.limited(only, 'facts').returncode, 0)
        for command in ('prepare', 'gpu 9480 venus 4096 1', 'kiosk status', 'usb 9480 046d:c52b', '--only prepare'):
            p = self.h.limited(only, command)
            self.assertEqual(p.returncode, 2, command)
            self.assertIn('may not', json.loads(p.stdout)['error'])
        self.assertFalse([c for c in self.h.calls() if c.startswith(('qm set', 'apt-get', 'systemd-run'))])

    def test_a_limited_key_without_a_command_or_with_an_unknown_list_does_nothing(self):
        for only, command in (('facts', None), ('', 'facts'), ('fact', 'facts')):
            p = self.h.limited(only, command)
            self.assertEqual(p.returncode, 2, (only, command))

    def test_gpu_venus(self):
        p = self.h.helper('gpu 9480 venus 4096 1')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'qm set 9480 --vga none --args {VENUS_ARGS} --hookscript local:snippets/workstation-gpu-guard '
                      '--delete audio0', self.h.calls())

    def test_gpu_venus_two_screens(self):
        p = self.h.helper('gpu 9480 venus 4096 2')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'qm set 9480 --vga none --args {VENUS_ARGS},max_outputs=2 '
                      '--hookscript local:snippets/workstation-gpu-guard --delete audio0', self.h.calls())

    def test_gpu_virgl(self):
        p = self.h.helper('gpu 9481 virgl 0 1')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('qm set 9481 --vga virtio-gl,memory=256 --hookscript local:snippets/workstation-gpu-guard '
                      '--delete args,audio0', self.h.calls())

    def test_gpu_spice_for_the_host_display(self):
        p = self.h.helper('gpu 9480 venus 2048 1 spice 3840x2160')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'qm set 9480 --vga none --args {SPICE_ARGS} --audio0 device=ich9-intel-hda,driver=spice '
                      '--hookscript local:snippets/workstation-gpu-guard', self.h.calls())

    def test_usb(self):
        (self.h.root / 'etc/pve/qemu-server/9480.conf').write_text(
            'memory: 8192\ntags: workstation\nusb0: host=1111:2222\nusb2: host=3333:4444\n')
        p = self.h.helper('usb 9480 248a:8208,4842:0001')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('qm set 9480 --usb0 host=248a:8208 --usb1 host=4842:0001 --delete usb2', self.h.calls())
        p = self.h.helper('usb 9480 none')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('qm set 9480 --delete usb0,usb2', self.h.calls())

    def test_kiosk_direct(self):
        p = self.h.helper('kiosk set 10.0.0.80 HDMI-A-1 3840x2160 60 direct 9480')
        self.assertEqual(p.returncode, 0, p.stderr)
        env = (self.h.root / 'etc/workstation/kiosk.env').read_text()
        self.assertIn('WS_MODE=direct\n', env)
        self.assertIn('WS_SOCKET=/run/workstation/spice-9480.sock\n', env)
        st = json.loads(self.h.helper('kiosk status').stdout)
        self.assertEqual((st['mode'], st['vmid']), ('direct', 9480))

    def test_refusals_run_nothing(self):
        for cmd in ('gpu 9480;ls venus 4096 1', 'gpu 9480 x 4096 1', 'gpu 9480 venus 99999 1', 'gpu 9480 venus 4096 9',
                    'gpu 9482 venus 4096 1', 'gpu 9999 venus 4096 1', 'gpu 9480 venus 4096',
                    'kiosk set 10.0.0.80 HDMI-A-1x 1920x1080 60', 'kiosk set 1.2.3.4;id HDMI-A-1 1920x1080 60',
                    'kiosk set 10.0.0.80 HDMI-A-1 big 60', 'kiosk set 10.0.0.80 HDMI-A-1 1920x1080 999',
                    'kiosk pair 10.0.0.80 12a4', 'kiosk pair 10.0.0.80 12345', 'reboot', '', 'gpu "9480" venus 4096 1 extra',
                    "facts 'unterminated", 'gpu 9480 venus 2048 1 spice big', 'gpu 9480 venus 2048 1 sdl 3840x2160',
                    'usb 9480 248a:820', 'usb 9480 1111:2222,1111:2222', 'usb 9482 1111:2222',
                    'usb 9480 0001:0001,0001:0002,0001:0003,0001:0004,0001:0005',
                    'kiosk set 10.0.0.80 HDMI-A-1 3840x2160 60 direct 9482', 'kiosk set 10.0.0.80 HDMI-A-1 3840x2160 60 hdmi 9480'):
            with self.subTest(cmd):
                p = self.h.helper(cmd)
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertEqual([c for c in self.h.calls() if not c.startswith('logger')], [])

    def test_facts(self):
        p = self.h.helper('facts')
        self.assertEqual(p.returncode, 0, p.stderr)
        f = json.loads(p.stdout)
        self.assertEqual(f['render_node'], '/dev/dri/renderD128')
        self.assertEqual(f['gtt_total_mib'], 61 * 1024)
        self.assertEqual(f['gtt_used_mib'], 30 * 1024)
        self.assertEqual(f['mem_available_mib'], 50 * 1024)
        self.assertEqual(f['connectors'], {'HDMI-A-1': 'connected', 'DP-1': 'disconnected'})
        self.assertEqual(f['packages']['cage'], '0.2.0-2')
        self.assertIn('helper', f)
        self.assertFalse(f['prepared'])

    def test_kiosk_set_and_off(self):
        p = self.h.helper('kiosk set 10.0.0.80 HDMI-A-1,DP-1 1920x1080 60')
        self.assertEqual(p.returncode, 0, p.stderr)
        env = (self.h.root / 'etc/workstation/kiosk.env').read_text()
        self.assertIn('WS_ADDRESS=10.0.0.80\n', env)
        self.assertIn('WLR_DRM_CONNECTORS=HDMI-A-1,DP-1\n', env)
        self.assertIn('WS_RESOLUTION=1920x1080\n', env)
        self.assertIn('WS_FPS=60\n', env)
        self.assertIn('systemctl enable workstation-kiosk.service', self.h.calls())
        self.assertIn('systemctl restart workstation-kiosk.service', self.h.calls())
        p = self.h.helper('kiosk off')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('systemctl disable --now workstation-kiosk.service', self.h.calls())

    def test_kiosk_status(self):
        self.h.helper('kiosk set 10.0.0.80 HDMI-A-1 1920x1080 60')
        p = self.h.helper('kiosk status')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout), {'active': True, 'address': '10.0.0.80', 'connectors': ['HDMI-A-1'],
                                                'resolution': '1920x1080', 'fps': 60, 'mode': 'stream', 'vmid': None})

    def test_kiosk_pair(self):
        p = self.h.helper('kiosk pair 10.0.0.80 4711')
        self.assertEqual(p.returncode, 0, p.stderr)
        calls = self.h.calls()
        self.assertIn('systemctl stop workstation-kiosk.service', calls)
        run = next(c for c in calls if c.startswith('systemd-run'))
        self.assertIn('--unit=workstation-kiosk-pair', run)
        self.assertIn('--uid=ws-kiosk', run)
        self.assertIn('RemainAfterExit=yes', run)
        self.assertTrue(run.endswith('/opt/workstation/moonlight/AppRun pair 10.0.0.80 --pin 4711'), run)

    def moonlight_conf(self):
        return self.h.root / 'var/lib/workstation/kiosk/.config/Moonlight Game Streaming Project/Moonlight.conf'

    def test_kiosk_pair_forgets_earlier_hosts(self):
        conf = self.moonlight_conf()
        conf.parent.mkdir(parents=True)
        conf.write_text('[General]\ncertificate="client"\nuniqueid=abc\n\n[hosts]\n1\\manualaddress=10.0.0.99\n'
                        '1\\srvcert=@ByteArray(old)\nsize=1\n\n[gcmapping]\nsize=0\n')
        p = self.h.helper('kiosk pair 10.0.0.80 4711')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(conf.read_text(), '[General]\ncertificate="client"\nuniqueid=abc\n\n[gcmapping]\nsize=0\n')

    def test_kiosk_pair_status(self):
        running = 'LoadState=loaded\nActiveState=active\nSubState=running\nResult=success\n'
        for show, expected in (('LoadState=not-found\nActiveState=inactive\nSubState=dead\nResult=success\n', 'none'),
                               (running, 'pending'),
                               ('LoadState=loaded\nActiveState=active\nSubState=exited\nResult=success\n', 'failed'),
                               ('LoadState=loaded\nActiveState=failed\nSubState=failed\nResult=exit-code\n', 'failed')):
            with self.subTest(expected):
                self.h.show.write_text(show)
                p = self.h.helper('kiosk pair-status 10.0.0.80')
                self.assertEqual(json.loads(p.stdout), {'pairing': expected})

    def test_kiosk_paired_when_moonlight_holds_the_server_certificate(self):
        self.h.show.write_text('LoadState=loaded\nActiveState=active\nSubState=running\nResult=success\n')
        conf = self.moonlight_conf()
        conf.parent.mkdir(parents=True)
        conf.write_text('[hosts]\n1\\localaddress=10.0.0.80\n1\\manualaddress=10.0.0.80\n'
                        '1\\srvcert=@ByteArray(-----BEGIN CERTIFICATE-----\\nMIIC)\nsize=1\n')
        self.assertEqual(json.loads(self.h.helper('kiosk pair-status 10.0.0.81').stdout), {'pairing': 'pending'})
        self.assertEqual(json.loads(self.h.helper('kiosk pair-status 10.0.0.80').stdout), {'pairing': 'paired'})
        self.assertIn('systemctl stop workstation-kiosk-pair.service', self.h.calls())

    def test_prepare_checks_appimage(self):
        p = self.h.helper('prepare')
        self.assertEqual(p.returncode, 1)
        self.assertIn('checksum', p.stdout + p.stderr)
        self.assertFalse(any(c.startswith('unsquashfs') for c in self.h.calls()))

    def test_prepare(self):
        pins = self.h.root / 'etc/workstation/pins.json'
        pins.parent.mkdir(parents=True)
        pins.write_text(json.dumps({'moonlight': {'version': '6.2.0', 'sha256': hashlib.sha256(b'fake-appimage').hexdigest(),
                                                  'url': 'https://example.invalid/Moonlight.AppImage', 'offset': 4}}))
        p = self.h.helper('prepare')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        calls = self.h.calls()
        apt = next(c for c in calls if c.startswith('apt-get install'))
        for pkg in ('virgl-server', 'mesa-vulkan-drivers', 'cage', 'seatd', 'libopengl0', 'libva-drm2', 'libva-x11-2',
                    'libva-wayland2', 'mesa-va-drivers', 'squashfs-tools'):
            self.assertIn(pkg, apt.split())
        self.assertTrue(any(c.startswith('unsquashfs -o 4 ') for c in calls), calls)
        self.assertIn('pvesh set /storage/local --content iso,backup,vztmpl,import,snippets', calls)
        self.assertTrue(any(c.startswith('useradd --system') and c.endswith('ws-kiosk') for c in calls), calls)
        self.assertIn('systemctl enable --now seatd.service', calls)
        guard = self.h.root / 'var/lib/vz/snippets/workstation-gpu-guard'
        self.assertTrue(os.access(guard, os.X_OK))
        self.assertTrue((self.h.root / 'etc/systemd/system/workstation-kiosk.service').exists())
        self.assertTrue(os.access(self.h.root / 'opt/workstation/kiosk-launch', os.X_OK))
        self.assertTrue(os.access(self.h.root / 'opt/workstation/kiosk-session', os.X_OK))
        self.assertIn('systemctl try-restart workstation-kiosk.service', self.h.calls())
        self.assertEqual(json.loads(p.stdout)['moonlight'], '6.2.0')

    def test_prepare_keeps_existing_kiosk_user(self):
        (self.h.root / 'etc').mkdir(parents=True, exist_ok=True)
        (self.h.root / 'etc/passwd').write_text('root:x:0:0::/root:/bin/sh\nws-kiosk:x:990:990::/var/lib/workstation/kiosk:/usr/sbin/nologin\n')
        pins = self.h.root / 'etc/workstation/pins.json'
        pins.parent.mkdir(parents=True)
        pins.write_text(json.dumps({'moonlight': {'version': '6.2.0', 'sha256': hashlib.sha256(b'fake-appimage').hexdigest(),
                                                  'url': 'https://example.invalid/Moonlight.AppImage', 'offset': 4}}))
        p = self.h.helper('prepare')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(any(c.startswith('useradd') for c in self.h.calls()))

    def test_facts_prepared_after_prepare(self):
        self.test_prepare()
        dpkg = Path(self.h.tmp.name) / 'dpkg.txt'
        dpkg.write_text(''.join(f'{pkg} 1.0\n' for pkg in PACKAGES))
        self.assertTrue(json.loads(self.h.helper('facts').stdout)['prepared'])
        dpkg.write_text('cage 1.0\n')
        self.assertFalse(json.loads(self.h.helper('facts').stdout)['prepared'])


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.h = HostEnv()

    def tearDown(self):
        self.h.close()

    def test_allows_when_room(self):
        self.h.vm(9480, 'workstation', 8192, VENUS_ARGS)
        p = self.h.guard(9480, 'pre-start')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_refuses_when_gtt_short(self):
        self.h.vm(9480, 'workstation', 8192, VENUS_ARGS)
        self.h.set_gtt(total=61 * 1024, used=55 * 1024)
        p = self.h.guard(9480, 'pre-start')
        self.assertEqual(p.returncode, 1)
        self.assertIn('GPU memory', p.stdout + p.stderr)

    def test_refuses_when_memory_short(self):
        self.h.vm(9480, 'workstation', 8192, VENUS_ARGS)
        self.h.set_mem_available(12 * 1024)
        p = self.h.guard(9480, 'pre-start')
        self.assertEqual(p.returncode, 1)
        self.assertIn('memory', p.stdout + p.stderr)

    def test_virgl_counts_no_gtt(self):
        self.h.set_gtt(total=61 * 1024, used=60 * 1024)
        p = self.h.guard(9481, 'pre-start')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_margins_from_file(self):
        self.h.vm(9480, 'workstation', 8192, VENUS_ARGS)
        (self.h.root / 'etc/workstation').mkdir(parents=True, exist_ok=True)
        (self.h.root / 'etc/workstation/guard.env').write_text('GTT_MARGIN_MIB=30000\n')
        p = self.h.guard(9480, 'pre-start')
        self.assertEqual(p.returncode, 1)

    def test_spice_socket_for_the_kiosk(self):
        self.h.vm(9480, 'workstation', 8192, SPICE_ARGS)
        self.assertEqual(self.h.guard(9480, 'pre-start').returncode, 0)
        self.assertIn('install -d -m 0750 -g ws-kiosk /run/workstation', self.h.calls())
        self.assertEqual(self.h.guard(9480, 'post-start').returncode, 0)
        self.assertIn('chgrp ws-kiosk /run/workstation/spice-9480.sock', self.h.calls())
        self.assertIn('chmod 0660 /run/workstation/spice-9480.sock', self.h.calls())

    def test_other_phases_pass(self):
        self.h.set_gtt(total=61 * 1024, used=61 * 1024)
        self.h.vm(9480, 'workstation', 8192, VENUS_ARGS)
        for phase in ('post-start', 'pre-stop', 'post-stop'):
            self.assertEqual(self.h.guard(9480, phase).returncode, 0)


if __name__ == '__main__':
    unittest.main()


class KioskSessionTest(unittest.TestCase):
    """kiosk-session ends when Moonlight reports the end of the stream, so systemd starts a new session."""

    def test_ends_when_the_stream_ends(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / 'moonlight'
            args = Path(tmp) / 'args'
            fake.write_text('#!/bin/sh\nprintf "%s\\n" "$*" > "$ARGS_FILE"\n'
                            'echo "00:00:04 - SDL Info (0): Starting video stream..."\n'
                            'echo "00:02:49 - Qt Critical: Connection terminated"\n'
                            'exec sleep 60\n')
            fake.chmod(0o755)
            env = dict(os.environ, WS_MOONLIGHT=str(fake), ARGS_FILE=str(args), WS_ADDRESS='10.0.0.80',
                       WS_RESOLUTION='1920x1080', WS_FPS='60')
            p = subprocess.run(['bash', str(ROOT / 'host/kiosk/kiosk-session')], env=env, capture_output=True,
                               text=True, timeout=10)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn('Connection terminated', p.stdout)
            self.assertEqual(args.read_text().split(), ['stream', '10.0.0.80', 'Desktop', '--resolution', '1920x1080',
                                                        '--fps', '60', '--display-mode', 'fullscreen'])

    def test_direct_mode_shows_the_spice_socket(self):
        with tempfile.TemporaryDirectory() as tmp:
            import socket as sk
            sock_path = Path(tmp) / 'spice.sock'
            server = sk.socket(sk.AF_UNIX)
            server.bind(str(sock_path))
            fake = Path(tmp) / 'remote-viewer'
            args = Path(tmp) / 'args'
            fake.write_text('#!/bin/sh\nprintf "%s\\n" "$*" > "$ARGS_FILE"\n')
            fake.chmod(0o755)
            asound = Path(tmp) / 'asound'
            for i, present in enumerate((0, 1)):
                (asound / 'card0').mkdir(parents=True, exist_ok=True)
                (asound / f'card0/eld#0.{i}').write_text(f'monitor_present\t\t{present}\n')
            for pcm, i in ((3, 0), (7, 1)):
                (asound / f'card0/pcm{pcm}p').mkdir()
                (asound / f'card0/pcm{pcm}p/info').write_text(f'card: 0\ndevice: {pcm}\nid: HDMI {i}\nname: HDMI {i}\n')
            env = dict(os.environ, WS_REMOTE_VIEWER=str(fake), ARGS_FILE=str(args), WS_MODE='direct',
                       WS_SOCKET=str(sock_path), WS_ASOUND=str(asound), HOME=tmp)
            p = subprocess.run(['bash', str(ROOT / 'host/kiosk/kiosk-session')], env=env, capture_output=True,
                               text=True, timeout=10)
            server.close()
            self.assertNotEqual(p.returncode, 0)
            self.assertEqual(args.read_text().split(), ['--kiosk', '--kiosk-quit', 'on-disconnect',
                                                        f'spice+unix://{sock_path}'])
            # the VM's sound goes to the HDMI output that has a monitor (the TV)
            self.assertIn('slave.pcm "hw:0,7"', (Path(tmp) / '.asoundrc').read_text())
