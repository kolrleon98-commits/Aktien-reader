#!/usr/bin/env python3
"""
Aktien-Radar: beobachtet hunderte Aktien und meldet starke Kursbewegungen.

Start:
    python bot.py --once        # einmal prüfen (für cron / Aufgabenplanung)
    python bot.py               # Dauerschleife, prüft alle N Minuten
    python bot.py --once --dry  # nur Konsole, keine Nachrichten senden
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import smtplib
import sys
import time
import tomllib
import urllib.parse
import urllib.request
from email.mime.text import MIMEText
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent
UA = {"User-Agent": "Mozilla/5.0 (aktien-radar)"}


# --------------------------------------------------------------------------- #
# Konfiguration
# --------------------------------------------------------------------------- #
def load_config(path: Path) -> dict:
    import os

    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    tg = cfg.setdefault("notify", {}).setdefault("telegram", {})
    tg["token"] = os.environ.get("TELEGRAM_TOKEN", tg.get("token", ""))
    tg["chat_id"] = os.environ.get("TELEGRAM_CHAT_ID", tg.get("chat_id", ""))
    return cfg


# --------------------------------------------------------------------------- #
# Aktien-Universum (Indizes von Wikipedia + eigene Liste)
# --------------------------------------------------------------------------- #
INDEX_SOURCES = {
    # name: (Wikipedia-URL, mögliche Spaltennamen, Yahoo-Suffix, Benchmark)
    "sp500": ("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", ["Symbol"], "", "^GSPC"),
    "nasdaq100": ("https://en.wikipedia.org/wiki/Nasdaq-100", ["Ticker", "Symbol"], "", "^NDX"),
    "dax": ("https://en.wikipedia.org/wiki/DAX", ["Ticker"], ".DE", "^GDAXI"),
    "mdax": ("https://en.wikipedia.org/wiki/MDAX", ["Symbol", "Ticker"], ".DE", "^MDAXI"),
    "eurostoxx50": ("https://en.wikipedia.org/wiki/EURO_STOXX_50", ["Ticker"], None, "^STOXX50E"),
}


def _fetch_html(url: str) -> str:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def tickers_from_index(name: str) -> list[str]:
    url, cols, suffix, _ = INDEX_SOURCES[name]
    tables = pd.read_html(io.StringIO(_fetch_html(url)))
    for t in tables:
        col = next((c for c in cols if c in t.columns), None)
        if col is None or len(t) < 20:
            continue
        out = []
        for raw in t[col].dropna().astype(str):
            s = raw.strip().split()[0]
            if suffix is None:                       # Ticker enthält schon Börsen-Suffix
                out.append(s)
            elif suffix == "":                       # US: BRK.B -> BRK-B (Yahoo-Schreibweise)
                out.append(s.replace(".", "-"))
            else:
                out.append(s if "." in s else s + suffix)
        return out
    raise RuntimeError(f"Keine Tickertabelle für '{name}' gefunden")


def build_universe(cfg: dict) -> list[str]:
    cache = BASE / "universe_cache.json"
    cached = json.loads(cache.read_text()) if cache.exists() else {}
    tickers: list[str] = []
    for idx in cfg["universe"].get("indices", []):
        try:
            lst = tickers_from_index(idx)
            cached[idx] = lst
        except Exception as e:  # Wikipedia nicht erreichbar -> letzte bekannte Liste
            lst = cached.get(idx, [])
            log(f"WARN Index {idx}: {e} -> nutze Cache ({len(lst)} Werte)")
        tickers += lst
    cache.write_text(json.dumps(cached, indent=1))

    extra = BASE / cfg["universe"].get("ticker_file", "tickers.txt")
    if extra.exists():
        for line in extra.read_text().splitlines():
            line = line.split("#")[0].strip()
            if line:
                tickers.append(line)
    excl = set(cfg["universe"].get("exclude", []))
    return sorted({t for t in tickers if t not in excl})


# --------------------------------------------------------------------------- #
# Kursdaten
# --------------------------------------------------------------------------- #
def download(tickers: list[str], chunk: int = 200) -> dict[str, pd.DataFrame]:
    import yfinance as yf

    frames: dict[str, pd.DataFrame] = {}
    for i in range(0, len(tickers), chunk):
        part = tickers[i : i + chunk]
        data = yf.download(part, period="1y", interval="1d", group_by="ticker",
                           auto_adjust=True, progress=False, threads=True)
        for t in part:
            try:
                df = data[t] if isinstance(data.columns, pd.MultiIndex) else data
                df = df.dropna(subset=["Close"])
                if len(df) >= 30:
                    frames[t] = df
            except KeyError:
                pass
    return frames


# --------------------------------------------------------------------------- #
# Signale
# --------------------------------------------------------------------------- #
def metrics(df: pd.DataFrame) -> dict:
    c, v = df["Close"], df["Volume"]
    ret = c.pct_change().dropna()
    vol60 = ret.iloc[-61:-1].std()                     # typische Tagesschwankung
    last, prev = c.iloc[-1], c.iloc[-2]
    chg1 = last / prev - 1
    return {
        "price": float(last),
        "date": str(df.index[-1].date()),
        "chg_1d": float(chg1),
        "chg_5d": float(last / c.iloc[-6] - 1) if len(c) > 6 else np.nan,
        "chg_20d": float(last / c.iloc[-21] - 1) if len(c) > 21 else np.nan,
        "sigma": float(chg1 / vol60) if vol60 and vol60 > 0 else np.nan,
        "from_high": float(last / c.max() - 1),        # Abstand zum 52-Wochen-Hoch
        "vol_ratio": float(v.iloc[-1] / v.iloc[-21:-1].mean()) if v.iloc[-21:-1].mean() > 0 else np.nan,
    }


def find_signals(frames: dict[str, pd.DataFrame], bench: dict[str, float], cfg: dict) -> list[dict]:
    s = cfg["signals"]
    out = []
    for t, df in frames.items():
        try:
            m = metrics(df)
        except Exception:
            continue
        m["ticker"] = t
        m["rel_1d"] = m["chg_1d"] - bench.get(bench_for(t, cfg), 0.0)
        reasons = []
        if abs(m["chg_1d"]) * 100 >= s["day_pct"]:
            reasons.append(f"Tag {m['chg_1d']*100:+.1f}%")
        if not np.isnan(m["sigma"]) and abs(m["sigma"]) >= s["sigma"]:
            reasons.append(f"{m['sigma']:+.1f}σ")
        if not np.isnan(m["chg_5d"]) and abs(m["chg_5d"]) * 100 >= s["week_pct"]:
            reasons.append(f"5 Tage {m['chg_5d']*100:+.1f}%")
        if s.get("drawdown_pct") and m["from_high"] * 100 <= -s["drawdown_pct"] and m["chg_1d"] < 0:
            reasons.append(f"{m['from_high']*100:.0f}% unter 52W-Hoch")
        if not reasons:
            continue
        if s.get("min_price") and m["price"] < s["min_price"]:
            continue
        # Richtung: am Tages- bzw. Wochenwert festmachen
        key_move = m["chg_1d"] if abs(m["chg_1d"]) * 100 >= s["day_pct"] or abs(m["sigma"]) >= s["sigma"] else m["chg_5d"]
        m["direction"] = "down" if key_move < 0 else "up"
        m["reasons"] = reasons
        m["score"] = max(abs(m["sigma"]) if not np.isnan(m["sigma"]) else 0, abs(m["chg_1d"]) * 100 / s["day_pct"])
        out.append(m)
    return sorted(out, key=lambda x: -x["score"])


def bench_for(ticker: str, cfg: dict) -> str:
    suffix_map = cfg.get("benchmarks", {})
    for suffix, b in suffix_map.items():
        if suffix and ticker.endswith(suffix):
            return b
    return suffix_map.get("default", "^GSPC")


def benchmark_moves(cfg: dict) -> dict[str, float]:
    import yfinance as yf

    syms = sorted(set(cfg.get("benchmarks", {}).values()))
    res = {}
    for b in syms:
        try:
            c = yf.Ticker(b).history(period="10d")["Close"].dropna()
            res[b] = float(c.iloc[-1] / c.iloc[-2] - 1)
        except Exception:
            pass
    return res


# --------------------------------------------------------------------------- #
# Duplikate vermeiden
# --------------------------------------------------------------------------- #
def filter_new(signals: list[dict], cfg: dict) -> list[dict]:
    path = BASE / "state.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    step = cfg["signals"].get("realert_step_pct", 3.0)
    cutoff = (dt.date.today() - dt.timedelta(days=7)).isoformat()
    state = {k: v for k, v in state.items() if k[:10] >= cutoff}   # eine Woche merken
    fresh = []
    for m in signals:
        key = f"{m['date']}:{m['ticker']}:{m['direction']}"           # Handelstag der Daten
        mag = abs(m["chg_1d"]) * 100
        if key not in state or mag >= state[key] + step:   # neu oder deutlich verschärft
            state[key] = mag
            fresh.append(m)
    path.write_text(json.dumps(state, indent=1))
    return fresh


# --------------------------------------------------------------------------- #
# KI-Einordnung (optional, Claude mit Websuche)
# --------------------------------------------------------------------------- #
def ai_context(m: dict, cfg: dict) -> str | None:
    ai = cfg.get("ai", {})
    if not ai.get("enabled"):
        return None
    try:
        import anthropic

        client = anthropic.Anthropic()  # liest ANTHROPIC_API_KEY
        prompt = (
            f"Die Aktie {m['ticker']} hat sich heute um {m['chg_1d']*100:+.1f}% bewegt "
            f"(relativ zum Markt {m['rel_1d']*100:+.1f}%, 5 Tage {m['chg_5d']*100:+.1f}%, "
            f"{m['from_high']*100:.0f}% vom 52-Wochen-Hoch). Suche aktuelle Nachrichten und erkläre "
            "in höchstens 3 kurzen Sätzen auf Deutsch: 1) Was ist der wahrscheinliche Auslöser? "
            "2) Unternehmensspezifisch oder marktweit? 3) Eher fundamental (z. B. Gewinnwarnung, "
            "Prognosesenkung, Klage, Übernahme) oder eher Stimmung/Überreaktion? "
            "Keine Kauf- oder Verkaufsempfehlung. Wenn du nichts findest, sag das."
        )
        resp = client.messages.create(
            model=ai.get("model", "claude-sonnet-5-5"),
            max_tokens=400,
            tools=[{"type": ai.get("web_search_tool", "web_search_20250305"),
                    "name": "web_search", "max_uses": 3}],
            messages=[{"role": "user", "content": prompt}],
        )
        text = " ".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
        return text or None
    except Exception as e:
        log(f"WARN KI-Einordnung {m['ticker']}: {e}")
        return None


# --------------------------------------------------------------------------- #
# Nachricht & Versand
# --------------------------------------------------------------------------- #
def fmt(m: dict) -> str:
    arrow = "🔻" if m["direction"] == "down" else "🚀"
    lines = [
        f"{arrow} {m['ticker']}  {m['price']:.2f}  ({m['chg_1d']*100:+.1f}% heute)",
        f"   Grund: {', '.join(m['reasons'])}",
        f"   vs. Markt {m['rel_1d']*100:+.1f}% · 20T {m['chg_20d']*100:+.1f}% · "
        f"52W-Hoch {m['from_high']*100:.0f}% · Volumen x{m['vol_ratio']:.1f}",
    ]
    if m.get("ai"):
        lines.append(f"   🤖 {m['ai']}")
    return "\n".join(lines)


def build_message(signals: list[dict], n_total: int) -> str:
    down = [m for m in signals if m["direction"] == "down"]
    up = [m for m in signals if m["direction"] == "up"]
    parts = [f"Aktien-Radar {dt.datetime.now():%d.%m. %H:%M} · {n_total} Werte geprüft"]
    if down:
        parts.append("\n▼ STARK GEFALLEN\n" + "\n".join(fmt(m) for m in down))
    if up:
        parts.append("\n▲ STARK GESTIEGEN\n" + "\n".join(fmt(m) for m in up))
    return "\n".join(parts)


def send_telegram(text: str, cfg: dict) -> None:
    tg = cfg["notify"]["telegram"]
    url = f"https://api.telegram.org/bot{tg['token']}/sendMessage"
    for i in range(0, len(text), 3900):  # Telegram-Limit 4096 Zeichen
        data = urllib.parse.urlencode({"chat_id": tg["chat_id"], "text": text[i:i + 3900],
                                       "disable_web_page_preview": "true"}).encode()
        urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=20).read()


def send_email(text: str, cfg: dict) -> None:
    e = cfg["notify"]["email"]
    msg = MIMEText(text, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = "Aktien-Radar: starke Bewegungen", e["from"], e["to"]
    with smtplib.SMTP(e["smtp_host"], e.get("smtp_port", 587), timeout=30) as s:
        s.starttls()
        s.login(e["user"], e["password"])
        s.send_message(msg)


def notify(text: str, cfg: dict, dry: bool) -> None:
    print(text)
    if dry:
        return
    n = cfg["notify"]
    if n.get("telegram", {}).get("enabled"):
        send_telegram(text, cfg)
    if n.get("email", {}).get("enabled"):
        send_email(text, cfg)


# --------------------------------------------------------------------------- #
# Ablauf
# --------------------------------------------------------------------------- #
def log(msg: str) -> None:
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", file=sys.stderr, flush=True)


def run_once(cfg: dict, dry: bool) -> None:
    tickers = build_universe(cfg)
    log(f"{len(tickers)} Ticker im Universum, lade Kurse …")
    frames = download(tickers)
    log(f"Kurse für {len(frames)} Ticker erhalten")
    signals = find_signals(frames, benchmark_moves(cfg), cfg)
    new = filter_new(signals, cfg)[: cfg["signals"].get("max_alerts", 15)]
    log(f"{len(signals)} Signale, davon {len(new)} neu")
    if not new:
        return
    for m in new[: cfg.get("ai", {}).get("max_per_run", 5)]:
        m["ai"] = ai_context(m, cfg)
    notify(build_message(new, len(frames)), cfg, dry)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(BASE / "config.toml"))
    ap.add_argument("--once", action="store_true", help="nur ein Durchlauf")
    ap.add_argument("--dry", action="store_true", help="nichts senden, nur ausgeben")
    ap.add_argument("--test", action="store_true", help="Telegram-Testnachricht senden")
    ap.add_argument("--heartbeat", action="store_true", help="kurzes Lebenszeichen senden")
    a = ap.parse_args()
    cfg = load_config(Path(a.config))
    if a.test:
        notify("✅ Aktien-Radar: Testnachricht – Telegram funktioniert.", cfg, False)
        return
    if a.heartbeat:
        notify(f"💤 Aktien-Radar läuft – Lebenszeichen vom {dt.datetime.now():%d.%m.}", cfg, a.dry)
        (BASE / "last_heartbeat.txt").write_text(dt.datetime.now().isoformat())
        return
    if a.once:
        try:
            run_once(cfg, a.dry)
        except Exception as e:
            notify(f"⚠️ Aktien-Radar Fehler: {e}", cfg, a.dry)
            raise
        return

    sched = cfg.get("schedule", {})
    every = sched.get("every_minutes", 15)
    start, end = sched.get("hours", [8, 23])
    heartbeat = sched.get("heartbeat_hour")          # z. B. 22 -> täglicher Ping um 22 Uhr
    last_err = last_ping = None
    notify(f"▶️ Aktien-Radar gestartet (alle {every} Min., Mo–Fr {start}–{end} Uhr)", cfg, a.dry)
    while True:
        now = dt.datetime.now()
        if now.weekday() < 5 and start <= now.hour < end:  # Mo–Fr, Handelszeiten
            try:
                run_once(cfg, a.dry)
            except Exception as e:
                log(f"FEHLER: {e}")
                if last_err is None or now - last_err > dt.timedelta(hours=1):
                    notify(f"⚠️ Aktien-Radar Fehler: {e}", cfg, a.dry)
                    last_err = now
        if heartbeat is not None and now.weekday() < 5 and now.hour == heartbeat and last_ping != now.date():
            notify(f"💤 Aktien-Radar läuft – Lebenszeichen vom {now:%d.%m.}", cfg, a.dry)
            last_ping = now.date()
        time.sleep(every * 60)


if __name__ == "__main__":
    main()
