# Backups

`bin/service backup` makes a backup point of the data disks ([design](superpowers/specs/2026-12-26-storage-and-backup-design.md)).
`bin/service restore` puts a point back ([below](#restore)). Old points go only when
`bin/service retention --yes` is run ([below](#which-points-stay)).

## What a backup takes: `backup --dry-run`

The dry run says what a backup takes and leaves out, so that it can be checked first.

```text
bin/service backup --dry-run --config PATH [--only NAME] [--format json]
```

```json
"backup": {"exclude": ["/home/anna/Videos/raw"], "always": ["/home/anna/.cache/game-mods"]}
```

Both are full paths below `/home`, `/workspace` or `/library`, per workstation.

### Rules

Each file falls under the first rule that matches:

1. a folder of saved games, or a path in `backup.always`: backed up
2. a path in `backup.exclude`: left out
3. it can be loaded again, **with proof**: left out
4. a cache by a public convention (`~/.cache`, `~/.var/app/*/cache`, a folder with `CACHEDIR.TAG`), the logs of
   Prism, the Windows system files of Proton: left out. **Only with proof** (rule 3): a file above 100 MiB, a file
   in a model folder (`models--*`, `datasets--*`, `spaces--*`, `hub/blobs`, `models`, `whisper`, `checkpoints`) and
   model weights (`.gguf`, `.safetensors`, `.pt`, `.pth`, `.ckpt`, `.onnx`)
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
the file, a changed or self-made file. This holds in a cache folder too: a model of one's own is in the backup, also
beside downloaded ones; so are the small files of a downloaded model that carry no published SHA-256. Other files in
caches are left out up to 100 MiB (rule 4), each listed in the point with its reason (`left-out.json`). Java that Prism downloads is backed up.

### What leaves the workstation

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

### How it runs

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

A server with a certificate of its own authority (`rest:`, `s3:`, WebDAV through `rclone:`) needs `ca_cert`, a
reference to that authority's certificate (PEM).

**Internxt through `rclone`** has limits that come from `rclone` (1.76.1) and Internxt, not from this service.
Without two-factor sign-in the run is unattended: `rclone` signs in again with the stored, obscured password. With
two-factor sign-in the setup asks for a code, a renewed token would have to be written back to `rclone_config`
(this service does not do that) and nobody can sign in again unattended. How long a token lives is not documented,
and not every plan of Internxt allows `rclone`.

## A backup point

```text
bin/service backup --config PATH [--only NAME] [--format json]
```

1. The stock-take in the workstation says what to leave out. A stopped VM is not asked: the answer of the last
   run is used.
2. The snapshot (below), then `restic` in the reader reads the disks. **An exclusion counts only if the file in
   the snapshot still has the size and time of the stock-take**, and only if `restic` can name exactly that file
   (a name with a line break cannot, so such a file is backed up).
3. The point holds `/ws/home`, `/ws/workspace`, `/ws/library` and `/ws-meta`: `point.json` (configuration without
   secrets, versions, owners of the home folders, what was left out and can be loaded again, SHA-256 of up to 20
   files chosen at random) and `left-out.json` (every file left out).

A point is **complete** only when `restic` read every file and its count agrees with the snapshot. It is tagged
`pending` while it is written, then `complete` or `incomplete`; `points` says `"complete": true` or `false`, and a
run that dies leaves no complete point. `health` names a last run that failed or was incomplete, with the time of
the last complete one, as far as this caller's state directory knows; a run that died is named as not finished. A
backup run never removes a point.

**The thin pool** of the host must have room, data and metadata: above 85 % no snapshot is taken, and a pool that
passes 90 % during a run ends the run and releases the snapshot. A full pool would halt every VM on the host.
Backups need LVM-thin.

**A run that dies** leaves no complete point. A second process beside it then releases the VM, stops the reader
and removes the snapshot, so that it does not keep growing. It acts only when the run's process is gone **and**
nothing holds the reader's lock: a run that is slow or stopped is left alone. What the dead run had uploaded
already is reused by the next one; its stale lock in the repository is removed (`restic unlock`).

**A run that is stopped** (SIGTERM: `systemctl stop`, the machine shutting down) cleans up before it ends: it
stops the reader, takes the disks from it and removes the snapshot, which can take two minutes while the reader is
still starting. A cleanup already under way is finished first. A stopped run records no complete point. Only a run
that is killed (SIGKILL, power) leaves all of this to the second process, which exists beside a snapshot only:
without one, a reader left running is removed by the next run that uses it.

**Two callers.** One state directory runs one backup at a time. The reader VM names its caller, and another one
(another machine or state directory) leaves a running reader alone. This check is not atomic: do not schedule two
callers for one `backup_reader.vmid` at the same moment.

**By hand, without the service:** `restic -r REPOSITORY snapshots`, then
`restic -r REPOSITORY restore ID --sparse --target DIR`. The files lie below `DIR/ws/`.

**The storage must allow writing and deleting.** `restic` marks a point as complete by rewriting its snapshot file
(`restic tag`), and it removes its own lock files. A repository that only accepts new files (append-only) does not
work.

## Restore

```text
bin/service restore --config PATH --only NAME --what WHAT [--point WHICH] --yes
bin/service restore --config PATH --only NAME --what WHAT [--point WHICH] --beside
bin/service restore --config PATH --only NAME --undo
```

| `--what` | Puts back |
| --- | --- |
| `all` | everything directly in `/home`, `/workspace` and `/library` of the point, except the copies earlier restores kept |
| `user:NAME` | `/home/NAME` and `/library/NAME` |
| `project:NAME` | `/workspace/NAME` |
| `path:/home/NAME/...` | one file or folder below `/home/NAME`, `/workspace` or `/library/NAME` |

`--point` is `latest` (default), a day (`YYYY-MM-DD`, the newest complete point of that day) or a point id from
`points` (an incomplete point can be asked for by id; `incomplete_point` in the answer says so). The VM must be running; on a new or emptied machine, run `apply` first.

**What is there now is never overwritten or deleted.** It is renamed to `<name>.before-restore-<time>` beside the
restored one, and stays until a person deletes it. It needs room on the disk and is part of later backups;
`status` and `health` list these copies with their size (`old_copies`, as measured by the restore).
`--beside` leaves today's version alone and puts the restored one beside it as `<name>.restored-<time>`. `--undo`
swaps the last restore back; run it again to redo it.

Before anything is replaced, a point of today's state is made (tag `before-restore`; `latest` and a day never pick
it). Without it nothing is restored, unless `--without-safety-point` is given. A person whose whole home is swapped
is signed out after the copy is there, right before the swap: every program of theirs is ended, and their
browser session starts again afterwards.

**The way of the data.** The reader restores the wanted paths onto a new disk in the host's thin pool; that disk is
then handed to the workstation, which copies from it, checks the number and size of the files against the point,
gives them to the accounts of the same name, and only then swaps the folders. The workstation never gets the
password or the repository. The data is in the pool twice for that time; a restore the pool has no room for is
refused. A restore that stops half-way is named by `health`; running it again, or `--undo`, finishes the swap first.

The copies earlier restores kept (`*.before-restore-*`, `*.restored-*`) directly in those folders are in the point,
but `all` does not bring them back, or every restore would double them; `old_copies_not_restored` names them and
`--what path:/...` restores one.

**Limits.** A hard link between a restored file or folder and anything outside it becomes two files.

### What is loaded again

A point also records, for a left out file, where it can be fetched: a fixed address and its checksum. After the
swap the workstation fetches these files, each person's with that person's rights (`loaded` in the answer). This
needs no repository and no password, and the reader VM is already gone.

| Left out | After a restore |
| --- | --- |
| Hugging Face files, Ollama models, Minecraft client, libraries and assets, mods Prism recorded from Modrinth | fetched again |
| mods from the configuration | `apply` installs them |
| Flatpak programs a person installed for themselves | installed again ([below](#flatpak-programs-of-a-person)) |
| Podman images from Docker Hub, GitHub or Quay | pulled again ([below](#podman-images-of-a-person)) |
| Steam games | install again; `install_again` names them |
| a path of `backup.exclude`, a cache | not in the point; named in `not_in_point` (caches are not) |

- A file takes its place only when size and checksum are those of the point. It is written beside first.
- Only HTTPS from the hosts of its kind is asked, also after a redirect (`guest/sources.py`). Nothing that needs a
  sign-in is fetched, and a point holds no token.
- What lies there is never overwritten, and no link is followed. When the folder kept beside still holds the same
  file, it is linked instead of fetched.
- Such a linked file is one file with two names (hard link), also with `--beside`, then with today's file. A program
  that changes it in place changes it under both names. Models and game files are normally replaced, not changed;
  copy the file first when you mean to edit it.
- A file that cannot be fetched is named with the reason in `loaded.failed`; the restore itself succeeded.
  `restore --only NAME --point … --what … --reload-only` tries again. It replaces nothing and needs no `--yes`.
- The downloads go out through the workstation's network. The sources see which public files it asks for.
- A point made before this existed records no address: everything left out is only named.

#### Flatpak programs of a person

The programs of `apply` are installed for the whole system and come back with it. This is about
`flatpak install --user` in `~/.local/share/flatpak`.

- The remote settings (`repo/config`) and signing keys stay in the backup only when every entry in them is on the
  list of harmless ones (`guest/flatpaks.py`). An address with a user, password or query, a proxy, header,
  authenticator, client certificate or unknown entry keeps them out; the programs are then only named. The dry run
  and the result of `backup` say so, without the value. When the store cannot be left out at all (a source is not
  reachable), everything is backed up and the message says that the settings are in the backup.
- After a restore of the home, each program is installed again as that person, from a remote that checks
  signatures, in the recorded version. When the source no longer has that version, the newest one stays and
  `loaded.programs.newer` names it. Runtimes and extensions come along by themselves.
- The restored store holds only folders and links, which Flatpak takes for installed programs. When not one
  program file is there, everything but settings and keys is removed first. `~/.var/app` is never touched, and a
  working installation is neither removed nor changed.
- With `--beside` nothing is installed; `install_again` names the programs.

#### Podman images of a person

A store is left out only without any container and when a public registry has every image; otherwise it is in the
backup as it is, locally built and private images with it.

- After a restore of the store's folder each image is pulled again as that person, by its digest and without any
  sign-in, and gets its tag back. `loaded.images` names what was pulled and what could not be.
- An image that is there already is not touched, also when its tag points to a newer one.
- A further name of a pulled image that no registry gives back (such as `localhost/…`) is named in
  `loaded.images.names_not_given_back`; `podman tag` sets it again. Points made before this existed do not record it.
- What is left of the store beside the images (folders, links, Podman's database) stays as it is.
- `--beside` pulls nothing; `install_again` names the images.

## Which points stay

```text
bin/service retention --config PATH [--only NAME]          # lists, changes nothing
bin/service retention --config PATH [--only NAME] --yes    # removes what it lists and frees the space
```

A schedule makes its points with `backup --scheduled`; only those fall under the rules. A point made without it
stays until a person removes it with `restic` (`by_hand` in the answer says how many there are and how much data
they added when they were made).

| Point | Stays |
| --- | --- |
| the 2 newest complete ones | always |
| made by hand | always |
| scheduled and complete | the newest of each of the last 7 days, 4 weeks and 6 months **that have points** |
| scheduled and incomplete | until it is 30 days old and 2 newer complete points exist |
| made before a restore | 30 days |

The last complete point is never removed. `"backup": {"retention": {"daily": 7, "weekly": 4, "monthly": 6}}`
changes the numbers of a workstation. Nothing is removed, and the answer says why in `refused`, when the clock of
this machine and of the reader VM differ by more than an hour, a point lies in the future, the clock went back
since the last run, or the last check found the repository damaged. `--yes` removes exactly the points the same
call lists, then runs `restic prune`; a `prune` that was cut off is finished by the next call.

## Scheduled backups

`backup --due` is what a timer runs, usually once an hour ([setting it up](../deploy/backup.md)). It acts only on
workstations with `backup.schedule`:

```json
"backup": {"repository": {"url": "..."},
           "schedule": {"at": "03:00", "max_age_days": 3, "retention": false, "restore_test": true,
                        "webhook": {"ref": "file:/etc/workstation-backup/webhook"}}}
```

| What | Rule |
| --- | --- |
| due | no complete point since the last `at` (local time of the machine with the timer); a missed time is caught up at the next run |
| stopped VM | is backed up as it is |
| after a failure | the next try is 4 hours later |
| someone streams | waits while someone [streams with Moonlight](contract.md#who-is-streaming) or a browser desktop is open (a forgotten tab counts too; the desktop the host's kiosk shows does not). After 36 hours without a complete point it backs up anyway and says `while_in_use`. If the guest cannot be asked, it backs up |
| not noticed | games played on a screen attached to the host, without a stream |
| retention | only with `retention: true`: once a week, from 7 complete scheduled points on. **It removes without asking** |
| check | once a month, from 3 complete scheduled points on |
| restore test | once a week, unless `restore_test: false`; never in the run that removes points ([below](#the-restore-test)) |

`health` says when no complete point was made for more than `max_age_days`, when the timer never ran or has not
run for a day, and, with retention off, when 14 or more points are over the rules or the repository has doubled.

The **webhook** (optional, `https` only, the address is a secret reference) gets a `POST` with JSON once a day
while overdue and once when it is good again: `{"service": "workstation", "workstation": NAME, "state":
"overdue", "days": 4}` or `"state": "ok"`. No path, file name or address is in it.

**Limit:** if the machine with the timer is off or broken, nothing is sent. Only something outside it can notice.

## The restore test

`check --restore-test [--point WHICH]` restores the newest complete point to a throwaway disk in the sealed reader
VM and looks at what comes back. The workstation is not touched.

| Checked | How |
| --- | --- |
| up to 20 files chosen at random when the point was made | their SHA-256 |
| every SQLite database | `PRAGMA integrity_check` (a journal is replayed first; a table that needs its program's own functions is not judged) |
| every git repository | `git fsck` |
| every Minecraft `level.dat` | it unpacks to its end |

The checks run without root, after the last call that needs the repository's password, and the reader's system disk
is deleted afterwards. When the thin pool has no room for all of it, only the sample files are restored, and the
result says `sample_only`. `points` shows `tested` for a point that passed; this is kept in the state directory of
the caller. `health` names a test that failed, and says when none passed for 14 days.

A point that holds files passes only if at least one file of its sample was checked; otherwise the test fails. A
point without any file is answered with `empty` and is not marked as tested.

A failed test can also mean that a file was already damaged in the workstation when the point was made.

## The check of the repository

```text
bin/service check --config PATH [--only NAME]
```

`restic check` of the structure and of one twelfth of the data: the part that was checked longest ago. Run monthly,
every part has its turn within a year; a month left out is not lost, its part is simply next. A damaged repository
is named by `health` and stops `retention --yes` until the failed part passes. Nothing runs by itself yet.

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
