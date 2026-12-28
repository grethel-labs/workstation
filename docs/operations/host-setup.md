# Preparing a Proxmox VE host

`bin/service` reaches the Proxmox host over two channels:

1. **The Proxmox API**, with an API token, for everything a token may do: create, start,
   stop and destroy VMs, cloud-init and the import of the cloud image.
2. **The host channel**: SSH as root with one dedicated key that may run only
   `/usr/local/sbin/workstation-host`. Proxmox lets only `root@pam` set the QEMU
   arguments that turn on Venus (Vulkan) and attach a hookscript, and the host kiosk
   needs packages and a system service. The helper does exactly these things.

Without a host channel only the `virgl` profile works and there is no kiosk.

## 1. Install the helper (once, as root on the host)

```sh
install -d /usr/local/lib/workstation-host/kiosk
install -m 755 host/workstation-host host/workstation-gpu-guard /usr/local/lib/workstation-host/
install -m 644 host/kiosk/workstation-kiosk.service /usr/local/lib/workstation-host/kiosk/
install -m 755 host/kiosk/kiosk-launch host/kiosk/kiosk-session /usr/local/lib/workstation-host/kiosk/
ln -sf /usr/local/lib/workstation-host/workstation-host /usr/local/sbin/workstation-host
```

Update it the same way after pulling a new version; `plan` then reports the host as
unprepared and `apply` runs `prepare` again.

## 2. Allow one key to run only the helper

Create a key pair for the host channel where `bin/service` runs (`ssh-keygen -t ed25519
-N '' -f workstation-host-key`) and add this line to `/root/.ssh/authorized_keys` on the
host:

```text
command="/usr/local/sbin/workstation-host",restrict ssh-ed25519 AAAA... workstation-host
```

`restrict` turns off port, agent and X11 forwarding and the TTY. The helper reads the
requested verb from `SSH_ORIGINAL_COMMAND`, accepts only its fixed verbs, checks every
argument and writes each call to the journal (`journalctl -t workstation-host`). Any
other command is refused with exit code 2.

From helper 0.5.0 a key can be limited to some verbs with `workstation-host --only VERB,VERB` as its forced
command; [scheduled backups](../../deploy/backup.md#the-helper-key) use that.

For backups (helper 0.4.0) it has three more verbs; they take numbers and a snapshot name, never a path:

| Verb | Does |
| --- | --- |
| `snap-attach VMID READER SNAPSHOT` | activates the data disks (serial `ws-home`, `ws-workspace`, `ws-library`) of the snapshot and attaches them read-only to the reader VM. Only for a VM tagged `workstation` (not `ws-restoring`), a reader tagged `ws-reader` that holds no other disk, a finished snapshot `ws-backup-…` made by the run that made that reader, on LVM-thin |
| `snap-detach READER` | takes every snapshot disk from the reader and deactivates it; refused while the reader runs (Proxmox would unplug a mounted disk) |
| `snap-recover VMID` | releases a workstation that a backup snapshot left locked: unlock, resume, thaw, remove the half-made snapshot. Only for its own snapshot names and only when no snapshot task runs. It names volumes the removal left behind |

Updating from 0.3.x only replaces the helper's file; `prepare` is not run again for it. Backups need 0.4.3 or newer:
older ones do not find the data disks and refuse (`holds no data disk`).

**Cluster note:** on Proxmox VE `/root/.ssh/authorized_keys` is a link to
`/etc/pve/priv/authorized_keys`, which every node of a cluster shares. The key is
accepted by every node, and each node runs its own copy of the helper. Install the
helper on every node, or the key is refused there with "command not found".

Put the private key where `bin/service` can read it and reference it as
`proxmox.host_channel.key` (`file:` or `env:`); put the host's key line from
`ssh-keyscan -t ed25519 HOST` into `proxmox.host_channel.known_host`.

Check the channel:

```sh
ssh -i workstation-host-key root@HOST facts
```

It prints JSON with the render node, GTT memory, connectors and installed packages.

## 3. What `prepare` changes on the host

`apply` runs `prepare` when `facts` reports `"prepared": false`. It:

- installs `virgl-server`, `mesa-vulkan-drivers`, `cage`, `seatd`, `libopengl0`,
  `libva-drm2`, `libva-x11-2`, `libva-wayland2`, `mesa-va-drivers`, `squashfs-tools`,
  `virt-viewer`, `gstreamer1.0-alsa`, `gstreamer1.0-plugins-base` and `-plugins-good` (the last four show a VM
  directly on the host display, with its sound);
- downloads Moonlight 6.2.0 (AppImage, SHA-256 checked before use) and unpacks it to
  `/opt/workstation/moonlight-6.2.0` without running it;
- creates the system user `ws-kiosk` (groups `video`, `render`, `input`, `audio`) and
  enables `seatd` (Debian's `seatd` gives seat access to group `video`);
- adds the content type `snippets` to storage `local` and copies the GPU guard
  hookscript to `/var/lib/vz/snippets/workstation-gpu-guard`;
- installs `workstation-kiosk.service` (not enabled until a `host_display` is
  configured) and writes `/etc/workstation/prepared.json`.

## 4. API token

Create a role and a token for the service user:

```sh
pveum role add WorkstationService --privs "VM.Allocate VM.Config.CDROM VM.Config.CPU \
  VM.Config.Cloudinit VM.Config.Disk VM.Config.HWType VM.Config.Memory VM.Config.Network \
  VM.Config.Options VM.PowerMgmt VM.Audit Datastore.AllocateSpace Datastore.AllocateTemplate \
  Datastore.Audit SDN.Use Sys.Audit VM.Snapshot"
pveum user add workstation@pve --comment "workstation service"
pveum acl modify / --users workstation@pve --roles WorkstationService
umask 077
pveum user token add workstation@pve service --privsep 0 --output-format json \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["value"])' > /root/workstation-pve-token
```

`VM.Snapshot` is only for backups (snapshot and its removal; no rollback). An existing role gets it with
`pveum role modify WorkstationService --append --privs VM.Snapshot`.

`VM.Config.Network` lets the token set the VM's interfaces; `SDN.Use` lets it attach them to
a bridge (Proxmox VE 8 and later check it per bridge and VLAN, below `/sdn/zones/localnetwork`;
the ACL on `/` covers that). Every bridge named in `interfaces` (or `defaults.bridge`) must
exist on the node, and an interface with a `vlan` tag needs a VLAN-aware bridge
(`bridge-vlan-aware yes` in `/etc/network/interfaces`). The service does not create bridges.

The last command writes the token secret to a file instead of the screen (Proxmox shows it
only once).

Keep the token secret in a secret store and reference it as `proxmox.token_secret`.
Give the certificate's SHA-256 fingerprint (`proxmox.tls_fingerprint`) or the CA file
(`proxmox.tls_ca`); certificate verification cannot be switched off.

The VM's disk is imported from a cloud image in an `import` content storage, for example
`local:import/resolute-server-cloudimg-amd64.qcow2` (Ubuntu 26.04). Ubuntu's `.img` cloud
image is qcow2; place it under that name:

```sh
install -m 644 resolute-server-cloudimg-amd64.img /var/lib/vz/import/resolute-server-cloudimg-amd64.qcow2
pvesm list local --content import
```

This token and these privileges were used in the lab to create, start and destroy a
workstation ([acceptance run](acceptance.md)).
