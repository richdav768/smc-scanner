#!/usr/bin/env python3
"""
SMC SCANNER v2 — live
=====================
Dijalankan tiap 15 menit (GitHub Actions). Setiap run:
  1. Melacak sinyal yang masih aktif: entry terisi? geser SL ke BE? kena TP/SL? kadaluarsa?
  2. Cek rem: sesi pasar, akhir pekan, berita berdampak tinggi, batas kerugian harian.
  3. Scan setup SMC baru, beri skor (struktur + BTC + funding/OI + likuiditas).
  4. Kirim HANYA setup baru (tidak mengulang), maksimal sesuai slot risiko.
  5. Ringkasan harian performa (win rate, R) sekali sehari.
State tersimpan di folder state/ (di-commit otomatis oleh workflow).

Bukan saran keuangan. Pakai untuk paper trade & evaluasi dulu.

  python scanner.py                 # live
  python scanner.py --demo          # data sintetis
  python scanner.py --no-telegram
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import time

import requests

from config import CONFIG
import smc_core as core

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(BASE, "state")
OUT_DIR = os.path.join(BASE, "out")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
JOURNAL = os.path.join(STATE_DIR, "journal.csv")
NEWS_FEED = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
FNG_API = "https://api.alternative.me/fng/?limit=1"
DOMINANCE_API = "https://api.coingecko.com/api/v3/global"
BULAN = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]
SIDE = {1: "LONG 🟢", -1: "SHORT 🔴"}
LBL = {1: "🟢", -1: "🔴", 0: "⚪"}
JOURNAL_COLS = ["id", "coin", "side", "entry", "sl", "tp", "rr_plan", "created_wib", "fill_wib", "exit_wib",
                "exit", "result", "r", "score", "session", "setup"]


# -----------------------------------------------------------------------------
# State & jurnal
# -----------------------------------------------------------------------------
def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"signals": {}, "seen": {}, "oi": {}, "last_summary": "", "halt_date": ""}


def save_state(st):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(STATE_FILE, "w") as f:
        json.dump(st, f, indent=1)


def wib(ms):
    return dt.datetime.fromtimestamp(ms / 1000, core.WIB) if ms else None


def fmt_wib(ms):
    return f"{wib(ms):%Y-%m-%d %H:%M}" if ms else ""


def journal_rows():
    try:
        with open(JOURNAL) as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []


def journal_add(tr):
    os.makedirs(STATE_DIR, exist_ok=True)
    new = not os.path.exists(JOURNAL)
    with open(JOURNAL, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=JOURNAL_COLS)
        if new:
            w.writeheader()
        w.writerow(dict(
            id=tr["id"], coin=tr["coin"], side="LONG" if tr["dir"] == 1 else "SHORT",
            entry=core.fp(tr["entry"]), sl=core.fp(tr["sl0"]), tp=core.fp(tr["tp"]), rr_plan=f"{tr['rr']:.2f}",
            created_wib=fmt_wib(tr["created_t"]), fill_wib=fmt_wib(tr.get("fill_t")),
            exit_wib=fmt_wib(tr.get("exit_t") or tr.get("last_t")), exit=core.fp(tr["exit"]) if tr.get("exit") else "",
            result=tr.get("result") or tr["status"].upper(), r="" if tr.get("r") is None else tr["r"],
            score=tr.get("score", ""), session=tr.get("session", ""), setup=tr.get("setup", "")))


# -----------------------------------------------------------------------------
# Telegram
# -----------------------------------------------------------------------------
class Notifier:
    def __init__(self, enabled):
        self.token = os.getenv("TELEGRAM_BOT_TOKEN")
        self.chat = os.getenv("TELEGRAM_CHAT_ID")
        self.enabled = enabled and self.token and self.chat

    def send(self, text, photo=None):
        print("\n" + text.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", ""))
        if not self.enabled:
            return
        base = f"https://api.telegram.org/bot{self.token}"
        try:
            if photo and len(text) <= 1024:
                with open(photo, "rb") as f:
                    requests.post(f"{base}/sendPhoto", data={"chat_id": self.chat, "caption": text,
                                                             "parse_mode": "HTML"}, files={"photo": f}, timeout=30)
            else:
                requests.post(f"{base}/sendMessage", data={"chat_id": self.chat, "text": text, "parse_mode": "HTML",
                                                           "disable_web_page_preview": True}, timeout=30)
        except requests.RequestException as ex:
            print(f"[telegram] gagal: {ex}")


# -----------------------------------------------------------------------------
# Data luar: berita & sentimen
# -----------------------------------------------------------------------------
def news_events(now_ms, hours_ahead=3):
    try:
        data = requests.get(NEWS_FEED, timeout=15).json()
    except Exception:
        return None
    now = dt.datetime.fromtimestamp(now_ms / 1000, dt.timezone.utc)
    out = []
    for ev in data:
        if ev.get("impact") != "High" or ev.get("country") not in ("USD", "CNY", "GBP", "EUR", "JPY"):
            continue
        try:
            t = dt.datetime.fromisoformat(ev["date"])
        except Exception:
            continue
        mins = (t - now).total_seconds() / 60
        if -60 <= mins <= hours_ahead * 60:
            out.append(dict(mins=mins, text=f"{t.astimezone(core.WIB):%H:%M} WIB · {ev['country']} {ev['title']}"))
    return out


def btc_dominance(st, now_ms):
    """Dominance BTC sekarang + perubahan ~24 jam (snapshot disimpan di state)."""
    try:
        dom = requests.get(DOMINANCE_API, timeout=15).json()["data"]["market_cap_percentage"]["btc"]
    except Exception:
        return None, None
    hist = st.setdefault("dominance", [])
    if not hist or now_ms - hist[-1][0] >= 55 * 60_000:
        hist.append([now_ms, dom])
    st["dominance"] = hist = [h for h in hist if now_ms - h[0] <= 30 * 3_600_000]
    old = [h for h in hist if now_ms - h[0] >= 20 * 3_600_000]
    return dom, (dom - old[0][1]) if old else None


def fear_greed():
    try:
        d = requests.get(FNG_API, timeout=15).json()["data"][0]
        return f"{d['value']} ({d['value_classification']})"
    except Exception:
        return None


# -----------------------------------------------------------------------------
# 1) Lacak sinyal aktif
# -----------------------------------------------------------------------------
EVENT_TXT = {
    "filled": "🔔 Entry terisi di {entry}",
    "be": "🛡️ Sudah +{be}R → geser SL ke entry (breakeven)",
    "TP": "✅ TP kena · <b>{r:+.2f}R</b>",
    "SL": "❌ SL kena · <b>{r:+.2f}R</b>",
    "BE": "➖ Keluar di breakeven · {r:+.2f}R",
    "TIME": "⏱️ Ditutup paksa (sudah {h} jam) di {exit} · {r:+.2f}R",
    "expired": "⌛ Limit tidak terisi dalam {exp} jam → batal",
    "cancelled": "🚫 Harga ke TP tanpa menyentuh entry → batal (jangan dikejar)",
}


def track(st, client, cfg, notifier, now_ms):
    for sid, tr in list(st["signals"].items()):
        try:
            m5 = client.candles(tr["coin"], "5m", cfg["m5_bars"], now_ms)
        except Exception as ex:
            print(f"[track] {tr['coin']}: {ex}")
            continue
        for i in range(len(m5)):
            t = m5.t[i]
            if t < tr["created_t"] or t <= tr["last_t"]:
                continue
            for ev in core.step_trade(tr, t, m5.h[i], m5.l[i], m5.c[i], m5.tf, cfg):
                txt = EVENT_TXT[ev].format(entry=core.fp(tr["entry"]), be=cfg["be_at_r"], r=tr.get("r") or 0,
                                           h=cfg["max_trade_min"] // 60, exit=core.fp(tr.get("exit") or 0),
                                           exp=cfg["entry_expiry_min"] // 60)
                notifier.send(f"<b>${tr['coin']} {SIDE[tr['dir']]}</b>\n{txt}")
            if tr["status"] in ("closed", "expired", "cancelled"):
                break
        if tr["status"] in ("closed", "expired", "cancelled"):
            journal_add(tr)
            del st["signals"][sid]


def losses_today(now_ms):
    today = f"{wib(now_ms):%Y-%m-%d}"
    return sum(1 for r in journal_rows() if r["exit_wib"].startswith(today) and r["result"] == "SL")


# -----------------------------------------------------------------------------
# 2) Skor tambahan: BTC, funding, OI
# -----------------------------------------------------------------------------
def record_oi(st, info, now_ms):
    hist = st["oi"].setdefault(info["coin"], [])
    hist.append([now_ms, info["oi"], info["mark"]])
    st["oi"][info["coin"]] = [h for h in hist if now_ms - h[0] <= 6 * 3_600_000]


def oi_change(st, coin, now_ms, cfg, info):
    """Perubahan OI & harga (%) dibanding snapshot ~1 jam lalu."""
    hist = st["oi"].get(coin, [])
    target = now_ms - cfg["oi_lookback_min"] * 60_000
    old = [h for h in hist if h[0] <= target + 15 * 60_000 and now_ms - h[0] >= 30 * 60_000]
    if not old or not old[-1][1] or not old[-1][2] or not info["mark"]:
        return None, None
    ref = old[-1]
    return (info["oi"] / ref[1] - 1) * 100, (info["mark"] / ref[2] - 1) * 100


def extra_score(s, cfg):
    d, sc, notes = s["dir"], 0.0, []
    dch = s.get("dom_chg")
    if s["coin"] != "BTC" and dch is not None and abs(dch) >= 0.5:
        if (dch > 0 and d == 1) or (dch < 0 and d == -1):
            sc -= 0.5
            notes.append(f"Dominance BTC {dch:+.1f} poin/24j — {'altcoin cenderung lemah' if dch > 0 else 'altcoin cenderung kuat'}")
        else:
            sc += 0.3
    corr = max(0.0, s["corr"])
    sc += corr * ((1.5 if s["btc_h1_ok"] else -2.0) + (0.5 if s["btc_m15_ok"] else -0.5))
    sc += 0.6 * (s["rs"] * d > 0)
    f = s["funding"]
    if f * d > cfg["funding_crowded"]:
        sc -= 1.5
        notes.append("Funding tinggi searah posisi (crowded) — rawan squeeze")
    elif f * d < 0:
        sc += 0.5
    if s["oi_chg"] is not None and abs(s["oi_chg"]) >= 1.0 and s["px_chg"]:
        moving_with = s["px_chg"] * d > 0
        if moving_with:
            sc += 0.5 if s["oi_chg"] > 0 else -0.5
    return sc, notes


# -----------------------------------------------------------------------------
# Pesan sinyal
# -----------------------------------------------------------------------------
def sizing(s, info, cfg):
    sl_frac = s["risk"] / s["entry"]
    eff = (cfg["risk_pct"] / 100) / sl_frac
    mm = 1 / (2 * max(info["max_lev"], 1))
    safe = max(1, min(int(1 / (1.5 * sl_frac + mm)), info["max_lev"]))
    if cfg["equity_usd"]:
        notional = cfg["equity_usd"] * cfg["risk_pct"] / 100 / sl_frac
        lev = max(1, min(safe, int(eff) + 1))
        return (f"⚖️ Risiko {cfg['risk_pct']:g}% = ${cfg['equity_usd'] * cfg['risk_pct'] / 100:,.2f} → "
                f"posisi ${notional:,.0f} (margin ${notional / lev:,.0f} @ {lev}×, maks aman {safe}×)")
    return f"⚖️ Risiko {cfg['risk_pct']:g}% modal ≈ leverage efektif {eff:.1f}× · batas aman ≤{safe}×"


def signal_text(s, info, btc, cfg, news):
    d = s["dir"]
    sl_pct = s["risk"] / s["entry"] * 100
    tp_pct = abs(s["tp"] - s["entry"]) / s["entry"] * 100
    exp = wib(s["created_t"] + cfg["entry_expiry_min"] * 60_000)
    if s["in_zone"] and s["m5_confirmed"]:
        status = "KONFIRMASI ✅ harga di zona + CHoCH M5 — pasang limit di entry"
    elif s["in_zone"]:
        status = "DI ZONA — pasang limit di entry, ideal tunggu CHoCH M5"
    else:
        status = "PENDING — pasang limit di entry"
    lines = [
        f"<b>${s['coin']} PERP — {SIDE[d]}</b> · skor {s['score']:.1f}",
        f"🔍 {' + '.join(s['tags'])}",
        f"📍 Entry <b>{core.fp(s['entry'])}</b> · harga kini {core.fp(s['price'])}",
        f"🛑 SL {core.fp(s['sl'])} (−{sl_pct:.2f}%)",
        f"🎯 TP {core.fp(s['tp'])} (+{tp_pct:.2f}%) · <b>RR 1:{s['rr']:.1f}</b>",
        f"📌 {status} · berlaku s/d {exp:%H:%M} WIB",
        sizing(s, info, cfg),
    ]
    if s["coin"] != "BTC":
        lines.append(f"₿ BTC H1 {LBL[btc['h1']]} M15 {LBL[btc['m15']]} · korelasi {s['corr']:.2f} · "
                     f"vs BTC {s['rs']:+.2f}%")
    perp = f"💰 Funding {s['funding'] * 100:+.4f}%/jam"
    if s["oi_chg"] is not None:
        perp += f" · OI {s['oi_chg']:+.1f}% (1j)"
    if s.get("dom") is not None:
        dch = "" if s.get("dom_chg") is None else f" ({s['dom_chg']:+.1f} poin/24j)"
        perp += f" · Dominance BTC {s['dom']:.1f}%{dch}"
    lines.append(perp)
    plan = f"🧭 Sesi {s['session'].title()} · "
    plan += f"SL→BE di +{cfg['be_at_r']:g}R · " if cfg["be_at_r"] else ""
    plan += f"tutup paksa {cfg['max_trade_min'] // 60} jam"
    lines.append(plan)
    for note in s["notes"]:
        lines.append(f"⚠️ {note}")
    if not s["btc_h1_ok"] and s["coin"] != "BTC":
        lines.append("⚠️ Melawan bias BTC H1")
    if news:
        lines.append("📰 " + "; ".join(x["text"] for x in news[:2]))
    lines.append("<i>Not Financial Advice</i>")
    return "\n".join(lines)


# -----------------------------------------------------------------------------
# Ringkasan harian
# -----------------------------------------------------------------------------
def fmt_stats(title, rows):
    trades = [dict(result=r["result"], r=float(r["r"])) for r in rows if r["r"] not in ("", None)]
    s = core.stats(trades)
    if not s["n"]:
        return f"{title}: belum ada trade selesai"
    pf = "∞" if s["pf"] == float("inf") else f"{s['pf']:.2f}"
    return (f"{title}: {s['n']} trade · win {s['win_rate']:.0f}% · total {s['total_r']:+.1f}R · "
            f"rata2 {s['avg_r']:+.2f}R · PF {pf} · DD {s['max_dd']:.1f}R")


def daily_summary(st, now_ms, btc, notifier, demo):
    today = f"{wib(now_ms):%Y-%m-%d}"
    if st.get("last_summary") == today:
        return
    st["last_summary"] = today
    rows = journal_rows()
    yday = f"{wib(now_ms - 86_400_000):%Y-%m-%d}"
    d30 = f"{wib(now_ms - 30 * 86_400_000):%Y-%m-%d}"
    lines = [
        "<b>📒 RINGKASAN HARIAN — SMC Scanner</b>",
        f"₿ BTC H1 {LBL[btc['h1']]} · M15 {LBL[btc['m15']]} · 1 jam {btc['move_pct']:+.2f}%",
    ]
    if not demo:
        fg = fear_greed()
        if fg:
            lines.append(f"😨 Fear & Greed: {fg}")
        dom, dch = btc_dominance(st, now_ms)
        if dom is not None:
            lines.append(f"👑 Dominance BTC {dom:.1f}%" + ("" if dch is None else f" ({dch:+.1f} poin/24j)"))
    lines += [
        fmt_stats("Kemarin", [r for r in rows if r["exit_wib"].startswith(yday)]),
        fmt_stats("30 hari", [r for r in rows if r["exit_wib"] >= d30]),
        fmt_stats("Semua", rows),
        f"📂 Sinyal aktif: {len(st['signals'])}",
        "<i>Evaluasi setelah ≥30 trade. Win rate × RR yang menentukan, bukan RR saja.</i>",
    ]
    notifier.send("\n".join(lines))


# -----------------------------------------------------------------------------
# MAIN
# -----------------------------------------------------------------------------
def run(demo=False, telegram=True, now_ms=None, client=None, cfg=None):
    cfg = cfg or CONFIG
    os.makedirs(OUT_DIR, exist_ok=True)
    client = client or (core.DemoClient() if demo else core.HyperliquidClient(cfg["request_pause"]))
    now_ms = now_ms or int(time.time() * 1000)
    notifier = Notifier(telegram)
    st = load_state()

    # 1) Lacak sinyal aktif
    track(st, client, cfg, notifier, now_ms)

    # Konteks BTC
    btc_h1 = client.candles("BTC", "1h", cfg["h1_bars"], now_ms)
    btc_m15 = client.candles("BTC", "15m", cfg["m15_bars"], now_ms)
    btc = core.btc_context(btc_m15, btc_h1, cfg)
    daily_summary(st, now_ms, btc, notifier, demo)

    # 2) Rem
    session = core.session_of(now_ms, cfg)
    weekend = core.is_weekend(now_ms)
    reason = None
    if session not in cfg["trade_sessions"]:
        reason = f"di luar sesi trading ({session})"
    elif weekend and cfg["weekend_mode"] == "off":
        reason = "akhir pekan"
    today = f"{wib(now_ms):%Y-%m-%d}"
    if not reason and losses_today(now_ms) >= cfg["daily_max_losses"]:
        reason = "batas kerugian harian tercapai"
        if st.get("halt_date") != today:
            st["halt_date"] = today
            notifier.send(f"🧯 <b>Rem harian aktif</b>: sudah {cfg['daily_max_losses']}× SL hari ini. "
                          "Tidak ada sinyal baru sampai besok. Istirahat juga bagian dari strategi.")
    news = [] if demo or not cfg["news_filter"] else (news_events(now_ms) or [])
    if not reason and any(-cfg["news_block_min"] <= x["mins"] <= cfg["news_block_min"] for x in news):
        reason = "dekat rilis berita berdampak tinggi"
    if not reason and btc["shock"] and cfg["require_btc_alignment"]:
        reason = "BTC sedang shock"

    dom, dom_chg = (None, None) if demo else btc_dominance(st, now_ms)
    uni = client.universe(cfg)
    infos = {u["coin"]: u for u in uni}
    for u in uni:                                   # simpan snapshot OI tiap run
        record_oi(st, u, now_ms)

    open_n = len(st["signals"])
    slots = cfg["max_open_signals"] - open_n
    if reason or slots <= 0:
        print(f"[scan] tidak cari sinyal baru: {reason or 'slot penuh'}")
        save_state(st)
        return []

    # 3) Scan
    cands = []
    for info in uni:
        coin = info["coin"]
        try:
            h1 = btc_h1 if coin == "BTC" else client.candles(coin, "1h", cfg["h1_bars"], now_ms)
            m15 = btc_m15 if coin == "BTC" else client.candles(coin, "15m", cfg["m15_bars"], now_ms)
            s = core.find_setup(coin, m15, h1, cfg)
            if not s or s["id"] in st["seen"] or s["id"] in st["signals"]:
                continue
            if any(x["coin"] == coin for x in st["signals"].values()):
                continue                            # satu sinyal aktif per koin
            d = s["dir"]
            s["corr"], s["rs"] = (1.0, 0.0) if coin == "BTC" else core.btc_relation(m15, btc_m15, cfg)
            s["btc_h1_ok"] = coin == "BTC" or btc["h1"] in (0, d)
            s["btc_m15_ok"] = coin == "BTC" or btc["m15"] in (0, d)
            if cfg["require_btc_alignment"] and not s["btc_h1_ok"]:
                continue
            if btc["shock"] == -d and s["corr"] >= 0.5:
                continue
            if s["in_zone"] or s["dist_atr"] < 0.5:
                s["m5_confirmed"] = core.m5_confirmation(s, client.candles(coin, "5m", cfg["m5_bars"], now_ms), cfg)
            if cfg["require_m5_confirm"] and not s["m5_confirmed"]:
                continue
            if weekend and cfg["weekend_mode"] == "strict" and not (s["m5_confirmed"] and s["rr"] >= 3):
                continue
            s["funding"] = info["funding"]
            s["dom"], s["dom_chg"] = dom, dom_chg
            s["oi_chg"], s["px_chg"] = oi_change(st, coin, now_ms, cfg, info)
            extra, s["notes"] = extra_score(s, cfg)
            s["score"] = core.base_score(s) + extra
            s["session"] = session
            s["m15"] = m15
            if s["score"] >= cfg["min_score"]:
                cands.append(s)
        except Exception as ex:
            print(f"[skip] {coin}: {ex}")

    # 4) Pilih sesuai slot risiko & korelasi
    cands.sort(key=lambda x: x["score"], reverse=True)
    picks = []
    for s in cands:
        if len(picks) >= slots:
            break
        pool = list(st["signals"].values()) + picks
        same = [x for x in pool if x["dir"] == s["dir"] and x.get("corr", 1) >= 0.6]
        if s["corr"] >= 0.6 and len(same) >= cfg["max_same_dir_correlated"]:
            continue
        try:
            spread, depth = client.book(s["coin"])
        except Exception as ex:                     # data orderbook gagal dibaca: jangan diam-diam buang sinyal
            print(f"[liq] {s['coin']}: orderbook tidak terbaca ({ex})")
            s["notes"].append("Likuiditas orderbook tidak bisa dicek — cek spread manual")
            picks.append(s)
            continue
        if spread is None or spread > cfg["max_spread_pct"] or depth < cfg["min_depth_usd"]:
            print(f"[liq] {s['coin']} dilewati: spread {spread}, depth {depth:,.0f}")
            continue
        picks.append(s)

    # 5) Kirim & simpan
    for s in picks:
        info = infos[s["coin"]]
        png = core.chart(s, s["m15"], os.path.join(OUT_DIR, f"{wib(now_ms):%Y%m%d_%H%M}_{s['coin']}.png"))
        notifier.send(signal_text(s, info, btc, cfg, news), png)
        tr = core.new_trade(s)
        tr.update(score=round(s["score"], 2), session=session, setup="+".join(s["tags"]), corr=round(s["corr"], 2))
        st["signals"][s["id"]] = tr
        st["seen"][s["id"]] = now_ms
    st["seen"] = {k: v for k, v in st["seen"].items() if now_ms - v <= 7 * 86_400_000}
    save_state(st)
    return picks


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--no-telegram", action="store_true")
    a = ap.parse_args()
    run(demo=a.demo, telegram=not a.no_telegram)
