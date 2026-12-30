import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from workstation.config import load_config  # noqa: E402
from workstation.guest import Guest, guest_document  # noqa: E402
from workstation.ssh import SshRunner  # noqa: E402

PROVISION = ROOT / 'guest/provision.py'


def document(**over):
    doc = {
        'address': '10.0.0.80',
        'users': [
            {'name': 'anna', 'password': 'pw-anna-123', 'console': True, 'browser': False},
            {'name': 'ben', 'password': 'pw-ben-456', 'console': False, 'browser': True},
            {'name': 'carl', 'password': 'pw-carl-789', 'console': False, 'browser': True},
        ],
        'screens': 1,
        'browser': {'enabled': True, 'allowed_networks': ['10.0.0.0/24', 'fd00::/64'], 'tls_cert': None, 'tls_key': None},
        'stream': {'enabled': True, 'allowed_networks': ['192.168.5.0/24']},
        'source_network': '10.0.9.0/24',
        'console_resolution': '1920x1080',
    }
    doc.update(over)
    return doc


class ProvisionDryRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'root'
        self.log = Path(self.tmp.name) / 'commands.log'

    def tearDown(self):
        self.tmp.cleanup()

    def run_provision(self, doc, *args):
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        p = subprocess.run([sys.executable, str(PROVISION), *args], input=json.dumps(doc), capture_output=True,
                           text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout.strip().splitlines()[-1])

    def commands(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def read(self, path):
        return (self.root / path.lstrip('/')).read_text()

    def exists(self, path):
        return (self.root / path.lstrip('/')).exists()

    def snapshot(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in sorted(self.root.rglob('*')) if p.is_file()}

    def tv_document(self):
        sys.path.insert(0, str(ROOT / 'guest'))
        import mood as moodlib
        users = [{'name': 'tv', 'password': 'pw-tv-123', 'console': True, 'browser': False}]
        return document(users=users, session='tv', bundles=[], mood=moodlib.from_palette('ocean', 3),
                        tv={'apps': ['jellyfin', 'youtube', 'netflix'], 'jellyfin_url': 'https://jf.example.internal'},
                        ambilight={'wled': '10.0.0.50', 'port': 4048, 'bottom_gap': 0.07,
                                   'edges': [{'side': 'bottom', 'count': 36, 'direction': 'right_to_left'},
                                             {'side': 'left', 'count': 43, 'direction': 'bottom_to_top'},
                                             {'side': 'top', 'count': 79, 'direction': 'left_to_right'},
                                             {'side': 'right', 'count': 43, 'direction': 'top_to_bottom'},
                                             {'side': 'bottom', 'count': 39, 'direction': 'right_to_left'}]},
                        cec=True, stream={'enabled': False, 'allowed_networks': []},
                        browser={'enabled': True, 'allowed_networks': ['10.0.0.0/24'], 'tls_cert': None, 'tls_key': None,
                                 'mirror_console': True},
                        console_resolution='3840x2160')

    def test_tv_session(self):
        result = self.run_provision(self.tv_document())
        conf = self.read('/etc/lightdm/lightdm.conf.d/50-workstation.conf')
        self.assertIn('autologin-user=tv', conf)
        self.assertIn('autologin-session=workstation-tv', conf)
        script = self.read('/usr/local/bin/workstation-tv-session')
        self.assertIn('xset s off -dpms', script)
        self.assertIn('xrandr -s 3840x2160', script)
        self.assertIn('tvhome.py browser', script)
        self.assertIn('ambilight.py configure', script)
        self.assertIn('tvcec.py', script)
        self.assertEqual(json.loads(self.read('/etc/workstation/tv.json'))['apps'], ['jellyfin', 'youtube', 'netflix'])
        self.assertIn('XF86HomePage', self.read('/home/tv/.config/openbox/tv-rc.xml'))
        self.assertTrue(self.exists('/usr/local/lib/workstation/tvhome/index.html'))
        amb = json.loads(self.read('/etc/workstation/ambilight.json'))
        self.assertEqual(sum(e['count'] for e in amb['edges']), 240)
        # the TV screen in the browser: a KasmVNC session of the console user that mirrors display :0
        self.assertEqual(result['kasm'][0]['user'], 'tv')
        self.assertTrue(result['kasm'][0]['mirror'])
        self.assertIn('kasmxproxy -a :0', self.read('/home/tv/.vnc/xstartup'))
        self.assertIn('while :; do', self.read('/home/tv/.vnc/xstartup'))  # follows console restarts
        argv = [c['argv'] for c in self.commands()]
        install = next(a for a in argv if a[:2] == ['apt-get', 'install'] and 'openbox' in a)
        for pkg in ('openbox', 'flatpak', 'hyperhdr', 'cec-utils'):
            self.assertIn(pkg, install)
        flat = next(a for a in argv if a[:2] == ['flatpak', 'install'])
        self.assertIn('org.mozilla.firefox', flat)
        self.assertIn('org.jellyfin.JellyfinDesktop', flat)
        self.assertIn('signed-by=/usr/share/keyrings/hyperhdr.asc', self.read('/etc/apt/sources.list.d/hyperhdr.list'))
        # the TV has no Xfce rice: the launcher follows the mood itself
        self.assertEqual(json.loads(self.read('/etc/workstation/mood.json'))['id'], 'ocean')
        self.assertFalse(self.exists('/home/tv/.config/gtk-3.0/gtk.css'))

    def test_desktop_rice_and_bundles(self):
        sys.path.insert(0, str(ROOT / 'guest'))
        import mood as moodlib
        doc = document(bundles=['dev', 'creative'], mood=moodlib.from_palette('cyber'), usb_remote='usbip')
        self.run_provision(doc)
        for user in ('anna', 'ben', 'carl'):
            svg = self.read(f'/home/{user}/.local/share/workstation/wallpaper-cyber.svg')
            self.assertIn('#070F19', svg)
            self.assertIn('#32DBE8', svg)
            self.assertIn('accent_bg_color #32DBE8', self.read(f'/home/{user}/.config/gtk-3.0/gtk.css'))
            self.assertEqual(json.loads(self.read(f'/home/{user}/.local/share/workstation/rice.json'))['label_rgba'][3], 1.0)
            self.assertIn('ws-rice-session', self.read(f'/home/{user}/.config/autostart/workstation-rice.desktop'))
        self.assertEqual(self.read('/etc/workstation/mood-users').split(), ['anna', 'ben', 'carl'])
        argv = [c['argv'] for c in self.commands()]
        install = next(a for a in argv if a[:2] == ['apt-get', 'install'] and 'xfce4' in a)
        for pkg in ('blender', 'kdenlive', 'git', 'papirus-icon-theme', 'linux-tools-common'):
            self.assertIn(pkg, install)
        self.assertIn('com.visualstudio.code', next(a for a in argv if a[:2] == ['flatpak', 'install']))
        self.assertIn('NOPASSWD: /usr/local/sbin/ws-usb-root', self.read('/etc/sudoers.d/workstation-usb'))
        self.assertIn(['visudo', '-cf', '/etc/sudoers.d/workstation-usb.new'], argv)
        self.assertIn('vhci-hcd', self.read('/etc/modules-load.d/workstation-usbip.conf'))
        # users reach the workstation over SSH from their own networks, each may open only their tunnel port
        sshd = self.read('/etc/ssh/sshd_config.d/50-workstation-usb.conf')
        self.assertIn('Match User ben\n    PasswordAuthentication yes\n    AllowTcpForwarding remote\n'
                      '    PermitListen localhost:32001 127.0.0.1:32001', sshd)
        self.assertIn('Match User anna\n', sshd)  # the console user streams with Moonlight and may bring USB too
        self.assertIn(['sshd', '-t'], argv)
        nft = self.read('/etc/nftables.conf')
        self.assertIn('ip saddr 10.0.0.0/24 tcp dport 22 accept', nft)
        self.assertIn('ip6 saddr fd00::/64 tcp dport 22 accept', nft)
        # off again: the drop-in goes
        self.run_provision(document())
        self.assertFalse(self.exists('/etc/ssh/sshd_config.d/50-workstation-usb.conf'))

    def test_timezone(self):
        self.run_provision(document(timezone='Europe/Berlin'))
        self.assertIn(['timedatectl', 'set-timezone', 'Europe/Berlin'], [c['argv'] for c in self.commands()])

    def test_bad_timezone_refused(self):
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        p = subprocess.run([sys.executable, str(PROVISION)], input=json.dumps(document(timezone='../etc/passwd')),
                           capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 2)

    def test_mood_command_rewrites_the_rice(self):
        sys.path.insert(0, str(ROOT / 'guest'))
        import mood as moodlib
        self.run_provision(document(mood=moodlib.from_palette('cyber')))
        out = self.run_provision(moodlib.from_palette('forest', 7), 'mood')
        self.assertEqual((out['mood'], out['revision']), ('forest', 7))
        self.assertIn('#78AC68', self.read('/home/ben/.local/share/workstation/wallpaper-forest.svg'))
        self.assertFalse(self.exists('/home/ben/.local/share/workstation/wallpaper-cyber.svg'))
        self.assertEqual(json.loads(self.read('/etc/workstation/mood.json'))['id'], 'forest')
        # apply again with the same configured mood keeps the mood set live ...
        self.run_provision(document(mood=moodlib.from_palette('cyber')))
        self.assertEqual(json.loads(self.read('/etc/workstation/mood.json'))['id'], 'forest')
        # ... a new mood in the configuration wins
        self.run_provision(document(mood=moodlib.from_palette('ocean')))
        self.assertEqual(json.loads(self.read('/etc/workstation/mood.json'))['id'], 'ocean')

    def test_bad_mood_refused(self):
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        bad = {'version': 1, 'id': 'x', 'colors': {'background': 'red'}, 'motion': {'intensity': 5}}
        p = subprocess.run([sys.executable, str(PROVISION), 'mood'], input=json.dumps(bad), capture_output=True,
                           text=True, env=env)
        self.assertEqual(p.returncode, 2)

    def test_users_and_passwords(self):
        self.run_provision(document())
        cmds = self.commands()
        for name, groups in (('anna', 'render,video,ssl-cert,input'), ('ben', 'render,video,ssl-cert'),
                             ('carl', 'render,video,ssl-cert')):
            add = [c for c in cmds if c['argv'][:1] == ['useradd'] and c['argv'][-1] == name]
            self.assertEqual(len(add), 1, name)
            self.assertIn(groups, add[0]['argv'])
        chpasswd = [c for c in cmds if c['argv'] == ['chpasswd']]
        self.assertEqual(len(chpasswd), 1)
        self.assertEqual(chpasswd[0]['stdin'], 'anna:pw-anna-123\nben:pw-ben-456\ncarl:pw-carl-789\n')
        for c in cmds:
            for pw in ('pw-anna-123', 'pw-ben-456', 'pw-carl-789'):
                self.assertFalse(any(pw in a for a in c['argv']), c)

    def test_only_console_holders_may_read_and_inject_input(self):
        # /dev/input and /dev/uinput belong to group input: a member reads every keyboard of the
        # console and can type into it. A browser-only person gets no such right, and loses it.
        (self.root / 'etc').mkdir(parents=True)
        (self.root / 'etc/group').write_text('input:x:994:anna,ben,carl\nvideo:x:44:carl\n')
        self.run_provision(self.multi_console_document())
        cmds = [c['argv'] for c in self.commands()]
        for name in ('anna', 'ben'):
            add = next(a for a in cmds if a[:1] == ['useradd'] and a[-1] == name)
            self.assertIn('render,video,ssl-cert,input', add)
        add = next(a for a in cmds if a[:1] == ['useradd'] and a[-1] == 'carl')
        self.assertIn('render,video,ssl-cert', add)
        self.assertIn(['gpasswd', '-d', 'carl', 'input'], cmds)  # was a member before (see /etc/group)
        self.assertFalse([a for a in cmds if a[:1] == ['gpasswd'] and a[2] in ('anna', 'ben')])

    KEEP = '/etc/cloud/cloud.cfg.d/99-workstation.cfg'

    def test_cloud_init_keeps_the_host_keys(self):
        self.run_provision(document())
        self.assertIn('ssh_deletekeys: false\n', self.read(self.KEEP))

    def test_keeping_the_host_keys_can_be_done_on_its_own(self):
        self.run_provision({}, 'keep-host-keys')
        self.assertIn('ssh_deletekeys: false\n', self.read(self.KEEP))

    DUMPS = '/etc/sysctl.d/60-workstation-no-dumps.conf'

    def test_crash_dumps_are_off(self):
        self.run_provision(document())
        self.assertIn('kernel.core_pattern=|/bin/false\n', self.read(self.DUMPS))
        cmds = [c['argv'] for c in self.commands()]
        self.assertIn(['systemctl', 'mask', '--now', 'apport.service'], cmds)
        self.assertIn(['sysctl', '-q', '-p', self.DUMPS], cmds)

    def test_crash_dumps_come_back_when_asked_for(self):
        self.run_provision(document())
        self.run_provision(document(crash_dumps=True))
        self.assertFalse(self.exists(self.DUMPS))
        cmds = [c['argv'] for c in self.commands()]
        self.assertIn(['systemctl', 'unmask', 'apport.service'], cmds)
        self.assertIn(['systemctl', 'enable', '--now', 'apport.service'], cmds)

    def test_console_user(self):
        self.run_provision(document())
        conf = self.read('/etc/lightdm/lightdm.conf.d/50-workstation.conf')
        self.assertIn('autologin-user=anna', conf)
        self.assertIn('autologin-session=xfce', conf)
        sun = self.read('/home/anna/.config/sunshine/sunshine.conf')
        for line in ('capture = x11', 'encoder = software', 'channels = 2', 'origin_web_ui_allowed = pc'):
            self.assertIn(line, sun)
        self.assertIn('app-dev.lizardbyte.app.Sunshine.service', self.read('/home/anna/.config/autostart/workstation-sunshine.desktop'))
        self.assertFalse(self.exists('/etc/workstation/kasm/anna.env'))

    def test_a_browser_session_of_the_console_user_leaves_sunshine_and_the_screen_alone(self):
        # found when an update restarted the browser desktop: its autostart moved Sunshine to it
        self.run_provision(document())
        for name in ('workstation-sunshine', 'workstation-console'):
            self.assertIn('case $DISPLAY in :0|:0.*)', self.read(f'/home/anna/.config/autostart/{name}.desktop'))

    def test_software_encoder_settings(self):
        self.run_provision(document())
        sun = self.read('/home/anna/.config/sunshine/sunshine.conf')
        self.assertIn('sw_preset = superfast\n', sun)
        self.assertIn('min_threads = 2\n', sun)
        doc = document()
        doc['stream'].update(encoder_preset='ultrafast', encoder_threads=4)
        self.run_provision(doc)
        sun = self.read('/home/anna/.config/sunshine/sunshine.conf')
        self.assertIn('sw_preset = ultrafast\n', sun)
        self.assertIn('min_threads = 4\n', sun)

    def test_bad_encoder_settings_refused(self):
        for bad in ({'encoder_preset': 'fast\nkey = x'}, {'encoder_threads': 0}, {'encoder_threads': '4'}):
            doc = document()
            doc['stream'].update(bad)
            p = self.provision_failing(doc)
            self.assertEqual(p.returncode, 2, f'{bad}: {p.stdout}')

    def test_user_directories_belong_to_the_user(self):
        self.run_provision(document())
        chowns = [c['argv'][1:] for c in self.commands() if c['argv'][:1] == ['chown']]
        for owner, d in (('ben', '/home/ben/.vnc'), ('carl', '/home/carl/.vnc'), ('anna', '/home/anna/.config'),
                         ('anna', '/home/anna/.config/autostart'), ('anna', '/home/anna/.config/sunshine')):
            self.assertIn([f'{owner}:{owner}', d], chowns)
        self.assertFalse([c for c in chowns if c[-1] in ('/home', '/home/anna', '/home/ben', '/home/carl')], chowns)

    def provision_failing(self, doc):
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        return subprocess.run([sys.executable, str(PROVISION)], input=json.dumps(doc), capture_output=True,
                              text=True, env=env)

    def test_symlinked_user_directory_is_refused(self):
        # A user who replaces ~/.vnc with a link to /etc must not get files written or chowned there.
        (self.root / 'etc').mkdir(parents=True)
        (self.root / 'home/ben').mkdir(parents=True)
        (self.root / 'home/ben/.vnc').symlink_to(self.root / 'etc')
        p = self.provision_failing(document())
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('symbolic link', p.stdout + p.stderr)
        self.assertFalse((self.root / 'etc/kasmvnc.yaml').exists())
        chowns = [c['argv'] for c in self.commands() if c['argv'][:1] == ['chown']]
        self.assertFalse([c for c in chowns if c[-1] == '/home/ben/.vnc'], chowns)

    def test_no_recursive_chown_in_a_home(self):
        self.run_provision(document())
        cmds = [c['argv'] for c in self.commands()]
        self.assertFalse([c for c in cmds if c[:2] == ['chown', '-R']], cmds)
        self.assertIn(['runuser', '-u', 'anna', '--', 'install', '-d', '-m', '0700', '/home/anna/.config/sunshine'], cmds)

    def test_planted_temporary_link_is_not_followed(self):
        victim = self.root / 'etc/shadow'
        victim.parent.mkdir(parents=True)
        victim.write_text('root:secret\n')
        (self.root / 'home/ben/.vnc').mkdir(parents=True)
        (self.root / 'home/ben/.vnc/xstartup.tmp').symlink_to(victim)
        self.run_provision(document())
        self.assertEqual(victim.read_text(), 'root:secret\n')
        self.assertIn('startxfce4', self.read('/home/ben/.vnc/xstartup'))

    def kasm_units(self, user='ben'):
        return [c['argv'] for c in self.commands() if c['argv'][:1] == ['systemctl']
                and f'workstation-kasm@{user}.service' in c['argv']]

    def test_second_run_keeps_browser_sessions(self):
        # A repeated apply must not end logged-in desktops; only a change restarts a session.
        tls = self.root / 'etc/workstation/tls'
        tls.mkdir(parents=True)
        (tls / 'cert.pem').write_text('cert')
        self.run_provision(document())
        self.log.unlink()
        self.run_provision(document())
        self.assertEqual(self.kasm_units(), [['systemctl', 'enable', 'workstation-kasm@ben.service'],
                                             ['systemctl', 'start', 'workstation-kasm@ben.service']])

    def test_changed_session_file_restarts_only_that_session(self):
        tls = self.root / 'etc/workstation/tls'
        tls.mkdir(parents=True)
        (tls / 'cert.pem').write_text('cert')
        self.run_provision(document())
        self.log.unlink()
        (self.root / 'home/ben/.vnc/xstartup').write_text('edited')
        self.run_provision(document())
        self.assertIn(['systemctl', 'restart', 'workstation-kasm@ben.service'], self.kasm_units('ben'))
        self.assertNotIn(['systemctl', 'restart', 'workstation-kasm@carl.service'], self.kasm_units('carl'))

    def test_new_certificate_restarts_sessions(self):
        self.run_provision(document())
        self.log.unlink()
        self.run_provision(document())  # dry run: no cert exists, so one is generated again
        self.assertIn(['systemctl', 'restart', 'workstation-kasm@ben.service'], self.kasm_units())

    def test_browser_session_started_once(self):
        self.run_provision(document())
        units = [c['argv'] for c in self.commands() if c['argv'][:1] == ['systemctl'] and 'workstation-kasm@ben.service' in c['argv']]
        self.assertEqual(units, [['systemctl', 'enable', 'workstation-kasm@ben.service'],
                                 ['systemctl', 'restart', 'workstation-kasm@ben.service']])

    def test_console_display_manager_started(self):
        self.run_provision(document())
        lightdm = [c['argv'] for c in self.commands() if c['argv'][-1:] == ['lightdm.service']]
        self.assertEqual(lightdm[-1], ['systemctl', 'restart', 'lightdm.service'])
        self.log.unlink()
        self.run_provision(document())
        lightdm = [c['argv'] for c in self.commands() if c['argv'][-1:] == ['lightdm.service']]
        self.assertEqual(lightdm[-1], ['systemctl', 'start', 'lightdm.service'])

    def test_console_restarted_when_sunshine_autostart_changes(self):
        self.run_provision(document())
        (self.root / 'home/anna/.config/autostart/workstation-sunshine.desktop').write_text('old\n')
        self.log.unlink()
        self.run_provision(document())
        lightdm = [c['argv'] for c in self.commands() if c['argv'][-1:] == ['lightdm.service']]
        self.assertEqual(lightdm[-1], ['systemctl', 'restart', 'lightdm.service'])

    def test_console_never_locks_or_blanks(self):
        self.run_provision(document(console_resolution='2560x1440'))
        self.assertIn('Hidden=true', self.read('/home/anna/.config/autostart/light-locker.desktop'))
        console = self.read('/home/anna/.config/autostart/workstation-console.desktop')
        self.assertIn('xset s off -dpms', console)
        self.assertIn('xrandr -s 2560x1440', console)
        power = self.read('/home/anna/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-power-manager.xml')
        self.assertIn('name="dpms-enabled" type="bool" value="false"', power)
        self.assertIn('name="blank-on-ac" type="int" value="0"', power)

    def test_xfce_leaves_screen_layout_to_the_session(self):
        # KasmVNC adds a screen per browser window; Xfce's display daemon must not
        # ask about it or save a profile that switches a screen off later.
        self.run_provision(document())
        xml = self.read('/etc/xdg/xfce4/xfconf/xfce-perchannel-xml/displays.xml')
        self.assertIn('<property name="Notify" type="int" value="0"/>', xml)
        self.assertIn('<property name="AutoEnableProfiles" type="bool" value="false"/>', xml)

    def test_console_locks_as_usual_when_not_streamed(self):
        # The lock is only given up for streaming; without a stream the console keeps Xfce's defaults.
        self.run_provision(document())
        self.run_provision(document(stream={'enabled': False, 'allowed_networks': []}))
        for f in ('/home/anna/.config/autostart/light-locker.desktop',
                  '/home/anna/.config/autostart/workstation-console.desktop',
                  '/home/anna/.config/autostart/workstation-sunshine.desktop',
                  '/home/anna/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-power-manager.xml'):
            self.assertFalse(self.exists(f), f)

    def test_own_power_settings_kept_when_not_streamed(self):
        own = self.root / 'home/anna/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-power-manager.xml'
        own.parent.mkdir(parents=True)
        own.write_text('<channel name="xfce4-power-manager"/>\n')
        self.run_provision(document(stream={'enabled': False, 'allowed_networks': []}))
        self.assertEqual(own.read_text(), '<channel name="xfce4-power-manager"/>\n')

    def test_removal_follows_no_link(self):
        elsewhere = self.root / 'etc/xdg/autostart'
        elsewhere.mkdir(parents=True)
        (elsewhere / 'workstation-sunshine.desktop').write_text('system file')
        (self.root / 'home/anna/.config').mkdir(parents=True)
        (self.root / 'home/anna/.config/autostart').symlink_to(elsewhere)
        p = self.provision_failing(document(stream={'enabled': False, 'allowed_networks': []}))
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual((elsewhere / 'workstation-sunshine.desktop').read_text(), 'system file')

    def test_bad_console_resolution(self):
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        p = subprocess.run([sys.executable, str(PROVISION)], input=json.dumps(document(console_resolution='1x1; rm')),
                           capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 2, p.stdout)

    def test_browser_sessions(self):
        result = self.run_provision(document())
        self.assertEqual(self.read('/etc/workstation/kasm/ben.env'), 'WS_DISPLAY=10\n')
        self.assertEqual(self.read('/etc/workstation/kasm/carl.env'), 'WS_DISPLAY=11\n')
        ben = self.read('/home/ben/.vnc/kasmvnc.yaml')
        self.assertIn('websocket_port: 8443', ben)
        self.assertIn('require_ssl: true', ben)
        self.assertIn('pem_certificate: /etc/workstation/tls/cert.pem', ben)
        self.assertIn('websocket_port: 8444', self.read('/home/carl/.vnc/kasmvnc.yaml'))
        self.assertIn('MESA_VK_WSI_DEBUG=sw', self.read('/home/ben/.vnc/xstartup'))
        unit = self.read('/etc/systemd/system/workstation-kasm@.service')
        self.assertIn('User=%i', unit)
        # the session writes its X cookie into the home: start only once /home is mounted
        self.assertIn('RequiresMountsFor=/home', unit)
        self.assertIn('-hw3d -drinode /dev/dri/renderD128', unit)
        kasmpw = [c for c in self.commands() if c['argv'][:1] == ['runuser'] and 'kasmvncpasswd' in c['argv']]
        self.assertEqual([c['stdin'] for c in kasmpw], ['pw-ben-456\npw-ben-456\n', 'pw-carl-789\npw-carl-789\n'])
        self.assertEqual([(k['user'], k['port']) for k in result['kasm']], [('ben', 8443), ('carl', 8444)])
        enabled = [c['argv'] for c in self.commands() if c['argv'][:2] == ['systemctl', 'enable']]
        self.assertIn(['systemctl', 'enable', 'workstation-kasm@ben.service'], enabled)

    def fake_kasm_www(self):
        www = self.root / 'usr/share/kasmvnc/www'
        (www / 'assets').mkdir(parents=True)
        for name in ('index.html', 'vnc.html'):
            (www / name).write_text('<!DOCTYPE html><html><head><title>KasmVNC</title></head><body></body></html>')
        (www / 'package.json').write_text('{}')

    def test_browser_stream_profile_wan(self):
        # Outside the lab the browser gets H.264 at 30 frames per second (measured: 24 fps and
        # 960x540 scaling by default); the client defaults come from a page copy served instead.
        self.fake_kasm_www()
        self.run_provision(document())
        apt = [c['argv'] for c in self.commands() if c['argv'][:2] == ['apt-get', 'install']]
        self.assertTrue(any('libavcodec62' in a and 'libswscale9' in a for a in apt))
        index = self.read('/etc/workstation/kasm-www/index.html')
        self.assertIn("framerate_streaming_mode:'30'", index)
        self.assertIn("video_stream_quality:'20'", index)
        self.assertIn("'wan-1'", index)
        self.assertLess(index.index('<script>'), index.index('<title>'))
        self.assertTrue((self.root / 'etc/workstation/kasm-www/package.json').is_symlink())
        self.assertIn('httpd_directory: /etc/workstation/kasm-www', self.read('/home/ben/.vnc/kasmvnc.yaml'))

    def test_browser_stream_profiles_differ(self):
        self.fake_kasm_www()
        for quality, fps, crf in (('lan', '60', '20'), ('mobile', '30', '15')):
            doc = document()
            doc['browser']['quality'] = quality
            self.run_provision(doc)
            index = self.read('/etc/workstation/kasm-www/index.html')
            self.assertIn(f"framerate_streaming_mode:'{fps}'", index)
            self.assertIn(f"video_stream_quality:'{crf}'", index)
            self.assertIn(f"'{quality}-1'", index)

    def test_phone_controls_are_served_with_the_client_page(self):
        self.fake_kasm_www()
        assets = self.root / 'usr/share/kasmvnc/www/assets'
        assets.mkdir(parents=True, exist_ok=True)
        (assets / '368_kasm_logo_only_192x192-abc.png').write_bytes(b'png')
        self.run_provision(document())
        index = self.read('/etc/workstation/kasm-www/index.html')
        self.assertIn('<script src="./ws-phone.js"></script>', index)
        self.assertIn('href="./ws-phone.css"', index)
        self.assertLess(index.index('ws_stream_profile'), index.index('ws-phone.js'))  # the phone values win
        self.assertIn('"video_stream_quality": "15"', index)  # a phone starts with the mobile profile
        self.assertNotIn('http://', index.split('<title>')[0])
        self.assertIn('pointer: coarse', self.read('/etc/workstation/kasm-www/ws-phone.js'))
        self.assertIn('html.ws-phone', self.read('/etc/workstation/kasm-www/ws-phone.css'))
        manifest = json.loads(self.read('/etc/workstation/kasm-www/ws-manifest.webmanifest'))
        self.assertEqual((manifest['display'], manifest['start_url']), ('standalone', './'))
        self.assertEqual(manifest['icons'][0]['src'], './assets/368_kasm_logo_only_192x192-abc.png')
        self.run_provision(document())  # a second apply keeps them
        self.assertTrue((self.root / 'etc/workstation/kasm-www/ws-phone.js').is_file())

    def test_browser_mirror_gets_the_same_keys_as_the_console(self):
        self.run_provision(self.one_desktop_document())
        xstartup = self.read('/home/anna/.vnc/xstartup')
        self.assertIn('ws-keys "$DISPLAY" :0', xstartup)
        self.assertIn("keycode 219 = adiaeresis Adiaeresis", self.read('/usr/local/bin/ws-keys'))
        apt = [c['argv'] for c in self.commands() if c['argv'][:2] == ['apt-get', 'install']]
        self.assertTrue(any('x11-xserver-utils' in a for a in apt))

    def test_browser_quality_off_leaves_kasmvnc_alone(self):
        self.fake_kasm_www()
        doc = document()
        doc['browser']['quality'] = 'off'
        self.run_provision(doc)
        self.assertFalse(self.exists('/etc/workstation/kasm-www'))
        self.assertNotIn('httpd_directory', self.read('/home/ben/.vnc/kasmvnc.yaml'))
        apt = [c['argv'] for c in self.commands() if c['argv'][:2] == ['apt-get', 'install']]
        self.assertFalse(any('libavcodec62' in a for a in apt))

    def test_bad_browser_quality_refused(self):
        doc = document()
        doc['browser']['quality'] = 'fast'
        p = subprocess.run([sys.executable, str(PROVISION)], input=json.dumps(doc), capture_output=True, text=True,
                           env=dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log)))
        self.assertEqual(p.returncode, 2, p.stdout)

    def multi_console_document(self, follow=True):
        return document(console_users=['ben'], follow_console=follow)

    def test_console_users_prepared(self):
        self.run_provision(self.multi_console_document())
        self.assertEqual(self.read('/etc/workstation/console-users'), 'anna\nben\n')
        self.assertIn('autologin-user=anna', self.read('/etc/lightdm/lightdm.conf.d/50-workstation.conf'))
        for user in ('anna', 'ben'):
            conf = self.read(f'/home/{user}/.config/sunshine/sunshine.conf')
            self.assertIn('file_state = /var/lib/workstation/sunshine/sunshine_state.json', conf)
            self.assertIn('pkey = /var/lib/workstation/sunshine/cakey.pem', conf)
            # only the GPU console (display :0) starts Sunshine, never a browser session of the same user
            self.assertIn('case $DISPLAY in :0|:0.*)', self.read(f'/home/{user}/.config/autostart/workstation-sunshine.desktop'))
            self.assertIn('case $DISPLAY in :0|:0.*)', self.read(f'/home/{user}/.config/autostart/workstation-console.desktop'))
        apps = json.loads(self.read('/home/ben/.config/sunshine/apps.json'))['apps']
        self.assertEqual([a['name'] for a in apps], ['Desktop (anna)', 'Desktop (ben)'])
        self.assertEqual(apps[1]['prep-cmd'][0]['do'], 'sudo -n /usr/local/sbin/ws-console-switch ben')
        self.assertIn('%ws-console ALL=(root) NOPASSWD: /usr/local/sbin/ws-console-switch *',
                      self.read('/etc/sudoers.d/workstation-console'))
        self.assertIn('--launch', self.read('/usr/local/sbin/ws-console-switch'))
        groups = [c['argv'] for c in self.commands() if c['argv'][:1] == ['usermod'] and 'ws-console' in c['argv'][2]]
        self.assertEqual(sorted(g[-1] for g in groups), ['anna', 'ben'])

    def test_without_follow_there_are_no_apps(self):
        self.run_provision(self.multi_console_document(follow=False))
        self.assertTrue(self.exists('/home/ben/.config/sunshine/sunshine.conf'))
        self.assertFalse(self.exists('/home/ben/.config/sunshine/apps.json'))
        self.assertFalse(self.exists('/etc/sudoers.d/workstation-console'))

    def test_single_console_user_is_as_before(self):
        self.run_provision(document())
        self.assertNotIn('file_state', self.read('/home/anna/.config/sunshine/sunshine.conf'))
        self.assertNotIn('x$DISPLAY', self.read('/home/anna/.config/autostart/workstation-sunshine.desktop'))
        self.assertFalse(self.exists('/etc/workstation/console-users'))

    def console_cmd(self, *args):
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        return subprocess.run([sys.executable, str(PROVISION), 'console', *args], capture_output=True, text=True, env=env)

    def test_console_switch(self):
        self.run_provision(self.multi_console_document())
        self.log.unlink()
        p = self.console_cmd('ben')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(json.loads(p.stdout.strip().splitlines()[-1]), {'console': 'ben', 'changed': True, 'from': 'anna'})
        self.assertIn('autologin-user=ben', self.read('/etc/lightdm/lightdm.conf.d/50-workstation.conf'))
        self.assertEqual(self.read('/var/lib/workstation/console-user'), 'ben\n')
        argvs = [c['argv'] for c in self.commands()]
        self.assertIn(['chown', '-R', 'ben:ben', '/var/lib/workstation/sunshine'], argvs)
        self.assertIn(['systemctl', 'restart', 'lightdm.service'], argvs)
        # the next apply keeps the person who holds the console
        self.run_provision(self.multi_console_document())
        self.assertIn('autologin-user=ben', self.read('/etc/lightdm/lightdm.conf.d/50-workstation.conf'))

    def test_console_switch_same_user_does_nothing(self):
        self.run_provision(self.multi_console_document())
        self.log.unlink()
        p = self.console_cmd('anna')
        self.assertEqual(p.returncode, 0)
        self.assertFalse(self.log.exists() and any(c['argv'][:2] == ['systemctl', 'restart'] for c in self.commands()))

    def test_console_launch_switch_ends_the_launch(self):
        # Started from a Moonlight desktop entry: the other person's entry switches the console after the
        # answer went out and fails the launch (Sunshine drops it); the own entry passes.
        self.run_provision(self.multi_console_document())
        self.log.unlink()
        self.assertEqual(self.console_cmd('anna', '--launch').returncode, 0)
        p = self.console_cmd('ben', '--launch')
        self.assertEqual(p.returncode, 3, p.stdout)
        argvs = [c['argv'] for c in self.commands()]
        timer = next(a for a in argvs if a[:1] == ['systemd-run'] and 'console-finish' in a and a[-1] == 'ben')
        self.assertIn('--on-active=3', timer)
        self.assertIn('--timer-property=AccuracySec=100ms', timer)  # systemd's default may add up to a minute
        self.assertFalse(['systemctl', 'restart', 'lightdm.service'] in argvs)

    def test_console_switch_refuses_others(self):
        self.run_provision(self.multi_console_document())
        for bad in ('carl', 'ben; id', '../x'):
            self.assertEqual(self.console_cmd(bad).returncode, 2, bad)

    def one_desktop_document(self):
        doc = document(console_users=['ben'], follow_console=True, one_desktop=True)
        doc['browser']['mirror_console'] = False
        return doc

    def test_installed_moonlight_helper_starts(self):
        self.run_provision(self.multi_console_document())
        installed = self.root / 'usr/local/lib/workstation/provision.py'
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        p = subprocess.run([sys.executable, '-I', '-B', str(installed), 'console', 'anna', '--launch'],
                           capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(json.loads(p.stdout), {'console': 'anna', 'changed': False})

    def test_one_desktop_holders_get_a_mirror_session(self):
        result = self.run_provision(self.one_desktop_document())
        kasm = {k['user']: k for k in result['kasm']}
        self.assertTrue(kasm['anna'].get('mirror') and kasm['ben'].get('mirror'))  # holders: the console, in the browser
        self.assertTrue(kasm['carl'].get('mirror') is None)  # others keep their own desktop
        self.assertIn('kasmxproxy', self.read('/home/ben/.vnc/xstartup'))
        self.assertIn('allow_resize: false', self.read('/home/anna/.vnc/kasmvnc.yaml'))

    def test_one_desktop_watcher_installed(self):
        self.run_provision(self.one_desktop_document())
        self.assertIn('desktop_watch.py', self.read('/etc/systemd/system/workstation-desktop-watch.service'))
        self.assertTrue(self.exists('/usr/local/lib/workstation/desktop_watch.py'))
        enabled = [c['argv'] for c in self.commands() if c['argv'][:2] == ['systemctl', 'enable']]
        self.assertIn(['systemctl', 'enable', '--now', 'workstation-desktop-watch.service'], enabled)

    def test_no_watcher_without_one_desktop(self):
        self.run_provision(self.multi_console_document())
        self.assertFalse(self.exists('/etc/systemd/system/workstation-desktop-watch.service'))
        off = [c['argv'] for c in self.commands() if c['argv'][:2] == ['systemctl', 'disable']]
        self.assertIn(['systemctl', 'disable', '--now', 'workstation-desktop-watch.service'], off)

    def test_stream_guard_refuses_another_person(self):
        self.run_provision(self.one_desktop_document())
        (self.root / 'run').mkdir(exist_ok=True)
        (self.root / 'run/workstation-sunshine-busy').write_text('')  # dry-run stand-in for an active Moonlight stream
        self.log.unlink()
        for args in (('ben',), ('ben', '--launch')):
            p = self.console_cmd(*args)
            self.assertEqual(p.returncode, 1, p.stdout)
            self.assertIn('anna streams right now', p.stdout)
        self.assertIn('autologin-user=anna', self.read('/etc/lightdm/lightdm.conf.d/50-workstation.conf'))
        self.assertEqual(self.console_cmd('anna', '--launch').returncode, 0)  # the holder's own entry passes
        forced = self.console_cmd('ben', '--force')
        self.assertEqual(forced.returncode, 0, forced.stdout)
        self.assertIn('autologin-user=ben', self.read('/etc/lightdm/lightdm.conf.d/50-workstation.conf'))

    def test_console_switch_stops_the_old_holders_sunshine(self):
        # Lingering keeps a person's services running after their console session ends: without this the
        # old holder's Sunshine keeps the ports and the new holder's cannot serve.
        self.run_provision(self.multi_console_document())
        self.log.unlink()
        self.assertEqual(self.console_cmd('ben').returncode, 0)
        argvs = [c['argv'] for c in self.commands()]
        stop = argvs.index(['systemctl', '--machine=anna@', '--user', 'stop',
                            'app-dev.lizardbyte.app.Sunshine.service'])
        self.assertLess(stop, argvs.index(['systemctl', 'restart', 'lightdm.service']))
        autostart = self.read('/home/ben/.config/autostart/workstation-sunshine.desktop')
        self.assertIn('reset-failed', autostart)  # many switches in a row hit the unit's start limit

    def test_console_finish_switches_after_the_launch(self):
        self.run_provision(self.one_desktop_document())
        self.log.unlink()
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        p = subprocess.run([sys.executable, str(PROVISION), 'console-finish', 'ben'], capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('autologin-user=ben', self.read('/etc/lightdm/lightdm.conf.d/50-workstation.conf'))
        argvs = [c['argv'] for c in self.commands()]
        self.assertIn(['systemctl', 'restart', 'lightdm.service'], argvs)

    def test_delayed_console_switch_preserves_a_stream_started_after_launch(self):
        self.run_provision(self.one_desktop_document())
        launch = self.console_cmd('ben', '--launch')
        self.assertEqual(launch.returncode, 3, launch.stdout + launch.stderr)
        (self.root / 'run').mkdir(exist_ok=True)
        (self.root / 'run/workstation-sunshine-busy').touch()
        self.log.unlink()
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        p = subprocess.run([sys.executable, str(PROVISION), 'console-finish', 'ben'],
                           capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('anna streams right now', p.stdout)
        self.assertIn('autologin-user=anna', self.read('/etc/lightdm/lightdm.conf.d/50-workstation.conf'))
        self.assertFalse(self.log.exists())

    def test_console_watchdog_installed_with_a_stream(self):
        self.run_provision(document())
        self.assertIn('console_watch.py', self.read('/etc/systemd/system/workstation-console-watch.service'))
        self.assertIn('OnUnitActiveSec=15', self.read('/etc/systemd/system/workstation-console-watch.timer'))
        self.assertTrue(self.exists('/usr/local/lib/workstation/console_watch.py'))
        enabled = [c['argv'] for c in self.commands() if c['argv'][:2] == ['systemctl', 'enable']]
        self.assertIn(['systemctl', 'enable', '--now', 'workstation-console-watch.timer'], enabled)

    def test_no_console_watchdog_without_a_stream(self):
        doc = document()
        doc['stream'] = {'enabled': False, 'allowed_networks': []}
        self.run_provision(doc)
        self.assertFalse(self.exists('/etc/systemd/system/workstation-console-watch.timer'))
        off = [c['argv'] for c in self.commands() if c['argv'][:2] == ['systemctl', 'disable']]
        self.assertIn(['systemctl', 'disable', '--now', 'workstation-console-watch.timer'], off)

    def test_console_user_with_browser(self):
        doc = document()
        doc['users'][0]['browser'] = True
        result = self.run_provision(doc)
        self.assertEqual([k['user'] for k in result['kasm']], ['anna', 'ben', 'carl'])

    def test_sunshine_credentials_before_passwords_once(self):
        self.run_provision(document())
        argvs = [c['argv'] for c in self.commands()]
        creds = [i for i, a in enumerate(argvs) if '--creds' in a]
        passwd = argvs.index(['chpasswd'])
        self.assertEqual(len(creds), 1)
        self.assertLess(creds[0], passwd)
        self.assertEqual(argvs[creds[0]][:4], ['runuser', '-u', 'anna', '--'])
        stored = self.read('/etc/workstation/sunshine-admin').splitlines()
        self.assertEqual(stored[0], 'admin')
        self.assertEqual(oct((self.root / 'etc/workstation/sunshine-admin').stat().st_mode & 0o777), '0o600')
        self.log.unlink()
        self.run_provision(document())
        self.assertFalse(any('--creds' in c['argv'] for c in self.commands()))

    def test_firewall(self):
        self.run_provision(document())
        nft = self.read('/etc/nftables.conf')
        self.assertIn('policy drop', nft)
        self.assertIn('ip saddr 10.0.9.0/24 tcp dport 22 accept', nft)
        self.assertIn('ip saddr 10.0.0.0/24 tcp dport { 8443, 8444 } accept', nft)
        self.assertIn('ip6 saddr fd00::/64 tcp dport { 8443, 8444 } accept', nft)
        self.assertIn('ip saddr 192.168.5.0/24 tcp dport { 47984, 47989, 48010 } accept', nft)
        self.assertIn('ip saddr 192.168.5.0/24 udp dport { 47998-48000, 48002, 48010 } accept', nft)
        self.assertNotIn('47990', nft)

    def sign_in_document(self, **over):
        browser = {'enabled': True, 'allowed_networks': ['10.0.0.0/24'], 'tls_cert': None, 'tls_key': None,
                   'sign_in': {'check': 'https://ws.example.org/outpost.goauthentik.io/auth/caddy',
                               'user_header': 'X-Authentik-Username'}}
        browser.update(over)
        return document(browser=browser)

    def test_browser_behind_sign_in(self):
        result = self.run_provision(self.sign_in_document())
        # the gate asks the sign-in about every request and opens the signed-in person's own session
        gate = self.read('/etc/workstation/gate/Caddyfile')
        self.assertIn(':8443 {', gate)
        self.assertIn('tls /etc/workstation/tls/cert.pem /etc/workstation/tls/key.pem', gate)
        self.assertIn('request_header -X-Authentik-Username', gate)  # a client cannot bring its own
        self.assertLess(gate.index('request_header -X-Authentik-Username'), gate.index('forward_auth'))
        self.assertIn('forward_auth https://ws.example.org {', gate)
        self.assertIn('uri /outpost.goauthentik.io/auth/caddy', gate)
        self.assertIn('header_up Host ws.example.org', gate)
        self.assertIn('copy_headers X-Authentik-Username', gate)
        self.assertIn('ben 8444', gate)
        self.assertIn('carl 8445', gate)
        self.assertIn('respond @nobody', gate)
        self.assertIn('reverse_proxy 127.0.0.1:{ws_port}', gate)
        unit = self.read('/etc/systemd/system/workstation-gate.service')
        self.assertIn('User=caddy', unit)
        self.assertNotIn('ssl-cert', unit)  # every desktop user is in that group
        argv = [c['argv'] for c in self.commands()]
        self.assertIn(['systemctl', 'enable', 'workstation-gate.service'], argv)
        self.assertIn(['systemctl', 'disable', '--now', 'caddy.service'], argv)
        self.assertIn('caddy', next(a for a in argv if a[:2] == ['apt-get', 'install'] and 'xfce4' in a))
        # the sessions listen inside the guest only and ask for no password of their own
        ben = self.read('/home/ben/.vnc/kasmvnc.yaml')
        self.assertIn('interface: 127.0.0.1', ben)
        self.assertIn('websocket_port: 8444', ben)
        self.assertIn('require_ssl: false', ben)
        self.assertEqual(self.read('/etc/workstation/kasm/ben.env'), 'WS_DISPLAY=10\nWS_KASM_ARGS=-DisableBasicAuth\n')
        self.assertIn('$WS_KASM_ARGS', self.read('/etc/systemd/system/workstation-kasm@.service'))
        # only the gate is open to the browser networks
        nft = self.read('/etc/nftables.conf')
        self.assertIn('ip saddr 10.0.0.0/24 tcp dport { 8443 } accept', nft)
        self.assertNotIn('8444', nft)
        self.assertEqual({k['port'] for k in result['kasm']}, {8443})

    def key_owner(self, name):
        return [c['argv'][1] for c in self.commands() if c['argv'][0] == 'chown' and c['argv'][-1].endswith(f'/tls/{name}')]

    def test_no_desktop_user_can_read_the_key_of_the_gate(self):
        self.run_provision(self.sign_in_document())
        self.assertEqual(self.key_owner('key.pem'), ['root:caddy'])
        # the sessions read their configuration's key as the person: one of their own, never the gate's
        ben = self.read('/home/ben/.vnc/kasmvnc.yaml')
        self.assertIn('pem_certificate: /etc/workstation/tls/local.pem', ben)
        self.assertIn('pem_key: /etc/workstation/tls/local-key.pem', ben)
        self.assertNotIn('/tls/key.pem', ben)
        self.assertEqual(self.key_owner('local-key.pem'), ['root:ssl-cert'])
        local = next(c['argv'] for c in self.commands() if c['argv'][:2] == ['openssl', 'req']
                     and c['argv'][-1].endswith('/tls/local.pem'))
        self.assertIn('subjectAltName=IP:127.0.0.1', local)

    def test_moving_to_the_local_certificate_does_not_end_a_running_desktop(self):
        self.run_provision(self.sign_in_document())
        yaml = self.root / 'home/ben/.vnc/kasmvnc.yaml'
        yaml.write_text(yaml.read_text().replace('tls/local.pem', 'tls/cert.pem').replace('tls/local-key.pem', 'tls/key.pem'))
        self.log.unlink()
        self.run_provision(self.sign_in_document())  # behind the gate a session uses no certificate
        argv = [c['argv'] for c in self.commands()]
        self.assertIn(['systemctl', 'start', 'workstation-kasm@ben.service'], argv)
        self.assertNotIn(['systemctl', 'restart', 'workstation-kasm@ben.service'], argv)
        self.assertIn('tls/local-key.pem', yaml.read_text())

    def test_a_changed_setting_still_restarts_a_session_behind_the_gate(self):
        self.run_provision(self.sign_in_document())
        yaml = self.root / 'home/ben/.vnc/kasmvnc.yaml'
        yaml.write_text(yaml.read_text().replace('websocket_port: 8444', 'websocket_port: 9999'))
        self.log.unlink()
        self.run_provision(self.sign_in_document())
        self.assertIn(['systemctl', 'restart', 'workstation-kasm@ben.service'], [c['argv'] for c in self.commands()])

    def test_without_a_gate_the_sessions_serve_the_workstations_certificate(self):
        self.run_provision(document())
        self.assertEqual(self.key_owner('key.pem'), ['root:ssl-cert'])
        self.assertIn('pem_key: /etc/workstation/tls/key.pem', self.read('/home/ben/.vnc/kasmvnc.yaml'))
        self.assertFalse(self.exists('/etc/workstation/tls/local-key.pem'))

    def test_without_sign_in_the_gate_goes(self):
        self.run_provision(self.sign_in_document())
        self.log.unlink()
        self.run_provision(document())
        self.assertFalse(self.exists('/etc/workstation/gate/Caddyfile'))
        argv = [c['argv'] for c in self.commands()]
        self.assertIn(['systemctl', 'disable', '--now', 'workstation-gate.service'], argv)
        self.assertNotIn('interface: 127.0.0.1', self.read('/home/ben/.vnc/kasmvnc.yaml'))
        self.assertEqual(self.read('/etc/workstation/kasm/ben.env'), 'WS_DISPLAY=10\n')

    def test_bad_sign_in(self):
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        for sign_in in ({'check': 'http://ws.example.org/x', 'user_header': 'X-Authentik-Username'},
                        {'check': 'https://ws.example.org/x', 'user_header': 'Cookie'},
                        {'check': 'https://ws.example.org/x}\nrespond 200', 'user_header': 'X-Authentik-Username'}):
            p = subprocess.run([sys.executable, str(PROVISION)], input=json.dumps(self.sign_in_document(sign_in=sign_in)),
                               capture_output=True, text=True, env=env)
            self.assertEqual(p.returncode, 2, sign_in)

    def test_single_interface_has_no_reverse_path_check(self):
        for doc in (document(), document(reverse_path_filter=False)):
            self.run_provision(doc)
            nft = self.read('/etc/nftables.conf')
            self.assertNotIn('prerouting', nft)
            self.assertNotIn('fib', nft)

    HOOK = '/etc/networkd-dispatcher/routable.d/50-workstation-routes'

    def test_several_interfaces_answer_through_the_card_asked(self):
        self.run_provision(document(reverse_path_filter=True))
        for state in ('routable', 'degraded', 'configured'):
            self.assertIn('/usr/local/lib/workstation/routes.py',
                          self.read(f'/etc/networkd-dispatcher/{state}.d/50-workstation-routes'))
        self.assertIn('ManageForeignRoutingPolicyRules=no', self.read('/etc/systemd/networkd.conf.d/50-workstation.conf'))
        self.assertIn(['python3', '-B', '/usr/local/lib/workstation/routes.py'],
                      [c['argv'] for c in self.commands()])

    def test_networks_of_a_card_are_kept_for_the_route_program(self):
        kept = '/etc/workstation-routes.json'
        self.run_provision(document(reverse_path_filter=True, routes={'eth1': ['10.60.0.0/16']}))
        self.assertEqual(json.loads(self.read(kept)), {'eth1': ['10.60.0.0/16']})
        self.run_provision(document(reverse_path_filter=True))
        self.assertFalse(self.exists(kept))
        self.provision_failing(document(reverse_path_filter=True, routes={'eth1': ['10.60.0.0/16; reboot']}))
        self.provision_failing(document(reverse_path_filter=True, routes={'eth1 up': ['10.60.0.0/16']}))

    def test_one_interface_gets_no_routing_rules_and_loses_earlier_ones(self):
        self.run_provision(document())
        self.assertFalse(self.exists(self.HOOK))
        self.assertFalse([c for c in self.commands() if 'routes.py' in ' '.join(c['argv'])])
        self.run_provision(document(reverse_path_filter=True))
        self.run_provision(document())
        self.assertFalse(self.exists(self.HOOK))
        self.assertFalse(self.exists('/etc/systemd/networkd.conf.d/50-workstation.conf'))
        self.assertIn(['python3', '-B', '/usr/local/lib/workstation/routes.py', 'clear'],
                      [c['argv'] for c in self.commands()])

    def test_several_interfaces_reverse_path_check(self):
        self.run_provision(document(reverse_path_filter=True, usb_remote='usbip'))
        nft = self.read('/etc/nftables.conf')
        pre = nft[nft.index('chain prerouting'):nft.index('chain input')]
        lines = [line.strip() for line in pre.splitlines()]
        self.assertEqual(lines[1:7], ['type filter hook prerouting priority -150; policy accept;',
                                      'iif lo accept',
                                      'udp sport 67 udp dport 68 accept',
                                      'icmpv6 type { nd-router-advert, nd-neighbor-solicit } accept',
                                      'fib saddr . iif oif missing drop',
                                      '}'])
        # the input rules match source networks on every interface, never an interface
        body = nft[nft.index('chain input'):nft.index('chain forward')]
        self.assertEqual([line.strip() for line in body.splitlines() if 'iif' in line], ['iif lo accept'])
        self.assertIn('ip saddr 10.0.9.0/24 tcp dport 22 accept', body)
        self.assertIn('ip saddr 192.168.5.0/24 udp dport { 47998-48000, 48002, 48010 } accept', body)
        self.assertIn('udp sport 67 udp dport 68 accept', body)  # the DHCP interface gets its lease
        self.assertIn('policy drop', body)

    def test_reverse_path_filter_must_be_boolean(self):
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        p = subprocess.run([sys.executable, str(PROVISION), 'apply'], input=json.dumps(document(reverse_path_filter='yes')),
                           capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 2)

    def test_health_reports_addresses(self):
        out = self.run_provision({}, 'health')
        self.assertEqual(out['addresses'], {})

    def test_firewall_replaces_only_its_own_table(self):
        self.run_provision(document())
        nft = self.read('/etc/nftables.conf')
        self.assertNotIn('flush ruleset', nft)
        lines = [line.strip() for line in nft.splitlines()]
        self.assertEqual(lines[2:4], ['table inet workstation', 'delete table inet workstation'])

    def accounts(self, groups=''):
        (self.root / 'etc').mkdir(parents=True, exist_ok=True)
        (self.root / 'etc/passwd').write_text('root:x:0:0::/root:/bin/bash\nwsadmin:x:1000:1000::/home/wsadmin:/bin/bash\n'
                                              'anna:x:1001:1001::/home/anna:/bin/bash\nben:x:1002:1002::/home/ben:/bin/bash\n'
                                              'carl:x:1003:1003::/home/carl:/bin/bash\n')
        (self.root / 'etc/subuid').write_text('wsadmin:100000:65536\nanna:165536:65536\nben:231072:65536\n')
        (self.root / 'etc/group').write_text(groups)

    BLOCKED = [{'to': '10.0.0.1/32', 'ports': [22, 8006]}, {'to': 'fd00:1::/64', 'ports': []}]

    def test_the_listed_targets_are_closed_to_the_named_people_and_their_containers(self):
        self.accounts()
        self.run_provision(document(egress={'blocked': self.BLOCKED, 'users': ['anna', 'ben']}))
        nft = self.read('/etc/nftables.conf')
        out = nft[nft.index('chain output'):]
        who = 'meta skuid { 1001, 1002, 165536-231071, 231072-296607 }'
        lines = [x.strip() for x in out.splitlines()]
        self.assertEqual(lines[1:4], ['type filter hook output priority 0; policy accept;',
                                      'ct state established,related accept', 'oif lo accept'])
        self.assertIn(f'{who} ip daddr 10.0.0.1/32 meta l4proto {{ tcp, udp }} th dport {{ 22, 8006 }} reject', lines)
        self.assertIn(f'{who} ip6 daddr fd00:1::/64 reject', lines)

    def test_without_a_list_nothing_going_out_is_limited(self):
        self.accounts()
        self.run_provision(document())
        self.assertNotIn('chain output', self.read('/etc/nftables.conf'))
        self.assertNotIn('egress', self.run_provision({}, 'health'))

    def test_health_says_when_the_block_is_not_as_applied_and_who_can_lift_it(self):
        self.accounts('sudo:x:27:wsadmin,ben\ndocker:x:998:carl\n')
        self.run_provision(document(egress={'blocked': self.BLOCKED, 'users': ['anna', 'ben']}))
        # a dry run asks nft nothing: what was kept at apply and what is there now differ
        (self.root / 'etc/workstation/egress.json').write_text(json.dumps({'chain': 'as applied', 'users': ['anna', 'ben']}))
        self.assertEqual(self.run_provision({}, 'health')['egress'], {'ok': False, 'can_lift': ['ben']})

    def test_upgrades_leave_the_desktops_running_and_a_timer_restarts_them(self):
        self.run_provision(document())
        conf = self.read('/etc/needrestart/conf.d/50-workstation.conf')
        self.assertIn('workstation-kasm@', conf)
        self.assertIn('workstation-gate', conf)
        self.assertIn('restarts.py check', self.read('/etc/systemd/system/workstation-restarts.service'))
        self.assertIn(['systemctl', 'enable', '--now', 'workstation-restarts.timer'], [c['argv'] for c in self.commands()])
        self.assertEqual(json.loads(self.read('/etc/workstation/restarts.json')), {'force_days': 0})

    def test_stream_off_no_sunshine(self):
        doc = document(stream={'enabled': False, 'allowed_networks': []})
        result = self.run_provision(doc)
        self.assertFalse(self.exists('/home/anna/.config/autostart/workstation-sunshine.desktop'))
        self.assertNotIn('47984', self.read('/etc/nftables.conf'))
        self.assertFalse(result['sunshine'])

    def test_packages(self):
        self.run_provision(document())
        apt = next(c['argv'] for c in self.commands() if c['argv'][:2] == ['apt-get', 'install'])
        for pkg in ('xfce4', 'lightdm', 'qemu-guest-agent', 'pipewire-pulse', 'nftables', 'mesa-vulkan-drivers', 'openssl'):
            self.assertIn(pkg, apt)
        downloads = [c['argv'] for c in self.commands() if c['argv'][:1] == ['download']]
        self.assertEqual(len(downloads), 2)
        enabled = [c['argv'] for c in self.commands() if c['argv'][:2] == ['systemctl', 'enable']]
        self.assertIn(['systemctl', 'enable', '--now', 'qemu-guest-agent.service'], enabled)

    def test_self_signed_certificate(self):
        self.run_provision(document())
        gen = [c['argv'] for c in self.commands() if c['argv'][:2] == ['openssl', 'req']]
        self.assertEqual(len(gen), 1)
        self.assertIn('subjectAltName=IP:10.0.0.80', gen[0])

    def test_given_certificate(self):
        doc = document()
        doc['browser']['tls_cert'] = '-----BEGIN CERTIFICATE-----\nX\n-----END CERTIFICATE-----\n'
        doc['browser']['tls_key'] = '-----BEGIN PRIVATE KEY-----\nY\n-----END PRIVATE KEY-----\n'
        self.run_provision(doc)
        self.assertIn('BEGIN CERTIFICATE', self.read('/etc/workstation/tls/cert.pem'))
        self.assertEqual(oct((self.root / 'etc/workstation/tls/key.pem').stat().st_mode & 0o777), '0o640')
        self.assertFalse([c for c in self.commands() if c['argv'][:2] == ['openssl', 'req']])

    def test_idempotent(self):
        self.run_provision(document())
        first = self.snapshot()
        self.run_provision(document())
        self.assertEqual(first, self.snapshot())

    def test_health_behind_sign_in(self):
        kasm = self.root / 'etc/workstation/kasm'
        kasm.mkdir(parents=True)
        (kasm / 'ben.env').write_text('WS_DISPLAY=10\nWS_KASM_ARGS=-DisableBasicAuth\n')
        result = self.run_provision({}, 'health')
        # the person opens the gate's port; the session itself listens inside on the next one
        self.assertEqual(result['kasm'], {'ben': {'ok': False, 'port': 8443, 'local_port': 8444}})

    def test_health_ports_follow_display(self):
        kasm = self.root / 'etc/workstation/kasm'
        kasm.mkdir(parents=True)
        (kasm / 'ben.env').write_text('WS_DISPLAY=10\n')
        (kasm / 'adam.env').write_text('WS_DISPLAY=11\n')
        result = self.run_provision({}, 'health')
        self.assertEqual(result['kasm'], {'ben': {'ok': False, 'port': 8443}, 'adam': {'ok': False, 'port': 8444}})

    def test_bad_document(self):
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        bad = document()
        bad['users'][0]['name'] = 'x;rm'
        p = subprocess.run([sys.executable, str(PROVISION)], input=json.dumps(bad), capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 2)


class GuestClientTest(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config(ROOT / 'examples/config.json')
        for name, value in (('WS_PW_ANNA', 'pw-anna-123'), ('WS_PW_BEN', 'pw-ben-456'), ('WS_PW_CARLA', 'pw-carla-1')):
            os.environ[name] = value

    def test_document(self):
        ws = self.cfg.workstations[0]
        doc = guest_document(ws, self.cfg.provisioning)
        self.assertEqual(doc['address'], '10.0.0.80')
        self.assertEqual(doc['users'][0], {'name': 'anna', 'password': 'pw-anna-123', 'console': True, 'browser': False,
                                          'desktop': None, 'vault_unlock': 'off'})
        self.assertEqual(doc['source_network'], '10.0.0.0/24')
        self.assertIsNone(doc['browser']['tls_cert'])
        self.assertIsNone(doc['browser']['sign_in'])
        self.assertEqual(doc['console_resolution'], '1920x1080')
        self.assertEqual(guest_document(ws, self.cfg.provisioning, '2560x1440')['console_resolution'], '2560x1440')

    def test_document_reverse_path_filter(self):
        self.assertFalse(guest_document(self.cfg.workstations[0], self.cfg.provisioning)['reverse_path_filter'])
        ws = self.cfg.workstations[0]
        two = replace(ws, interfaces=[ws.interfaces[0], replace(ws.interfaces[0], name='lan', bridge='vmbr7', ip=None,
                                                                gateway=None, dns=[], dhcp=True)])
        self.assertTrue(guest_document(two, self.cfg.provisioning)['reverse_path_filter'])

    def test_provision_passes_secrets_on_stdin(self):
        runner = mock.create_autospec(SshRunner, instance=True)
        runner.run.return_value = '{"kasm": [], "sunshine": true}\n'
        Guest(runner).provision(self.cfg.workstations[0], self.cfg.provisioning)
        runner.copy.assert_called_once()
        cmd, = [c for c in runner.run.call_args_list if 'provision.py' in ' '.join(c[0][0])]
        self.assertEqual(cmd[0][0], ['sudo', 'python3', '-B', '/var/lib/workstation/guest/provision.py', 'apply'])
        self.assertIn('pw-anna-123', cmd[1]['stdin'])
        for call in runner.run.call_args_list:
            self.assertFalse(any('pw-' in a for a in call[0][0]))

    def test_upload_replaces_code_that_root_left_behind(self):
        """The guest code runs as root. Bytecode written then belongs to root, so the next
        upload could not remove the old copy as wsadmin and every second apply failed."""
        runner = mock.create_autospec(SshRunner, instance=True)
        runner.run.return_value = '{"kasm": [], "sunshine": true}\n'
        guest = Guest(runner)
        guest.provision(self.cfg.workstations[0], self.cfg.provisioning)
        guest.health()
        commands = [c[0][0] for c in runner.run.call_args_list]
        self.assertIn(['sudo', 'rm', '-rf', '/var/lib/workstation/guest'], commands)
        for command in commands:
            if 'python3' in command:
                self.assertEqual(command[:3], ['sudo', 'python3', '-B'])


if __name__ == '__main__':
    unittest.main()


class WaitReadyTest(unittest.TestCase):
    """cloud-init exits 2 when it finished with recoverable errors (deprecated keys in Proxmox's data)."""

    def runner(self, codes):
        from workstation.ssh import RemoteError
        calls = []

        class Runner:
            def run(self, command, stdin=None, timeout=600):
                calls.append(command)
                code = codes[min(len(calls), len(codes)) - 1]
                if code:
                    raise RemoteError(f'cloud-init failed ({code})', 'status: done', returncode=code)
                return 'status: done'
        return Runner(), calls

    def test_degraded_cloud_init_is_ready(self):
        runner, calls = self.runner([2])
        with mock.patch('time.sleep') as sleep:
            Guest(runner).wait_ready(timeout=60)
        self.assertEqual(len(calls), 1)
        sleep.assert_not_called()

    def test_failed_cloud_init_is_not_ready(self):
        runner, calls = self.runner([1])
        with mock.patch('time.sleep'), mock.patch('time.monotonic', side_effect=[0, 0, 100, 100]):
            with self.assertRaises(Exception) as ctx:
                Guest(runner).wait_ready(timeout=60)
        self.assertIn('not ready', str(ctx.exception))

    def test_changed_host_key_fails_at_once(self):
        from workstation.ssh import RemoteError

        class Runner:
            def run(self, command, stdin=None, timeout=600):
                raise RemoteError('10.0.0.80: cloud-init failed (255): Host key verification failed.', '', 255)
        with mock.patch('time.sleep') as sleep, mock.patch('time.monotonic', side_effect=[0, 0, 1000, 1000]):
            with self.assertRaises(RemoteError) as ctx:
                Guest(Runner()).wait_ready(timeout=600)
        sleep.assert_not_called()
        self.assertIn('host key', str(ctx.exception))


class MoonlightGuestTest(unittest.TestCase):
    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('ws_provision_ml', PROVISION)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'etc/lightdm/lightdm.conf.d').mkdir(parents=True)
        (self.root / 'etc/lightdm/lightdm.conf.d/50-workstation.conf').write_text('[Seat:*]\nautologin-user=tgrethel\n')
        self.mod.ROOT = str(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def fake_run(self, sessions, sunshine):
        def run(argv, stdin=None, check=True, user=None):
            if argv[:2] == ['loginctl', 'list-sessions']:
                return sessions
            if argv[:1] == ['systemctl'] and 'is-active' in argv:
                return 'active\n' if sunshine else 'inactive\n'
            return ''
        return run

    def test_console_session_is_the_holder_on_seat0(self):
        text = ('      1 1001 anna     seat0 tty7\n     c2 1002 tgrethel -     -\n     c3 1002 tgrethel seat0 tty7\n')
        self.assertTrue(self.mod.console_session(text, 'tgrethel'))  # a browser session has no seat
        self.assertFalse(self.mod.console_session('c2 1002 tgrethel - -\n', 'tgrethel'))
        self.assertFalse(self.mod.console_session('', 'tgrethel'))
        self.assertFalse(self.mod.console_session('1 1001 anna seat0 tty7\n', 'tgrethel'))

    def test_sunshine_down_without_console_session(self):
        with mock.patch.object(self.mod, 'run', self.fake_run('c2 1002 tgrethel - -\n', False)):
            with self.assertRaises(RuntimeError) as ctx:
                self.mod.require_sunshine()
        self.assertEqual(str(ctx.exception), 'Sunshine is not running: console has no session')

    def test_sunshine_down_with_console_session(self):
        with mock.patch.object(self.mod, 'run', self.fake_run('c3 1002 tgrethel seat0 tty7\n', False)):
            with self.assertRaises(RuntimeError) as ctx:
                self.mod.require_sunshine()
        self.assertIn('console has a session', str(ctx.exception))

    def test_sunshine_up_passes(self):
        with mock.patch.object(self.mod, 'run', self.fake_run('c3 1002 tgrethel seat0 tty7\n', True)):
            self.mod.require_sunshine()

    def test_no_pending_pairing_message(self):
        self.mod.SUNSHINE_WAIT = 0.2
        (self.root / 'etc/workstation').mkdir(parents=True)
        (self.root / 'etc/workstation/sunshine-admin').write_text('admin\nsecret\n')
        self.mod.require_sunshine = lambda: None
        calls = lambda m, path, body=None: {'pairings': []}  # noqa: E731
        with mock.patch.object(self.mod, 'sunshine_api', lambda: (calls, self.mod.time.monotonic() + 0.1)), \
                mock.patch('time.sleep'):
            with self.assertRaises(RuntimeError) as ctx:
                self.mod.sunshine_accept('1234', 'Timo Mac')
        self.assertIn('no pending pairing: start pairing in Moonlight first', str(ctx.exception))

    def test_list(self):
        (self.root / 'etc/workstation').mkdir(parents=True, exist_ok=True)
        clients = {'named_certs': [{'name': 'Timo Mac', 'uuid': 'u1'}, {'name': 'kiosk', 'uuid': 'u2'}]}
        api = lambda m, path, body=None: clients  # noqa: E731
        with mock.patch.object(self.mod, 'run', self.fake_run('c3 1002 tgrethel seat0 tty7\n', True)), \
                mock.patch.object(self.mod, 'sunshine_api', lambda: (api, 0)), \
                mock.patch.object(self.mod, 'addresses', lambda out: {'eth1': ['10.10.111.78/16']}):
            out = self.mod.moonlight_list()
        self.assertEqual(out, {'console_user': 'tgrethel', 'console_session': True, 'sunshine': True,
                               'clients': ['Timo Mac', 'kiosk'], 'addresses': {'eth1': ['10.10.111.78/16']}})

    def test_list_while_sunshine_is_down_still_answers(self):
        with mock.patch.object(self.mod, 'run', self.fake_run('', False)), \
                mock.patch.object(self.mod, 'addresses', lambda out: {}):
            out = self.mod.moonlight_list()
        self.assertEqual((out['console_session'], out['sunshine'], out['clients']), (False, False, None))

    def test_health_reports_console_session(self):
        with mock.patch.object(self.mod, 'run', self.fake_run('c2 1002 tgrethel - -\n', False)):
            out = self.mod.health()
        self.assertEqual((out['console_user'], out['console_session']), ('tgrethel', False))
        self.assertNotIn('old_copies', out)

    def test_health_names_the_copies_restores_left_beside(self):
        folder = self.root / 'var/lib/workstation/restore'
        folder.mkdir(parents=True)
        (self.root / 'old').mkdir()
        (folder / 'kept.json').write_text(json.dumps({'kept': [{'path': str(self.root / 'old'), 'bytes': 5},
                                                              {'path': str(self.root / 'deleted'), 'bytes': 9}]}))
        with mock.patch.object(self.mod, 'run', self.fake_run('', False)):
            out = self.mod.health()
        self.assertEqual(out['old_copies'], [{'path': str(self.root / 'old'), 'bytes': 5}])


class OneDesktopModuleTest(unittest.TestCase):
    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('ws_provision_od', PROVISION)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.mod.ROOT = str(self.root)
        self.mod.GRACE_SECONDS = 3

    def tearDown(self):
        self.tmp.cleanup()

    def test_busy_state_from_serverinfo(self):
        class Resp:
            def __init__(self, text):
                self.text = text

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return self.text.encode()
        for state, expected in (('SUNSHINE_SERVER_BUSY', True), ('SUNSHINE_SERVER_FREE', False)):
            with mock.patch.object(self.mod.urllib.request, 'urlopen', lambda *a, **k: Resp(f'<root><state>{state}</state></root>')), \
                    mock.patch.object(self.mod, 'run', return_value=''):
                self.assertEqual(self.mod.sunshine_busy(), expected)
        with mock.patch.object(self.mod.urllib.request, 'urlopen', side_effect=OSError('refused')):
            self.assertFalse(self.mod.sunshine_busy())  # Sunshine down: nobody is streaming

    def busy_app(self, sockets='', disconnected=None, fails=None):
        """Sunshine's app runs: is someone streaming? sockets: what ss shows for the stream's ports;
        disconnected: seconds since a client last left, as the journal has it."""
        def run(argv, **kw):
            if argv[0] == fails:
                raise RuntimeError(f'{fails} failed')
            if argv[0] == 'ss':
                return sockets
            return '' if disconnected is None else \
                f'{time.time() - disconnected:.6f} ws sunshine[1]: Info: CLIENT DISCONNECTED\n'
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = b'<root><state>SUNSHINE_SERVER_BUSY</state></root>'
        with mock.patch.object(self.mod.urllib.request, 'urlopen', return_value=resp), \
                mock.patch.object(self.mod, 'run', run), mock.patch.object(self.mod, 'DRYRUN', False):
            return self.mod.sunshine_busy()

    def test_a_connected_client_streams(self):
        self.assertTrue(self.busy_app(sockets='UNCONN 0 0 0.0.0.0:47999 0.0.0.0:*\n', disconnected=3600))

    def test_a_dropped_connection_still_counts_for_a_while(self):
        self.assertTrue(self.busy_app(disconnected=9 * 60))

    def test_a_stream_left_disconnected_counts_no_longer(self):
        self.assertFalse(self.busy_app(disconnected=11 * 60))

    def test_what_cannot_be_told_counts_as_streaming(self):
        self.assertTrue(self.busy_app())  # the journal says nothing
        self.assertTrue(self.busy_app(disconnected=3600, fails='ss'))
        self.assertTrue(self.busy_app(fails='journalctl'))

    def test_who_is_busy_moonlight_and_open_browser_desktops(self):
        sessions = {'kasm': {'anna': {'port': 8444}, 'ben': {'port': 8444, 'local_port': 8446}}}
        asked = []

        def run(argv, **kw):
            asked.append(argv[-1])
            return 'ESTAB 0 0 10.0.0.2:8446 10.0.0.9:50000' if '8446' in argv[-1] else ''
        with mock.patch.object(self.mod, 'kasm_sessions', lambda: sessions['kasm']), \
                mock.patch.object(self.mod, 'run', run), mock.patch.object(self.mod, 'sunshine_busy', lambda strict=False: False):
            self.assertEqual(self.mod.busy(), {'moonlight': False, 'browser': ['ben']})
        self.assertEqual(asked, ['( sport = :8444 )', '( sport = :8446 )'])

    SEAT = 'c3 1002 tgrethel seat0 tty7\n'
    PANEL = '0x00e00003 -1 host xfce4-panel\n'
    PAD = '0x01600003  0 host *Untitled 1 - Mousepad\n'

    def end_session(self, windows, logout_ends=True):
        """Run end_console_session with a fake guest; windows(seconds) is what wmctrl lists then."""
        calls, now = [], [0.0]

        def run(argv, stdin=None, check=True, user=None):
            calls.append((now[0], argv))
            if argv[:2] == ['loginctl', 'list-sessions']:
                out = logout_ends and any('xfce4-session-logout' in a for _, a in calls)
                return '' if out else self.SEAT
            if argv[:2] == ['id', '-u']:
                return '1002\n'
            return windows(now[0]) if argv[-2:] == ['wmctrl', '-l'] else ''

        def sleep(seconds):
            now[0] += seconds
        with mock.patch.object(self.mod, 'run', run), mock.patch.object(self.mod.time, 'sleep', sleep), \
                mock.patch.object(self.mod.time, 'monotonic', lambda: now[0]):
            self.mod.end_console_session('tgrethel')
        return calls

    def test_graceful_end_asks_the_apps_first(self):
        calls = self.end_session(lambda t: self.PANEL + self.PAD if t < 1 else self.PANEL)
        closed = [a[-1] for _, a in calls if a[-3:-1] == ['-i', '-c']]
        self.assertEqual(closed, ['0x01600003'])  # the panel and the desktop are not program windows
        when, logout = next((t, c) for t, c in calls if 'xfce4-session-logout' in c)
        self.assertLess(when, 2)  # nothing left open: no waiting
        for part in ('DISPLAY=:0', '--logout', 'XDG_RUNTIME_DIR=/run/user/1002',
                     'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1002/bus'):
            self.assertIn(part, logout)  # without the session bus the logout just hangs
        self.assertFalse(any(c[:2] == ['loginctl', 'terminate-session'] for _, c in calls))

    def test_graceful_end_leaves_an_open_save_question_the_grace_period(self):
        calls = self.end_session(lambda t: self.PANEL + self.PAD)  # the program asks, nobody answers
        when = next(t for t, c in calls if 'xfce4-session-logout' in c)
        self.assertGreaterEqual(when, self.mod.GRACE_SECONDS)

    def test_graceful_end_terminates_a_session_that_ignores_the_logout(self):
        calls = self.end_session(lambda t: self.PANEL, logout_ends=False)
        asked = next(t for t, c in calls if 'xfce4-session-logout' in c)
        ended = next(t for t, c in calls if c == ['loginctl', 'terminate-session', 'c3'])
        self.assertGreaterEqual(ended - asked, self.mod.LOGOUT_SECONDS)

    def test_a_closing_session_is_no_console_session(self):
        # a leftover program (ssh-agent) keeps a logged-out session listed as "closing" on the seat
        def run(argv, stdin=None, check=True, user=None):
            if argv[:2] == ['loginctl', 'list-sessions']:
                return '214 1002 tgrethel seat0 - user\n284 1002 tgrethel seat0 - user\n'
            if argv[:2] == ['loginctl', 'show-session']:
                return 'closing\n' if argv[2] == '214' else 'active\n'
            return ''
        with mock.patch.object(self.mod, 'run', run):
            self.assertEqual(self.mod.seat_session_id('tgrethel'), '284')

    def test_browser_login_lines(self):
        ok = 'websocket 3: 127.0.0.1 127.0.0.1 - "GET / HTTP/1.1" 200 3500'
        self.assertTrue(self.mod.is_browser_login(ok))
        self.assertTrue(self.mod.is_browser_login('x "GET /index.html HTTP/1.1" 200 71361'))  # what KasmVNC logs for the page
        self.assertTrue(self.mod.is_browser_login('x "GET /?resize=scale HTTP/1.1" 200 12'))
        self.assertFalse(self.mod.is_browser_login('x "GET /assets/a.js HTTP/1.1" 200 12'))
        self.assertFalse(self.mod.is_browser_login('x "GET / HTTP/1.1" 401 158'))  # not signed in: no login

    def test_browser_login_gives_the_console_to_that_person(self):
        switched = []
        with mock.patch.object(self.mod, 'switch_console', lambda name, **kw: switched.append(name) or ({}, 0)):
            self.mod.browser_login('ben')
        self.assertEqual(switched, ['ben'])

    def test_browser_login_refused_by_the_guard_is_only_logged(self):
        def refuse(name, **kw):
            raise RuntimeError('anna streams right now')
        with mock.patch.object(self.mod, 'switch_console', refuse), redirect_stdout(io.StringIO()) as out:
            self.mod.browser_login('ben')
        self.assertIn('anna streams right now', out.getvalue())


class SunshineAcceptTest(unittest.TestCase):
    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('ws_provision', PROVISION)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / 'etc/workstation').mkdir(parents=True)
        (root / 'etc/workstation/sunshine-admin').write_text('admin\nsecret\n')
        (root / 'etc/lightdm/lightdm.conf.d').mkdir(parents=True)
        (root / 'etc/lightdm/lightdm.conf.d/50-workstation.conf').write_text('[Seat:*]\nautologin-user=anna\n')
        self.mod.ROOT = str(root)
        self.mod.SUNSHINE_WAIT = 0.2
        self.mod.require_sunshine = lambda: None  # tested in MoonlightGuestTest

    def tearDown(self):
        self.tmp.cleanup()

    def test_waits_for_sunshine_then_reports(self):
        with mock.patch('time.sleep'):
            with self.assertRaises(RuntimeError) as ctx:
                self.mod.sunshine_accept('1234', 'kiosk')
        self.assertIn('Sunshine did not answer', str(ctx.exception))


    def api(self, pending):
        posts = []

        class Resp:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(self.body).encode()

        def urlopen(req, context=None, timeout=None):
            if req.get_method() == 'GET':
                return Resp({'pairings': pending})
            posts.append(json.loads(req.data))
            return Resp({'status': True})
        return urlopen, posts

    def test_accepts_the_only_pending_pairing(self):
        urlopen, posts = self.api([{'id': 'P1'}])
        with mock.patch.object(self.mod.ssl, 'create_default_context'), \
                mock.patch.object(self.mod.urllib.request, 'urlopen', urlopen):
            self.assertEqual(self.mod.sunshine_accept('1234', 'kiosk-pve1'), {'paired': 'kiosk-pve1'})
        self.assertEqual(posts, [{'pairing_id': 'P1', 'pin': '1234', 'name': 'kiosk-pve1'}])

    def test_refuses_to_guess_between_pending_pairings(self):
        # Someone else in the guest may have started a pairing too; never hand them the console.
        urlopen, posts = self.api([{'id': 'P1'}, {'id': 'P2'}])
        with mock.patch.object(self.mod.ssl, 'create_default_context'), \
                mock.patch.object(self.mod.urllib.request, 'urlopen', urlopen):
            with self.assertRaises(RuntimeError) as ctx:
                self.mod.sunshine_accept('1234', 'kiosk-pve1')
        self.assertIn('more than one', str(ctx.exception))
        self.assertEqual(posts, [])

    def test_pin_read_from_stdin(self):
        seen = {}
        with mock.patch.object(self.mod, 'sunshine_accept', lambda pin, name: seen.update(pin=pin, name=name) or {}), \
                mock.patch.object(self.mod.sys, 'stdin', io.StringIO('4321\n')), redirect_stdout(io.StringIO()):
            self.assertEqual(self.mod.main(['provision.py', 'sunshine-accept', 'kiosk-pve1']), 0)
        self.assertEqual(seen, {'pin': '4321', 'name': 'kiosk-pve1'})

    def test_client_passes_pin_on_stdin(self):
        runner = mock.Mock()
        runner.run.return_value = '{"paired": "kiosk-pve1"}'
        Guest(runner).sunshine_accept('4321', 'kiosk-pve1')
        argv, kwargs = runner.run.call_args[0][0], runner.run.call_args[1]
        self.assertNotIn('4321', ' '.join(argv))
        self.assertEqual(argv[-2:], ['sunshine-accept', 'kiosk-pve1'])
        self.assertEqual(kwargs.get('stdin'), '4321\n')


class SunshineForgetTest(SunshineAcceptTest):
    def test_forget_removes_every_entry_with_the_name(self):
        listing = {'named_certs': [{'name': 'kiosk-pve1', 'uuid': 'A'}, {'name': 'laptop', 'uuid': 'B'},
                                   {'name': 'kiosk-pve1', 'uuid': 'C'}], 'status': True}
        posts = []

        class Resp:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(self.body).encode()

        def urlopen(req, context=None, timeout=None):
            if req.get_method() == 'GET':
                return Resp(listing)
            posts.append((req.full_url, json.loads(req.data)))
            return Resp({'status': True})

        with mock.patch.object(self.mod.ssl, 'create_default_context'), \
                mock.patch.object(self.mod.urllib.request, 'urlopen', urlopen):
            result = self.mod.sunshine_forget('kiosk-pve1')
        self.assertEqual(posts, [('https://127.0.0.1:47990/api/clients/unpair', {'uuid': 'A'}),
                                 ('https://127.0.0.1:47990/api/clients/unpair', {'uuid': 'C'})])
        self.assertEqual(result, {'forgotten': 2})

    def test_client_runs_forget(self):
        runner = mock.Mock()
        runner.run.return_value = '{"forgotten": 1}'
        self.assertEqual(Guest(runner).sunshine_forget('kiosk-pve1'), {'forgotten': 1})
        self.assertEqual(runner.run.call_args[0][0][-2:], ['sunshine-forget', 'kiosk-pve1'])


class AddressesTest(unittest.TestCase):
    def test_parse_ip_json(self):
        import importlib.util
        sys.path.insert(0, str(ROOT / 'guest'))
        try:
            spec = importlib.util.spec_from_file_location('ws_provision', PROVISION)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        finally:
            sys.path.remove(str(ROOT / 'guest'))
        text = json.dumps([
            {'ifname': 'eth0', 'addr_info': [{'family': 'inet', 'local': '10.0.0.85', 'prefixlen': 24, 'scope': 'global'}]},
            {'ifname': 'eth1', 'addr_info': [{'family': 'inet', 'local': '10.0.1.23', 'prefixlen': 24, 'scope': 'global',
                                              'dynamic': True},
                                             {'family': 'inet6', 'local': 'fe80::1', 'prefixlen': 64, 'scope': 'link'}]},
            {'ifname': 'eth2', 'addr_info': []},
        ])
        self.assertEqual(mod.addresses(text), {'eth0': ['10.0.0.85/24'], 'eth1': ['10.0.1.23/24']})
        self.assertEqual(mod.addresses(''), {})
        self.assertEqual(mod.addresses('not json'), {})
