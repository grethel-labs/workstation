# Closing targets to the desktop users

A desktop user of a workstation can by default open every address the workstation can reach, including the
management interfaces of the host and of other services in its networks. `egress.blocked` names what they may
not open. Without it nothing going out is limited.

```json
"egress": {
  "blocked": [
    {"to": "192.0.2.1", "ports": [22, 8006]},
    {"to": "198.51.100.0/24", "ports": [8200, 8443]},
    {"to": "2001:db8:1::/64"}
  ]
},
"users": [{"name": "admin", "full_egress": true, "password": {"ref": "env:ADMIN_PASSWORD"}}]
```

- `to` is an IPv4 or IPv6 address or network. Names are not accepted: what a name points to can change.
- With `ports` those TCP and UDP ports are closed; without, the target is closed altogether, ping included.
- Everyone in `users` is limited except those with `full_egress: true`. The service account and the system's own
  services are not limited, so `apply`, backups and updates work as before.

## What it covers

The rule is in the workstation's firewall and goes by the user a connection belongs to. So it holds for the
desktop at the screen, in the browser and over Moonlight, for a terminal in any of them, for SSH sessions and
their port forwards, and for the person's containers. Answers to connections that come in are not touched:
someone reaches their desktop from a blocked network as before.

## What it does not cover

- **A user with administrator rights** (`sudo`, or groups like `docker` or `lxd`) can lift it. The service gives
  nobody such rights; `health` names a limited user who has them.
- A machine the user may reach can pass traffic on to one they may not.
- A system service that connects somewhere because a user asked it to (a print server, for example).
- Connections that are already open when `apply` adds a target stay open until they end.

`apply` writes the rule; `health` says when it is missing or differs from what was applied.

## Choosing the list

Name the management ports, not whole networks: the address of the host with its web interface and SSH, the
secret store, the management tool. Leave what people use (media server, printers, the internet) unnamed.
