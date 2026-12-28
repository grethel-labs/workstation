# Scheduled backups on a machine that stays on

The timer needs a machine that is always on, keeps the configuration and the state directory, and reaches the
Proxmox API, the host channel, and port 22 of the workstation and of the backup reader from
`provisioning.source_network`. The Proxmox host itself can be that machine; then the steps below change the host,
and it must already have an address from which it reaches both VMs. What a run does:
[scheduled backups](../docs/backup.md#scheduled-backups).

## What the user can do

`ws-backup` has no shell, no password and no `sudo`. It can do what its secrets allow, and that is not little:

| Secret | What it allows |
| --- | --- |
| Proxmox API token | the role `WorkstationService` ([host setup](../docs/operations/host-setup.md)): create, change, stop and destroy VMs |
| host channel key | every verb of `workstation-host`, nothing else on the host |
| `provisioning.ssh_key` | root inside the workstations and the reader, through `wsadmin` |
| repository password and access | read, write and delete all backups |

Whoever takes over this user can do all of that. Give it a token and keys of its own, so they can be revoked
without touching anything else.

## Set up (as root)

```sh
adduser --system --group --no-create-home --shell /usr/sbin/nologin ws-backup
git clone https://github.com/grethel-labs/workstation /opt/workstation   # stays owned by root
install -d -o root -g ws-backup -m 750 /etc/workstation-backup /etc/workstation-backup/secrets
install -o root -g ws-backup -m 640 workstation.json /etc/workstation-backup/config.json
# each secret into its own file, without showing it:
install -o ws-backup -g ws-backup -m 600 /dev/stdin /etc/workstation-backup/secrets/NAME
install -m 644 /opt/workstation/deploy/ws-backup.service /opt/workstation/deploy/ws-backup.timer /etc/systemd/system/
systemctl daemon-reload
```

Reference the secrets in the configuration as `file:/etc/workstation-backup/secrets/NAME` (the host channel key
and the token too: the process that releases a snapshot gets no environment variables).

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

To update, `git pull` in `/opt/workstation` while no run is active (`systemctl is-active ws-backup.service`).

## Way back

```sh
systemctl disable --now ws-backup.timer
systemctl is-active ws-backup.service      # wait until it is not running
ws health                                  # no snapshot left behind
rm /etc/systemd/system/ws-backup.service /etc/systemd/system/ws-backup.timer
systemctl daemon-reload
deluser ws-backup
rm -r /etc/workstation-backup /var/lib/workstation-backup /opt/workstation
```

Then remove this user's line from `/root/.ssh/authorized_keys` on the host and delete its API token. The
repository and its points stay; its password must be kept elsewhere, or they cannot be read any more.
