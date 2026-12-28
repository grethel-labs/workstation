"""Evidence that a file can be loaded again (design 5.2, rule 3).

Each finder looks at the walked files and says, for some of them, how to prove it: which checksum the file
must have, as the source publishes it (or, where only the program's own record exists, as that says). A
proof that cannot be had (source not reachable, private, unknown) leaves the file in the backup.

Only checksums and names of public models, images and mods are sent, each to its own source, and only for
files that source's own records name. Never paths or file names of people.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable

import flatpaks
import podman

CHECKED, PROGRAM, STEAM, CONFIGURED = 'checked', 'according to the program', 'according to Steam', 'checked (configuration)'
HEX40, HEX64 = re.compile(r'^[0-9a-f]{40}$'), re.compile(r'^[0-9a-f]{64}$')
NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$')
MAX_META, MAX_ANSWER = 64 * 1024 * 1024, 32 * 1024 * 1024
MOJANG_HOSTS = ('https://piston-meta.mojang.com/', 'https://launchermeta.mojang.com/')
MOD_FOLDERS = {'mods', 'bepinex', 'melonloader', 'skse', 'reshade-shaders'}


@dataclass
class Claim:
    kind: str                       # huggingface, ollama, flatpak, image, minecraft, mod, steam
    name: str                       # public name (empty for mods)
    evidence: str
    algo: str | None                # sha1 / sha256 of the file, or None: the proof covers a whole store
    expected: Callable[[], str | bool | None]   # asked only when needed; None or False: no proof
    url: Callable[[], str | None] = lambda: None   # where to fetch it again, asked after the proof


def web_fetch(url: str, headers: dict | None = None) -> tuple[int, bytes, dict]:
    if not url.startswith('https://'):
        return 0, b'', {}
    req = urllib.request.Request(url, headers={'User-Agent': 'workstation-backup', **(headers or {})},
                                 method='HEAD' if '/manifests/sha256:' in url else 'GET')
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 (https only, checked above)
            body = resp.read(MAX_ANSWER + 1)
            return (resp.status, body, dict(resp.headers)) if len(body) <= MAX_ANSWER else (0, b'', {})
    except (urllib.error.URLError, OSError, ValueError):
        return 0, b'', {}


class Context:
    def __init__(self, files: dict, links: dict, fetch, run, mods: list[dict], hasher) -> None:
        self.files, self.links, self.run, self.mods, self.hasher = files, links, run, mods, hasher
        self._fetch, self._answers = fetch, {}
        self.programs: list = []           # Flatpak programs a restore can install again
        self.images: list = []             # Podman images a restore can pull again
        self.unsafe: dict[str, str] = {}   # Flatpak settings file: why it is not kept on purpose

    def fetch(self, url: str, headers: dict | None = None) -> tuple[int, bytes, dict]:
        key = (url, json.dumps(headers, sort_keys=True))
        if key not in self._answers:
            self._answers[key] = self._fetch(url, headers)
        return self._answers[key]

    def get_json(self, url: str, headers: dict | None = None, sha1: str | None = None):
        status, body, _ = self.fetch(url, headers)
        if status != 200 or (sha1 and hashlib.sha1(body).hexdigest() != sha1):
            return None
        try:
            return json.loads(body)
        except ValueError:
            return None

    def read(self, path: str, limit: int = MAX_META) -> bytes | None:
        """A walked, regular file of at most limit bytes."""
        if path not in self.files or self.files[path][0] > limit:
            return None
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            return None
        with os.fdopen(fd, 'rb') as f:
            return f.read(limit)

    def read_json(self, path: str):
        body = self.read(path)
        try:
            return None if body is None else json.loads(body)
        except (ValueError, RecursionError):
            return None


def huggingface(ctx: Context) -> dict[str, Claim]:
    out: dict[str, Claim] = {}
    link_re = re.compile(r'^(.*/(models|datasets|spaces)--([^/]+))/snapshots/([0-9a-f]{40})/(.+)$')
    for link, target in ctx.links.items():
        m = link_re.match(link)
        if not m:
            continue
        repo_dir, kind, joined, revision, file = m.groups()
        blob = os.path.normpath(os.path.join(os.path.dirname(link), target))
        parts = joined.split('--')
        content = blob
        if content in ctx.links:  # huggingface_hub 1 and later: one store of contents for all models (hub/blobs)
            content = os.path.normpath(os.path.join(os.path.dirname(content), ctx.links[content]))
            if not content.startswith(f'{os.path.dirname(repo_dir)}/blobs/'):
                continue
        if (content not in ctx.files or os.path.dirname(blob) != f'{repo_dir}/blobs' or not HEX64.match(os.path.basename(blob))
                or not 1 <= len(parts) <= 2 or not all(NAME.match(x) for x in parts)):
            continue
        repo = '/'.join(parts)

        def expected(kind=kind, repo=repo, revision=revision, file=file):
            url = f'https://huggingface.co/api/{kind}/{repo}/tree/{revision}?recursive=true'
            for _ in range(20):
                status, body, headers = ctx.fetch(url)
                try:
                    entries = json.loads(body) if status == 200 else []
                    for e in entries:
                        if e.get('path') == file:
                            return (e.get('lfs') or {}).get('oid')
                except (ValueError, TypeError, AttributeError):
                    return None
                nxt = re.search(r'<(https://huggingface\.co/[^>]+)>;\s*rel="next"', headers.get('Link', ''))
                if not nxt:
                    return None
                url = nxt.group(1)
            return None
        prefix = '' if kind == 'models' else f'{kind}/'
        url = f'https://huggingface.co/{prefix}{repo}/resolve/{revision}/{urllib.parse.quote(file)}'
        out[content] = Claim('huggingface', repo, CHECKED, 'sha256', expected, lambda url=url: url)
    return out


def ollama(ctx: Context) -> dict[str, Claim]:
    out: dict[str, Claim] = {}
    manifest_re = re.compile(r'^(.*/models)/manifests/registry\.ollama\.ai/([^/]+)/([^/]+)/([^/]+)$')
    for path in list(ctx.files):
        m = manifest_re.match(path)
        if not m or not all(NAME.match(x) for x in m.groups()[1:]):
            continue
        root, ns, model, tag = m.groups()
        doc = ctx.read_json(path)
        for digest in _layer_digests(doc):
            blob = f'{root}/blobs/sha256-{digest}'
            if blob in ctx.files:
                def expected(ns=ns, model=model, tag=tag, digest=digest):
                    published = ctx.get_json(f'https://registry.ollama.ai/v2/{ns}/{model}/manifests/{tag}',
                                             {'Accept': 'application/vnd.docker.distribution.manifest.v2+json'})
                    return digest if digest in _layer_digests(published) else None
                name = model if ns == 'library' else f'{ns}/{model}'
                url = f'https://registry.ollama.ai/v2/{ns}/{model}/blobs/sha256:{digest}'
                out[blob] = Claim('ollama', f'{name}:{tag}', CHECKED, 'sha256', expected, lambda url=url: url)
    return out


def _layer_digests(doc) -> list[str]:
    try:
        entries = [*doc['layers'], *([doc['config']] if 'config' in doc else [])]
        digests = [e['digest'].removeprefix('sha256:') for e in entries]
    except (TypeError, KeyError, AttributeError):
        return []
    return [d for d in digests if HEX64.match(d)]


def minecraft(ctx: Context) -> dict[str, Claim]:
    """Versions, libraries and assets as Mojang's version files list them (Prism and the vanilla launcher)."""
    versions: dict[str, set[str]] = {}
    pack_re = re.compile(r'^(.*/PrismLauncher)/instances/[^/]+/mmc-pack\.json$')
    jar_re = re.compile(r'^(.*/\.minecraft)/versions/([^/]+)/[^/]+\.jar$')
    for path in list(ctx.files):
        if m := pack_re.match(path):
            doc = ctx.read_json(path)
            for c in doc.get('components', []) if isinstance(doc, dict) else []:
                if isinstance(c, dict) and c.get('uid') == 'net.minecraft' and NAME.match(str(c.get('version', ''))):
                    versions.setdefault(m.group(1), set()).add(c['version'])
        elif m := jar_re.match(path):
            if NAME.match(m.group(2)):
                versions.setdefault(m.group(1), set()).add(m.group(2))
    if not versions:
        return {}
    index = ctx.get_json('https://piston-meta.mojang.com/mc/game/version_manifest_v2.json')
    known = {v.get('id'): v for v in (index or {}).get('versions', []) if isinstance(v, dict)}
    out: dict[str, Claim] = {}
    for root, ids in versions.items():
        for vid in sorted(ids):
            entry = known.get(vid)
            if not entry or not str(entry.get('url', '')).startswith(MOJANG_HOSTS):
                continue
            doc = ctx.get_json(entry['url'], sha1=entry.get('sha1'))
            try:
                _version_claims(ctx, out, root, vid, doc)
            except (TypeError, KeyError, AttributeError):
                continue
    return out


def _version_claims(ctx: Context, out: dict, root: str, vid: str, doc: dict) -> None:
    def add(path, sha1, url):
        if path in ctx.files and HEX40.match(str(sha1)):
            out[path] = Claim('minecraft', vid, CHECKED, 'sha1', lambda s=sha1: s, lambda u=url: u)

    client = doc['downloads']['client']
    add(f'{root}/libraries/com/mojang/minecraft/{vid}/minecraft-{vid}-client.jar', client['sha1'], client.get('url'))
    add(f'{root}/versions/{vid}/{vid}.jar', client['sha1'], client.get('url'))
    for lib in doc.get('libraries', []):
        downloads = lib.get('downloads', {})
        for artifact in [downloads.get('artifact'), *downloads.get('classifiers', {}).values()]:
            if artifact:
                add(os.path.normpath(f'{root}/libraries/{artifact["path"]}'), artifact['sha1'], artifact.get('url'))
    assets = doc.get('assetIndex')
    if not assets or not str(assets.get('url', '')).startswith(MOJANG_HOSTS):
        return
    objects = ctx.get_json(assets['url'], sha1=assets.get('sha1'))
    add(f'{root}/assets/indexes/{assets["id"]}.json', assets.get('sha1'), assets['url'])
    for item in (objects or {}).get('objects', {}).values():
        name = f'{str(item["hash"])[:2]}/{item["hash"]}'
        add(f'{root}/assets/objects/{name}', item['hash'], f'https://resources.download.minecraft.net/{name}')


def mods(ctx: Context) -> dict[str, Claim]:
    """Mods, shader and resource packs: named in the configuration, or recorded by Prism as from Modrinth."""
    out: dict[str, Claim] = {}
    place = re.compile(r'^.*/instances/[^/]+/\.?minecraft/(mods|shaderpacks|resourcepacks)/[^/]+$')
    configured: dict[str, set[str]] = {}
    for item in ctx.mods:
        configured.setdefault(item['filename'], set()).add(item['sha256'])
    for path in list(ctx.files):
        if not place.match(path):
            continue
        sums = configured.get(os.path.basename(path))
        if sums:
            out[path] = Claim('mod', '', CONFIGURED, 'sha256',
                              lambda p=path, s=sums: h if (h := ctx.hasher(p, 'sha256')) in s else None)
    for path in list(ctx.files):
        if not (path.endswith('.pw.toml') and os.path.basename(os.path.dirname(path)) == '.index'):
            continue
        body = ctx.read(path, 65536)
        try:
            doc = tomllib.loads((body or b'').decode())
            file, record = doc['filename'], doc['update']['modrinth']
        except (ValueError, KeyError, TypeError):
            continue
        target = os.path.join(os.path.dirname(os.path.dirname(path)), str(file))
        if not record or '/' in str(file) or target not in ctx.files or target in out or not place.match(target):
            continue

        published: dict = {}

        def expected(target=target, recorded=str(doc.get('download', {}).get('hash', '')).lower(),
                     algo=str(doc.get('download', {}).get('hash-format', '')), published=published):
            # asked only when the file still is what Prism recorded
            if algo not in ('sha1', 'sha512') or ctx.hasher(target, algo) != recorded:
                return None
            sha1 = ctx.hasher(target, 'sha1')
            found = ctx.get_json(f'https://api.modrinth.com/v2/version_file/{sha1}?algorithm=sha1')
            try:
                matching = [f for f in found['files'] if f['hashes']['sha1'] == sha1]
                if matching:
                    published['url'] = matching[0].get('url')
                return sha1 if matching else None
            except (TypeError, KeyError, AttributeError):
                return None
        out[target] = Claim('mod', '', CHECKED, 'sha1', expected, lambda published=published: published.get('url'))
    return out


def _vdf(text: str) -> dict:
    """Steam's key-value text."""
    tokens = re.findall(r'"((?:\\.|[^"\\])*)"|([{}])', text)
    root: dict = {}
    stack, key = [root], None
    for string, brace in tokens:
        if brace == '{':
            if key is None or len(stack) > 8:
                return {}
            child: dict = {}
            stack[-1][key.lower()] = child
            stack.append(child)
            key = None
        elif brace == '}':
            if len(stack) == 1:
                return {}
            stack.pop()
        elif key is None:
            key = string
        else:
            stack[-1][key.lower()] = string
            key = None
    return root


def _varint(b: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while shift < 70:
        c = b[i]
        i += 1
        value |= (c & 127) << shift
        if c < 128:
            return value, i
        shift += 7
    raise ValueError('number too long')


def _fields(b: bytes):
    i = 0
    while i < len(b):
        key, i = _varint(b, i)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, i = _varint(b, i)
        elif wire == 2:
            n, i = _varint(b, i)
            value = b[i:i + n]
            i += n
        elif wire in (1, 5):
            n = 8 if wire == 1 else 4
            value = b[i:i + n]
            i += n
        else:
            raise ValueError('unknown field')
        yield number, value


def depot_manifest(raw: bytes) -> dict[str, str] | None:
    """{file path: sha1} of a manifest in Steam's depotcache; None when unreadable or names are encrypted."""
    try:
        parts, i = {}, 0
        while i + 4 <= len(raw):
            magic, = struct.unpack_from('<I', raw, i)
            if magic == 0x32C415AB:
                break
            size, = struct.unpack_from('<I', raw, i + 4)
            parts[magic] = raw[i + 8:i + 8 + size]
            i += 8 + size
        if dict(_fields(parts[0x1F4812BE])).get(4):
            return None
        out = {}
        for number, value in _fields(parts[0x71F617D0]):
            if number == 1:
                entry = dict(_fields(value))
                name = entry[1].decode().rstrip('\0').replace('\\', '/')
                if len(entry.get(5, b'')) == 20 and not entry.get(3, 0) & 64:
                    out[name] = entry[5].hex()
        return out
    except (KeyError, IndexError, ValueError, TypeError, AttributeError, struct.error):
        return None


def steam(ctx: Context) -> dict[str, Claim]:
    out: dict[str, Claim] = {}
    depots = {os.path.basename(p): p for p in ctx.files if os.path.basename(os.path.dirname(p)) == 'depotcache'}
    acf_re = re.compile(r'^(.*/steamapps)/appmanifest_[0-9]+\.acf$')
    for path in list(ctx.files):
        m = acf_re.match(path)
        body = ctx.read(path, 1 << 20) if m else None
        app = _vdf(body.decode('utf-8', 'replace')).get('appstate') if body else None
        if not isinstance(app, dict):
            continue
        try:
            flags, folder = int(app['stateflags']), str(app['installdir'])
            updated, size = int(app['lastupdated']), int(app['sizeondisk'])
            name = str(app.get('name') or folder)[:100]
            wanted = [f'{int(d)}_{int(v["manifest"])}.manifest' for d, v in app.get('installeddepots', {}).items()]
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
        if flags != 4 or folder in ('', '.', '..') or '/' in folder:  # 4: fully installed
            continue
        base = f'{m.group(1)}/common/{folder}/'
        inside = [p for p in ctx.files if p.startswith(base)]
        records = [depot_manifest(ctx.read(depots[w]) or b'') if w in depots else None for w in wanted]
        if wanted and all(r is not None for r in records):
            for record in records:
                for file, sha1 in record.items():
                    target = os.path.normpath(base + file)
                    if target.startswith(base) and target in ctx.files:
                        out[target] = Claim('steam', name, STEAM, 'sha1', lambda s=sha1: s)
        elif (inside and not any(ctx.files[p][1] / 1e9 > updated + 60 for p in inside)
              and abs(sum(ctx.files[p][0] for p in inside) - size) <= size // 100
              and not any(part.lower() in MOD_FOLDERS for p in inside for part in p[len(base):].split('/')[:-1])):
            for target in inside:
                out[target] = Claim('steam', name, STEAM, None, lambda: True)
    return out


def flatpak(ctx: Context, home: str) -> dict[str, Claim]:
    """Programs a person installed for themselves; their data (~/.var/app) is not part of this."""
    store = f'{home}/.local/share/flatpak/'
    inside = [p for p in ctx.files if p.startswith((store + 'app/', store + 'runtime/', store + 'repo/', store + 'appstream/'))]
    if not inside:
        return {}

    def every_ref_published() -> bool:
        listed = ctx.run(['flatpak', 'list', '--user', '--columns=ref,origin'])
        rows = [line.split('\t') for line in (listed or '').splitlines() if line.strip()]

        def published(ref: str, origin: str) -> bool:
            # the column of commits is cut short, and a source answers only to the whole one
            commit = (ctx.run(['flatpak', 'info', '--user', '--show-commit', ref]) or '').strip()
            return bool(HEX64.match(commit)) and ctx.run(
                ['flatpak', 'remote-info', '--user', f'--commit={commit}', origin, ref]) is not None
        return bool(rows) and all(
            len(r) == 2 and not r[0].startswith('-') and NAME.match(r[1]) and published(r[0], r[1]) for r in rows)

    config = store + 'repo/config'
    text = (ctx.read(config, flatpaks.CONFIG_LENGTH) or b'').decode('utf-8', 'replace') if config in ctx.files else None
    reason = None if text is None else flatpaks.unsafe(text)
    if reason:
        ctx.unsafe[config] = reason
    result: list[bool] = []

    def expected():
        if not result:
            result.append(every_ref_published())
            if result[0] and text is not None and not reason:
                ctx.programs += _programs(ctx, flatpaks.verified(text))
        return result[0]
    claim = Claim('flatpak', 'programs installed for one person', PROGRAM, None, expected)
    if text is not None and not reason:  # the remote and its key come back with the files
        inside = [p for p in inside if p != config and not (p.startswith(store + 'repo/') and p.endswith('.trustedkeys.gpg'))]
    return {p: claim for p in inside}


def _programs(ctx: Context, remotes: set) -> list[dict]:
    """Programs only: the runtimes and extensions they need come with them."""
    out = []
    for line in (ctx.run(['flatpak', 'list', '--user', '--app', '--columns=ref,origin']) or '').splitlines():
        ref, _, rest = line.partition('\t')
        remote, ref = rest.split('\t')[0].strip(), f'app/{ref.strip()}'
        if remote not in remotes or not flatpaks.APP_RE.fullmatch(ref):
            continue
        commit = (ctx.run(['flatpak', 'info', '--user', '--show-commit', ref]) or '').strip()
        if flatpaks.COMMIT_RE.fullmatch(commit):
            out.append({'ref': ref, 'remote': remote, 'commit': commit})
    return out


REGISTRIES = {'docker.io': ('registry-1.docker.io', 'https://auth.docker.io/token?service=registry.docker.io&scope=repository:{}:pull'),
              'ghcr.io': ('ghcr.io', 'https://ghcr.io/token?scope=repository:{}:pull'),
              'quay.io': ('quay.io', 'https://quay.io/v2/auth?service=quay.io&scope=repository:{}:pull')}
ACCEPT = ('application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, '
          'application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json')


def _published_image(ctx: Context, image: dict) -> bool:
    for name in image.get('names') or []:
        host, _, rest = str(name).partition('/')
        repo = rest.split('@')[0].rsplit(':', 1)[0]
        digest = str(image.get('digest', ''))
        if host in REGISTRIES and re.fullmatch(r'[a-z0-9._/-]{1,200}', repo) and re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
            api, auth = REGISTRIES[host]
            token = (ctx.get_json(auth.format(repo)) or {}).get('token')
            if token and ctx.fetch(f'https://{api}/v2/{repo}/manifests/{digest}',
                                   {'Authorization': f'Bearer {token}', 'Accept': ACCEPT})[0] == 200:
                return True
    return False


def images(ctx: Context) -> dict[str, Claim]:
    """A Podman store is left out as a whole, or not at all: only without any container (their layers hold
    changes) and with every image known to its registry. Volumes are not images and stay in the backup."""
    out: dict[str, Claim] = {}
    for path in [p for p in ctx.files if p.endswith('/overlay-images/images.json')]:
        store = path.removesuffix('overlay-images/images.json')
        listed = ctx.read_json(path)
        containers_file = f'{store}overlay-containers/containers.json'
        containers = ctx.read_json(containers_file) if containers_file in ctx.files else []
        if containers != [] or not isinstance(listed, list) or not listed or not all(isinstance(i, dict) for i in listed):
            continue
        inside = [p for p in ctx.files if p.startswith((store + 'overlay/', store + 'overlay-images/', store + 'overlay-layers/'))]
        result: list[bool] = []

        def expected(listed=listed, result=result, store=store.removesuffix('/')):
            if not result:
                result.append(all(_published_image(ctx, i) for i in listed))
                if result[0]:
                    ctx.images += _references(store, listed)
            return result[0]
        names = ', '.join(sorted(str((i.get('names') or ['?'])[0]) for i in listed))[:200]
        out.update({p: Claim('image', names, CHECKED, None, expected) for p in inside})
    return out


def _references(store: str, listed: list) -> list[dict]:
    """Each name of each image in the store, as a pull by digest needs it; `also`: its other names (localhost/...),
    which a pull does not give back."""
    out = {}
    for image in listed:
        digest = str(image.get('digest', ''))
        names = [str(n) for n in image.get('names') or []]
        others = [n for n in names if not podman.parse(n)]
        for name in names:
            if found := podman.parse(name):
                out[(*found, digest)] = {'store': store, 'name': found[0], 'tag': found[1], 'digest': digest,
                                         **({'also': others} if others else {})}
    return list(out.values())


def claims(ctx: Context, homes: list[str]) -> dict[str, Claim]:
    out: dict[str, Claim] = {}
    for finder in (huggingface, ollama, minecraft, mods, steam, images):
        out.update(finder(ctx))
    for home in homes:
        out.update(flatpak(ctx, home))
    return out
