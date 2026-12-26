# What a backup takes: `bin/service backup --dry-run`

**No backup is made yet** ([design](superpowers/specs/2026-12-26-storage-and-backup-design.md), phase 1). The dry
run says what the backup will take and leave out, so that it can be checked first.

```text
bin/service backup --dry-run --config PATH [--only NAME] [--format json]
```

```json
"backup": {"exclude": ["/home/anna/Videos/raw"], "always": ["/home/anna/.cache/game-mods"]}
```

Both are full paths below `/home`, `/workspace` or `/library`, per workstation.

## Rules

Each file falls under the first rule that matches:

1. a folder of saved games, or a path in `backup.always`: backed up
2. a path in `backup.exclude`: left out
3. it can be loaded again, **with proof**: left out
4. a cache by a public convention (`~/.cache`, `~/.var/app/*/cache`, a folder with `CACHEDIR.TAG`), the logs of
   Prism, the Windows system files of Proton: left out; a file above 100 MiB only with proof
5. everything else: backed up

Saved games come from the [Ludusavi manifest](https://github.com/mtkennerly/ludusavi-manifest)
(`guest/data`, pinned by commit and checksum, `scripts/ludusavi.py` makes the file), plus Prism's `saves`,
`screenshots` and map data, Steam's `compatdata` (without the Windows files) and `userdata`.

| Proof | Against | Said as |
| --- | --- | --- |
| Hugging Face files, wherever a Hugging Face cache lies | SHA-256 the model's page publishes for that revision | checked |
| Ollama models | digest in the registry's manifest | checked |
| Minecraft client, libraries, assets | SHA-1 in Mojang's version files | checked |
| mods, shaders, resource packs | checksum in the configuration, or known to Modrinth and recorded by Prism as from there | checked |
| Podman images (the whole store, only without any container) | the registry (Docker Hub, GitHub, Quay) knows the digest | checked |
| Flatpak programs a person installed | the remote still offers that commit | according to the program |
| Steam games | SHA-1 per file in Steam's `depotcache` | according to Steam |

Without a readable Steam manifest, a game is left out only when Steam records it as fully installed, no file is
newer than its last update, the size fits and there is no known mod folder; otherwise it is backed up whole.
"According to" means the record is a file in the guest: a wrong record can only leave out files of the person who
can write it. Anything that cannot be proven is backed up: a source that is unreachable, private or does not know
the file, a changed or self-made file. This holds in a cache folder too, for every file that looks like a download of
one of these sources; other files in caches are left out up to 100 MiB (rule 4). Java that Prism downloads is backed up.

## What leaves the workstation

Only for files that their source's own records name, and only to that source:

| To | What is sent |
| --- | --- |
| `huggingface.co` | model name and revision |
| `registry.ollama.ai` | model name and tag |
| `piston-meta.mojang.com` | nothing about the person (the version lists are fetched) |
| `api.modrinth.com` | the checksum of a mod Prism recorded as from Modrinth |
| Docker Hub, `ghcr.io`, `quay.io` | image name and digest |
| the person's Flatpak remote | program name and commit |

No file name and no path of a person is sent. The sources see the workstation's network address.

## How it runs

Every person's folders are read by a process with that person's rights (`nice 19`, idle I/O), never as root:
their files can only make their own result wrong. Root puts the answers together and checks them; an answer
that names a file outside the person's folders is discarded, and everything of that person is backed up.
Links are not followed, other file systems are not entered; a link or a file directly beside the folders in
`/home` or `/library` is named as not looked at. An answer is read up to a limit and a time, and names with
characters a terminal would act on are shown escaped. Checksums are kept under
`/var/lib/workstation/stocktake` and computed again only when size or time change; nothing is written into
anybody's folders. Interrupting the command stops the run in the workstation too.

The output names files and folders only where the person chose them (`backup.exclude`) or a folder above 5 GiB
is not recognised; otherwise it gives sums.
