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

## The repository

**No backup is written yet.** A repository can be configured, created and listed, and the parts that read a
snapshot are there; `backup` without `--dry-run`
and `restore` are not built.

```text
bin/service backup --create-repository --config PATH [--only NAME]
bin/service points --config PATH [--only NAME] [--format json]
```

```json
"backup_reader": {"vmid": 9700, "bridge": "vmbr0", "ip": "192.0.2.90/24", "gateway": "192.0.2.1", "dns": ["192.0.2.53"]},
"workstations": [{
  "backup": {"repository": {
    "url": "sftp:backup@backup.example:/srv/restic/ws",
    "ssh_key": {"ref": "file:/etc/workstation/backup_key"},
    "known_host": "backup.example ssh-ed25519 AAAA...",
    "password": {"ref": "file:/etc/workstation/backup_password"}
  }}
}]
```

It is a [restic](https://restic.net) repository, reached as one of:

| `url` | Also needed | May connect to |
| --- | --- | --- |
| `sftp:user@host:/path`, `sftp://user@host:port//path` | `ssh_key`, `known_host` (the server's host key line) | that host and port |
| `rest:https://host[:port]/path` | `env` with `RESTIC_REST_USERNAME`, `RESTIC_REST_PASSWORD`, if the server asks | that host and port |
| `s3:https://host[:port]/bucket/path` | `env` with `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | that host and port |
| `rclone:remote:path` | `rclone_config`, `allow` | only what `allow` names, such as `0.0.0.0/0:443` |

`allow` adds targets for any kind. Every secret is a reference (`openbao:`, `file:`, `env:`), never text in the
configuration, and no password may be part of the address.

**The password.** Without `password`, it is `openbao:opstend/apps/workstation/<name>/backup#password` (needs
the `openbao` section). `--create-repository` makes a new one only when none is kept there **and** the address
holds no repository, stores it before the repository is made (needs `openbao.writer`), and never overwrites one.
With `file:` or `env:` you make the password yourself. **Keep a copy of it away from this machine: without it,
every backup is lost.** Workstations that share a repository need the same `password` reference.

**The reader VM** is the only machine that holds the password and reaches the repository; the workstation never
does. It is the VM `backup_reader.vmid`, tagged `ws-reader` (another VM at that number is never touched). Every
run makes its system disk anew from `defaults.image` and deletes it afterwards. A small cache disk without
secrets stays with the stopped VM. Its firewall drops everything except SSH from `provisioning.source_network`,
name resolution at `dns`, and the repository; it forwards nothing. Before anything is sent to it, the caller
checks that the machine at that address is the VM it just made (a mark in its `authorized_keys`), so a
workstation on the same network cannot pose as the reader. The caller loads `restic` (and `rclone` when
needed) in a fixed release, checks its SHA-256 and copies it in. The secrets go in on standard input and are in
restic's environment and in memory only for that call. Whoever is root on the Proxmox host can read the memory
of this VM, as of every VM.

A server with a certificate of its own authority (`rest:`, `s3:`, WebDAV through `rclone:`) cannot be used yet:
the certificate must be one the reader's system trusts. A token that `rclone` renews during a run is not written
back to `rclone_config`.

## The snapshot a backup reads

Proxmox takes a snapshot of the VM without memory, and the guest agent freezes the file systems for it. Before,
the guest lowers `vm.dirty_bytes` to 64 MB and runs `sync`, so the freeze stays short; the old values come back
right after, at the latest by a timer after 15 minutes. The data disks of the snapshot are attached to the reader
VM read-only and mounted below `/ws`; the host never mounts them. Afterwards the reader is shut down, its disks and
the snapshot are removed, and
the next run removes what an interrupted one left.

**If a snapshot task dies** (the host's daemon stops, memory runs out) while the guest is frozen, the VM stays
halted and locked. The run sees it and has the host helper release it. A second process beside the run does the
same if the run itself dies; it runs in a systemd unit of its own where it can. `health` reports a locked VM and
a snapshot left behind.

**A known limit:** when the whole machine that runs `bin/service` goes down (power, network to the host) and the
snapshot task dies at the same time, the VM stays halted until the next backup run or a person releases it
(`qm unlock`, `qm resume`, `qm guest cmd ID fsfreeze-thaw`, `qm delsnapshot ID NAME --force`). Without systemd
the second process also ends when its whole session is stopped. There is no timer on the Proxmox host.
