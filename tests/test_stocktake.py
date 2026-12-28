"""The stock-take: what a backup would leave out, and why. Files are made in a temporary folder; the
sources (Hugging Face, Ollama, ...) are answered by a table of addresses."""
import gzip
import hashlib
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'guest'))

import proofs  # noqa: E402
import saves  # noqa: E402
import stocktake  # noqa: E402


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def sha1(b):
    return hashlib.sha1(b).hexdigest()


class Web:
    def __init__(self, answers=None):
        self.answers, self.asked = answers or {}, []

    def __call__(self, url, headers=None):
        self.asked.append(url)
        if url not in self.answers:
            return 404, b'', {}
        a = self.answers[url]
        return 200, a if isinstance(a, bytes) else json.dumps(a).encode(), {}


class Tree(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, 'home/anna')
        os.makedirs(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, rel, content=b'x'):
        path = os.path.join(self.home, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as f:
            f.write(content)
        return path

    def scan(self, web=None, **request):
        return stocktake.scan({'roots': [{'path': self.home, 'kind': 'home'}], **request},
                              fetch=web or Web(), rules=saves.Saves([], {}))

    def reasons(self, result):
        """{path below home: rule} of everything left out."""
        return {os.path.relpath(p, self.home): reason for p, _, _, reason, *_ in result['excluded']}


class Order(Tree):
    """Each rule against every higher one: saved game > exclusion > proof > cache > back up."""

    def hf(self):
        blob = b'model weights' * 10
        base = '.cache/huggingface/hub/models--org--net'
        self.put(f'{base}/blobs/{sha256(blob)}', blob)
        link = os.path.join(self.home, f'{base}/snapshots/{"a" * 40}/m.bin')
        os.makedirs(os.path.dirname(link))
        os.symlink(f'../../blobs/{sha256(blob)}', link)
        web = Web({f'https://huggingface.co/api/models/org/net/tree/{"a" * 40}?recursive=true':
                   [{'type': 'file', 'path': 'm.bin', 'lfs': {'oid': sha256(blob)}}]})
        return f'{base}/blobs/{sha256(blob)}', web

    def test_a_proof_beats_a_cache(self):
        rel, web = self.hf()
        self.assertEqual(self.reasons(self.scan(web))[rel], 'loadable')

    def test_an_exclusion_beats_a_proof_and_is_named(self):
        rel, web = self.hf()
        path = os.path.join(self.home, rel)
        self.assertEqual(self.reasons(self.scan(web, exclude=[path]))[rel], 'excluded')
        self.assertEqual(web.asked, [])  # nothing is asked for what is left out anyway

    def test_always_beats_exclusion_proof_and_cache(self):
        rel, web = self.hf()
        path = os.path.join(self.home, rel)
        self.assertNotIn(rel, self.reasons(self.scan(web, exclude=[path], always=[path])))

    def test_a_saved_game_beats_exclusion_and_cache(self):
        save = '.cache/x/Steam/userdata/1/2/save'
        self.put(save)
        result = self.scan(exclude=[os.path.join(self.home, '.cache')])
        self.assertNotIn(save, self.reasons(result))

    def test_an_exclusion_beats_a_cache_and_a_plain_file_is_backed_up(self):
        self.put('.cache/a/b')
        self.put('notes.txt')
        self.assertEqual(self.reasons(self.scan(exclude=[os.path.join(self.home, '.cache/a')])), {'.cache/a/b': 'excluded'})


class Caches(Tree):
    def test_conventions(self):
        self.put('.cache/a')
        self.put('.var/app/org.x.Y/cache/b')
        self.put('.var/app/org.x.Y/data/c')
        self.put('proj/target/CACHEDIR.TAG', b'Signature: 8a477f597d28d172789f06886806bc55\n')
        self.put('proj/target/d')
        self.put('proj/other/CACHEDIR.TAG', b'not the tag')
        self.put('.local/share/PrismLauncher/logs/latest.log')
        self.put('node_modules/e')
        left = self.reasons(self.scan())
        self.assertEqual(sorted(left), ['.cache/a', '.local/share/PrismLauncher/logs/latest.log',
                                        '.var/app/org.x.Y/cache/b', 'proj/target/CACHEDIR.TAG', 'proj/target/d'])

    def test_in_a_model_folder_only_what_the_source_knows_is_left_out(self):
        hub = '.cache/huggingface/hub'
        mine = [f'{hub}/models--org--net/snapshots/{"a" * 40}/my-finetune.bin',  # put there by hand, no blob
                f'{hub}/models--org--net/notes', f'{hub}/datasets--org--set/train.csv', f'{hub}/spaces--o--s/app.py',
                f'{hub}/blobs/ab/abcdef', '.cache/whisper/mine', '.cache/torch/hub/checkpoints/mine',
                '.cache/lm-studio/models/me/net/file', '.cache/app/models/own']
        for rel in mine:
            self.put(rel)
        self.assertEqual(self.reasons(self.scan()), {})

    def test_model_weights_are_no_cache_wherever_they_lie(self):
        names = [f'.cache/app/out{x}' for x in ('.gguf', '.safetensors', '.pt', '.pth', '.ckpt', '.onnx', '.GGUF')]
        for rel in [*names, '.var/app/org.x.Y/cache/own.gguf']:
            self.put(rel)
        self.assertEqual(self.reasons(self.scan()), {})

    def test_the_rest_of_a_model_cache_stays_a_cache(self):
        for rel in ('.cache/huggingface/xet/chunk', '.cache/huggingface/token.lock', '.cache/thumbs/t.png', '.cache/modelsx/a'):
            self.put(rel)
        self.assertEqual(set(self.reasons(self.scan()).values()), {'cache'})
        self.assertEqual(len(self.reasons(self.scan())), 4)

    def test_a_large_file_in_a_cache_needs_a_proof(self):
        path = self.put('.cache/big')
        os.truncate(path, stocktake.CACHE_PROOF_OVER + 1)
        self.assertEqual(self.reasons(self.scan()), {})

    def test_lost_and_found_of_a_disk_is_not_called_unreadable(self):
        os.makedirs(os.path.join(self.home, 'lost+found'), mode=0)
        self.assertEqual(self.scan()['unreadable'], 0)

    def test_links_are_not_followed(self):
        outside = os.path.join(self.tmp.name, 'outside')
        os.makedirs(outside)
        Path(outside, 'secret').write_text('s')
        os.makedirs(os.path.join(self.home, '.cache'))
        os.symlink(outside, os.path.join(self.home, '.cache/link'))
        result = self.scan()
        self.assertFalse(any('secret' in p for p, *_ in result['excluded']))


class Sources(Tree):
    """What a point needs to fetch a left out file again: kind, address, checksum."""

    def sources(self, result):
        return {path[len(self.home) + 1:]: rest[0] for path, _, _, _, *rest in result['excluded'] if rest}

    def test_hugging_face(self):
        blob, revision = b'public' * 9, 'b' * 40
        base = 'hub/datasets--org--set'
        self.put(f'{base}/blobs/{sha256(blob)}', blob)
        link = os.path.join(self.home, f'{base}/snapshots/{revision}/a dir/m #1.bin')
        os.makedirs(os.path.dirname(link))
        os.symlink(f'../../../blobs/{sha256(blob)}', link)
        web = Web({f'https://huggingface.co/api/datasets/org/set/tree/{revision}?recursive=true':
                   [{'type': 'file', 'path': 'a dir/m #1.bin', 'lfs': {'oid': sha256(blob)}}]})
        self.assertEqual(self.sources(self.scan(web)), {f'{base}/blobs/{sha256(blob)}': [
            'huggingface', f'https://huggingface.co/datasets/org/set/resolve/{revision}/a%20dir/m%20%231.bin',
            'sha256', sha256(blob)]})

    def test_ollama(self):
        blob = b'weights' * 9
        self.put(f'.ollama/models/blobs/sha256-{sha256(blob)}', blob)
        manifest = {'layers': [{'digest': 'sha256:' + sha256(blob)}]}
        self.put('.ollama/models/manifests/registry.ollama.ai/library/tiny/latest', json.dumps(manifest).encode())
        web = Web({'https://registry.ollama.ai/v2/library/tiny/manifests/latest': manifest})
        self.assertEqual(self.sources(self.scan(web)), {f'.ollama/models/blobs/sha256-{sha256(blob)}': [
            'ollama', f'https://registry.ollama.ai/v2/library/tiny/blobs/sha256:{sha256(blob)}', 'sha256', sha256(blob)]})

    def test_minecraft_only_from_mojangs_own_hosts_and_without_a_query(self):
        base = '.local/share/PrismLauncher'
        jar, lib, odd, token, asset = b'client', b'library', b'elsewhere', b'token', b'asset'
        index = json.dumps({'objects': {'a': {'hash': sha1(asset)}}}).encode()
        artifact = lambda path, body, url: {'downloads': {'artifact': {'path': path, 'sha1': sha1(body), 'url': url}}}
        version = json.dumps({
            'downloads': {'client': {'sha1': sha1(jar), 'url': 'https://piston-data.mojang.com/c.jar'}},
            'libraries': [artifact('a.jar', lib, 'https://libraries.minecraft.net/a.jar'),
                          artifact('b.jar', odd, 'https://example.org/b.jar'),
                          artifact('c.jar', token, 'https://libraries.minecraft.net/c.jar?key=secret')],
            'assetIndex': {'id': '1', 'sha1': sha1(index), 'url': 'https://piston-meta.mojang.com/i.json'}}).encode()
        self.put(f'{base}/instances/a/mmc-pack.json',
                 json.dumps({'components': [{'uid': 'net.minecraft', 'version': '1.21'}]}).encode())
        client = f'{base}/libraries/com/mojang/minecraft/1.21/minecraft-1.21-client.jar'
        for rel, body in ((client, jar), (f'{base}/libraries/a.jar', lib), (f'{base}/libraries/b.jar', odd),
                          (f'{base}/libraries/c.jar', token), (f'{base}/assets/objects/{sha1(asset)[:2]}/{sha1(asset)}', asset)):
            self.put(rel, body)
        web = Web({'https://piston-meta.mojang.com/mc/game/version_manifest_v2.json':
                   {'versions': [{'id': '1.21', 'url': 'https://piston-meta.mojang.com/v.json', 'sha1': sha1(version)}]},
                   'https://piston-meta.mojang.com/v.json': version, 'https://piston-meta.mojang.com/i.json': index})
        result = self.scan(web)
        self.assertEqual({k: v[1] for k, v in self.sources(result).items()}, {
            client: 'https://piston-data.mojang.com/c.jar',
            f'{base}/libraries/a.jar': 'https://libraries.minecraft.net/a.jar',
            f'{base}/assets/objects/{sha1(asset)[:2]}/{sha1(asset)}':
                f'https://resources.download.minecraft.net/{sha1(asset)[:2]}/{sha1(asset)}'})
        self.assertEqual(len(self.reasons(result)), 5)  # left out either way, the other two are only named

    def test_mods_from_modrinth_but_none_from_the_configuration(self):
        base = '.local/share/PrismLauncher/instances/a/minecraft/mods'
        configured, modrinth = b'configured mod', b'modrinth mod'
        self.put(f'{base}/c.jar', configured)
        self.put(f'{base}/m.jar', modrinth)
        self.put(f'{base}/.index/m.pw.toml',
                 f'filename = "m.jar"\n[download]\nhash-format = "sha1"\nhash = "{sha1(modrinth)}"\n'
                 f'[update.modrinth]\nmod-id = "abc"\n'.encode())
        web = Web({f'https://api.modrinth.com/v2/version_file/{sha1(modrinth)}?algorithm=sha1':
                   {'files': [{'hashes': {'sha1': sha1(modrinth)}, 'url': 'https://cdn.modrinth.com/data/a/m.jar'}]}})
        result = self.scan(web, mods=[{'filename': 'c.jar', 'sha256': sha256(configured), 'url': 'https://cdn.modrinth.com/c.jar'}])
        self.assertEqual(self.sources(result), {f'{base}/m.jar': [
            'mod', 'https://cdn.modrinth.com/data/a/m.jar', 'sha1', sha1(modrinth)]})


class Proofs(Tree):
    def test_a_self_made_file_among_loadable_models_is_backed_up(self):
        blob = b'public' * 9
        base = 'hub/models--org--net'
        self.put(f'{base}/blobs/{sha256(blob)}', blob)
        mine = b'self trained' * 9
        self.put(f'{base}/blobs/{sha256(mine)}', mine)
        for name, content in (('m.bin', blob), ('mine.bin', mine)):
            link = os.path.join(self.home, f'{base}/snapshots/{"b" * 40}/{name}')
            os.makedirs(os.path.dirname(link), exist_ok=True)
            os.symlink(f'../../blobs/{sha256(content)}', link)
        web = Web({f'https://huggingface.co/api/models/org/net/tree/{"b" * 40}?recursive=true':
                   [{'type': 'file', 'path': 'm.bin', 'lfs': {'oid': sha256(blob)}}]})
        result = self.scan(web)
        self.assertEqual(self.reasons(result), {f'{base}/blobs/{sha256(blob)}': 'loadable'})
        self.assertEqual(result['listed'][0]['name'], 'org/net')
        self.assertEqual(result['listed'][0]['evidence'], 'checked')

    def test_a_failed_proof_means_back_up_also_in_a_cache(self):
        # design 5.2: "a file whose proof fails ... is backed up", e.g. a small self-made file in ~/.cache
        mine = b'self trained' * 9
        base = '.cache/huggingface/hub/models--org--net'
        self.put(f'{base}/blobs/{sha256(mine)}', mine)
        link = os.path.join(self.home, f'{base}/snapshots/{"e" * 40}/mine.bin')
        os.makedirs(os.path.dirname(link))
        os.symlink(f'../../blobs/{sha256(mine)}', link)
        web = Web({f'https://huggingface.co/api/models/org/net/tree/{"e" * 40}?recursive=true': []})
        self.assertEqual(self.reasons(self.scan(web)), {})
        self.assertEqual(self.reasons(self.scan(Web())), {})  # nor when the source cannot be asked

    def test_hugging_face_with_the_blobs_shared_between_models(self):
        # huggingface_hub 1 and later: models--x/blobs/<sha256> is itself a link into hub/blobs/<xx>/<name>
        blob = b'public' * 9
        base = 'hub/models--org--net'
        self.put('hub/blobs/ab/abcdef', blob)
        for link, target in ((f'{base}/blobs/{sha256(blob)}', '../../blobs/ab/abcdef'),
                             (f'{base}/snapshots/{"d" * 40}/m.bin', f'../../blobs/{sha256(blob)}')):
            path = os.path.join(self.home, link)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            os.symlink(target, path)
        web = Web({f'https://huggingface.co/api/models/org/net/tree/{"d" * 40}?recursive=true':
                   [{'type': 'file', 'path': 'm.bin', 'lfs': {'oid': sha256(blob)}}]})
        self.assertEqual(self.reasons(self.scan(web)), {'hub/blobs/ab/abcdef': 'loadable'})

    def test_a_changed_file_or_an_unreachable_source_means_back_up(self):
        blob = b'public' * 9
        base = 'hub/models--org--net'
        self.put(f'{base}/blobs/{sha256(blob)}', b'changed')
        link = os.path.join(self.home, f'{base}/snapshots/{"c" * 40}/m.bin')
        os.makedirs(os.path.dirname(link))
        os.symlink(f'../../blobs/{sha256(blob)}', link)
        url = f'https://huggingface.co/api/models/org/net/tree/{"c" * 40}?recursive=true'
        listed = Web({url: [{'type': 'file', 'path': 'm.bin', 'lfs': {'oid': sha256(blob)}}]})
        self.assertEqual(self.reasons(self.scan(listed)), {})
        self.put(f'{base}/blobs/{sha256(blob)}', blob)
        self.assertEqual(self.reasons(self.scan(Web())), {})

    def test_ollama_needs_the_digest_in_the_registry(self):
        blob = b'weights' * 9
        digest = 'sha256:' + sha256(blob)
        self.put(f'.ollama/models/blobs/sha256-{sha256(blob)}', blob)
        manifest = {'layers': [{'digest': digest}]}
        self.put('.ollama/models/manifests/registry.ollama.ai/library/tiny/latest', json.dumps(manifest).encode())
        web = Web({'https://registry.ollama.ai/v2/library/tiny/manifests/latest': manifest})
        self.assertEqual(self.reasons(self.scan(web)), {f'.ollama/models/blobs/sha256-{sha256(blob)}': 'loadable'})
        self.assertEqual(self.reasons(self.scan(Web())), {})

    def test_minecraft_versions_libraries_and_assets(self):
        base = '.var/app/org.prismlauncher.PrismLauncher/data/PrismLauncher'
        jar, lib, asset = b'client', b'library', b'asset'
        index = json.dumps({'objects': {'a': {'hash': sha1(asset)}}}).encode()
        version = json.dumps({'downloads': {'client': {'sha1': sha1(jar)}},
                              'libraries': [{'downloads': {'artifact': {'path': 'org/x/x.jar', 'sha1': sha1(lib)}}}],
                              'assetIndex': {'id': '1', 'sha1': sha1(index), 'url': 'https://piston-meta.mojang.com/i.json'}}).encode()
        self.put(f'{base}/instances/a/mmc-pack.json',
                 json.dumps({'components': [{'uid': 'net.minecraft', 'version': '1.21'}]}).encode())
        self.put(f'{base}/libraries/com/mojang/minecraft/1.21/minecraft-1.21-client.jar', jar)
        self.put(f'{base}/libraries/org/x/x.jar', lib)
        self.put(f'{base}/libraries/net/fabricmc/own.jar', b'other')
        self.put(f'{base}/assets/objects/{sha1(asset)[:2]}/{sha1(asset)}', asset)
        web = Web({'https://piston-meta.mojang.com/mc/game/version_manifest_v2.json':
                   {'versions': [{'id': '1.21', 'url': 'https://piston-meta.mojang.com/v.json', 'sha1': sha1(version)}]},
                   'https://piston-meta.mojang.com/v.json': version, 'https://piston-meta.mojang.com/i.json': index})
        left = self.reasons(self.scan(web))
        self.assertEqual(sorted(left), [f'{base}/assets/objects/{sha1(asset)[:2]}/{sha1(asset)}',
                                        f'{base}/libraries/com/mojang/minecraft/1.21/minecraft-1.21-client.jar',
                                        f'{base}/libraries/org/x/x.jar'])

    def test_mods_from_the_configuration_or_modrinth_only_and_others_are_never_asked(self):
        base = '.local/share/PrismLauncher/instances/a/minecraft/mods'
        configured, modrinth, own = b'configured mod', b'modrinth mod', b'my mod'
        self.put(f'{base}/c.jar', configured)
        self.put(f'{base}/m.jar', modrinth)
        self.put(f'{base}/own.jar', own)
        self.put(f'{base}/.index/m.pw.toml',
                 f'filename = "m.jar"\n[download]\nhash-format = "sha1"\nhash = "{sha1(modrinth)}"\n'
                 f'[update.modrinth]\nmod-id = "abc"\n'.encode())
        web = Web({f'https://api.modrinth.com/v2/version_file/{sha1(modrinth)}?algorithm=sha1':
                   {'files': [{'hashes': {'sha1': sha1(modrinth)}}]}})
        result = self.scan(web, mods=[{'filename': 'c.jar', 'sha256': sha256(configured), 'url': 'https://example.org/c.jar'}])
        self.assertEqual(sorted(self.reasons(result)), [f'{base}/c.jar', f'{base}/m.jar'])
        self.assertEqual(web.asked, [f'https://api.modrinth.com/v2/version_file/{sha1(modrinth)}?algorithm=sha1'])

    def steam(self, game_files, manifest_files, encrypted=False, state=4):
        acf = (f'"AppState"\n{{\n "appid" "7"\n "StateFlags" "{state}"\n "installdir" "Game"\n "name" "Game"\n'
               f' "buildid" "5"\n "LastUpdated" "{int(os.path.getmtime(self.home)) + 100}"\n'
               f' "SizeOnDisk" "{sum(len(v) for v in game_files.values())}"\n "InstalledDepots"\n {{\n  "8"\n  {{\n'
               f'   "manifest" "99"\n  }}\n }}\n}}\n')
        base = '.local/share/Steam'
        self.put(f'{base}/steamapps/appmanifest_7.acf', acf.encode())
        for name, content in game_files.items():
            self.put(f'{base}/steamapps/common/Game/{name}', content)
        if manifest_files is not None:
            self.put(f'{base}/depotcache/8_99.manifest', depot_manifest(manifest_files, encrypted))
        return f'{base}/steamapps/common/Game'

    def test_steam_files_that_match_the_depot_record_are_left_out_changed_ones_are_not(self):
        folder = self.steam({'game.pak': b'original', 'cfg.ini': b'changed', 'mods/new.pak': b'mod'},
                            {'game.pak': b'original', 'cfg.ini': b'as shipped'})
        result = self.scan()
        self.assertEqual(self.reasons(result), {f'{folder}/game.pak': 'loadable'})
        self.assertEqual(result['listed'][0]['evidence'], 'according to Steam')

    def test_steam_without_a_readable_record_only_an_untouched_game_is_left_out(self):
        folder = self.steam({'game.pak': b'data'}, None)
        self.assertEqual(self.reasons(self.scan()), {f'{folder}/game.pak': 'loadable'})
        self.put(f'{folder}/mods/x', b'')
        self.assertEqual(self.reasons(self.scan()), {})

    def test_steam_encrypted_names_and_unfinished_installs(self):
        self.steam({'game.pak': b'data'}, {'game.pak': b'data'}, encrypted=True, state=1026)
        self.assertEqual(self.reasons(self.scan()), {})

    def test_flatpak_needs_the_remote_to_confirm_every_program(self):
        self.put('.local/share/flatpak/app/org.x.Y/x86_64/stable/' + 'd' * 64 + '/files/bin', b'p')
        self.put('.local/share/flatpak/repo/objects/o', b'o')

        def flatpak(published):
            def run(argv):
                if argv[1] == 'list':
                    return 'org.x.Y/x86_64/stable\tflathub\n'
                if argv[1] == 'info':
                    return 'd' * 64 + '\n'
                return '' if published and '--commit=' + 'd' * 64 in argv else None  # as the real one: 404 for 12
            return stocktake.scan({'roots': [{'path': self.home, 'kind': 'home'}]}, fetch=Web(), rules=saves.Saves([], {}),
                                  run=run)
        self.assertEqual(len(flatpak(True)['excluded']), 2)
        self.assertEqual(flatpak(False)['excluded'], [])

    def flatpak_store(self, config):
        self.put('.local/share/flatpak/app/org.x.Y/x86_64/stable/' + 'd' * 64 + '/files/bin', b'p')
        self.put('.local/share/flatpak/repo/config', config.encode())
        self.put('.local/share/flatpak/repo/flathub.trustedkeys.gpg', b'public key')

    def flatpak_scan(self, confirmed=True):
        def run(argv):
            if argv[1] == 'list':
                ref = 'org.x.Y/x86_64/stable\tflathub'
                return (ref if '--app' in argv else 'app/' + ref) + '\n'
            if argv[1] == 'info':
                return 'd' * 64 + '\n'
            return '' if confirmed else None
        return stocktake.scan({'roots': [{'path': self.home, 'kind': 'home'}]}, fetch=Web(), rules=saves.Saves([], {}),
                              run=run)

    CONFIG = '[core]\nmode=bare-user-only\n[remote "flathub"]\nurl=https://dl.flathub.org/repo/\ngpg-verify=true\n'

    def test_harmless_flatpak_settings_and_keys_stay_in_the_backup_and_the_programs_are_recorded(self):
        self.flatpak_store(self.CONFIG)
        result = self.flatpak_scan()
        self.assertEqual(list(self.reasons(result)),
                         ['.local/share/flatpak/app/org.x.Y/x86_64/stable/' + 'd' * 64 + '/files/bin'])
        self.assertEqual(result['programs'], [{'ref': 'app/org.x.Y/x86_64/stable', 'remote': 'flathub', 'commit': 'd' * 64}])
        self.assertEqual(result['notes'], [])

    def test_other_flatpak_settings_stay_out_and_the_report_says_why_without_the_value(self):
        self.flatpak_store(self.CONFIG + 'proxy=http://me:pw@proxy\n')
        result = self.flatpak_scan()
        self.assertEqual(len(result['excluded']), 3)
        self.assertEqual(result['programs'], [])
        self.assertEqual(len(result['notes']), 1)
        self.assertIn('not known to be harmless', result['notes'][0])
        self.assertIn('left out', result['notes'][0])
        self.assertNotIn('pw', result['notes'][0].replace('password', ''))

    def test_secret_settings_of_a_store_that_is_backed_up_whole_are_said_to_be_in_the_backup(self):
        self.flatpak_store(self.CONFIG.replace('flathub.org/repo/', 'flathub.org/repo/?token=x'))
        result = self.flatpak_scan(confirmed=False)
        self.assertEqual(result['excluded'], [])
        self.assertIn('in the backup', result['notes'][0])

    def test_container_images_are_left_out_only_without_containers_and_with_every_digest_confirmed(self):
        base = '.local/share/containers/storage'
        self.put(f'{base}/overlay/l1/diff/f', b'layer')
        self.put(f'{base}/volumes/v/_data/f', b'data')
        self.put(f'{base}/overlay-images/images.json',
                 json.dumps([{'id': '1', 'names': ['docker.io/library/alpine:latest'], 'digest': 'sha256:' + 'e' * 64}]).encode())
        web = Web({'https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/alpine:pull': {'token': 't'},
                   f'https://registry-1.docker.io/v2/library/alpine/manifests/sha256:{"e" * 64}': {}})
        left = self.reasons(self.scan(web))
        self.assertIn(f'{base}/overlay/l1/diff/f', left)
        self.assertNotIn(f'{base}/volumes/v/_data/f', left)
        self.assertEqual(self.scan(web)['images'], [{'store': os.path.join(self.home, base), 'name': 'docker.io/library/alpine',
                                                     'tag': 'latest', 'digest': 'sha256:' + 'e' * 64}])
        # a name of its own: a pull does not give it back, so the point keeps it to say so
        self.put(f'{base}/overlay-images/images.json', json.dumps([{'id': '1', 'digest': 'sha256:' + 'e' * 64,
                 'names': ['localhost/mine:latest', 'docker.io/library/alpine:latest']}]).encode())
        self.assertEqual(self.scan(web)['images'][0]['also'], ['localhost/mine:latest'])
        self.put(f'{base}/overlay-containers/containers.json', b'[{"id": "c"}]')
        self.assertEqual(self.scan(web)['images'], [])
        self.assertEqual(self.reasons(self.scan(web)), {})


def depot_manifest(files, encrypted):
    def varint(n):
        out = b''
        while True:
            b, n = n & 127, n >> 7
            out += bytes([b | 128 if n else b])
            if not n:
                return out

    def field(num, value):
        if isinstance(value, int):
            return varint(num << 3) + varint(value)
        return varint(num << 3 | 2) + varint(len(value)) + value
    payload = b''.join(field(1, field(1, name.encode()) + field(2, len(c)) + field(5, hashlib.sha1(c).digest()))
                       for name, c in files.items())
    meta = field(1, 8) + field(2, 99) + field(4, int(encrypted))
    return b''.join(struct.pack('<II', magic, len(body)) + body
                    for magic, body in ((0x71F617D0, payload), (0x1F4812BE, meta))) + struct.pack('<I', 0x32C415AB)


class Report(Tree):
    def test_large_unrecognised_folders_are_named_at_their_deepest(self):
        for name in ('a', 'b'):
            path = self.put(f'Videos/raw/{name}')
            os.truncate(path, 3 * 1024 ** 3)
        result = self.scan()
        self.assertEqual([(os.path.relpath(x['path'], self.home), x['bytes']) for x in result['large']],
                         [('Videos/raw', 6 * 1024 ** 3)])

    def test_checksums_are_kept_until_size_or_time_change(self):
        blob = b'x' * 100
        path = self.put(f'.ollama/models/blobs/sha256-{sha256(blob)}', blob)
        manifest = {'layers': [{'digest': 'sha256:' + sha256(blob)}]}
        self.put('.ollama/models/manifests/registry.ollama.ai/library/t/latest', json.dumps(manifest).encode())
        web = Web({'https://registry.ollama.ai/v2/library/t/manifests/latest': manifest})
        first = self.scan(web)
        self.assertEqual(first['cache'][path][3]['sha256'], sha256(blob))
        cache = {path: first['cache'][path][:3] + [{'sha256': '0' * 64}]}
        self.assertEqual(self.reasons(self.scan(web, cache=cache)), {})  # the kept value is used
        os.utime(path, ns=(1, 1))
        self.assertEqual(len(self.reasons(self.scan(web, cache=cache))), 1)  # computed again


class Careful(unittest.TestCase):
    def test_programs_get_a_cache_folder_of_their_own_that_is_removed(self):
        out = stocktake.run_program(['sh', '-c', 'echo x > "$XDG_CACHE_HOME/f" && echo "$XDG_CACHE_HOME"']).strip()
        self.assertTrue(out.startswith(tempfile.gettempdir()))
        self.assertFalse(os.path.exists(out))

    def test_a_caller_that_goes_away_stops_the_run(self):
        read, write = os.pipe()
        stopped = threading.Event()
        stocktake.watch_caller(write, stopped.set)
        self.assertFalse(stopped.wait(0.2))
        os.close(read)
        self.assertTrue(stopped.wait(3))
        os.close(write)


class Names(Tree):
    """Names are the person's to choose; none of them may cost the report."""

    def test_an_odd_or_long_public_name_is_cleaned_not_refused(self):
        folder = '.local/share/Steam/steamapps'
        acf = ('"AppState" { "appid" "7" "StateFlags" "4" "installdir" "Game" "name" "Ga\u200bme\x1b' + 'x' * 400 +
               '" "LastUpdated" "9999999999" "SizeOnDisk" "4" }')
        self.put(f'{folder}/appmanifest_7.acf', acf.encode())
        self.put(f'{folder}/common/Game/g.pak', b'data')
        result = stocktake.check(self.scan(), [self.home])
        (item,) = result['listed']
        self.assertTrue(item['name'].isprintable() and len(item['name']) <= 300 and item['name'].startswith('Ga?me?x'))

    def test_a_long_chosen_path_comes_back(self):
        path = os.path.join(self.home, *['d' * 100] * 4)
        os.makedirs(path)
        Path(path, 'f').write_text('x')
        result = stocktake.check(self.scan(exclude=[path]), [self.home])
        self.assertEqual(result['named'][0]['path'], path)


class Worker(unittest.TestCase):
    """The process of a person is read with limits: its owner can only spoil their own result."""

    def run_worker(self, code, **kw):
        return stocktake.answer_of([sys.executable, '-c', code], '{}', **kw)

    def test_an_answer_beyond_the_limit_ends_the_process(self):
        started = time.monotonic()
        with self.assertRaisesRegex(stocktake.Unusable, 'too long'):
            self.run_worker('import sys\nwhile True: sys.stdout.write("x" * 65536)', limit=1 << 20)
        self.assertLess(time.monotonic() - started, 20)

    def test_a_process_that_hangs_is_ended(self):
        with self.assertRaisesRegex(stocktake.Unusable, 'too long'):
            self.run_worker('import time; time.sleep(60)', seconds=1)

    def test_a_crash_tells_the_code_and_the_kind_never_the_message(self):
        with self.assertRaises(stocktake.Unusable) as caught:
            self.run_worker('raise KeyError("/home/anna/diary of a secret.txt")')
        self.assertIn('1', str(caught.exception))
        self.assertIn('KeyError', str(caught.exception))
        self.assertNotIn('diary', str(caught.exception))

    def test_a_good_answer_and_much_noise_on_stderr(self):
        self.assertEqual(self.run_worker('import sys; sys.stderr.write("x" * 3000000); print("{}")'), {})


class Collect(unittest.TestCase):
    """Root only puts results together: every person is scanned with their own rights, and what comes back
    is checked."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        for d in ('home/anna', 'home/ben', 'workspace', 'library/shared', 'library/anna'):
            os.makedirs(f'{root}/{d}')

    def tearDown(self):
        self.tmp.cleanup()

    def collect(self, spawn, **doc):
        return stocktake.collect({'users': [{'name': 'anna'}, {'name': 'ben'}], 'volumes': ['library'], **doc},
                                 spawn=spawn, base=self.tmp.name, state=f'{self.tmp.name}/state')

    def test_each_folder_is_scanned_as_its_owner_and_shared_folders_without_a_person(self):
        seen = []

        def spawn(who, request):
            seen.append((who['name'], [r['path'].removeprefix(self.tmp.name) for r in request['roots']]))
            return stocktake.scan(request, fetch=Web(), rules=saves.Saves([], {}))
        self.collect(spawn)
        self.assertEqual(sorted(seen), [('anna', ['/home/anna', '/library/anna']), ('ben', ['/home/ben']),
                                        ('shared folders', ['/workspace', '/library/shared'])])

    def test_a_person_can_only_judge_their_own_files(self):
        def spawn(who, request):
            result = stocktake.scan(request, fetch=Web(), rules=saves.Saves([], {}))
            if who['name'] == 'anna':
                result['excluded'] = [[f'{self.tmp.name}/home/ben/thesis', 1, 1, 'cache']]
            return result
        out = self.collect(spawn)
        self.assertIn('error', out['people']['anna'])
        self.assertEqual(out['excluded'], [])
        self.assertNotIn('error', out['people']['ben'])

    def test_every_folder_is_in_the_report(self):
        os.makedirs(f'{self.tmp.name}/home/shared')
        os.symlink('/tmp', f'{self.tmp.name}/home/elsewhere')
        out = self.collect(lambda who, request: stocktake.scan(request, fetch=Web(), rules=saves.Saves([], {})))
        self.assertEqual(sorted(out['people']), ['anna', 'ben', 'shared'])
        self.assertIn('totals', out['shared'])
        self.assertEqual(out['not_looked_at'], [f'{self.tmp.name}/home/elsewhere'])

    def test_the_mark_of_a_volume_is_not_reported_but_only_that_file(self):
        for d in ('home', 'library'):
            Path(f'{self.tmp.name}/{d}/.workstation-volume').write_text('')
        os.symlink('/tmp', f'{self.tmp.name}/library/.workstation-volume-link')
        os.makedirs(f'{self.tmp.name}/home/carl')
        Path(f'{self.tmp.name}/home/notes').write_text('x')
        out = self.collect(lambda who, request: stocktake.scan(request, fetch=Web(), rules=saves.Saves([], {})))
        self.assertEqual(out['not_looked_at'],
                         [f'{self.tmp.name}/home/notes', f'{self.tmp.name}/library/.workstation-volume-link'])

    def test_a_source_is_taken_only_when_it_is_well_formed(self):
        good = ['ollama', 'https://registry.ollama.ai/v2/library/t/blobs/sha256:' + 'a' * 64, 'sha256', 'a' * 64]
        bad = [['ollama', 'https://example.org/x', 'sha256', 'a' * 64],
               ['nothing', good[1], 'sha256', 'a' * 64],
               [good[0], good[1], 'md5', 'a' * 32],
               [good[0], good[1], 'sha256', 'a' * 40],
               [good[0], good[1] + '?t=1', 'sha256', 'a' * 64]]
        for source, taken in [(good, True), *[(x, False) for x in bad]]:
            def spawn(who, request, source=source):
                result = stocktake.scan(request, fetch=Web(), rules=saves.Saves([], {}))
                if who['name'] == 'anna':
                    result['excluded'] = [[f'{self.tmp.name}/home/anna/m', 1, 1, 'loadable', source]]
                return result
            out = self.collect(spawn)
            self.assertEqual(out['excluded'] == [[f'{self.tmp.name}/home/anna/m', 1, 1, 'loadable', source]], taken, source)
            self.assertEqual('error' in out['people']['anna'], not taken, source)

    def test_recorded_programs_and_notes_are_taken_only_when_well_formed(self):
        good = {'ref': 'app/org.x.Y/x86_64/stable', 'remote': 'flathub', 'commit': 'a' * 64}
        note = stocktake.FLATPAK_NOTES[0]
        for programs, notes, taken in (([good], [note], True), ([{**good, 'ref': '--system'}], [], False),
                                       ([{**good, 'commit': 'a'}], [], False), ([], ['free text'], False)):
            def spawn(who, request, programs=programs, notes=notes):
                result = stocktake.scan(request, fetch=Web(), rules=saves.Saves([], {}))
                return {**result, 'programs': programs, 'notes': notes} if who['name'] == 'anna' else result
            report = self.collect(spawn)['people']['anna']
            self.assertEqual('error' not in report, taken, (programs, notes))

    def test_an_answer_nested_without_end_costs_only_that_person(self):
        def spawn(who, request):
            if who['name'] == 'ben':
                return json.loads('[' * 200_000 + ']' * 200_000)
            return stocktake.scan(request, fetch=Web(), rules=saves.Saves([], {}))
        out = self.collect(spawn)
        self.assertIn('RecursionError', out['people']['ben']['error'])
        self.assertNotIn('error', out['people']['anna'])

    def test_a_broken_answer_costs_only_that_person(self):
        def spawn(who, request):
            if who['name'] == 'ben':
                return {'excluded': 'all of it'}
            return stocktake.scan(request, fetch=Web(), rules=saves.Saves([], {}))
        out = self.collect(spawn)
        self.assertIn('error', out['people']['ben'])
        self.assertNotIn('error', out['people']['anna'])


if __name__ == '__main__':
    unittest.main()
