"""Flatpak programs a person installed for themselves (~/.local/share/flatpak).

A backup leaves the programs out, keeps the remote settings with their signing keys when every entry in them
is known to be harmless, and records each program with its commit. After a restore they are installed again,
as that person. Their data (~/.var/app) is never touched here."""
from __future__ import annotations

import configparser
import glob
import os
import re
import shutil
import subprocess
import urllib.parse

SECRET_ADDRESS = 'a remote has an address with a user, password or query'
UNKNOWN_ENTRY = 'the remote settings hold an entry that is not known to be harmless'
UNREADABLE = 'the remote settings could not be read'
REASONS = (SECRET_ADDRESS, UNKNOWN_ENTRY, UNREADABLE)

NOT_HERE = 'flatpak is not installed in this workstation'
SETTINGS = 'the Flatpak settings do not allow it'
FAILED = 'flatpak could not install it'
WHY = (NOT_HERE, SETTINGS, FAILED)

CONFIG_LENGTH = 65536
APP_RE = re.compile(r'app/[A-Za-z0-9][A-Za-z0-9._-]{0,200}/[A-Za-z0-9_]{1,20}/[A-Za-z0-9][A-Za-z0-9._-]{0,100}')
REMOTE_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,95}')
COMMIT_RE = re.compile(r'[0-9a-f]{64}')
CORE = {'repo_version', 'mode', 'min-free-space-size', 'xa.languages', 'xa.extra-languages'}
REMOTE = {'url', 'gpg-verify', 'gpg-verify-summary', 'collection-id', 'xa.default-branch', 'xa.noenumerate', 'xa.nodeps',
          'xa.prio', 'xa.disable', 'xa.subset', 'xa.main-ref', 'xa.title', 'xa.comment', 'xa.description', 'xa.icon',
          'xa.homepage', 'url-is-set'}
REMOTE |= {f'{k}-is-set' for k in ('xa.title', 'xa.comment', 'xa.description', 'xa.icon', 'xa.homepage',
                                   'xa.default-branch')}
SECTION_RE = re.compile(r'remote "([^"]*)"')


def _parse(text: str) -> configparser.RawConfigParser:
    parser = configparser.RawConfigParser(delimiters=('=',), comment_prefixes=('#',), default_section='\0')
    parser.optionxform = str
    parser.read_string(text)
    return parser


def unsafe(text: str) -> str | None:
    """Why these settings (repo/config) may not go into a backup on purpose, or None. A list of what may."""
    try:
        parser = _parse(text)
    except (configparser.DuplicateOptionError, configparser.DuplicateSectionError):
        return UNKNOWN_ENTRY
    except configparser.Error:
        return UNREADABLE
    for section in parser.sections():
        known = CORE if section == 'core' else REMOTE if SECTION_RE.fullmatch(section) else None
        if known is None or not set(parser[section]) <= known:
            return UNKNOWN_ENTRY
        for key, value in parser[section].items():
            if '://' not in value and key != 'url':
                continue
            try:
                parts = urllib.parse.urlsplit(value)
                secret = parts.username or parts.password or parts.query or parts.fragment or '@' in parts.netloc
            except ValueError:
                return UNKNOWN_ENTRY
            if secret:
                return SECRET_ADDRESS
            if key == 'url' and parts.scheme != 'https':
                return UNKNOWN_ENTRY
    return None


def verified(text: str) -> set[str]:
    """The remotes whose signatures are checked."""
    parser = _parse(text)
    return {m.group(1) for s in parser.sections() if (m := SECTION_RE.fullmatch(s))
            and parser[s].get('gpg-verify', 'true') == 'true'}


def run_flatpak(argv: list[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=3600, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, ''
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return 1, ''
    return done.returncode, done.stdout[:1 << 16]


def _read(path: str) -> str | None:
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
            return f.read(CONFIG_LENGTH)
    except (OSError, UnicodeError):
        return None


def _deployed(folder: str) -> bool:
    """Whether a program or runtime (app|runtime/ID/ARCH/BRANCH) has its files."""
    return os.path.isfile(f'{folder}/active/metadata') or any(
        os.path.isfile(x) for x in glob.glob(f'{glob.escape(folder)}/*/metadata'))


def _folders(path: str, depth: int) -> list[str]:
    """Real folders this many levels below path: a link (app/ID/current) is neither listed nor followed."""
    if os.path.islink(path) or not os.path.isdir(path):
        return []
    if not depth:
        return [path]
    return [y for name in sorted(os.listdir(path)) for y in _folders(f'{path}/{name}', depth - 1)]


def _remove(path: str) -> None:
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.unlink(path)


def _holds_files(path: str) -> bool:
    """A regular file anywhere below path, links not counted and not followed."""
    for folder, _, names in os.walk(path):
        if any(not os.path.islink(f'{folder}/{n}') for n in names):
            return True
    return False


def _clear_leftovers(store: str) -> None:
    """A restored store is only folders and links, which flatpak takes for installed programs. Only what holds
    not one file goes. With no file in any program and no object, the repository is made anew around settings
    and keys."""
    if not any(_holds_files(f'{store}/{x}') for x in ('app', 'runtime', 'repo/objects')):
        for rel in ('app', 'runtime', 'appstream', 'exports', '.changed', 'repo/objects', 'repo/refs', 'repo/state',
                    'repo/tmp', 'repo/extensions'):
            _remove(f'{store}/{rel}')
        for rel in ('objects', 'tmp', 'state', 'extensions', 'refs/heads', 'refs/mirrors', 'refs/remotes'):
            os.makedirs(f'{store}/repo/{rel}', exist_ok=True)
        return
    for kind in ('app', 'runtime'):
        for folder in _folders(f'{store}/{kind}', 3):  # ID/ARCH/BRANCH
            if not _holds_files(folder):
                _remove(folder)


def reinstall(home: str, programs: list, run=run_flatpak) -> dict:
    """Install [[ref, remote, commit]] again with the rights of the person who calls."""
    out = {'installed': [], 'there': 0, 'newer': [], 'failed': []}
    store = f'{home}/.local/share/flatpak'
    text = None
    linked = (f'{home}/.local', f'{home}/.local/share', store, *[f'{store}/{x}' for x in ('repo', 'app', 'runtime',
                                                                                          'repo/objects')])
    if not any(os.path.islink(x) for x in linked):
        text = _read(f'{store}/repo/config')
    remotes = verified(text) if text is not None and unsafe(text) is None else set()
    wanted = []
    for ref, remote, commit in programs:
        if remote in remotes and APP_RE.fullmatch(ref) and REMOTE_RE.fullmatch(remote) and COMMIT_RE.fullmatch(commit):
            wanted.append((ref, remote, commit))
        else:
            out['failed'].append([ref, SETTINGS])
    if not wanted:
        return out
    _clear_leftovers(store)
    user = ['--user', '-y', '--noninteractive']
    for ref, remote, commit in wanted:
        if _deployed(f'{store}/{ref}'):
            out['there'] += 1  # what a person has now is not changed
            continue
        code, _ = run(['flatpak', 'install', *user, remote, ref])
        if code != 0 or not _deployed(f'{store}/{ref}'):  # success alone is not enough (see the leftovers)
            out['failed'].append([ref, NOT_HERE if code == 127 else FAILED])
            continue
        out['installed'].append(ref)
        if run(['flatpak', 'info', '--user', '--show-commit', ref])[1].strip() != commit:
            if run(['flatpak', 'update', *user, f'--commit={commit}', ref])[0] != 0:
                out['newer'].append(ref)  # the source no longer has that version: the newest one stays
    return out
