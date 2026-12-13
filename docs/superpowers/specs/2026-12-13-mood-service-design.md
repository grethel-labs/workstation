# Mood service: design

Date: 2026-12-13. Status: proposed. Owner decision needed: a new repository
`grethel-labs/mood` (not created; see *Open decisions*).

## Intent

"A mood service of its own, with an interface in the grethel-labs repositories, to
customise everything in the smart home live and visually." One place says what the
current mood is; every consumer (workstation rice, TV interface, WLED/ambilight, later
picture frames, Home Assistant scenes, OpsTend's web app) follows it, live.

## What exists already

- The owner's palette: 40 moods with stable ids, German/English labels, five semantic
  colours and a motion intensity, plus a bounded *custom* colour (TiChan42
  Infrastructure, `system_mood_palette`, ADR-027). Its rule stays: the palette says what
  a mood *means*; consumers map it themselves; no consumer flags in the palette.
- The workstation service (this repository, from 0.2.0) is the first consumer: a mood
  document in the guest, applied live to Xfce and the TV launcher, and
  `bin/service mood --set` as the push path.

## Interface (stable from now on)

### The mood document (`application/vnd.grethel.mood+json`, version 1)

```json
{
  "version": 1,
  "id": "ocean",
  "labels": {"en": "Ocean", "de": "Ozean"},
  "colors": {"background": "#0C151B", "primary": "#59B4CB", "accent": "#88D1E0",
             "highlight": "#D6F3F7", "foreground": "#EFFBFC"},
  "motion": {"intensity": 40},
  "revision": 17,
  "changed_at": "2026-12-13T10:00:00Z",
  "scope": "home"
}
```

- `id` is a palette id or `custom` (then `colors` are the user's, validated `#RRGGBB`).
- `revision` grows by one with every change in a scope; consumers ignore older revisions.
- Consumers must work with only `id`, `colors` and `motion`; other fields are optional.

### The service

| Call | Purpose |
| --- | --- |
| `GET /v1/palette` | the catalogue (ids, labels, colours, motion) |
| `GET /v1/scopes/{scope}/mood` | the current mood document of a scope (`home`, `living-room`, `ws-anna` …); `ETag` = revision |
| `PUT /v1/scopes/{scope}/mood` | set `{"id": "…"}` or `{"id": "custom", "colors": {…}}`; returns the new document |
| `GET /v1/scopes/{scope}/events` | Server-Sent Events: one `mood` event per change (the full document) |
| `GET /v1/scopes/{scope}/mood?wait=30&after=REV` | long poll for clients without SSE |

Scopes inherit: a room without its own mood follows `home`. Schedules (the owner's
time-of-day moods: dawn 5:00, morning 7:00, daytime 10:00, evening 18:00, night 22:00)
are rules in the service that PUT a mood; consumers never schedule.

**Security.** TLS always (certificate from the directory service or pinned). Reading
the mood: any device of the home network with a read token (a mood is not secret, but
the service is not public). Changing it: tokens per client, kept in OpenBao
(`opstend/apps/mood/clients/<name>`), and OpsTend's sign-in for people. No Internet
exposure.

### Consumers

| Consumer | Maps | Transport |
| --- | --- | --- |
| workstation guests (Xfce rice) | wallpaper, GTK accent, panel, terminal, rofi | SSE from the service; until it exists: `bin/service mood --set` writes the document over SSH |
| TV launcher (tv-home) | CSS variables, wallpaper | reads the guest's mood file every 3 s |
| Ambilight / WLED | idle colour = `primary`, brightness from `motion.intensity` | the TV guest's HyperHDR, or the service's WLED adapter for strips without a TV |
| Home Assistant | scene per mood | HA's REST integration polling `GET …/mood` (or MQTT bridge, later) |
| OpsTend | shows and sets the mood of the home | OpsTend's web app calls the service; the service is an OpsTend application (container) with a health check |

### In OpsTend

The service runs as an OpsTend application (own container, as the owner decided for
services on 2026-12-06), with its tokens in OpenBao and its state (current mood per
scope, schedules, revision) in a small SQLite file that OpsTend backs up. OpsTend's web
app gets a "Mood" tile that reads the palette and PUTs a mood. OpsTend's MCP server can
expose `set_mood` so Zorec can change it on request.

## Implementation outline (after the owner's OK)

1. Repository `grethel-labs/mood`: Python standard library HTTP server (like the other
   grethel-labs services), `bin/service` contract (validate, plan, apply, status,
   health), palette as data, SSE, schedules, tests.
2. Workstation: `mood.source: {"url": …, "token": ref}` in the guest — a user service
   that follows the SSE stream and calls the existing `mood.py apply` (the document
   format is already the one above).
3. OpsTend integration: application definition, tile, MCP tool.
4. WLED adapter for strips without a TV (scenes per mood, all-off), following the
   owner's WLED ownership rules (one realtime sender per controller).

## Open decisions for the owner

1. Create the public repository `grethel-labs/mood` (name?), released like the others.
2. Which scopes exist (rooms) and who may change the mood (everyone at home, or only
   signed-in people).
3. Whether the owner's 40 mood photos (Unsplash licence, 51 MB) go into the service as
   wallpapers or stay generated.
