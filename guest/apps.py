"""Applications of a workstation: what to install and set up, per app, in the order of the document.

An entry of `apps` is `{id, users?, options?, setup?}` for an app of the catalog below, or a custom
app that brings its own `apt`, `apt_repo`, `flatpak`, `deb` and `setup`. Everything here is data and
validation; provision.py runs it (install first, then each app's hook and setup steps).
"""
from __future__ import annotations

import re
import time
import urllib.parse
import uuid

ID_RE = re.compile(r'^[a-z][a-z0-9-]{1,40}$')
USER_RE = re.compile(r'^[a-z_][a-z0-9_-]{0,30}$')
APT_RE = re.compile(r'^[a-z0-9][a-z0-9.+-]{1,80}$')
FLATPAK_RE = re.compile(r'^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+){2,6}$')
WORD_RE = re.compile(r'^[a-z0-9][a-z0-9._-]{0,40}$')
SHA_RE = re.compile(r'^[0-9a-f]{64}$')
HOST_RE = re.compile(r'^[A-Za-z0-9.-]{1,253}$')
STEP_AS = ('root', 'user')
STEP_WHEN = ('change', 'always')
MAX_STEPS, MAX_ARGV, MAX_ARG = 16, 32, 512
SETUP_KEYS = {'run', 'as', 'when', 'timeout'}
CUSTOM_KEYS = {'apt', 'apt_repo', 'flatpak', 'deb', 'binary', 'launcher', 'icons'}
ENTRY_KEYS = {'id', 'users', 'options', 'setup', 'dock', 'update'}
ICON_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$')
DESKTOP_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.desktop$')
FILE_DIR = '/usr/local/share/workstation/files'
CHROME_POLICY_DIR = '/etc/opt/chrome/policies/managed'
CHROME_POLICY = f'{CHROME_POLICY_DIR}/workstation.json'
BITWARDEN_ID = 'nngceckbapebfimnlniiiahkandclblb'  # the Bitwarden browser extension in the Chrome Web Store
CHROME_UPDATE_URL = 'https://clients2.google.com/service/update2/crx'
DYNAMIC_DIR = '/var/lib/workstation/dynamic'
DYNAMIC_ID_RE = re.compile(r'^[a-z][a-z0-9-]{1,40}$')
BOOKMARK_DEPTH, BOOKMARK_MAX = 5, 300
PROFILE_BOOKMARKS = '.config/google-chrome/Default/Bookmarks'
SET_MARK = 'ws_set'  # meta_info key that marks a folder this service wrote into a profile
SET_NAME_RE = re.compile(r'^[a-z][a-z0-9-]{1,40}$')
GROUP_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')

CLAUDE_REPO = {'key_url': 'https://downloads.claude.ai/keys/claude-code.asc',
               'key_sha256': 'bd70a5e4a268002704024ceba7f8446024114e94f3f0bdd11c23a9e592be81c6',
               'suite': 'stable', 'components': 'main'}
CHATGPT_DEB_SHA256 = '35f490c7ccc48228f34078d1f226149cd768b306c2015d8e0538b11101041ba1'

CATALOG: dict[str, dict] = {
    # Google's own apt repository; the key is pinned by checksum. Works in a KasmVNC session on the
    # Venus GPU without extra flags (tested: sandbox on, GL 4.6, GPU raster).
    'google-chrome': {
        'apt_repo': {'name': 'google-chrome', 'key_url': 'https://dl.google.com/linux/linux_signing_key.pub',
                     'key_sha256': '54dea5f6c2a26091578cf52a999cebc6b64df478d37ad4dce96376b711e3b27c',
                     'uri': 'https://dl.google.com/linux/chrome/deb/', 'suite': 'stable', 'components': 'main',
                     'arch': 'amd64'},
        'apt': ['google-chrome-stable'],
        'hook': 'chrome',
        'dock': 'google-chrome.desktop',
        'icons': ['google-chrome'],
        'setup': [
            # Without this file Chrome opens a terms dialog (AVC licence) on the first start of every profile.
            {'run': ['sh', '-c', 'mkdir -p "$HOME/.config/google-chrome" && touch "$HOME/.config/google-chrome/First Run"'],
             'as': 'user', 'when': 'change'},
            {'run': ['xdg-settings', 'set', 'default-web-browser', 'google-chrome.desktop'], 'as': 'user', 'when': 'change'}],
    },
    # `icons`: the icon names of the app; a desktop theme draws its own icon under these names (a tile with the
    # initial for an app it has no sprite for), so no foreign icon is left in the dock.
    'discord': {'flatpak': ['com.discordapp.Discord'], 'dock': 'com.discordapp.Discord.desktop',
                'icons': ['com.discordapp.Discord']},
    'vscode': {'flatpak': ['com.visualstudio.code'], 'dock': 'com.visualstudio.code.desktop',
               'icons': ['com.visualstudio.code']},
    # Software store for Flathub apps (and Ubuntu packages); Flathub is set up as a system remote.
    'app-store': {'apt': ['gnome-software', 'gnome-software-plugin-flatpak'], 'flatpak': [],
                  'dock': 'org.gnome.Software.desktop', 'needs_flatpak': True, 'icons': ['org.gnome.Software']},
    # The Flatpak sandbox cannot see the guest's Java; Prism downloads the Java each game version needs.
    # Anthropic's signed apt repository (stable channel); the key is pinned by checksum. Updates arrive with
    # apt (`update: true` upgrades at every apply). Everybody signs in once with their own account.
    'claude-code': {
        'apt_repo': dict(CLAUDE_REPO, name='claude-code', uri='https://downloads.claude.ai/claude-code/apt/stable'),
        'apt': ['claude-code'],
        'launcher': {'name': 'Claude Code', 'comment': 'Claude Code in a terminal', 'exec': ['claude'], 'terminal': True,
                     'icon': 'utilities-terminal'},
    },
    # Official Linux beta of the Claude desktop app (Ubuntu/Debian x64), same key and signing as above.
    'claude-desktop': {
        'apt_repo': dict(CLAUDE_REPO, name='claude-desktop', uri='https://downloads.claude.ai/claude-desktop/apt/stable'),
        'apt': ['claude-desktop'],
        'dock': 'com.anthropic.Claude.desktop',
    },
    # OpenAI's release binary from GitHub (checksum pinned); bump the pin to update.
    'codex': {
        'binary': [{'url': 'https://github.com/openai/codex/releases/download/rust-v0.179.0/codex-x86_64-unknown-linux-musl.tar.gz',
                    'sha256': '8b465d21c85547983e2b4c789f5c05075b746fcff7cd67455b65481c78c93e74',
                    'name': 'codex', 'member': 'codex-x86_64-unknown-linux-musl', 'dir': 'bin'}],
        'launcher': {'name': 'Codex', 'comment': 'OpenAI Codex in a terminal', 'exec': ['codex'], 'terminal': True,
                     'icon': 'utilities-terminal'},
    },
    # OpenAI's ChatGPT desktop app for Linux (preview, includes Codex). The download address always serves the
    # newest build, so the pin moves with it: when apply reports a checksum mismatch, update the pin.
    'chatgpt-desktop': {
        'deb': {'url': 'https://persistent.oaistatic.com/codex-app-prod/linux/deb/latest/chatgpt_amd64.deb',
                'sha256': CHATGPT_DEB_SHA256, 'package': 'chatgpt'},
        'dock': 'chatgpt.desktop',
    },
    # OpenCode (opencode.ai, release binary, checksum pinned). With options.gateway the listed users get a
    # ready configuration for an OpenAI-compatible gateway; nobody gets it without a key of their own.
    'opencode': {
        'binary': [{'url': 'https://github.com/anomalyco/opencode/releases/download/v2.6.4/opencode-linux-x64.tar.gz',
                    'sha256': 'df2551f1e95cb7f2a2582643303693faf09d0cda16689d5f9f7b1ff380bdd170',
                    'name': 'opencode', 'member': 'opencode', 'dir': 'lib'}],
        'hook': 'opencode',
        'launcher': {'name': 'OpenCode', 'comment': 'OpenCode in a terminal', 'exec': ['opencode'], 'terminal': True,
                     'icon': 'utilities-terminal'},
    },
    'minecraft': {'flatpak': ['org.prismlauncher.PrismLauncher'], 'hook': 'minecraft',
                  'dock': 'org.prismlauncher.PrismLauncher.desktop', 'icons': ['org.prismlauncher.PrismLauncher']},
}


class Invalid(ValueError):
    pass


def _https(url: object, where: str) -> str:
    parts = urllib.parse.urlsplit(str(url))
    if (not isinstance(url, str) or parts.scheme != 'https' or not HOST_RE.fullmatch(parts.hostname or '')
            or parts.username or parts.query or parts.fragment or len(url) > 400 or any(c in url for c in ' \n\r"\'')):
        raise Invalid(f'{where}: expected an https URL without credentials or query')
    return url


def _list(value: object, where: str, pattern: re.Pattern, limit: int = 64) -> list[str]:
    if not isinstance(value, list) or len(value) > limit or not all(isinstance(v, str) and pattern.fullmatch(v) for v in value):
        raise Invalid(f'{where}: expected a list of names')
    return list(dict.fromkeys(value))


def _step(step: object, where: str) -> dict:
    if not isinstance(step, dict) or not set(step) <= SETUP_KEYS or 'run' not in step:
        raise Invalid(f'{where}: expected an object with run, as, when, timeout')
    argv = step['run']
    if (not isinstance(argv, list) or not 1 <= len(argv) <= MAX_ARGV
            or not all(isinstance(a, str) and 0 < len(a) <= MAX_ARG and '\0' not in a for a in argv)):
        raise Invalid(f'{where}.run: expected a list of 1 to {MAX_ARGV} argument strings (no shell)')
    if not argv[0].startswith('/') and '/' in argv[0]:
        raise Invalid(f'{where}.run[0]: a command name or an absolute path')
    who, when = step.get('as', 'root'), step.get('when', 'change')
    timeout = step.get('timeout', 600)
    if who not in STEP_AS or when not in STEP_WHEN or isinstance(timeout, bool) or not isinstance(timeout, int) \
            or not 1 <= timeout <= 3600:
        raise Invalid(f'{where}: as is one of {", ".join(STEP_AS)}, when one of {", ".join(STEP_WHEN)}, timeout 1..3600')
    return {'run': list(argv), 'as': who, 'when': when, 'timeout': timeout}


def _repo(value: object, where: str) -> dict:
    keys = {'name', 'key_url', 'key_sha256', 'uri', 'suite', 'components', 'arch'}
    if not isinstance(value, dict) or not {'name', 'key_url', 'key_sha256', 'uri', 'suite', 'components'} <= set(value) <= keys:
        raise Invalid(f'{where}: expected name, key_url, key_sha256, uri, suite, components')
    out = {k: str(value[k]) for k in value}
    _https(out['key_url'], f'{where}.key_url')
    _https(out['uri'], f'{where}.uri')
    if not WORD_RE.fullmatch(out['name']) or not SHA_RE.fullmatch(out['key_sha256']) or not all(
            WORD_RE.fullmatch(out[k]) for k in ('suite', 'components') + (('arch',) if 'arch' in out else ())):
        raise Invalid(f'{where}: bad name, key_sha256, suite, components or arch')
    return out


def _deb(value: object, where: str) -> dict:
    if not isinstance(value, dict) or set(value) != {'url', 'sha256', 'package'}:
        raise Invalid(f'{where}: expected url, sha256, package')
    _https(value['url'], f'{where}.url')
    if not SHA_RE.fullmatch(str(value['sha256'])) or not APT_RE.fullmatch(str(value['package'])):
        raise Invalid(f'{where}: bad sha256 or package')
    return {k: str(value[k]) for k in ('url', 'sha256', 'package')}


BIN_NAME_RE = re.compile(r'^[a-z][a-z0-9-]{1,30}$')
MEMBER_RE = re.compile(r'^[A-Za-z0-9._-]{1,80}(/[A-Za-z0-9._-]{1,80}){0,3}$')
BIN_DIRS = {'bin': '/usr/local/bin', 'lib': '/usr/local/lib/workstation/bin'}


def _binaries(value: object, where: str) -> list[dict]:
    """Release binaries: a plain file or one member of a .tar.gz, checked by SHA-256, installed for everybody."""
    if not isinstance(value, list) or len(value) > 8:
        raise Invalid(f'{where}: expected a list')
    out = []
    for n, item in enumerate(value):
        w = f'{where}[{n}]'
        if not isinstance(item, dict) or not {'url', 'sha256', 'name'} <= set(item) <= {'url', 'sha256', 'name', 'member', 'dir'}:
            raise Invalid(f'{w}: expected url, sha256, name (and member, dir)')
        _https(item['url'], f'{w}.url')
        member = item.get('member')
        if not SHA_RE.fullmatch(str(item['sha256'])) or not BIN_NAME_RE.fullmatch(str(item['name'])) \
                or (member is not None and (not isinstance(member, str) or not MEMBER_RE.fullmatch(member) or '..' in member.split('/'))) \
                or item.get('dir', 'bin') not in BIN_DIRS:
            raise Invalid(f'{w}: bad sha256, name, member or dir (bin, lib)')
        if member is not None and not item['url'].endswith('.tar.gz'):
            raise Invalid(f'{w}.member: only for a .tar.gz url')
        out.append({'url': item['url'], 'sha256': item['sha256'], 'name': item['name'], 'member': member,
                    'dir': item.get('dir', 'bin')})
    return out


def _launcher(value: object, where: str) -> dict:
    keys = {'name', 'comment', 'exec', 'terminal', 'icon'}
    if not isinstance(value, dict) or not {'name', 'exec'} <= set(value) <= keys:
        raise Invalid(f'{where}: expected name, exec (and comment, terminal, icon)')
    argv = value['exec']
    if not isinstance(argv, list) or not 1 <= len(argv) <= 16 or not all(
            isinstance(a, str) and 0 < len(a) <= 200 and re.fullmatch(r'[A-Za-z0-9._/=:+@-]+', a) for a in argv):
        raise Invalid(f'{where}.exec: expected a short list of plain arguments')
    if not isinstance(value['name'], str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._-]{0,40}', value['name']):
        raise Invalid(f'{where}.name: expected a short plain name')
    comment = value.get('comment', '')
    icon = value.get('icon', 'applications-other')
    if not isinstance(comment, str) or not re.fullmatch(r'[A-Za-z0-9 ._,()-]{0,100}', comment) \
            or not isinstance(icon, str) or not re.fullmatch(r'[A-Za-z0-9._/-]{1,100}', icon) \
            or not isinstance(value.get('terminal', True), bool):
        raise Invalid(f'{where}: bad comment, icon or terminal')
    return {'name': value['name'], 'comment': comment, 'exec': list(argv), 'terminal': value.get('terminal', True), 'icon': icon}


def desktop_entry(app_id: str, launcher: dict) -> str:
    return ('[Desktop Entry]\nType=Application\nVersion=1.0\n' f'Name={launcher["name"]}\nComment={launcher["comment"]}\n'
            f'Exec={" ".join(launcher["exec"])}\nIcon={launcher["icon"]}\nTerminal={str(launcher["terminal"]).lower()}\n'
            f'Categories=Development;\nStartupNotify=true\nX-Workstation-App={app_id}\n')


def normalize(entry: object, user_names: list[str]) -> dict:
    """Validate one entry and merge it with its catalog base; return the full spec."""
    if not isinstance(entry, dict) or not isinstance(entry.get('id'), str) or not ID_RE.fullmatch(entry['id']):
        raise Invalid('apps: every entry needs an id like "google-chrome"')
    app_id = entry['id']
    base = CATALOG.get(app_id)
    allowed = ENTRY_KEYS | (CUSTOM_KEYS if base is None else set())
    if not set(entry) <= allowed:
        raise Invalid(f'apps[{app_id}]: unknown keys {sorted(set(entry) - allowed)}; '
                      + ('a catalog app takes only users, options, setup' if base else 'allowed: ' + ', '.join(sorted(allowed))))
    spec = {'id': app_id, 'apt': [], 'flatpak': [], 'apt_repo': None, 'deb': None, 'setup': [], 'hook': None, 'dock': None,
            'needs_flatpak': False, 'icons': [], 'binary': [], 'launcher': None, 'update': False}
    if 'update' in entry:
        if not isinstance(entry['update'], bool):
            raise Invalid(f'apps[{app_id}].update: expected true or false')
        spec['update'] = entry['update']
    if 'dock' in entry:
        dock = entry['dock']
        if dock is not False and not (isinstance(dock, str) and DESKTOP_RE.fullmatch(dock)):
            raise Invalid(f'apps[{app_id}].dock: a desktop file like "app.desktop", or false')
    if base:
        spec.update({k: (list(v) if isinstance(v, list) else v) for k, v in base.items()})
    else:
        spec['apt'] = _list(entry.get('apt', []), f'apps[{app_id}].apt', APT_RE)
        spec['flatpak'] = _list(entry.get('flatpak', []), f'apps[{app_id}].flatpak', FLATPAK_RE)
        if entry.get('apt_repo') is not None:
            spec['apt_repo'] = _repo(entry['apt_repo'], f'apps[{app_id}].apt_repo')
        if entry.get('deb') is not None:
            spec['deb'] = _deb(entry['deb'], f'apps[{app_id}].deb')
        if entry.get('binary') is not None:
            spec['binary'] = _binaries(entry['binary'], f'apps[{app_id}].binary')
        if entry.get('launcher') is not None:
            spec['launcher'] = _launcher(entry['launcher'], f'apps[{app_id}].launcher')
        spec['icons'] = _list(entry.get('icons', []), f'apps[{app_id}].icons', ICON_RE, 8)
        if spec['apt_repo'] and not spec['apt']:
            raise Invalid(f'apps[{app_id}].apt_repo: needs apt packages from it')
    extra = entry.get('setup', [])
    if not isinstance(extra, list) or len(spec['setup']) + len(extra) > MAX_STEPS:
        raise Invalid(f'apps[{app_id}].setup: expected a list of at most {MAX_STEPS} steps')
    spec['setup'] = [_step(s, f'apps[{app_id}].setup[{i}]') for i, s in enumerate(spec['setup'] + extra)]
    users = entry.get('users', user_names)
    users = _list(users, f'apps[{app_id}].users', USER_RE, 16)
    if not set(users) <= set(user_names):
        raise Invalid(f'apps[{app_id}].users: {sorted(set(users) - set(user_names))} are not users of this workstation')
    spec['users'] = users
    if 'dock' in entry:
        spec['dock'] = entry['dock'] or None
    if not spec['icons'] and spec['dock']:
        spec['icons'] = [spec['dock'][:-len('.desktop')]]   # the usual Icon= of a desktop file is its own name
    options = entry.get('options', {})
    if not isinstance(options, dict):
        raise Invalid(f'apps[{app_id}].options: expected an object')
    if options and not spec['hook']:
        raise Invalid(f'apps[{app_id}].options: this app has no options')
    spec['options'] = HOOKS[spec['hook']][0](options, f'apps[{app_id}].options') if spec['hook'] else {}
    gateway = spec['options'].get('gateway') if spec['hook'] == 'opencode' else None
    if gateway and not set(gateway['keys']) <= set(spec['users']):
        raise Invalid(f'apps[{app_id}].options.gateway.keys: users {sorted(set(gateway["keys"]) - set(spec["users"]))} are not users of this app')
    for one in spec['options'].get('sets', []):
        if not set(one['users']) <= set(user_names):
            raise Invalid(f'apps[{app_id}].options.sets[{one["name"]}]: {sorted(set(one["users"]) - set(user_names))} '
                          'are not users of this workstation')
    return spec


def validate(apps: object, user_names: list[str]) -> list[dict]:
    if not isinstance(apps, list) or len(apps) > 32:
        raise Invalid('apps: expected a list of at most 32 entries')
    specs = [normalize(a, user_names) for a in apps]
    ids = [s['id'] for s in specs]
    if len(set(ids)) != len(ids):
        raise Invalid('apps: ids must be unique')
    return specs


# --- Google Chrome: policies, managed bookmarks -----------------------------------------------------

def _bookmark(item: object, where: str, depth: int, count: list[int]) -> dict:
    if not isinstance(item, dict) or not isinstance(item.get('name'), str) or not 1 <= len(item['name']) <= 80 \
            or any(ord(c) < 32 for c in item['name']):
        raise Invalid(f'{where}: expected a bookmark {{name, url}} or folder {{name, children | source}}')
    count[0] += 1
    if count[0] > BOOKMARK_MAX:
        raise Invalid(f'{where}: too many bookmarks')
    kind = [k for k in ('url', 'children', 'source') if k in item]
    if len(kind) != 1 or set(item) != {'name', kind[0]}:
        raise Invalid(f'{where}: exactly one of url, children, source besides name')
    if kind[0] == 'url':
        url = item['url']
        parts = urllib.parse.urlsplit(url) if isinstance(url, str) else None
        if parts is None or parts.scheme not in ('http', 'https') or not parts.hostname or len(url) > 800:
            raise Invalid(f'{where}.url: expected an http(s) URL')
        return {'name': item['name'], 'url': url}
    if kind[0] == 'source':
        if not isinstance(item['source'], str) or not DYNAMIC_ID_RE.fullmatch(item['source']):
            raise Invalid(f'{where}.source: expected a list name like "opstend-apps"')
        return {'name': item['name'], 'source': item['source']}
    if depth >= BOOKMARK_DEPTH or not isinstance(item['children'], list):
        raise Invalid(f'{where}.children: expected a list, folders nest at most {BOOKMARK_DEPTH} deep')
    return {'name': item['name'], 'children': [_bookmark(c, f'{where}.children[{i}]', depth + 1, count)
                                                for i, c in enumerate(item['children'])]}


def _chrome_options(options: dict, where: str) -> dict:
    if not set(options) <= {'toplevel_name', 'bookmarks', 'policies', 'sets', 'groups', 'bitwarden_server'}:
        raise Invalid(f'{where}: allowed keys toplevel_name, bookmarks, policies, sets, groups, bitwarden_server')
    server = options.get('bitwarden_server')
    if server is not None:
        _https(server, f'{where}.bitwarden_server')
        server = server.rstrip('/')
    top = options.get('toplevel_name', 'Workstation')
    if not isinstance(top, str) or not 1 <= len(top) <= 40:
        raise Invalid(f'{where}.toplevel_name: expected a short text')
    items = options.get('bookmarks', [])
    if not isinstance(items, list):
        raise Invalid(f'{where}.bookmarks: expected a list')
    count = [0]
    policies = options.get('policies', {})
    if not isinstance(policies, dict) or {'ManagedBookmarks', 'BookmarkBarEnabled'} & set(policies) or not all(
            re.fullmatch(r'3rdparty|[A-Za-z][A-Za-z0-9]{2,80}', k) for k in policies):
        raise Invalid(f'{where}.policies: expected Chrome policy names to values (bookmarks are set by bookmarks)')
    groups = options.get('groups', {})
    if not isinstance(groups, dict) or len(groups) > 64 or not all(
            GROUP_RE.fullmatch(g) and isinstance(m, list) and len(m) <= 64 and all(isinstance(u, str) and USER_RE.fullmatch(u) for u in m)
            for g, m in groups.items()):
        raise Invalid(f'{where}.groups: expected group names to lists of user names')
    sets = options.get('sets', [])
    if not isinstance(sets, list) or len(sets) > 32:
        raise Invalid(f'{where}.sets: expected a list of at most 32 sets')
    clean_sets = [_set(x, f'{where}.sets[{i}]', count) for i, x in enumerate(sets)]
    if len({x['name'] for x in clean_sets}) != len(clean_sets):
        raise Invalid(f'{where}.sets: names must be unique')
    return {'toplevel_name': top, 'bookmarks': [_bookmark(b, f'{where}.bookmarks[{i}]', 1, count) for i, b in enumerate(items)],
            'policies': policies, 'bitwarden_server': server, 'sets': clean_sets, 'groups': {g: list(dict.fromkeys(m)) for g, m in groups.items()}}


def _set(item: object, where: str, count: list[int]) -> dict:
    """A bookmark set for persons and/or groups: {name, title?, bookmarks, users?, groups?}; written into profiles."""
    if not isinstance(item, dict) or not {'name', 'bookmarks'} <= set(item) <= {'name', 'title', 'bookmarks', 'users', 'groups'} \
            or not isinstance(item['name'], str) or not SET_NAME_RE.fullmatch(item['name']) \
            or not isinstance(item['bookmarks'], list):
        raise Invalid(f'{where}: expected {{name (like "potabo"), bookmarks, users?, groups?}}')
    users = _list(item.get('users', []), f'{where}.users', USER_RE, 16)
    groups = _list(item.get('groups', []), f'{where}.groups', GROUP_RE, 16)
    if not users and not groups:
        raise Invalid(f'{where}: a set needs users or groups (a set for everyone is a plain managed bookmark)')
    title = item.get('title', item['name'].replace('-', ' ').title())
    if not isinstance(title, str) or not 1 <= len(title) <= 80 or any(ord(c) < 32 for c in title):
        raise Invalid(f'{where}.title: expected a short text')
    return {'name': item['name'], 'title': title, 'users': users, 'groups': groups,
            'bookmarks': [_bookmark(b, f'{where}.bookmarks[{i}]', 1, count) for i, b in enumerate(item['bookmarks'])]}


def validate_dynamic(items: object) -> list[dict]:
    """A dynamic bookmark list: [{name, url}] with http(s) URLs only."""
    if not isinstance(items, list) or len(items) > BOOKMARK_MAX:
        raise Invalid('dynamic list: expected a list')
    count = [0]
    out = [_bookmark(i, 'dynamic list', BOOKMARK_DEPTH, count) for i in items]
    if not all('url' in i for i in out):
        raise Invalid('dynamic list: only bookmarks with a url')
    return out


def _managed(items: list[dict], dynamic: dict[str, list[dict]]) -> list[dict]:
    out = []
    for item in items:
        if 'children' in item:
            out.append({'name': item['name'], 'children': _managed(item['children'], dynamic)})
        elif 'source' in item:
            out.append({'name': item['name'], 'children': dynamic.get(item['source'], [])})
        else:
            out.append(item)
    return out


def chrome_policy(options: dict, dynamic: dict[str, list[dict]]) -> dict:
    """Chrome managed policy: bookmark bar on, managed bookmarks (static + dynamic lists)."""
    managed = [{'toplevel_name': options['toplevel_name']}] + _managed(options['bookmarks'], dynamic)
    policy = {'DefaultBrowserSettingEnabled': False, **options['policies'], 'BookmarkBarEnabled': True,
              'ManagedBookmarks': managed}
    if options.get('bitwarden_server'):
        # The Bitwarden extension is installed by policy and starts with this server (its managed storage).
        forced = [e for e in policy.get('ExtensionInstallForcelist', []) if not str(e).startswith(BITWARDEN_ID)]
        policy['ExtensionInstallForcelist'] = forced + [f'{BITWARDEN_ID};{CHROME_UPDATE_URL}']
        three = dict(policy.get('3rdparty') or {})
        extensions = dict(three.get('extensions') or {})
        extensions[BITWARDEN_ID] = {'environment': {'base': options['bitwarden_server']}}
        policy['3rdparty'] = {**three, 'extensions': extensions}
    return policy


# --- Bookmark sets in a user's Chrome profile -----------------------------------------------------------

def sets_for_user(options: dict, user: str, members: dict[str, list[str]]) -> list[dict]:
    """The sets of one user: named directly, or through a group (members: group -> user names)."""
    out = []
    for one in options.get('sets', []):
        if user in one['users'] or any(user in members.get(g, []) for g in one['groups']):
            out.append(one)
    return out


def _chrome_time() -> str:
    return str(int((time.time() + 11644473600) * 1000000))


def _node(item: dict, ids: list[int], dynamic: dict[str, list[dict]], now: str) -> dict:
    ids[0] += 1
    base = {'date_added': now, 'guid': str(uuid.uuid4()), 'id': str(ids[0])}
    if 'url' in item:
        return {**base, 'name': item['name'], 'type': 'url', 'url': item['url']}
    children = item['children'] if 'children' in item else dynamic.get(item['source'], [])
    return {**base, 'children': [_node(c, ids, dynamic, now) for c in children], 'date_modified': now, 'name': item['name'],
            'type': 'folder'}


def _max_id(node: object) -> int:
    if not isinstance(node, dict):
        return 0
    kids = list(node.get('children', [])) + list(node.get('roots', {}).values())
    return max([int(node['id']) if str(node.get('id', '')).isdigit() else 0] + [_max_id(k) for k in kids])


def merge_profile_bookmarks(existing: dict | None, wanted: list[dict], dynamic: dict[str, list[dict]]) -> dict | None:
    """Bookmarks file of a Chrome profile with the wanted sets as folders on the bookmark bar.

    Folders this service wrote earlier are marked (meta_info ws_set) and are replaced; everything else is kept.
    Returns None when nothing has to change. wanted: [{name, title, bookmarks}]."""
    doc = existing if isinstance(existing, dict) and isinstance(existing.get('roots'), dict) else None
    now = _chrome_time()
    if doc is None:
        doc = {'roots': {'bookmark_bar': {'children': [], 'date_added': now, 'date_modified': now, 'id': '1',
                                          'name': 'Bookmarks bar', 'type': 'folder'},
                         'other': {'children': [], 'date_added': now, 'date_modified': now, 'id': '2',
                                   'name': 'Other bookmarks', 'type': 'folder'},
                         'synced': {'children': [], 'date_added': now, 'date_modified': now, 'id': '3',
                                    'name': 'Mobile bookmarks', 'type': 'folder'}}, 'version': 1}
    bar = doc['roots'].setdefault('bookmark_bar', {'children': [], 'id': '1', 'name': 'Bookmarks bar', 'type': 'folder',
                                                  'date_added': now, 'date_modified': now})
    kept = [c for c in bar.get('children', []) if not (isinstance(c, dict) and SET_MARK in (c.get('meta_info') or {}))]
    ids = [_max_id(doc)]
    mine = []
    for one in wanted:
        node = _node({'name': one['title'], 'children': one['bookmarks']}, ids, dynamic, now)
        node['meta_info'] = {SET_MARK: one['name']}
        mine.append(node)
    old_mine = [c for c in bar.get('children', []) if isinstance(c, dict) and SET_MARK in (c.get('meta_info') or {})]

    def shape(nodes: list[dict]) -> str:
        return repr([_strip(n) for n in nodes])
    if shape(old_mine) == shape(mine):
        return None
    bar['children'] = kept + mine
    bar['date_modified'] = now
    doc.pop('checksum', None)  # Chrome computes it again on its next save
    return doc


def _strip(node: dict) -> tuple:
    """A node without ids, guids and dates, to tell whether two folders hold the same bookmarks."""
    return (node.get('name'), node.get('type'), node.get('url'), tuple(_strip(c) for c in node.get('children', [])),
            tuple(sorted((node.get('meta_info') or {}).items())))


# --- Minecraft: Prism Launcher defaults --------------------------------------------------------------

INSTANCE_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9 ._-]{0,40}$')
VERSION_RE = re.compile(r'^[0-9][0-9A-Za-z._-]{0,30}$')
FILENAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._+-]{0,120}\.(jar|zip)$')
SERVER_RE = re.compile(r'^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(:[0-9]{1,5})?$')
LOADERS = {'fabric': 'net.fabricmc.fabric-loader', 'quilt': 'org.quiltmc.quilt-loader'}


def _file(value: object, where: str) -> dict:
    """A mod or shader pack: an https url or a path under FILE_DIR, always with a SHA-256."""
    if not isinstance(value, dict) or not ({'sha256'} <= set(value) <= {'url', 'path', 'filename', 'sha256'}) \
            or ('url' in value) == ('path' in value):
        raise Invalid(f'{where}: expected sha256 and exactly one of url, path (and optionally filename)')
    if not SHA_RE.fullmatch(str(value['sha256'])):
        raise Invalid(f'{where}.sha256: expected 64 hex digits')
    if 'url' in value:
        _https(value['url'], f'{where}.url')
        name = urllib.parse.unquote(urllib.parse.urlsplit(value['url']).path.rsplit('/', 1)[-1])
    else:
        path = str(value['path'])
        if not path.startswith(FILE_DIR + '/') or '..' in path.split('/') or '\0' in path:
            raise Invalid(f'{where}.path: expected a file under {FILE_DIR}')
        name = path.rsplit('/', 1)[-1]
    name = value.get('filename', name)
    if not isinstance(name, str) or not FILENAME_RE.fullmatch(name):
        raise Invalid(f'{where}: file name must be like pack.jar or pack.zip (set filename)')
    return {'url': value.get('url'), 'path': value.get('path'), 'sha256': value['sha256'], 'filename': name}


def _instance(value: object, where: str) -> dict:
    keys = {'name', 'minecraft', 'loader', 'loader_version', 'server', 'memory_mib', 'mods', 'shaderpacks', 'shader'}
    if not isinstance(value, dict) or not {'name', 'minecraft', 'loader', 'loader_version'} <= set(value) <= keys:
        raise Invalid(f'{where}: expected name, minecraft, loader, loader_version (and server, memory_mib, mods, shaderpacks, shader)')
    if not INSTANCE_NAME_RE.fullmatch(str(value['name'])) or not VERSION_RE.fullmatch(str(value['minecraft'])) \
            or value['loader'] not in LOADERS or not VERSION_RE.fullmatch(str(value['loader_version'])):
        raise Invalid(f'{where}: bad name, minecraft, loader (fabric, quilt) or loader_version')
    out = {k: value[k] for k in ('name', 'minecraft', 'loader', 'loader_version')}
    if 'server' in value:
        if not isinstance(value['server'], str) or not SERVER_RE.fullmatch(value['server']):
            raise Invalid(f'{where}.server: expected host or host:port')
        out['server'] = value['server']
    mem = value.get('memory_mib')
    if mem is not None and (isinstance(mem, bool) or not isinstance(mem, int) or not 1024 <= mem <= 65536):
        raise Invalid(f'{where}.memory_mib: expected 1024..65536')
    out['memory_mib'] = mem
    for key in ('mods', 'shaderpacks'):
        items = value.get(key, [])
        if not isinstance(items, list) or len(items) > 64:
            raise Invalid(f'{where}.{key}: expected a list')
        out[key] = [_file(i, f'{where}.{key}[{n}]') for n, i in enumerate(items)]
    shader = value.get('shader')
    if shader is not None and shader not in [f['filename'] for f in out['shaderpacks']]:
        raise Invalid(f'{where}.shader: must be the file name of one of the shaderpacks')
    out['shader'] = shader
    return out


def _minecraft_options(options: dict, where: str) -> dict:
    if not set(options) <= {'memory_mib', 'instances'}:
        raise Invalid(f'{where}: allowed keys memory_mib, instances')
    mem = options.get('memory_mib', 6144)
    if isinstance(mem, bool) or not isinstance(mem, int) or not 1024 <= mem <= 65536:
        raise Invalid(f'{where}.memory_mib: expected 1024..65536')
    items = options.get('instances', [])
    if not isinstance(items, list) or len(items) > 16:
        raise Invalid(f'{where}.instances: expected a list')
    instances = [_instance(i, f'{where}.instances[{n}]') for n, i in enumerate(items)]
    slugs = [instance_slug(i['name']) for i in instances]
    if len(set(slugs)) != len(slugs):
        raise Invalid(f'{where}.instances: names must be distinct')
    return {'memory_mib': mem, 'instances': instances}


def instance_slug(name: str) -> str:
    return re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')


def prism_config_updates(options: dict) -> dict[str, str]:
    """Global Prism defaults (each instance may override): memory, Java found by itself."""
    return {'MinMemAlloc': '1024', 'MaxMemAlloc': str(options['memory_mib']), 'AutomaticJavaSwitch': 'true',
            'AutomaticJavaDownload': 'true'}


def instance_files(inst: dict, default_mem: int) -> dict[str, str]:
    """Text files of a Prism instance, relative to its folder (written only when the instance is new)."""
    import json
    cfg = ['[General]', 'ConfigVersion=1.3', 'InstanceType=OneSix', 'iconKey=default', f'name={inst["name"]}',
           'OverrideMemory=true', 'MinMemAlloc=1024', f'MaxMemAlloc={inst["memory_mib"] or default_mem}']
    if inst.get('server'):
        cfg += ['JoinServerOnLaunch=true', f'JoinServerOnLaunchAddress={inst["server"]}']
    pack = {'formatVersion': 1, 'components': [
        {'uid': 'net.minecraft', 'version': inst['minecraft'], 'important': True},
        {'uid': 'net.fabricmc.intermediary', 'version': inst['minecraft']},
        {'uid': LOADERS[inst['loader']], 'version': inst['loader_version']}]}
    return {'instance.cfg': '\n'.join(cfg) + '\n', 'mmc-pack.json': json.dumps(pack, indent=2) + '\n'}


def iris_properties(shader: str) -> str:
    return f'enableShaders=true\nshaderPack={shader}\n'


GATEWAY_URL_RE = re.compile(r'^https://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?$')
GATEWAY_KEY_RE = re.compile(r'^gwk_[A-Za-z0-9_-]{43}$')
MODEL_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:/+-]{0,100}$')


def _opencode_options(options: dict, where: str) -> dict:
    """options.gateway: url, ca (PEM; on the host a {ref}), keys {user: key (on the host a {ref})}, models, default_model."""
    if not set(options) <= {'gateway'}:
        raise Invalid(f'{where}: allowed key gateway')
    gw = options.get('gateway')
    if gw is None:
        return {}
    allowed = {'url', 'ca', 'keys', 'models', 'default_model'}
    if not isinstance(gw, dict) or not {'url', 'keys'} <= set(gw) <= allowed:
        raise Invalid(f'{where}.gateway: expected url, keys (and ca, models, default_model)')
    if not isinstance(gw['url'], str) or not GATEWAY_URL_RE.fullmatch(gw['url']):
        raise Invalid(f'{where}.gateway.url: expected https://host[:port] (the gateway on the internal network)')
    keys = gw['keys']
    if not isinstance(keys, dict) or not keys or len(keys) > 16 or not all(
            USER_RE.fullmatch(u) and _ref_or(k, GATEWAY_KEY_RE) for u, k in keys.items()):
        raise Invalid(f'{where}.gateway.keys: expected {{user: {{"ref": ...}}}} with a client key of the gateway per user')
    ca = gw.get('ca')
    if ca is not None and not (_ref_or(ca, re.compile(r'^-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s-]{50,20000}-----END CERTIFICATE-----\s*$'))):
        raise Invalid(f'{where}.gateway.ca: expected the gateway authority as PEM (or a ref to it)')
    models = gw.get('models', [])
    if not isinstance(models, list) or len(models) > 100 or not all(isinstance(m, str) and MODEL_ID_RE.fullmatch(m) for m in models):
        raise Invalid(f'{where}.gateway.models: expected a list of model ids')
    default = gw.get('default_model')
    if default is not None and (not isinstance(default, str) or not MODEL_ID_RE.fullmatch(default)):
        raise Invalid(f'{where}.gateway.default_model: expected a model id')
    return {'gateway': {'url': gw['url'], 'ca': ca, 'keys': dict(keys), 'models': list(models), 'default_model': default}}


def _ref_or(value: object, pattern: re.Pattern) -> bool:
    """A secret reference (host side, resolved before the guest sees it) or a value of the right shape."""
    if isinstance(value, dict):
        return set(value) == {'ref'} and isinstance(value['ref'], str)
    return isinstance(value, str) and bool(pattern.fullmatch(value))


def opencode_config(gw: dict, key: str, models: list[str]) -> dict:
    """The user's opencode.json: one OpenAI-compatible provider, the gateway; the key stays in this file (mode 0600)."""
    default = gw['default_model'] or (models[0] if models else None)
    config = {'$schema': 'https://opencode.ai/config.json',
              'provider': {'opstend': {'npm': '@ai-sdk/openai-compatible', 'name': 'OpsTend AI',
                                       'options': {'baseURL': gw['url'] + '/v1', 'apiKey': key},
                                       'models': {m: {'name': m} for m in models}}}}
    if default:
        config['model'] = f'opstend/{default}'
    return config


HOOKS = {'chrome': (_chrome_options,), 'minecraft': (_minecraft_options,), 'opencode': (_opencode_options,)}
