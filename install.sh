#!/usr/bin/env bash
# Installiert den Aktien-Radar auf einem Ubuntu-/Debian-Server als Dauerdienst.
# Aufruf im entpackten Ordner:  sudo bash install.sh
set -euo pipefail

DIR=/opt/aktien-radar

if [[ $EUID -ne 0 ]]; then echo "Bitte mit sudo ausführen."; exit 1; fi

echo "==> Pakete installieren"
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip >/dev/null

echo "==> Benutzer 'radar' und Ordner $DIR anlegen"
id radar &>/dev/null || useradd --system --home "$DIR" --shell /usr/sbin/nologin radar
mkdir -p "$DIR"
cp bot.py config.toml tickers.txt requirements.txt aktien-radar.service "$DIR"/

echo "==> Python-Umgebung einrichten (dauert 1–2 Minuten)"
python3 -m venv "$DIR/venv"
"$DIR/venv/bin/pip" install -q --upgrade pip
"$DIR/venv/bin/pip" install -q -r "$DIR/requirements.txt"

if [[ ! -f "$DIR/.env" ]]; then
  echo
  read -rp "Telegram-Bot-Token (von @BotFather): " TOKEN
  read -rp "Deine Telegram-Chat-ID (von @userinfobot): " CHAT
  read -rp "Anthropic-API-Key für KI-Einordnung (leer lassen = ohne KI): " AKEY
  printf 'TELEGRAM_TOKEN=%s\nTELEGRAM_CHAT_ID=%s\nANTHROPIC_API_KEY=%s\n' "$TOKEN" "$CHAT" "$AKEY" > "$DIR/.env"
  if [[ -n "$AKEY" ]]; then
    sed -i '/^\[ai\]/,/^\[/ s/^enabled = false/enabled = true/' "$DIR/config.toml"
  fi
fi
chmod 600 "$DIR/.env"
chown -R radar:radar "$DIR"

echo "==> Telegram testen"
sudo -u radar bash -c "set -a; source $DIR/.env; set +a; cd $DIR && TZ=Europe/Berlin venv/bin/python bot.py --test" \
  && echo "    Testnachricht gesendet – schau in Telegram." \
  || { echo "    Telegram-Test fehlgeschlagen: Token/Chat-ID in $DIR/.env prüfen, dann erneut: sudo bash install.sh"; exit 1; }

echo "==> Dienst einrichten und starten"
cp "$DIR/aktien-radar.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now aktien-radar

echo
echo "Fertig. Der Radar läuft und startet nach jedem Neustart automatisch."
echo "  Status:     systemctl status aktien-radar"
echo "  Log live:   journalctl -u aktien-radar -f"
echo "  Neustart:   systemctl restart aktien-radar   (nach Änderungen an $DIR/config.toml)"
