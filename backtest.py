#!/usr/bin/env python3
"""
BACKTEST v3 — strategi BREAKOUT
===============================
Menguji aturan deteksi breakout & manajemen trade yang sama dengan scanner live
(smc_core.find_breakout + step_trade), candle demi candle, tanpa melihat masa depan.

Diuji     : breakout, bias HTF, konfluensi (skor), RR bersih, filter BTC, sesi, entry
            (konfirmasi/momentum/retest), SL/TP, breakeven, kadaluarsa, tutup paksa, fee & slippage.
Tidak diuji: funding/OI/orderbook, batas slot portofolio, rem harian, filter berita.
Pelacakan : backtest pakai candle TF setup (M15/H1); live pakai M5 (lebih presisi).
Data      : Hyperliquid hanya menyimpan 5000 candle terakhir → M15 ±50 hari, H1 ±185 hari.

  python backtest.py                         # config sekarang
  python backtest.py --experiments           # bandingkan 10 varian
  python backtest.py --days 45 --days-h1 180 --coins 20
  python backtest.py --demo --experiments
"""
from __future__ import annotations

import argparse
import csv
import os
import time
from collections import defaultdict

from config import CONFIG
import smc_core as core
from scanner import Notifier, fmt_wib

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
WARM = 500
SETUP_KEYS = ("setup_tf", "entry_mode", "brk_lookback", "brk_level_age", "brk_min_atr", "brk_body_ratio",
              "brk_vol_mult", "brk_max_age", "brk_fail_atr", "retest_tol_atr", "retest_sl_atr", "confirm_window",
              "require_htf_bias", "swing_len", "breakout_by", "fvg_min_atr", "compression_atr", "pd_range_h4_bars",
              "block_htf_obstacle", "min_rr", "sl_buffer_atr", "min_risk_atr", "max_risk_atr",
              "max_entry_distance_atr", "maker_fee", "taker_fee", "h1_bars", "max_rr")
_CACHE = {}

# Tiap varian menyebut TF & mode entry secara eksplisit.
EXPERIMENTS = [
    ("M15 · konfirmasi retest", dict(setup_tf="15m", entry_mode="confirm")),
    ("M15 · momentum (entry saat breakout)", dict(setup_tf="15m", entry_mode="momentum")),
    ("M15 · limit di retest", dict(setup_tf="15m", entry_mode="retest")),
    ("H1 · konfirmasi retest", dict(setup_tf="1h", entry_mode="confirm")),
    ("H1 · momentum (entry saat breakout)", dict(setup_tf="1h", entry_mode="momentum")),
    ("H1 · limit di retest", dict(setup_tf="1h", entry_mode="retest")),
    ("M15 · konfirmasi + filter longgar", dict(setup_tf="15m", entry_mode="confirm", brk_vol_mult=1.2, brk_min_atr=1.0)),
    ("M15 · konfirmasi + wajib searah BTC", dict(setup_tf="15m", entry_mode="confirm", require_btc_alignment=True)),
    ("H1 · konfirmasi + wajib searah BTC", dict(setup_tf="1h", entry_mode="confirm", require_btc_alignment=True)),
    ("H1 · konfirmasi + filter longgar", dict(setup_tf="1h", entry_mode="confirm", brk_vol_mult=1.2, brk_min_atr=1.0)),
]


def _bias_series(h1, cfg):
    return h1 if cfg["setup_tf"] == "15m" else h1.resample(core.MS["4h"])


def cached_setup(coin, i, ltf, h1, close_t, cfg):
    key = (coin, i, tuple(cfg.get(k) for k in SETUP_KEYS))
    if key not in _CACHE:
        ctx = h1.upto(close_t, cfg["h1_bars"])
        _CACHE[key] = core.find_breakout(coin, ltf.slice(i - WARM + 1, i + 1), _bias_series(ctx, cfg), ctx, cfg)
    return _CACHE[key]


def backtest_coin(coin, ltf, h1, btc_ltf, btc_h1, cfg):
    trades, open_tr, seen = [], None, set()
    tf = ltf.tf
    for i in range(WARM, len(ltf)):
        t, close_t = ltf.t[i], ltf.t[i] + tf
        if open_tr:
            core.step_trade(open_tr, t, ltf.h[i], ltf.l[i], ltf.c[i], tf, cfg)
            if open_tr["status"] in ("closed", "expired", "cancelled"):
                trades.append(open_tr)
                open_tr = None
            continue
        s = cached_setup(coin, i, ltf, h1, close_t, cfg)
        if not s or s["id"] in seen:
            continue
        seen.add(s["id"])
        sess = core.session_of(close_t, cfg)
        if sess not in cfg["trade_sessions"]:
            continue
        weekend = core.is_weekend(close_t)
        strict = weekend and cfg["weekend_mode"] == "strict"
        if (weekend and cfg["weekend_mode"] == "off") or (strict and s["rr"] < 3):
            continue
        d = s["dir"]
        bl = btc_ltf.upto(close_t, WARM)
        bh = btc_h1.upto(close_t, cfg["h1_bars"])
        btc = core.btc_context(bl, _bias_series(bh, cfg), cfg)
        win = ltf.slice(i - WARM + 1, i + 1)
        corr, rs = (1.0, 0.0) if coin == "BTC" else core.btc_relation(win, bl, cfg)
        h_ok = coin == "BTC" or btc["h1"] in (0, d)
        l_ok = coin == "BTC" or btc["m15"] in (0, d)
        if cfg["require_btc_alignment"] and not h_ok:
            continue
        if btc["shock"] == -d and corr >= 0.5:
            continue
        score = core.base_score(s) + max(0.0, corr) * ((1.5 if h_ok else -2.0) + (0.5 if l_ok else -0.5)) \
            + 0.6 * (rs * d > 0)
        if score < cfg["min_score"] + (1 if strict else 0):
            continue
        open_tr = core.new_trade(s, cfg)
        open_tr.update(score=round(score, 2), session=sess, setup="+".join(s["tags"]))
    if open_tr:
        trades.append(open_tr)
    return trades


def run_variant(data, cfg):
    tf15 = cfg["setup_tf"] == "15m"
    trades = []
    for coin, (m15, h1) in data["coins"].items():
        ltf = m15 if tf15 else h1
        if len(ltf) < WARM + 100:
            continue
        trades += backtest_coin(coin, ltf, h1, data["btc_m15"] if tf15 else data["btc_h1"], data["btc_h1"], cfg)
    return trades


def line(title, trades):
    s = core.stats(trades)
    if not s["n"]:
        return f"{title}: 0 trade"
    pf = "∞" if s["pf"] == float("inf") else f"{s['pf']:.2f}"
    return (f"{title}: {s['n']} trade · win {s['win_rate']:.0f}% · rata2 {s['avg_r']:+.2f}R · "
            f"total {s['total_r']:+.1f}R · PF {pf} · DD {s['max_dd']:.1f}R")


def run_experiments(data, base_cfg, days, days_h1):
    rows = []
    for name, over in EXPERIMENTS:
        cfg = dict(base_cfg, **over)
        done = sorted([t for t in run_variant(data, cfg) if t.get("result")], key=lambda t: t["created_t"])
        ser = data["btc_m15"] if cfg["setup_tf"] == "15m" else data["btc_h1"]
        t0, t1 = ser.t[min(WARM, len(ser) - 1)], ser.t[-1]
        mid = t0 + (t1 - t0) / 2
        st = core.stats(done)
        a = core.stats([t for t in done if t["created_t"] < mid]).get("avg_r")
        b = core.stats([t for t in done if t["created_t"] >= mid]).get("avg_r")
        rows.append((name, st, a, b))
        print(f"[eksperimen] {name}: {st.get('n', 0)} trade, {st.get('avg_r', 0):+.2f}R")
    rows.sort(key=lambda r: r[1].get("avg_r", -9) if r[1].get("n", 0) >= 15 else -9 + r[1].get("n", 0) / 100,
              reverse=True)
    out = [f"<b>🔬 EKSPERIMEN BREAKOUT — M15 {days} hari · H1 {days_h1} hari · {len(data['coins'])} koin</b>",
           "Urut dari rata-rata R terbaik (min 15 trade). P1/P2 = rata2 R paruh pertama/kedua.", ""]
    for name, st, a, b in rows:
        if not st.get("n"):
            out.append(f"• {name}: 0 trade")
            continue
        pf = "∞" if st["pf"] == float("inf") else f"{st['pf']:.2f}"
        ok = a is not None and b is not None and a > 0 and b > 0 and st["n"] >= 15
        out.append(f"• <b>{name}</b>\n   {st['n']} trade · win {st['win_rate']:.0f}% · {st['avg_r']:+.2f}R · "
                   f"PF {pf} · DD {st['max_dd']:.1f}R · P1 {'-' if a is None else f'{a:+.2f}'} / "
                   f"P2 {'-' if b is None else f'{b:+.2f}'} {'✅' if ok else '⚠️'}")
    out += ["", "✅ = positif di kedua paruh data & ≥15 trade.",
            "<i>Pilih yang masuk akal DAN stabil, bukan sekadar angka tertinggi.</i>"]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=45, help="hari data M15 (maks 50)")
    ap.add_argument("--days-h1", type=int, default=180, help="hari data H1 (maks 185)")
    ap.add_argument("--coins", type=int, default=CONFIG["top_n_by_volume"])
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--no-telegram", action="store_true")
    ap.add_argument("--experiments", action="store_true")
    a = ap.parse_args()
    cfg = dict(CONFIG, top_n_by_volume=a.coins)
    days, days_h1 = min(a.days, 50), min(a.days_h1, 185)
    need_m15 = a.experiments or cfg["setup_tf"] == "15m"
    need_long_h1 = a.experiments or cfg["setup_tf"] == "1h"
    h1_days = days_h1 if need_long_h1 else days
    client = core.DemoClient(history_days=max(days, h1_days) + 25) if a.demo else core.HyperliquidClient(cfg["request_pause"])
    t0 = time.time()

    uni = client.universe(cfg)
    m15_bars = days * 96 + WARM
    h1_bars = h1_days * 24 + WARM + 24
    btc_m15 = client.candles("BTC", "15m", m15_bars) if need_m15 else None
    btc_h1 = client.candles("BTC", "1h", h1_bars)
    data = dict(btc_m15=btc_m15, btc_h1=btc_h1, coins={})
    for u in uni:
        coin = u["coin"]
        try:
            m15 = (btc_m15 if coin == "BTC" else client.candles(coin, "15m", m15_bars)) if need_m15 else None
            h1 = btc_h1 if coin == "BTC" else client.candles(coin, "1h", h1_bars)
            data["coins"][coin] = (m15, h1)
        except Exception as ex:
            print(f"[skip] {coin}: {ex}")

    os.makedirs(OUT_DIR, exist_ok=True)
    if a.experiments:
        text = run_experiments(data, cfg, days, days_h1)
        text += f"\n<i>Durasi {time.time() - t0:.0f} detik.</i>"
        with open(os.path.join(OUT_DIR, "experiments_report.txt"), "w") as f:
            f.write(text.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", ""))
        Notifier(not a.no_telegram).send(text)
        return

    all_trades = run_variant(data, cfg)
    with open(os.path.join(OUT_DIR, "backtest_trades.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["coin", "side", "mode", "created_wib", "fill_wib", "exit_wib", "entry", "sl", "tp", "rr_plan",
                    "result", "r", "score", "session", "setup"])
        for t in sorted(all_trades, key=lambda x: x["created_t"]):
            w.writerow([t["coin"], "LONG" if t["dir"] == 1 else "SHORT", t["mode"], fmt_wib(t["created_t"]),
                        fmt_wib(t.get("fill_t")), fmt_wib(t.get("exit_t")), core.fp(t["entry"]), core.fp(t["sl0"]),
                        core.fp(t["tp"]), f"{t['rr']:.2f}", t.get("result") or t["status"].upper(),
                        "" if t.get("r") is None else t["r"], t["score"], t["session"], t["setup"]])
    done = [t for t in all_trades if t.get("result")]
    s = core.stats(done)
    groups = defaultdict(list)
    for t in done:
        groups[("sesi", t["session"])].append(t)
        groups[("arah", "LONG" if t["dir"] == 1 else "SHORT")].append(t)
        for tag in ("FVG", "OB", "Sweep", "Kompresi"):
            groups[(tag, "ada" if tag in t["setup"] else "tidak")].append(t)
    period = days if cfg["setup_tf"] == "15m" else h1_days
    rep = [f"<b>🧪 BACKTEST BREAKOUT — {cfg['setup_tf']} · {cfg['entry_mode']} · {period} hari · "
           f"{len(data['coins'])} koin{' (DEMO)' if a.demo else ''}</b>",
           line("Total", done),
           f"Batal/tidak terisi: {sum(t['status'] in ('expired', 'cancelled') for t in all_trades)} · "
           f"TP {s.get('tp', 0)} · SL {s.get('sl', 0)} · BE {s.get('be', 0)} · Time {s.get('time', 0)}", ""]
    rep += [line(f"{k[0]} {k[1]}", v) for k, v in sorted(groups.items())]
    rep.append("")
    if s.get("n", 0) < 30:
        rep.append("⚠️ Sampel < 30 trade — belum bisa disimpulkan.")
    elif s["avg_r"] > 0.15:
        rep.append("✅ Ekspektansi positif. Lanjut paper trade untuk konfirmasi live.")
    elif s["avg_r"] > 0:
        rep.append("🟡 Ekspektansi tipis — rawan habis oleh slippage.")
    else:
        rep.append("❌ Ekspektansi negatif. Jangan dipakai live.")
    rep.append(f"<i>Durasi {time.time() - t0:.0f} detik. Detail: backtest_trades.csv</i>")
    text = "\n".join(rep)
    with open(os.path.join(OUT_DIR, "backtest_report.txt"), "w") as f:
        f.write(text.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", ""))
    Notifier(not a.no_telegram).send(text)


if __name__ == "__main__":
    main()
