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
* Policies are machine-wide: every user of the workstation sees the same managed bookmarks.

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
