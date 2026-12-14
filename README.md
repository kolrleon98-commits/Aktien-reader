# Aktien-Radar – Kursalarme per Telegram

Läuft dauerhaft auf einem kleinen Linux-Server. Beobachtet DAX, MDAX, S&P 500 und eigene Werte und meldet dir per Telegram, wenn eine Aktie ungewöhnlich stark fällt oder steigt. Optional ordnet Claude per Nachrichtensuche ein, warum.

## 1. Telegram-Bot anlegen (3 Minuten)

1. In Telegram **@BotFather** öffnen → `/newbot` → Name vergeben → **Token** kopieren.
2. Deinen neuen Bot öffnen und auf **Start** tippen. Sonst darf er dir nicht schreiben.
3. **@userinfobot** öffnen → er zeigt dir deine **Chat-ID** (eine Zahl).

## 2. Server mieten

Ein kleiner Server mit Ubuntu 24.04 reicht völlig: 1–2 CPU-Kerne, 2 GB RAM. Er kostet je nach Anbieter ein paar Euro im Monat (z. B. Hetzner, Netcup, IONOS, Strato). Ein Raspberry Pi zu Hause geht genauso.

## 3. Installieren (5 Minuten)

Auf deinem PC im Ordner mit der entpackten ZIP-Datei:

```
scp -r aktien-radar root@DEINE-SERVER-IP:/root/
ssh root@DEINE-SERVER-IP
cd aktien-radar
sudo bash install.sh
```

Das Skript fragt Token und Chat-ID ab und schickt eine **Testnachricht**. Danach startet es den Dienst. Der Bot läuft ab dann rund um die Uhr, auch nach Server-Neustarts. Bei einem Absturz startet er nach einer Minute neu.

Was du in Telegram bekommst:
- **▶️ Gestartet**: einmal beim Start
- **🔻 / 🚀 Alarme**: bei starken Bewegungen, gebündelt in einer Nachricht
- **⚠️ Fehler**: falls etwas klemmt (höchstens einmal pro Stunde)
- **💤 Lebenszeichen**: Mo–Fr um 22 Uhr. Kommt es nicht, stimmt etwas nicht.

## Bedienung auf dem Server

| Was | Befehl |
|---|---|
| Läuft er? | `systemctl status aktien-radar` |
| Live-Protokoll | `journalctl -u aktien-radar -f` |
| Einstellungen ändern | `nano /opt/aktien-radar/config.toml`, danach `systemctl restart aktien-radar` |
| Eigene Aktien ergänzen | `nano /opt/aktien-radar/tickers.txt` (Yahoo-Schreibweise, z. B. `SAP.DE`), danach neu starten |
| Anhalten | `systemctl stop aktien-radar` |
| Telegram testen | `cd /opt/aktien-radar && sudo -u radar bash -c 'set -a; . ./.env; venv/bin/python bot.py --test'` |

## Wann wird gemeldet?

| Signal | Standard | Bedeutung |
|---|---|---|
| Tagesbewegung | ±6 % | klassischer Schwellenwert |
| σ-Bewegung | ±3σ | 3-fache normale Tagesschwankung der Aktie. Fängt auch ruhige Werte ab, für die 4 % schon extrem sind |
| Wochenbewegung | ±12 % in 5 Tagen | schleichende Abstürze oder Rallys |
| Drawdown | > 35 % unter 52W-Hoch | Zusatzhinweis bei fallenden Werten |

Geprüft wird Mo–Fr von 8 bis 23 Uhr alle 15 Minuten. Dieselbe Aktie wird pro Tag nur einmal gemeldet, außer die Bewegung verschärft sich um weitere 3 Prozentpunkte. Alles lässt sich in `config.toml` ändern.

Jede Meldung zeigt auch die Bewegung **relativ zum Markt**. −8 % an einem Tag, an dem der Markt −7 % macht, ist ein Crash-Tag und kein Einzelfall.

## KI-Einordnung (optional)

Gib bei der Installation einen API-Key von console.anthropic.com an. Dann sucht Claude für die bis zu 5 stärksten Bewegungen pro Durchlauf nach Nachrichten und schreibt dazu, ob eher Fundamentales dahintersteckt (z. B. eine Gewinnwarnung) oder eher Stimmung. Das kostet wenige Cent pro Alarm. Nachträglich aktivieren: Key in `/opt/aktien-radar/.env` eintragen, in `config.toml` unter `[ai]` `enabled = true` setzen, neu starten.

## Grenzen

- Die kostenlosen Yahoo-Finance-Daten sind ca. 15 Min. verzögert und inoffiziell. Um Gelegenheiten zu finden, reicht das, für Daytrading nicht.
- Der Bot findet Bewegungen, keine Kaufgelegenheiten. Ein starker Fall nach einer Gewinnwarnung oder Bilanzproblemen geht oft weiter.
