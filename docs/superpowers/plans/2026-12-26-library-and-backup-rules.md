# Plan: library disk and backup rules (phases 0 and 1)

Spec: [storage and backup design](../specs/2026-12-26-storage-and-backup-design.md). Refs #12. Tests first; no backup is written yet.
Two pull requests: **PR 1** = A, B1, B2. **PR 2** = B3, B4, B5 (on top of PR 1).

## A: measurement (results go to section 9 of the spec)
- Two throwaway VMs made with `qm` (desktop with plain VGA, no virgl/venus; reader VM with nested virtualisation). Nothing on the host changes.
- Freeze: `qm snapshot` without RAM, at least 10 runs under load; gap seen by a heartbeat in the guest; kill the call mid-way, check thaw and session.
- Reading: (a) libguestfs inside the reader VM, (b) the reader mounts the read-only snapshot disks itself. Compare speed, memory, restic second run, owners, ACLs, xattrs, hard links, holes.
- Steam: `appmanifest_*.acf` from public documentation and made-up files; no account.

## B1: third disk `library`
- `workstation/config.py` VOLUMES (scsi3, WSLIBRARY), `guest/volumes.py`, `config/schema.json`, example, `docs/volumes.md`.
- `guest/provision.py`: `setup_library` gives `/library/<user>` to the person, `/library/shared` to the workspace group; `kept_ids` also reads `/library/<user>`.
- Tests: `tests/test_volumes.py`; a configuration without `library` gives an empty plan and the same guest steps.

## B2: programs point there (new `guest/library.py`, pure rules + setup)
- Per person, only with the disk and only when the program's default folder is missing or empty: Hugging Face (`HF_HUB_CACHE`), Ollama (`OLLAMA_MODELS`), Podman (`storage.conf` graphroot). Otherwise it stays and the apply result says so.
- Steam: create `/library/<user>/SteamLibrary`; register it only if `libraryfolders.vdf` can be changed safely (decided by A), else tell the person.

## B3: stock-take (`guest/stocktake.py` rules, `guest/proofs.py` evidence)
- Rule order of spec 5.2; proofs for Hugging Face, Ollama, Flatpak, container images, Minecraft; Steam only as far as A carries. Source unreachable or check fails: backed up.
- Only checksums and names of public models/mods leave the guest, only for files their source's own records name. Checksum cache under `/var/lib/workstation`.

## B4: saved games
- `scripts/ludusavi.py` turns the manifest pinned by commit and SHA-256 into `guest/data/ludusavi-paths.json.gz` (paths only, about 250 to 500 KB instead of 17 MB), with MIT notice. Own additions: Prism, Steam `compatdata`, `userdata`.

## B5: `bin/service backup --dry-run`
- `workstation/{cli,config,guest}.py`, `backup.exclude`/`backup.always`; without `--dry-run` exit 3 as today. Text and JSON; file names only for folders above 5 GB.
- Runs `provision.py stocktake` with nice/ionice and a time limit; walks with directory descriptors, no symlinks, no other file systems; size limits on every file it parses.

## Test way
`python3 -m unittest discover -s tests`; live on the throwaway VM: apply with `library` (needs virgl), dry-run with self-made files among loadable ones.
