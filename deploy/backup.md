# Scheduled backups on a machine that stays on

The timer needs a machine that is always on, keeps the configuration and the state directory, and reaches the
Proxmox API, the host channel, and port 22 of the workstation and of the backup reader from
`provisioning.source_network`. The Proxmox host itself can be that machine; then the steps below change the host,
and it must already have an address from which it reaches both VMs. What a run does:
[scheduled backups](../docs/backup.md#scheduled-backups).

## What the user can do

`ws-backup` has no shell, no password and no `sudo`. It gets a Proxmox user of its own and a helper key that is
limited to backups:

| Secret | What it allows |
| --- | --- |
| Proxmox API token `ws-backup@pve!timer` | look at the workstation, take and remove its snapshots; create and change the reader VM; use space on the two storages. It cannot stop or destroy the workstation, change, copy or remove its disks, or touch another VM. **It can roll a shut-down workstation back to an old snapshot** (see below) |
| host channel key | `facts` and the three `snap-*` verbs of `workstation-host`, nothing else |
| `provisioning.ssh_key` | **root inside the workstations** and the reader, through `wsadmin` |
| repository password and access | **read, write and delete all backups** |

The last two are what a backup is made of and cannot be narrowed here.

**Keep no old snapshots on the workstation.** Proxmox's `VM.Snapshot`, which a backup needs, also allows a rollback.
While the workstation runs that is refused (it would need `VM.PowerMgmt`), but whoever takes over this user could
turn a shut-down workstation back to a snapshot you made earlier, and everything newer would be gone from its disks.
The snapshots a backup takes are removed at the end of each run.

The roles below were tried on a Proxmox VE 9 lab host: a backup and a restore test run with them, and destroying,
stopping, tagging, cloning the workstation or detaching, resizing, moving, copying or deleting its disks is refused.

## Proxmox user and token (as root on the host)

One block per workstation VM ID (`WS`); `READER` is `backup_reader.vmid`, `BRIDGE` its bridge.

```sh
WS=100 READER=101 BRIDGE=vmbr0 DISKS=local-lvm IMAGES=local
pveum role add WsBackupSource  --privs "VM.Audit VM.Snapshot"
pveum role add WsBackupReader  --privs "VM.Audit VM.Allocate VM.PowerMgmt VM.Config.Disk VM.Config.CDROM \
  VM.Config.CPU VM.Config.Memory VM.Config.Network VM.Config.HWType VM.Config.Options VM.Config.Cloudinit"
pveum role add WsBackupStorage --privs "Datastore.AllocateSpace Datastore.Audit"
pveum role add WsBackupImage   --privs "Datastore.Audit"
pveum role add WsBackupNet     --privs "SDN.Use"
pveum role add WsBackupAudit   --privs "Sys.Audit"
pveum user add ws-backup@pve --comment "scheduled workstation backups"
pveum acl modify /vms/$WS --users ws-backup@pve --roles WsBackupSource
pveum acl modify /vms/$READER --users ws-backup@pve --roles WsBackupReader
pveum acl modify /storage/$DISKS --users ws-backup@pve --roles WsBackupStorage
pveum acl modify /storage/$IMAGES --users ws-backup@pve --roles WsBackupImage
pveum acl modify /sdn/zones/localnetwork/$BRIDGE --users ws-backup@pve --roles WsBackupNet
pveum acl modify / --users ws-backup@pve --roles WsBackupAudit --propagate 0   # how full the thin pool is
umask 077
pveum user token add ws-backup@pve timer --privsep 0 --output-format json \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["value"])' > /root/ws-backup-token
```

Proxmox drops the rights on a VM when that VM is destroyed: after rebuilding the workstation, run its `acl` line
again. The same holds for the reader VM: normally it stays (only its system disk is replaced for each run, and
`destroy` leaves it alone), but if someone deletes it, run the `acl` line for `/vms/$READER` again. Way back: `pveum user delete ws-backup@pve` (removes its token and rights), then `pveum role delete NAME`
for the six roles.

## The helper key

The host needs helper 0.5.0 or newer. **An older one ignores the limit**, so check it after adding the line to
`/root/.ssh/authorized_keys`:

```text
command="/usr/local/sbin/workstation-host --only facts,snap-attach,snap-detach,snap-recover",restrict ssh-ed25519 AAAA... ws-backup
```

```sh
ssh -i KEY root@HOST kiosk status    # must answer "this key may not run that"
```

## Install a release (as root)

The service runs a published release, not `main`: a merge does not reach these rights until you install it.
Every release is signed by the repository's release workflow. Download and check it (needs
[`sigstore`](https://pypi.org/project/sigstore/); this can be another machine, then compare the file's SHA-256
on the service host):

```sh
V=0.0.0   # the release you read the notes of
gh release download v$V --repo grethel-labs/workstation
sha256sum -c SHA256SUMS
python3 -m sigstore verify github workstation-$V.tar.gz --bundle workstation-$V.tar.gz.sigstore.json \
  --repository grethel-labs/workstation --ref refs/heads/main
```

Go on only when it says `OK`.

```sh
install -d /opt/workstation-releases
tar xzf workstation-$V.tar.gz -C /opt/workstation-releases    # stays owned by root
ln -sfn /opt/workstation-releases/workstation-$V /opt/workstation
```

To update, do the same with the new version while no run is active (`systemctl is-active ws-backup.service`);
pointing the link at the old folder goes back. The helper on the host comes from the same folder.

## Set up (as root)

```sh
adduser --system --group --no-create-home --shell /usr/sbin/nologin ws-backup
install -d -o root -g ws-backup -m 750 /etc/workstation-backup /etc/workstation-backup/secrets
install -o root -g ws-backup -m 640 workstation.json /etc/workstation-backup/config.json
# each secret into its own file, without showing it:
install -o ws-backup -g ws-backup -m 600 /dev/stdin /etc/workstation-backup/secrets/NAME
install -m 644 /opt/workstation/deploy/ws-backup.service /opt/workstation/deploy/ws-backup.timer /etc/systemd/system/
systemctl daemon-reload
```

Reference the secrets in the configuration as `file:/etc/workstation-backup/secrets/NAME` (the host channel key
and the token too: the process that releases a snapshot gets no environment variables). Set `proxmox.token_id`
to `ws-backup@pve!timer` and leave `host_display` out: the limited key may not ask about the kiosk.

Try it once by hand before the timer starts:

```sh
ws() { runuser -u ws-backup -- env XDG_STATE_HOME=/var/lib/workstation-backup /opt/workstation/bin/service "$@" \
       --config /etc/workstation-backup/config.json; }
install -d -o ws-backup -g ws-backup -m 700 /var/lib/workstation-backup
ws backup --create-repository     # once; says so when it exists
systemctl start ws-backup.service && journalctl -u ws-backup.service -n 20
ws health
systemctl enable --now ws-backup.timer
```

## Restore

This user cannot restore: putting data back changes the workstation's disks. Restore with your own
configuration and the token of the [host setup](../docs/operations/host-setup.md), with the timer stopped
(`systemctl stop ws-backup.timer`, start it again afterwards). If a restore was cut off, finish or undo it that
way before the timer runs again.

## Way back

```sh
systemctl disable --now ws-backup.timer
systemctl is-active ws-backup.service      # wait until it is not running
ws health                                  # no snapshot left behind
rm /etc/systemd/system/ws-backup.service /etc/systemd/system/ws-backup.timer
systemctl daemon-reload
deluser ws-backup
rm -r /etc/workstation-backup /var/lib/workstation-backup /opt/workstation /opt/workstation-releases
```

Then remove this user's line from `/root/.ssh/authorized_keys` on the host and its Proxmox user (above). The
repository and its points stay; its password must be kept elsewhere, or they cannot be read any more.
