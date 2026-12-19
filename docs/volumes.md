# Data volumes: persistent /home and a shared /workspace

A workstation can keep its users' files and its projects on **their own Proxmox disks**, apart from the
system disk. They survive `bin/service destroy` and a rebuild of the VM.

```json
"volumes":   {"home": {"size_gib": 200}, "workspace": {"size_gib": 100}},
"workspace": {"group": "workspace",
              "projects": [{"url": "https://github.com/grethel-labs/workstation", "path": "workstation"}]}
```

- `volumes.home` mounts on `/home`, `volumes.workspace` on `/workspace`. Either may be left out
  (then that directory stays on the system disk). Sizes are in GiB, at least 2.
- `workspace.group` (default `workspace`): every configured user and `wsadmin` is a member.
  `/workspace` is setgid and has default ACLs, so whatever one person creates, the others in the group
  can change. Git repositories get `core.sharedRepository=group`; `/workspace/*` is a system-wide
  `safe.directory`, so git does not refuse a repository another user cloned.
- `workspace.projects`: `{url, path}`. Only `https://` URLs without credentials; `path` is relative to
  `/workspace` (at most four parts, none starting with a dot). A project that is already there is left alone
  (the service never pulls or resets); a failed clone is reported per project and does not stop the apply.

The members of the workspace group trust each other: a git hook or configuration inside a shared project
runs with the rights of whoever uses git there, and `/workspace/*` is exempt from git's ownership check
on purpose. Put people in the group who may edit each other's code.

## How the volumes survive

| | |
|---|---|
| disks | `scsi1` (home) and `scsi2` (workspace), found in the guest by their disk serial (`WSHOME`, `WSWORKSPACE`), not by device name |
| file system | ext4 with the labels `ws-home` / `ws-workspace`, mounted through `/etc/fstab` with `nofail` |
| formatting | only a disk with no file system at all; a disk with anything else is refused, never touched |
| `destroy --yes` | stops the VM, hands the disks to a config-only **holder VM** (`vmid + 100000`, tag `workstation-data`, named `<name>-data`; it has no CPU or RAM use and is never started), then destroys the VM. A rename of the volumes, no copy |
| `destroy --yes --delete-volumes` | the only way the service deletes volumes: the VM and the holder with its disks |
| `apply` of a missing VM | creates the VM, takes the volumes back from the holder (`kept from before` in the plan), starts it |
| growing | raise `size_gib`; the plan shows `grow the home volume`, the disk is enlarged online and the file system with it. Volumes are never shrunk (the plan reports it) |
| users | a user whose home already exists on the volume gets that home's uid and gid again, whatever the order of `users` |
| SSH | the service user's home (`wsadmin`) is copied onto a reattached volume, so the service keeps its access |

A holder VM that does not carry the tag, or a holder that already holds a disk in the slot, stops the plan
(or the destroy) with a message instead of guessing.

## First time on a workstation that has data

When a volume is new and the directory on the system disk holds data, the guest stops the sessions of the
users, copies it with `rsync -aHAX --numeric-ids`, **verifies** the copy with a second rsync that must report no
difference, and only then mounts the volume over the directory. The old copy stays on the system disk below the
mount point; look at it with `sudo mount --bind / /mnt && ls /mnt/home`, and delete it yourself once the volume
is confirmed. The result of each apply reports `migrated` / `reattached` per volume; `health` reports a volume
that is not mounted.

## Private repositories

Not implemented, on purpose: the VM holds no token. The way to get there, when you decide on it: a read-only
**deploy key per repository** (GitHub: Settings → Deploy keys), kept in OpenBao and written by the service
to `/etc/workstation/keys/` (mode 0640, group `workspace`), plus an `ssh://`/`git@` URL form in
`workspace.projects`. Until then clone private repositories by hand with your own credentials; they land in
the same shared `/workspace`.

## Open for the managed part

Quotas, backups and an OpsTend view are [workstation#12](https://github.com/grethel-labs/workstation/issues/12).
The disks are ordinary Proxmox disks with backups on, so `vzdump` of the VM includes them while attached; the
holder VM (tag `workstation-data`) is what a backup job for detached volumes would select.
