# Deployment

No playbooks or images are supplied. `bin/service apply` creates the workstation VMs from an
Ubuntu cloud image you import into Proxmox; the host needs a one-time
[host setup](../docs/operations/host-setup.md).

`ws-backup.service` and `ws-backup.timer` make the scheduled backups ([setup](backup.md)).
