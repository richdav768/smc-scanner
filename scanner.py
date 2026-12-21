#!/usr/bin/env python3
"""
SCANNER v3.3 (BREAKOUT) — live
=====================
Dijalankan tiap 15 menit (GitHub Actions). Setiap run:
  1. Melacak sinyal yang masih aktif: entry terisi? geser SL ke BE? kena TP/SL? kadaluarsa?
  2. Cek rem: sesi pasar, akhir pekan, berita berdampak tinggi, batas kerugian harian.
  3. Scan BREAKOUT baru (FVG/OB/sweep hanya penambah skor) + BTC + funding/OI + likuiditas.
  4. Kirim HANYA setup baru (tidak mengulang), maksimal sesuai slot risiko.
  5. Ringkasan harian performa (win rate, R) sekali sehari.
  v3.2: setiap sinyal diberi GRADE (A / AA / AAA) + paragraf analisis & alasan entry.
  v3.3: anti false-break: konfirmasi close setelah breakout, SMT divergence (vs BTC/ETH), SL di balik struktur.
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
import html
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
GRADES_FILE = os.path.join(STATE_DIR, "grades.csv")      # v3.2: grade per sinyal (journal.csv tidak diubah)
NEWS_FEED = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
FNG_API = "https://api.alternative.me/fng/?limit=1"
DOMINANCE_API = "https://api.coingecko.com/api/v3/global"
BULAN = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]
SIDE = {1: "LONG 🟢", -1: "SHORT 🔴"}
LBL = {1: "🟢", -1: "🔴", 0: "⚪"}
JOURNAL_COLS = ["id", "coin", "side", "entry", "sl", "tp", "rr_plan", "created_wib", "fill_wib", "exit_wib",
                "exit", "result", "r", "risk_mult", "score", "session", "setup"]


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
    if os.path.exists(JOURNAL):                 # header versi lama → arsipkan
        with open(JOURNAL) as f:
            head = f.readline().strip().split(",")
        if head != JOURNAL_COLS:
            os.replace(JOURNAL, JOURNAL.replace(".csv", f"_lama_{int(time.time())}.csv"))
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
            risk_mult=tr.get("risk_mult", 1.0), score=tr.get("score", ""), session=tr.get("session", ""),
            setup=tr.get("setup", "")))


def grade_log(s, now_ms):
    """Catat grade tiap sinyal di file terpisah, supaya journal.csv (rekam jejak) tetap utuh."""
    os.makedirs(STATE_DIR, exist_ok=True)
    new = not os.path.exists(GRADES_FILE)
    with open(GRADES_FILE, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["id", "coin", "side", "grade", "score", "konfluensi", "created_wib"])
        w.writerow([s["id"], s["coin"], "LONG" if s["dir"] == 1 else "SHORT", s["grade"], f"{s['score']:.2f}",
                    "+".join(core.confluences(s)), fmt_wib(now_ms)])


# -----------------------------------------------------------------------------
# Telegram
# -----------------------------------------------------------------------------
class Notifier:
    def __init__(self, enabled):
        self.token = os.getenv("TELEGRAM_BOT_TOKEN")
        self.chat = os.getenv("TELEGRAM_CHAT_ID")
        self.enabled = enabled and self.token and self.chat

    @staticmethod
    def _chunks(text, limit=3900):
        """Telegram membatasi 4096 karakter per pesan: potong per baris."""
        parts, cur = [], ""
        for line in text.split("\n"):
            if len(cur) + len(line) + 1 > limit and cur:
                parts.append(cur)
                cur = ""
            cur += line + "\n"
        if cur.strip():
            parts.append(cur)
        return parts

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
                for part in self._chunks(text):
                    requests.post(f"{base}/sendMessage", data={"chat_id": self.chat, "text": part, "parse_mode": "HTML",
                                                               "disable_web_page_preview": True}, timeout=30)
        except requests.RequestException as ex:
            print(f"[telegram] gagal: {ex}")

    def _text(self, base, text, reply_to=None):
        """Kirim teks (dipotong bila > batas Telegram). Mengembalikan message_id pesan pertama."""
        first = None
        for part in self._chunks(text):
            data = {"chat_id": self.chat, "text": part, "parse_mode": "HTML", "disable_web_page_preview": True}
            if reply_to and first is None:
                data["reply_parameters"] = json.dumps({"message_id": reply_to, "allow_sending_without_reply": True})
            r = requests.post(f"{base}/sendMessage", data=data, timeout=30)
            if first is None:
                first = (r.json().get("result") or {}).get("message_id")
        return first

    def send_signal(self, text, analysis=None, photo=None):
        """
        v3.2: sinyal (format lama) + chart, dengan paragraf analisis di bawahnya.
        Caption foto Telegram maksimal 1024 karakter: kalau muat, analisis digabung di caption yang sama;
        kalau tidak, analisis dikirim sebagai BALASAN tepat di bawah sinyal.
        """
        strip = lambda x: x.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", "")
        print("\n" + strip(text))
        if analysis:
            print("\n" + strip(analysis))
        if not self.enabled:
            return
        base = f"https://api.telegram.org/bot{self.token}"
        try:
            msg_id = None
            if analysis and len(text) + len(analysis) + 2 <= 1024:   # muat dalam 1 caption → gabung
                text, analysis = text + "\n\n" + analysis, None
            if photo:
                with open(photo, "rb") as f:
                    data = {"chat_id": self.chat, "parse_mode": "HTML"}
                    if len(text) <= 1024:
                        data["caption"] = text
                    r = requests.post(f"{base}/sendPhoto", data=data, files={"photo": f}, timeout=30)
                msg_id = (r.json().get("result") or {}).get("message_id")
                if len(text) > 1024:                 # caption kepanjangan: chart dulu, lalu teks sinyal
                    msg_id = self._text(base, text, reply_to=msg_id) or msg_id
            else:
                msg_id = self._text(base, text)
            if analysis:
                self._text(base, analysis, reply_to=msg_id)
        except (requests.RequestException, ValueError) as ex:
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
    "be": "🛡️ Sudah +{be}R → SL digeser ke entry (breakeven){trail_txt}",
    "partial": "💰 TP kena → ambil {pp}% posisi · sisa {rp}% diikuti trailing stop (SL kini {sl})",
    "TRAIL": "🏁 Sisa posisi keluar di trailing stop {exit} · total <b>{r:+.2f}R</b>",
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
                txt = EVENT_TXT[ev].format(entry=core.fp(tr["entry"]), be=cfg["be_at_r"] or 1.5, r=tr.get("r") or 0,
                                           pp=int(cfg["partial_pct"] * 100), rp=int(100 - cfg["partial_pct"] * 100),
                                           sl=core.fp(tr["sl"]),
                                           trail_txt=" & trailing stop aktif" if tr.get("runner") else "",
                                           h=cfg["max_trade_min"] * tr.get("time_mult", 1) // 60,
                                           exit=core.fp(tr.get("exit") or 0),
                                           exp=cfg["entry_expiry_min"] * tr.get("time_mult", 1) // 60)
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
    rp = cfg["risk_pct"] * core.risk_mult(s.get("score", 0), cfg)   # risiko bisa mengikuti skor
    cfg = dict(cfg, risk_pct=rp)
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
    mult = cfg["h1_time_mult"] if s["tf"] == "H1" else 1
    exp = wib(s["created_t"] + cfg["entry_expiry_min"] * 60_000 * mult)
    if s["mode"] == "confirm":
        status = "ENTRY SEKARANG — breakout sudah di-retest & dikonfirmasi"
        exp_txt = f"lewati jika harga sudah lari > 0.5R dari entry"
    elif s["mode"] == "momentum":
        status = "ENTRY SEKARANG — candle breakout baru close"
        exp_txt = f"lewati jika harga sudah lari > 0.5R dari entry"
    else:
        status = "PENDING — pasang limit di level retest"
        exp_txt = None
    lines = [
        f"<b>${s['coin']} PERP — {SIDE[d]}</b> · skor {s['score']:.1f}"
        + (f" · Grade <b>{s['grade']}</b> {GRADE_ICON[s['grade']]}" if s.get("grade") else ""),
        f"🔍 {' + '.join(s['tags'])}",
        f"🧱 Level breakout {core.fp(s['level'])}",
        f"📍 Entry <b>{core.fp(s['entry'])}</b>" + (" (market)" if s["mode"] != "retest" else " (limit)")
        + f" · harga kini {core.fp(s['price'])}",
        f"🛑 SL {core.fp(s['sl'])} (−{sl_pct:.2f}%)",
        (f"🎯 TP {core.fp(s['tp'])} (+{tp_pct:.2f}%) · <b>RR 1:{s['rr']:.1f}</b>" if cfg["exit_mode"] == "fixed" else
         f"🎯 TP {core.fp(s['tp'])} (+{tp_pct:.2f}%, RR 1:{s['rr']:.1f}) → ambil {int(cfg['partial_pct'] * 100)}%, "
         f"sisa trailing {cfg['trail_atr']:g}×ATR" if cfg["exit_mode"] == "partial" else
         f"🎯 Tanpa TP tetap · trailing {cfg['trail_atr']:g}×ATR mulai +{cfg['be_at_r'] or 1.5:g}R "
         f"(acuan likuiditas {core.fp(s['tp'])}, RR 1:{s['rr']:.1f})"),
        f"📌 {status} · " + (exp_txt or f"limit berlaku s/d {exp:%H:%M} WIB"),
        sizing(s, info, cfg),
    ]
    if s["coin"] != "BTC":
        lines.append(f"₿ BTC bias {LBL[btc['h1']]} · TF setup {LBL[btc['m15']]} · korelasi {s['corr']:.2f} · "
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
    plan += f"tutup paksa {cfg['max_trade_min'] * mult // 60} jam"
    lines.append(plan)
    for note in s["notes"]:
        lines.append(f"⚠️ {note}")
    if not s["btc_h1_ok"] and s["coin"] != "BTC":
        lines.append("⚠️ Melawan bias BTC")
    if news:
        lines.append("📰 " + "; ".join(x["text"] for x in news[:2]))
    lines.append("<i>Not Financial Advice</i>")
    return "\n".join(lines)



# -----------------------------------------------------------------------------
# v3.2: paragraf analisis & alasan entry (dikirim di bawah format sinyal)
# -----------------------------------------------------------------------------
GRADE_ICON = {"AAA": "🥇", "AA": "🥈", "A": "🥉"}
def _num(x, nd=1):
    """Angka gaya Indonesia (koma desimal)."""
    return f"{x:.{nd}f}".replace(".", ",")


def _hours(bars, tf_ms):
    h = bars * tf_ms / 3_600_000
    return f"{_num(h, 0 if h >= 10 or h == int(h) else 1)} jam"


def analysis_text(s, info, btc, cfg, news):
    """Satu paragraf ringkas: inti analisis + alasan entry + alasan grade."""
    d, coin, tf = s["dir"], s["coin"], s["tf"]
    up = d == 1
    fp = core.fp
    bias_tf = "H1" if tf == "M15" else "H4"
    join = lambda xs: ", ".join(xs[:-1]) + " dan " + xs[-1] if len(xs) > 1 else xs[0]

    # 1) Setup: breakout + konfluensi
    conf = [n for n, ok in (("FVG", s["fvg"]), ("Order Block", s["ob_zone"]), ("sweep likuiditas", s["sweep"]),
                            ("kompresi", s["compression"]), (f"equal {'highs' if up else 'lows'}", s["equal"])) if ok]
    t = (f"{coin} breakout {'naik' if up else 'turun'} dari range {_hours(cfg['brk_lookback'], s['tf_ms'])} di "
         f"{fp(s['level'])} dengan candle kuat ({_num(s['brk_rng_atr'])}× ATR, volume {_num(s['vr'])}×)"
         + (f" plus {join(conf)}" if conf else ""))
    # v3.3: konfirmasi & SMT
    ref_name = "ETH" if coin == "BTC" else "BTC"
    v33 = []
    if s.get("confirm_n"):
        v33.append(f"dikonfirmasi {s['confirm_n']} candle close bertahan {'di atas' if up else 'di bawah'} level")
    if s.get("smt") == "confirm":
        v33.append(f"{ref_name} ikut menembus {'high' if up else 'low'}-nya (SMT searah)")
    elif s.get("smt") == "divergence":
        v33.append(f"{ref_name} belum ikut menembus (divergensi SMT)")
    t += ("; " + join(v33) + ". ") if v33 else ". "

    # 2) Konteks yang penting saja
    trend_ok = s.get("htf_bias") == d
    btc_ok = coin == "BTC" or s["btc_h1_ok"]
    if coin == "BTC":
        ctx = [f"Tren {bias_tf} {'searah' if trend_ok else 'belum searah'}"]
    elif trend_ok and btc_ok:
        ctx = [f"Tren {bias_tf} dan BTC searah"]
    else:
        ctx = [f"Tren {bias_tf} {'searah' if trend_ok else 'belum searah'}", f"BTC {'searah' if btc_ok else 'berlawanan'}"]
    f = s["funding"]
    if f * d > cfg["funding_crowded"]:
        ctx.append("funding sudah crowded searah posisi")
    elif f * d < 0:
        ctx.append("funding berlawanan (bahan bakar squeeze)")
    if s.get("oi_chg") is not None and s.get("px_chg") is not None and s["px_chg"] * d > 0 and abs(s["oi_chg"]) >= 1:
        ctx.append("OI naik mendukung" if s["oi_chg"] > 0 else "OI turun (dorongan lemah)")
    if cfg["block_htf_obstacle"]:
        ctx.append("tidak ada rintangan H4/Daily sebelum TP")
    t += ", ".join(ctx) + ". "

    # 3) Entry, SL, TP
    src = {"htf": "level likuiditas H4/Daily", "swing": f"swing {'high' if up else 'low'} berikutnya",
           "measured": "target measured move", "cap": f"batas {_num(cfg['max_rr'], 0)}R"}.get(s.get("tp_src"), "likuiditas berikutnya")
    if s["mode"] == "retest":
        t += (f"Entry limit {fp(s['entry'])} di retest ({'resistance jadi support' if up else 'support jadi resistance'}), ")
    else:
        t += f"Entry market sekitar {fp(s['entry'])}, "
    sw = s.get("sl_swing")
    sup = "support" if up else "resistance"
    if s.get("sl_type") == "structure":
        sl_txt = (f"SL {fp(s['sl'])} {'di bawah swing low' if up else 'di atas swing high'} {fp(sw)} "
                  f"({sup} sebelumnya) + buffer anti-sweep")
    elif s.get("sl_type") == "atr_ok":
        sl_txt = f"SL {fp(s['sl'])} di balik level, sudah melewati {sup} sebelumnya"
    elif s.get("sl_type") == "atr_far":
        sl_txt = f"SL {fp(s['sl'])} di balik level ({sup} sebelumnya terlalu jauh)"
    else:
        sl_txt = f"SL {fp(s['sl'])} di balik level"
    t += f"{sl_txt}, TP {fp(s['tp'])} di {src} (RR 1:{_num(s['rr'])}). "

    # 4) Grade: alasan singkat
    g = s.get("grade", "A")
    notes = s.get("notes") or []
    if g == "AAA":
        why = "skor tinggi, konfluensi lengkap, searah BTC, tanpa peringatan"
    else:
        lim = []
        if not btc_ok:
            lim.append("melawan BTC")
        if notes:
            lim.append("ada peringatan ⚠️")
        if len(core.confluences(s)) < cfg["grade_aaa_min_confluence"]:
            lim.append("konfluensi kurang")
        if s["score"] < cfg["grade_aaa_score"]:
            lim.insert(0, f"skor {_num(s['score'])}")
        why = join(lim) if lim else f"skor {_num(s['score'])}"
    t += f"Grade {g}: {why}."
    warn = (["akhir pekan"] if core.is_weekend(s["created_t"]) else []) + (["ada rilis berita"] if news else [])
    if s.get("smt") == "divergence":
        warn.append(f"{ref_name} tidak ikut breakout (risiko false break)")
    if warn:
        t += f" Waspadai {join(warn)}."
    return "📝 <b>Analisis:</b> " + html.escape(t, quote=False)


# -----------------------------------------------------------------------------
# Ringkasan harian
# -----------------------------------------------------------------------------
def fmt_stats(title, rows):
    trades = [dict(result=r["result"], r=float(r["r"]) * float(r.get("risk_mult") or 1))
              for r in rows if r["r"] not in ("", None)]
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
        "<b>📒 RINGKASAN HARIAN — Breakout Scanner</b>",
        f"₿ BTC bias {LBL[btc['h1']]} · TF setup {LBL[btc['m15']]} · 1 jam {btc['move_pct']:+.2f}%",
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
    tf15 = cfg["setup_tf"] == "15m"

    def series(coin, h1=None):
        """(ltf setup, candle bias, ctx H1) sesuai setup_tf."""
        h1 = h1 or client.candles(coin, "1h", cfg["h1_bars"], now_ms)
        if tf15:
            return client.candles(coin, "15m", cfg["m15_bars"], now_ms), h1, h1
        return h1, h1.resample(core.MS["4h"]), h1

    btc_ltf, btc_bias, btc_ctx = series("BTC")

    _eth = {}

    def eth_ltf():
        """v3.3: pembanding SMT untuk BTC (diambil hanya jika BTC punya kandidat breakout)."""
        if "c" not in _eth:
            try:
                _eth["c"] = client.candles("ETH", "15m" if tf15 else "1h",
                                           cfg["m15_bars"] if tf15 else cfg["h1_bars"], now_ms)
            except Exception as ex:
                print(f"[smt] ETH tidak terbaca: {ex}")
                _eth["c"] = None
        return _eth["c"]
    btc = core.btc_context(btc_ltf, btc_bias, cfg)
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
            ltf, bias_c, ctx = (btc_ltf, btc_bias, btc_ctx) if coin == "BTC" else series(coin)
            s = core.find_breakout(coin, ltf, bias_c, ctx, cfg, ref=eth_ltf if coin == "BTC" else btc_ltf)
            if not s or s["id"] in st["seen"] or s["id"] in st["signals"]:
                continue
            if any(x["coin"] == coin for x in st["signals"].values()):
                continue                            # satu sinyal aktif per koin
            d = s["dir"]
            s["corr"], s["rs"] = (1.0, 0.0) if coin == "BTC" else core.btc_relation(ltf, btc_ltf, cfg)
            s["btc_h1_ok"] = coin == "BTC" or btc["h1"] in (0, d)
            s["btc_m15_ok"] = coin == "BTC" or btc["m15"] in (0, d)
            if cfg["require_btc_alignment"] and not s["btc_h1_ok"]:
                continue
            if btc["shock"] == -d and s["corr"] >= 0.5:
                continue
            if s["mode"] != "retest" and now_ms - s["created_t"] > 20 * 60_000:
                continue                            # sinyal entry market sudah basi (>20 menit)
            weekend_strict = weekend and cfg["weekend_mode"] == "strict"
            if weekend_strict and s["rr"] < 3:
                continue
            s["funding"] = info["funding"]
            s["dom"], s["dom_chg"] = dom, dom_chg
            s["oi_chg"], s["px_chg"] = oi_change(st, coin, now_ms, cfg, info)
            extra, s["notes"] = extra_score(s, cfg)
            s["score"] = core.base_score(s) + extra
            s["grade"], s["grade_why"] = core.grade(s, cfg)      # v3.2: label kualitas (tidak memfilter)
            s["session"] = session
            s["ltf"] = ltf
            if s["score"] >= cfg["min_score"] + (1 if weekend_strict else 0):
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
        png = core.chart(s, s["ltf"], os.path.join(OUT_DIR, f"{wib(now_ms):%Y%m%d_%H%M}_{s['coin']}.png"))
        analysis = analysis_text(s, info, btc, cfg, news) if cfg.get("analysis_text", True) else None
        notifier.send_signal(signal_text(s, info, btc, cfg, news), analysis, png)
        tr = core.new_trade(s, cfg)
        tr.update(score=round(s["score"], 2), session=session, setup="+".join(s["tags"]), corr=round(s["corr"], 2),
                  risk_mult=core.risk_mult(s["score"], cfg), grade=s["grade"])
        grade_log(s, now_ms)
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
