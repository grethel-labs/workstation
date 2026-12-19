# Users from the Directory

Instead of local accounts with passwords in the configuration, a workstation can take its people from the
[Directory](https://github.com/grethel-labs/directory) (FreeIPA). The names are the same as the ones authentik
shows, so the sign-in gate (`X-Authentik-Username`) maps to the right session.

```json
"directory": {"realm": "IPA.HOME.ARPA", "server": "ipa01.ipa.home.arpa", "address": "10.96.0.10",
              "otp": {"ref": "file:/run/secrets/ws-main-otp"}},
"users": [{"name": "tgrethel", "directory": true, "console": true}]
```

- `users[].directory: true` replaces `password`. Local and Directory users can be mixed; a Directory user's
  browser session needs `browser.sign_in` (a Directory user has no local password for KasmVNC's own login).
- `directory.domain` defaults to the realm in lower case; the VM becomes `<name>.<domain>`
  (ipa-client-install needs a fully qualified name).
- `directory.address` is where the VM asks for the Directory's zone: a resolved drop-in sends only that zone
  there, everything else keeps using the normal resolver. The server name is also put in `/etc/hosts`.
- **Network:** the VM must reach the Directory server on 53, 88, 464, 389, 636 and 443 (UDP also 53, 88, 464).
  This service does not open them; the host firewall that fronts the Directory has to.

## Joining: one-time password, no admin password

The first apply runs `ipa-client-install --unattended --no-ntp --mkhomedir` with a **one-time password** for the
VM's host entry. Create it in the Directory with `ipa host-add <fqdn> --random` (or through the Directory's
panel / OpsTend's Directory account) and point `directory.otp` at a file or OpenBao reference. The password is
used once: after the VM is enrolled (`/etc/ipa/default.conf` exists) it is not read again, so the reference may
point to nothing afterwards. No admin password is ever part of the configuration. `ipa-join` only takes the
one-time password as an argument, so it is visible to local users for the seconds the join runs.

## A local user becomes the Directory user

When a configured Directory user also exists as a local account (same name), the guest turns it into the
Directory account: the user's sessions are ended, the local entry is removed (`userdel` without `-r`, so the home
stays), and everything the old uid/gid owned on every local file system (the volumes of
[volumes.md](volumes.md) included) is handed to the Directory uid/gid with `chown -h`/`chgrp -h`. A second search
must find nothing left or the apply fails. The result lists `from`/`to` per user. Not covered: POSIX ACL entries
that name the old numeric uid.

Removing a local user that is no longer in the configuration is not automatic; do it by hand (back up the home
first), so a typo in the list can never delete a person's files.

## Console, Sunshine, groups

Directory users get the machine-local groups (render, video, ssl-cert, input for console holders, the workspace
group) through `gpasswd`, because their account itself lives in the Directory. `console: true`, `console_users`
and `follow_console` work as before.
