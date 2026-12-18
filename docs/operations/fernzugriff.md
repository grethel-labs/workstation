# Fernzugriff: flüssiger Desktop von außen

Stand: 2026-12-18. Gemessen auf einer Test-VM (4 Kerne, Venus-GPU, KasmVNC 1.5.2). Die Strecke
Heimnetz → VPS → Tunnel → Labor wurde nicht Ende-zu-Ende gemessen (siehe „Nicht getestet“).

## Warum der Browser ruckelte

Der KasmVNC-Client steht ab Werk auf **24 Bilder pro Sekunde** und auf dem Voreinstellungsmodus „2“
(Videobereiche auf 960×540 verkleinert, JPEG/WebP-Einzelbilder). Der Server (`-FrameRate 60`)
war es nicht: er schickt nur, was der Client verlangt. Dazu kam: Ohne FFmpeg-Bibliotheken im Gast
kann KasmVNC keinen H.264-Videostrom senden; auf einer schwachen Leitung schrumpft die
Bildrate dann auf wenige Bilder (gemessen: 4 fps bei 6 Mbit/s).

## Was jetzt eingestellt ist (`browser.quality`)

```json
"browser": { "enabled": true, "allowed_networks": ["10.94.0.0/24"], "quality": "wan" }
```

| Wert | gedacht für | Bilder/s | H.264-Qualitätswert | Datenrate (gemessen) |
| --- | --- | --- | --- | --- |
| `lan` | Heimnetz/Labor, Kabel oder gutes WLAN | 60 | 20 | 4,2 Mbit/s |
| `wan` (Standard) | Internet von zu Hause | 30 | 20 | 3,1–3,6 Mbit/s |
| `mobile` | Mobilfunk, schwaches WLAN, Hotel | 30 | 15 | 1,8–1,9 Mbit/s |
| `off` | KasmVNC-Werte unverändert | 24 | – | – |

`apply` installiert die FFmpeg-Bibliotheken (`libavcodec62` …), die KasmVNC zum H.264-Senden
lädt, und liefert die Seite des Clients mit diesen Voreinstellungen aus
(`/etc/workstation/kasm-www`, eine Kopie der KasmVNC-Seite mit einem kleinen Skript). Das Skript
setzt die Werte **einmal pro Profil und Browser**; was jemand danach im Client ändert
(Zahnrad → Stream Quality), bleibt erhalten. Wechselt man das Profil, setzt der Browser die Werte
beim nächsten Laden einmal neu. Der Client nimmt H.264 über WebCodecs; die Dekodierung läuft in
der Hardware von Mac, iPhone und iPad.

## Messung (Test-VM, Playwright/Chromium, 1600×900, drehende Zahnräder, 15–20 s)

Netz nachgebildet im Gast mit `tc netem`: „WAN“ = 40 ms ± 15 ms, 0,3 % Verlust, 15 Mbit/s;
„schwach“ = 60 ms ± 25 ms, 1 % Verlust, 6 Mbit/s. „Aktualisierungen/s“ sind gezeichnete
Bildänderungen im Browser, „p95“ der Abstand zwischen ihnen.

| Strecke | Einstellung | Aktualisierungen/s | p95-Abstand | Datenrate |
| --- | --- | --- | --- | --- |
| LAN | vorher (Werkseinstellung) | 24,4 | 50 ms | 5,3 Mbit/s |
| LAN | `lan` | 59,9 | 18 ms | 4,2 Mbit/s |
| WAN 15 Mbit/s | vorher | 23,8 | 67 ms | 5,3 Mbit/s |
| WAN 15 Mbit/s | `wan` | 28,1 | 67 ms | 3,6 Mbit/s |
| schwach 6 Mbit/s | vorher | **4,1** | **505 ms** | 2,1 Mbit/s |
| schwach 6 Mbit/s | `wan` | 9,5 | 227 ms | 2,4 Mbit/s |
| schwach 6 Mbit/s | `mobile` | **26,5** | 97 ms | 1,9 Mbit/s |

Weitere Beobachtungen: Die Voreinstellungen „3“ und „4“ des Clients (60 fps) laufen im LAN
(44 fps bei 11 Mbit/s), brechen aber auf 15 Mbit/s zusammen („4“ zeigte nichts mehr). Ein
H.264-Strom mit 60 fps kam auf der nachgebildeten WAN-Strecke nicht zuverlässig an; deshalb sind
60 fps nur im Profil `lan`.
Strecke VPS → Labor durch den Tunnel: 26 ms RTT, kaum Schwankung (5 Pings). Das Labor zur
öffentlichen Adresse des VPS schwankte stärker (25–81 ms).

## Besserer Client als der Browser

Reihenfolge für Sie (Mac, iPhone, iPad): **Moonlight** für Spiele und Video, der Browser für
alles andere. RDP ist unten bewertet, aber nicht eingebaut.

### Moonlight zur Sunshine-Konsole

- **Konsole wechselt mit der Person (`console_users`, `follow_console`):** Statt eines festen
  Konsolenbenutzers dürfen mehrere Benutzer die Konsole halten, einer zur Zeit:
  `"console_users": ["tgrethel"]` (der `console: true`-Benutzer bleibt der Start). Von Hand:
  `bin/service console --config … --set tgrethel` (beendet die bisherige Konsolensitzung; Browser-Sitzungen
  laufen weiter; die Kopplung mit Moonlight bleibt, Sunshines Zustand liegt gemeinsam in
  `/var/lib/workstation/sunshine`). Mit `"follow_console": true` zeigt Moonlight pro Benutzer einen Eintrag
  „Desktop (NAME)“; wer **seinen** Eintrag startet, bekommt die Konsole. Der erste Start schlägt dabei
  absichtlich fehl (die Konsole wird nach 3 s umgestellt): nach etwa 20 Sekunden noch einmal verbinden.
  Sunshines Anmeldung auf dem Mac/iPad bleibt dabei gekoppelt. Wer den Eintrag eines anderen startet,
  nimmt diesem die Konsole weg; das ist so gewollt (die Konsole sperrt nie).
- Zeigt **die Konsole** (den Benutzer mit `console: true`, hier `anna`), nicht die Browser-Sitzungen
  von `ben` oder `tgrethel`. Wer Moonlight nutzen will, muss die Konsole halten (siehe oben).
- Apps: Mac **Moonlight** (moonlight-stream.org, Version für macOS), iPhone/iPad **Moonlight Game
  Streaming** im App Store, Windows/Linux/Android ebenfalls Moonlight.
- Einstellungen für Internet: 1080p, 60 fps (30 fps bei Mobilfunk), Codec H.264 (HEVC nur, wenn
  Gerät und Server es können), Bitrate 15–20 Mbit/s (Mobilfunk 8–10), Rahmen-Pacing „niedrige
  Latenz“.
- Der Sunshine-Stream wurde hier bisher nur mit dem Kiosk (Moonlight auf dem Host) getestet, nicht
  von einem Gerät außerhalb. Bitraten sind Richtwerte aus der Sunshine-Praxis, nicht gemessen.
- Sunshine hört auf eigenen Ports (47984–48010, UDP/TCP). **Nie direkt ins Internet**, nur durch ein
  VPN (nächster Abschnitt).

### RDP (xrdp) – bewertet, nicht eingebaut

Gründe dagegen: Eine RDP-Sitzung wäre ein dritter, getrennter Desktop (xrdp startet ein eigenes
Xorg, ohne die Venus-/virgl-GPU der Konsole); H.264/AVC444 verlangt in xrdp zusätzliche
Einrichtung (hier nicht ausprobiert); ein zusätzlicher Anmeldeweg (PAM) vergrößert die Angriffsfläche; der
Browser mit H.264 liefert jetzt vergleichbare Bildraten. Es wäre sinnvoll, wenn jemand die
Windows-App/Remmina zwingend braucht – dann als wählbare Funktion je Benutzer nachrüsten.

### Sicher von außen: VPN, keine offenen Ports

- OpsTends WireGuard-VPN (`GET /api/vpn`: Hub `node-cn-0001`, Netz 10.213.0.0/24) verbindet
  **Hosts** (der VPS `grethel-org` ist ein Peer), nicht persönliche Geräte. Für iPhone/iPad/Mac
  gibt es dort heute keine Client-Konfiguration.
- Empfehlung: ein VPN für Ihre Geräte (eigener WireGuard-Server, Tailscale oder NetBird; OpsTend
  erlaubt „Bring your own VPN“) mit Zugang zu 10.94.0.0/24 und dann Moonlight/Browser auf die VM-Adresse.
  Apps: **WireGuard** (Mac, iOS, iPadOS), **Tailscale**, **NetBird**.
- Der Browser-Zugang über `https://ws.grethel.org` (Anmeldung per authentik) bleibt der einfache Weg
  ohne VPN; er trägt jetzt H.264.
- Einen VPN-Eingang oder Port zu öffnen braucht Ihr ausdrückliches OK; das ist hier nicht geschehen.

## Nicht getestet

- `follow_console` mit einem echten Moonlight-Client: getestet ist nur, dass der Eintrag (Sudo-Helfer) auf der
  Test-VM die Konsole umstellt (eigener Eintrag Exit 0, fremder Exit 3 mit Umstellung nach 3 s) und Sunshine danach
  beim neuen Benutzer mit dem gemeinsamen Zustand läuft. Ob Moonlight den fehlgeschlagenen Start sauber anzeigt, nicht.

- Ende-zu-Ende über Heimnetz → VPS → Tunnel → Gate-Caddy (nur die Teilstrecken und die Test-VM).
- Safari/iOS/iPadOS (WebCodecs-Dekodierung dort wurde nicht ausprobiert), echte Mobilfunkstrecken.
- Moonlight/Sunshine von außerhalb des Labors, RDP, Wirkung auf `ws-main` (siehe Übergabe).
- CPU-Kosten: Der H.264-Encoder läuft in Software; auf der Test-VM (4 Kerne) blieb der Xvnc-Prozess
  bei etwa 10 % Last mit einem Zuschauer.
