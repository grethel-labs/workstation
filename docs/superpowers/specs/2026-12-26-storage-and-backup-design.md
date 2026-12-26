# Storage and backup of a workstation: design

Date: 2026-12-26. Status: **approved by the owner on 2026-12-26; nothing is built yet.** The owner chose way A
(section 4) and the rules in section 2; calls made while writing are listed under *Rulings*.
Issue: [workstation#12](https://github.com/grethel-labs/workstation/issues/12).

## 1. Intent

The owner asked (2026-12-26, shortened, translated) for a storage concept "including the backup of the
storage, preferably with well-known open source methods": **one uniform backup point** that can be restored,
in which static data such as programs or language models is left out when it is too large, while dynamic data
such as the data of programs is kept.

Today `/home` and `/workspace` are disks of their own that survive a rebuild of the VM
([volumes](../../volumes.md)). There is no backup: `backup` and `restore` answer "not implemented".

**Goals**

1. One backup point per night for the whole workstation, all of it from the same moment.
2. Restore everything, one person, one project, one folder or one file, also beside today's version.
3. Large data that can be loaded again is left out, and a list says what it was, so it comes back too.
4. Known open source tools; the data can be read without this service and without OpsTend.
5. The storage locations and retention rules already set up in OpsTend are used, not a second set.

**Not goals:** a backup engine of our own; an image of the system disk (it is rebuilt from the
configuration); high availability; worlds of Minecraft *servers* (they are backed up where the server runs).

**Would make it a failure:** a file is missing after a restore and nobody was told that it was left out.

## 2. Rules the owner agreed to

1. **Only what provably can be loaded again is left out. Everything else is backed up**, whatever its size
   and whichever disk it is on.
2. A large file or folder that is not recognised is backed up. From 5 GB the workstation points it out, and
   one click leaves it out from then on.
3. **Known folders of saved games are always backed up**, also on the disk for large programs. This rule
   wins over every other.
4. A restore first makes a backup point of today's state.

## 3. What exists

| Fact | Where |
| --- | --- |
| `/home` and `/workspace` are ext4 on Proxmox disks, found by serial; kept by a holder VM after `destroy` | `guest/volumes.py`, `docs/volumes.md` |
| The guest agent is on, so Proxmox freezes the guest's file systems while it takes a snapshot | VM option `agent` |
| The service acts through the Proxmox API (token) and a root helper with fixed, checked verbs | `docs/operations/host-setup.md` |
| Flatpak programs are installed system-wide, so they are on the system disk; their data is in `~/.var/app` | `guest/apps.py` |
| Secrets are read from OpenBao at run time and travel on stdin | `workstation/ssh.py` |
| OpsTend: restic repositories, six kinds of storage location, retention per target, restore test | OpsTend `docs/backups.md`, `docs/design-storage.md` |
| There is **no OpsTend adapter** for the workstation; `bin/service` is run by hand | `integration/opstend/README.md` |

A running workstation with five users holds about 2.3 GB on both data disks and about 7 GB of Flatpak
programs on the system disk (measured 2026-12-26). The first backup is small; what makes it large later is
games and models.

## 4. Approaches

- **A. Snapshot, then restic (chosen by the owner).** A snapshot fixes all data disks at one moment, restic
  reads from it: encrypted, only changes are sent, any file can be restored alone and can be left out alone.
  OpsTend already works with restic. Costs: the rules for what is left out are ours to write.
- **B. Proxmox Backup Server.** Very good for whole VMs, and it restores single files. It needs a server of
  its own and can leave data out only per disk, not per folder, which is the heart of this request.
- **C. ZFS snapshots and `zfs send`.** Fast and simple, but it needs ZFS on the host and a second ZFS system
  as target. Cloud storage needs another tool anyway, and data is left out only per dataset.

## 5. Design

### 5.1 Disks

| Disk | Mount | Content | Backup |
| --- | --- | --- | --- |
| system | `/` | Ubuntu, packages, Flatpak programs | no; rebuilt by `apply`, listed in the point |
| `home` | `/home` | people's files, settings, saved games | yes |
| `workspace` | `/workspace` | shared projects | yes |
| **`library`** (new, optional) | `/library` | games, language models, container images | only what cannot be loaded again |

`volumes.library: {"size_gib": 500}` works like the other two volumes: own disk, label, growth, holder VM.
`/library/<user>` belongs to that person, `/library/shared` to the workspace group. Programs are pointed there
by the service where the program has a setting for it: Steam library, Hugging Face, Ollama, Podman images.
Without the disk everything works as before, and the same rules apply inside `/home`.

The disk is a convenience (large data does not fill `/home`), **not** what decides about the backup.

### 5.2 What is left out

Each file falls under the first rule that matches:

| | Rule | Result |
| --- | --- | --- |
| 1 | a folder of saved games, or a path in `backup.always` | backed up |
| 2 | a path in `backup.exclude` (a person's choice) | left out, named in the point |
| 3 | can be loaded again, with proof (below) | left out, listed with its source |
| 4 | a cache by a public convention (`~/.cache`, `~/.var/app/*/cache`, a folder with `CACHEDIR.TAG`) and logs of known programs; a file above 100 MB there needs the proof of rule 3, because some tools keep models in their cache | left out |
| 5 | everything else | backed up |

**Proof** means one of these, checked, not guessed from size or name:

| Kind | Proof | Listed as |
| --- | --- | --- |
| Hugging Face models, wherever they are (also in `~/.cache`) | the file's SHA-256 is the one the model's page publishes | model, revision, file, SHA-256 |
| Ollama models | the file's digest is in the model's manifest from the registry | name, digest |
| Flatpak programs a user installed | remote and commit, as Flatpak reports them | program, commit |
| container images | digest of the registry; volumes of containers are **not** images and are backed up | name, digest |
| Minecraft versions, libraries, assets | SHA-1 in Mojang's version files | version |
| Minecraft mods, shaders, resource packs | the checksum in the configuration, or known to Modrinth | file, source, checksum |
| Steam games | Steam's own record says "fully installed"; files changed by hand since then are backed up | game, build number |

A file whose proof fails, whose source cannot be asked, or that changed since it was checked is backed up. So
a self-trained model or a self-made mod is in the backup, even in the middle of loadable ones. Checksums are
kept per file and computed again only when size or time change.

**Saved games.** The list of folders comes from the
[Ludusavi manifest](https://github.com/mtkennerly/ludusavi-manifest) (MIT, made from PCGamingWiki, maintained),
delivered pinned by SHA-256 with each release. Steam's `compatdata` (where Windows games keep their data) is
always backed up except its Windows system files; its `userdata` is always backed up. The manifest does not
know every launcher: it has `~/.minecraft/saves`, but not Prism's folders, so our own additions come on top.

**Minecraft (Prism):**

| Backed up | Listed only |
| --- | --- |
| worlds (`saves`), screenshots, map data of mods | game versions, libraries, assets |
| settings, key bindings, server list | Java |
| instances and the configuration of mods | mods, shaders and packs with a known checksum |
| mods, packs and schematics added by hand | caches, logs |

**What is not recognised.** Folders above 5 GB that rule 5 backs up are named by `status` and later in
OpsTend ("Videos/raw, 42 GB, is backed up. Leave it out?"). A choice is per folder and can be taken back.
Build folders such as `node_modules` count as unknown and are backed up: they can hold changes of one's own.

`bin/service backup --dry-run` shows what would be backed up, left out and why, without writing anything.

### 5.3 How a backup point is made

1. **Stock-take in the guest:** the rules above give the exclusions and the list of loadable things.
2. **Snapshot** of the VM through Proxmox's API. Proxmox freezes the guest's file systems, takes the snapshot
   of all disks and thaws them. The desktop halts for a moment and nobody is signed out.
3. **Read** the snapshot of the data disks, read-only. An exclusion counts only if the file still has the
   size and time of the stock-take.
4. **restic** writes one restic snapshot with all data disks and a file `point.json`: configuration without
   secrets, versions, users with their uid and gid, list of loadable things, what was left out.
5. **Delete the Proxmox snapshot**, also after a failure. One left behind by a crash is removed by the next
   run, and `health` reports it.

Before step 1 every run checks for the leftover of a run that was killed during step 2 and recovers it (9.1):
a locked VM in `save-vm` is unlocked, resumed and thawed, and the half-made snapshot is deleted with `--force`.
Unlocking needs `root`, so the root helper gets this as a fixed, checked operation. Before step 2 the guest lowers
`vm.dirty_bytes` and runs `sync`, and restores the values afterwards.

If the freeze fails, the point is still made but marked "not frozen". A stopped VM needs no freeze.

**Who reads the disks.** The host's kernel never mounts a guest's file system: whoever is root in the guest
decides its bytes, and a crafted file system could attack the kernel of the host. The disks are read by a
small sealed VM that lives only for this operation. Debian's `libguestfs` does exactly this; phase 0 measures
whether it is fast enough and keeps ownership, ACLs and extended attributes. If not, a small VM of our own with
restic takes its place. The guest itself never gets the repository's password or access to the storage, so
malware in a workstation cannot delete its backups.

**What a snapshot can and cannot do.** It is like the state after a power cut: ext4, SQLite and git recover
from that. A running game may lose what it had not saved yet, usually a few minutes in Minecraft.
Therefore `backup.after_games: true` can make a further point after a game ends, at most once an hour.

**First version: LVM-thin** on the host. On another kind of storage `plan` says that backups are not possible
there, instead of making weaker ones. ZFS and Ceph can follow; nothing else in the design depends on it.

### 5.4 Where it goes, and for how long

- The repository is one of OpsTend's storage locations. OpsTend copies the point to the other backup targets
  by its existing rules. Retention is OpsTend's per target: 7 daily, 4 weekly, 6 monthly, the two newest always.
- Points made by hand stay until someone deletes them; those made before a restore stay for 30 days.
- Identical data is stored once, also between two workstations in one repository.
- An append-only location is recommended: then not even a host that was taken over can delete older points.
- A repository only on the same machine as the workstation does not count as a backup; `health` says so.

### 5.5 Restore

```text
bin/service restore --only NAME --point latest --what all
bin/service restore --only NAME --point 2026-12-24 --what user:anna
bin/service restore --only NAME --point 2026-12-24 --what project:website
bin/service restore --only NAME --point 2026-12-24 --what path:/home/anna/…/saves/MyWorld --beside
```

1. A backup point of today's state is made. If that fails, the restore stops, unless the data is gone anyway.
2. The data goes into a new folder on the same disk. Room is checked first.
3. Number of files and size are compared with the point.
4. The folders are swapped by renaming: never half old, half new. The person is signed out for this step
   when their whole home is restored. With `--beside`, the restored version stays next to today's under a
   name with the date; a Minecraft world then shows up as a second world.
5. Owners are set by **name**: a person who has another uid on a new VM still owns their files.
6. Loadable things are loaded again from the list and checked against their checksum. What its source no
   longer offers is named; it is not a failure of the restore.

After the loss of a host: `apply` builds the VM from its configuration, then `restore --what all`.
Without this service, `restic restore` with the repository's password is enough.

### 5.6 Proof that a point works

- **Each time:** restic's own result, and the number of files compared with the snapshot.
- **Weekly:** the newest point is restored to a throwaway disk in the sealed reader VM. Checked are files
  against their checksums, SQLite databases (`integrity_check`), git repositories (`git fsck`) and Minecraft
  worlds (`level.dat` can be read). Without room for all of it a sample is restored, and the result says so.
- **Monthly:** restic reads a part of the repository itself, so that every part had its turn within a year.

A point shows "tested" only after such a test. An old untested point is not shown as good.

### 5.7 Both sides of the contract

**Workstation** (`docs/contract.md`, `service.yaml`): `backup`, `restore` and the new `points` become
operations with JSON results. The repository with its password comes on stdin or from the configuration
(`backup.repository`, secrets as references). Without OpsTend it works from the configuration and a timer.

**OpsTend:** an adapter that calls these operations. It brings the time plan, the location, the approval of a
restore, the audit log and a page: size and growth of each disk with a warning before it is full, points,
what was left out, notices from 5 GB, restore by choosing a time and then all, a person, a project or a file.
OpsTend's rule that a *managed* machine never holds storage credentials stays: if the Proxmox host is only
managed, the data goes through the OpsTend node that keeps the backup. This part gets its own short design in
the OpsTend repository, which refers to this one, before it is built.

**Privacy:** an administrator can restore another person's files, as they can read them today. File names are
listed only when someone opens a point, and every restore and every opened point is in the audit log.

## 6. Rest of issue #12

| Wish | Where |
| --- | --- |
| size, growth, warning | phase 3 |
| backup, copies elsewhere, restore per person or project | phases 2 and 3 |
| owners stay right on a new VM | 5.5, phase 2 |
| quota per person | phase 4: ext4 quota, off by default |
| projects with unpushed work | phase 4: shown; a project is never removed without asking |
| encryption at rest, selectable | phase 4, own design: who unlocks the disk after a restart is open |

The backups themselves are always encrypted.

## 7. Order of work

| Phase | Content | Done when (live, on a throwaway workstation) |
| --- | --- | --- |
| 0 | Measurement, nothing kept: snapshot while a desktop runs, reading through `libguestfs`, Steam's records | duration of the freeze, speed, ownership and ACLs are written down here |
| 1 | `library` disk, rules, stock-take, `backup --dry-run` | a self-made file among loadable ones is recognised; the owner sees the list for their own workstation |
| 2 | `backup`, `points`, `restore`, weekly test, first repository | VM and disks deleted, rebuilt, restored: a Minecraft world, a git project and SQLite data are complete, a model is loaded again |
| 3 | OpsTend: adapter, time plan, locations, page | a point made by OpsTend's plan is copied to a second location and restored from there |
| 4 | point after a game, quotas, unpushed work, encryption | each for itself |

After phase 2 the data is safe, without waiting for OpsTend.

## 8. Rulings

| My call | Why | If it is wrong |
| --- | --- | --- |
| Proof instead of "everything on the library disk is left out" | a self-made file there would be lost silently | backups are larger than needed |
| Caches are left out without proof, except files above 100 MB | the convention says that programs make them again; the owner agreed for Minecraft's caches | a program that misuses its cache loses small files there |
| Build folders are backed up | they can hold own changes, and restic stores duplicates once | more small files, a longer run; excluded by one setting |
| The host never mounts a guest's file system | root in the guest must not reach the host's kernel | the detour through a VM costs time and about 1 GB of memory during the run |
| Snapshot through Proxmox instead of our own LVM commands | known, frozen and thawed by Proxmox, visible in its interface | the system disk is in the snapshot too; it costs hardly any room for that short time |
| One repository, copied on by OpsTend | the guest's data is read once | the first location must be reachable, otherwise the point waits and is reported |
| 30 days for points made before a restore | long enough to notice a mistake | a number in the settings |

**Left to the builder:** names of files and functions, format of `point.json`, time of the nightly run (outside
OpsTend's own backups), limits for disk and network load, wording.

## 9. Measured (phase 0, 2026-12-26)

On a throwaway virtual machine with 8 GB of memory, a signed-in Xfce session and three data disks on LVM-thin,
Proxmox VE 9. Numbers come from a synthetic load on one host; they are not a promise for other hardware.

### 9.1 How long the desktop halts

A program in the guest wrote one line with `fsync` every 20 ms and noted the longest gap during
`qm snapshot` (without memory). A second program that wrote nothing showed that the machine itself is not paused.

| Load while the snapshot is taken | Runs | Median stall | Worst |
| --- | --- | --- | --- |
| desktop use: small saves, a database, a 20 MB/s download | 10 | 0.3 s | 0.7 s |
| writing as fast as possible, defaults | 12 | 3.3 s | 18.5 s |
| the same, `vm.dirty_bytes` 256 MB, `sync` first | 10 | 2.4 s | 4.7 s |
| the same, `vm.dirty_bytes` 64 MB, `sync` first | 10 | 0.9 s | 2.1 s |

The stall is the time the guest needs to write out what it still holds in memory. So before a snapshot the guest
lowers `vm.dirty_bytes` to 64 MB (background 16 MB), runs `sync`, and puts the old values back afterwards. With
that the two second limit of this design holds for desktop use and was missed once, by 0.1 s, in the worst case.
The session stayed signed in through all runs and the guest thawed after every one.

**A call that dies in the middle leaves the guest halted.** When the process that takes the snapshot was killed
while the file systems were frozen, the virtual machine stayed paused (`save-vm`) and locked, and nothing thawed
it by itself. The way back, without a restart and without signing anybody out: `qm unlock`, `qm resume`,
`qm guest cmd <id> fsfreeze-thaw`, `qm delsnapshot <id> <name> --force`. The first snapshot after it may fail
once ("snapshot already started"); its clean-up removes the leftover and the next one works. Unlocking needs
`root`, so the root helper needs this as a fixed operation, and every run has to check for it first. This was
tested by killing `qm`; stopping a running API task was not tested.

### 9.2 Reading the snapshot

100 000 small files, a 3 GB file, access control lists, extended attributes, a hard link, a symbolic link and a
2 GB file with holes; the reader is a virtual machine with 2 GB of memory and `restic`.

| | own reader that mounts the disks read-only | `libguestfs` (`guestmount`) |
| --- | --- | --- |
| mount | 0.3 s | 15 to 18 s |
| first run, 5.7 GB | 26 s | 107 s |
| next run | 2 s, on a newer snapshot too (only the changed files are read) | 134 s without `--ignore-inode` (every file read again), 20 s with it |
| memory in the reader at the peak | 0.3 GB | 1.5 GB |
| needs nested virtualisation | no | for usable speed |
| owners, ACLs, attributes, hard links, holes | kept, checked after a restore with `--sparse` | visible through the mount; restore not compared |
| robustness | no failure | twice a disk could not be mounted again ("Broken pipe") |

**Recommendation: a small reader of our own** that mounts the disks with `ro,nosuid,nodev`. It is faster, needs
less memory and no nested virtualisation, and is still a virtual machine, so the host never mounts a guest's file
system. Attaching a snapshot disk read-only to a running virtual machine worked without a restart. It needs
activating the snapshot volume and passing its path, which only `root` may do: a further fixed operation of the
root helper. A snapshot that was not frozen still has an open journal; reading such a disk read-only is not tested.

### 9.3 Steam

`appmanifest_<id>.acf` holds the state ("fully installed"), the build number, the size on disk and per depot the
manifest number. It holds no checksum of any file. Steam keeps the depot manifests in `depotcache`, and they do.

Measured with SteamCMD and an anonymous sign-in (a free redistributable, 111 MB, 4 files): the manifest
`depotcache/<depot>_<manifest>.manifest` is readable without Steam (a short header per section, then Protocol
Buffers), lists every file with its size and SHA-1, names were not encrypted, and all four checksums matched the
files. So a proof **per file** is possible: a file whose checksum equals Steam's record is left out, a changed or
added file (a mod) is backed up. The record is a file in the guest, so the list says "according to Steam", not
"checked".

Not checked: the desktop client with a bought game (no account was used); it may write names encrypted
(`filenames_encrypted` in the manifest). If a game has no readable manifest, the fallback is: left out only when
Steam records it as fully installed **and** nothing points to a change (no file newer than Steam's last update,
the total size fits, no known mod folder); otherwise the whole game is backed up. Saved games, `compatdata` and
`userdata` are always backed up, also when the game is left out.

### 9.4 Still open

- Whether each location's speed is enough for the first run of a large `library`; it may take several nights
  and must be able to continue.
