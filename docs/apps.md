# Apps and per-app setup

`workstations[].apps` installs applications and runs setup for them, in the order of the list.
It builds on the `bundles` (which stay as they are) and is meant for everything a bundle does not cover.

```json
"apps": [
  {"id": "google-chrome", "options": {"toplevel_name": "Grethel", "bookmarks": [
      {"name": "GitHub", "url": "https://github.com"},
      {"name": "OpsTend Apps", "source": "opstend-apps"},
      {"name": "Team", "children": [{"name": "Wiki", "url": "https://wiki.example.org/"}]}]}},
  {"id": "discord"},
  {"id": "vscode"},
  {"id": "minecraft", "users": ["tgrethel"], "options": {"memory_mib": 8192}},
  {"id": "my-tool", "apt": ["htop"], "setup": [
      {"run": ["/usr/local/bin/prepare"], "as": "root"},
      {"run": ["git", "config", "--global", "init.defaultBranch", "main"], "as": "user", "when": "change"}]}
]
```

## Entries

| Key | Meaning |
| --- | --- |
| `id` | A catalog app (`google-chrome`, `discord`, `vscode`, `minecraft`) or a name of your own. Unique per workstation. |
| `users` | Users the per-user steps and per-user files are made for. Default: all users of the workstation. |
| `options` | Only for catalog apps that have options (below). |
| `setup` | Extra steps, run after the app's own. |
| `apt`, `apt_repo`, `flatpak`, `deb` | Custom apps only: Ubuntu packages, an apt repository (key pinned by SHA-256), Flathub ids, a `.deb` (SHA-256). Catalog apps bring their own. |

Everything is validated when the configuration is read (`validate`, `plan`) and again in the guest before
anything runs. Unknown keys, URLs that are not https, downloads without a checksum, and shell strings as steps are refused.

## Steps

A step is `{"run": [argv...], "as": "root"|"user", "when": "change"|"always", "timeout": seconds}`.
`run` is an argument list, never a shell string (use `["sh", "-c", "..."]` yourself if you need a shell).
`as: user` runs once for each user of the app, with `HOME` set, in that user's home. Every step sees `WS_APP`
and `WS_USER` (and `WS_USERS` as root).

* **Order:** all installs first (one `apt-get update`, one apt call, one Flatpak call), then for each app in
  list order its hook (see Chrome, Minecraft) and then its steps in order. A failing step stops the apply and
  names app, step and the log.
* **Idempotent:** `when: change` (default) runs again only when the app's definition (packages, steps, users,
  options) changed since the last success; `when: always` runs on every apply. The state is
  `/var/lib/workstation/apps/<id>.sha256`.
* **Logs:** `/var/log/workstation/apps/<id>.log` (command, exit code, the end of the output).

## Why Flatpak apps did not start in a browser session

Flatpak needs the user's runtime directory (`/run/user/UID`) and a session bus. A KasmVNC session has no
login session behind it, so the directory did not exist and VS Code, Discord and Prism failed at once. Now each
browser user is "lingering" (`loginctl enable-linger`) and the session script exports `XDG_RUNTIME_DIR`.

## Google Chrome

Installed from Google's apt repository (key pinned by checksum). It runs in a KasmVNC session on the Venus GPU
without extra flags (tested: sandbox on, OpenGL 4.6, hardware rasterization). The `First Run` file is created in
each user's profile so Chrome does not open its terms dialog first, and Chrome becomes the default browser.

Settings are Chrome policies in `/etc/opt/chrome/policies/managed/workstation.json`, written from `options`:

* `bookmarks`: items `{name, url}`, folders `{name, children: [...]}` (up to 5 levels), and dynamic folders
  `{name, source: "<list>"}`. `toplevel_name` names the single folder Chrome shows for managed bookmarks on
  the bookmark bar (Chrome allows one). The bookmark bar is switched on.
* `policies`: further Chrome policies (name: value), e.g. `{"BrowserSignin": 0}`.
* `bookmarks` are machine-wide (Chrome policy): every user of the workstation sees them. Put only what is for
  everyone there. Per-person and per-group folders are `sets`, below.

### Bitwarden extension (password manager)

`options.bitwarden_server` (an https URL, for example the Vaultwarden of OpsTend) installs the Bitwarden browser
extension in every user's Chrome by policy (`ExtensionInstallForcelist`, update URL of the Chrome Web Store) and sets
its managed storage to that server (`3rdparty.extensions.<id>.environment.base`), so people only sign in (with
single sign-on, when the server uses it). Other extensions and policies you set stay. Without the option
nothing is installed. The apps for iPhone, Mac, Windows and Android take the same server address by hand.

```json
"options": {"bitwarden_server": "https://vault.example.org"}
```

#### Unlocking the vault after the single sign-on (optional, off by default)

Vaultwarden with single sign-on still asks for a master password after every login. Per user you can choose
`"vault_unlock": "auto"` (default `"off"`). The workstation then makes a random master password for that user and
keeps it in OpenBao at `opstend/apps/workstation/<ws>/<user>#vault` (or the `vault_password` reference you give,
which must be an OpenBao reference). It needs the `openbao` section and the Bitwarden option. The password never
goes to the guest.

Show it once, to set it as the master password in the web vault at the first sign-in (the person does this):

```
bin/service vault-password --only WS --user NAME
```

It prints the password on stdout (not with `--format json`) and a note on stderr.

Making the password needs to write into OpenBao, which the normal read role of the service must not do. Switch on the
write permission in the app access of OpsTend (off by default); OpsTend then issues a second AppRole, the writer,
which can only create and update below `apps/workstation/` and never delete. Put it into the configuration; only
`vault-password` uses it:

```json
"openbao": {"url": "https://...", "tls_fingerprint": "...", "approle": {"role_id": {...}, "secret_id": {...}},
  "writer": {"approle": {"role_id": {"ref": "file:/etc/ws/writer-role"}, "secret_id": {"ref": "file:/etc/ws/writer-secret"}}}}
```

Without the writer, `vault-password` says so instead of a bare 403. Showing a password that already exists needs only
the read role.

**Risk, read before you switch it on.** Whoever can read the OpenBao entry, or the user's Chrome profile on the VM
disk, can open that vault. Then only the authentik sign-in (with a second factor) protects it. Use it only for people
for whom that is acceptable and leave it off for the others.

**The extension timeout is not set by the workstation.** The Bitwarden extension has no managed setting for the vault
timeout, and Chrome does not allow writing into the storage of a policy-installed extension from outside. So the
person sets "Vault timeout: Never" in the extension once, by hand. For the phones and computers of the same people:
the Bitwarden apps unlock with Face ID, Touch ID or Windows Hello, so the master password is not typed there either.

Follow-up (not built): an OpsTend action with a `secret` output field that shows the password once, without the CLI.

### Bookmark sets per person or group

`options.sets` are folders for some people only. Each set is `{name, title?, bookmarks, users?, groups?}`;
`users` are users of this workstation, `groups` are group names (a Directory group, or any group of the guest).
Group members come from the guest's own groups plus the explicit `options.groups` map (`{"crew": ["anna", "ben"]}`).

```json
"options": {"toplevel_name": "Grethel", "bookmarks": [{"name": "OpsTend", "url": "https://opstend.example"}],
  "groups": {"potabo": ["tgrethel"]},
  "sets": [{"name": "potabo", "title": "Potabo", "users": ["tgrethel"], "bookmarks": [
    {"name": "Wiki", "url": "https://wiki.potabo.de/"}]}]}
```

A set is not a policy: it is written as an ordinary folder on the bookmark bar into each member's Chrome profile
(`~/.config/google-chrome/Default/Bookmarks`), so the user can see it, use it and sync it. The folder is marked
(`meta_info.ws_set`); an update replaces only marked folders, the user's own bookmarks stay, and a removed set
takes its folder away again. The file is written only while the user's Chrome is closed (a running Chrome
would overwrite it on exit): an open Chrome is reported as `pending` and the next `apply` or `bookmarks`
refresh writes it. Dynamic folders (`source`) work inside sets too.

### Refreshing "OpsTend Apps" from a timer

`deploy/ws-bookmarks.service` and `deploy/ws-bookmarks.timer` run `bin/service bookmarks` every 15 minutes
(systemd user units; copy to `~/.config/systemd/user/`, adjust the paths, `systemctl --user enable --now ws-bookmarks.timer`).

### Bookmarks and tabs on the other devices

* **Floccus** (browser extension for Chrome, Firefox, Edge, Brave; the apps for iPhone/iPadOS are in Floccus's
  own project) syncs bookmark folders over a self-hosted WebDAV (for example Nextcloud) or a Git repository, without a Google
  account. Put the Floccus extension on the workstation (a `ExtensionInstallForcelist` policy or by hand), create
  an account with your server and the folder to sync. Marked set folders are ordinary bookmarks, so Floccus carries them to the
  Mac, iPhone and Windows too. Floccus syncs bookmarks, not open tabs.
* **Tab groups** are synced by Chrome only through a Google account (Chrome sync). This is the one option for them
  and it is not self-hosted: sign in to Chrome on each device and switch on "Tab groups" in sync settings. Without it,
  tab groups stay on the device.

### Dynamic folder from OpsTend

A `source` folder is filled with a list pushed from the host. The list `opstend-apps` is read from OpsTend
(its live, http-published web apps) by the host that runs this service, with an account in the top-level
`bookmark_sources`; no credential enters a guest and the certificate is pinned:

```json
"bookmark_sources": {"opstend-apps": {"kind": "opstend-publications", "url": "https://opstend.example:8443",
  "tls_fingerprint": "AA:BB:...", "username": "reader", "password": {"ref": "file:/etc/workstation/opstend.pw"}}}
```

`apply` fills the folder once; `./bin/service bookmarks --config CFG [--only NAME]` refreshes it (run it from a
timer, e.g. every 15 minutes). The guest keeps the last list, validates it (http/https links only) and rewrites
the policy; Chrome applies a changed policy file without restart.

## Minecraft

Prism Launcher (Flathub). The Flatpak cannot see the guest's Java, so Prism downloads the Java each game version
needs (`AutomaticJavaDownload`); `options.memory_mib` (default 6144) is Prism's default maximum memory per
instance, each instance may override it. Fabric, Quilt and NeoForge are installed from Prism per instance.
Starting the game needs a Microsoft account with Minecraft: sign in once in Prism (Accounts, device code).

### Minecraft instances

`options.instances` creates Prism instances (once; an existing instance keeps its own settings, only missing
files are added):

```json
{"id": "minecraft", "users": ["tgrethel"], "options": {"memory_mib": 8192, "instances": [
  {"name": "EternityCraft", "minecraft": "26.4", "loader": "fabric", "loader_version": "0.20.1",
   "server": "eternitycraft.de", "memory_mib": 8192,
   "mods": [{"url": "https://cdn.modrinth.com/.../fabric-api.jar", "sha256": "..."},
            {"path": "/usr/local/share/workstation/files/club.jar", "sha256": "..."}],
   "shaderpacks": [{"url": "https://cdn.modrinth.com/.../Pack.zip", "sha256": "..."}],
   "shader": "Pack.zip"}]}}
```

Mods and shader packs always carry a SHA-256 and come from an https `url` or a `path` under
`/usr/local/share/workstation/files/` (for files without a stable link). `server` makes the game join on start.
`shader` is written to Iris' settings. Prism installs the game, Java and the loader at the first start.

## Dock and app store

Each app can put a launcher into the bottom dock of the Xfce panel (`dock`: the catalog sets it for Chrome,
VS Code, Discord, Prism and the store; `"dock": false` turns it off, `"dock": "x.desktop"` sets another).
`app-store` installs GNOME Software with the Flathub source, so users can install Flathub apps themselves.
