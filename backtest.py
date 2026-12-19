#!/usr/bin/env python3
"""
BACKTEST SMC v2
===============
Menguji aturan yang SAMA dengan scanner live (smc_core.find_setup + step_trade) ke data historis
Hyperliquid, candle demi candle, tanpa melihat masa depan.

Yang diuji : struktur (BOS/OB/FVG/sweep/premium-discount/rintangan HTF), RR, filter BTC, sesi,
             entry limit, SL/TP, breakeven, kadaluarsa, tutup paksa, fee.
Yang TIDAK : funding/OI/orderbook (tidak ada data historis gratis), konfirmasi M5
             (data M5 Hyperliquid hanya ~17 hari), batas slot portofolio & rem harian.
Hyperliquid hanya menyimpan 5000 candle terakhir per TF → M15 maksimal ±50 hari.

  python backtest.py                 # 20 koin teratas, 45 hari
  python backtest.py --days 30 --coins 10
  python backtest.py --demo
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


def backtest_coin(coin, m15, h1, btc_m15, btc_h1, cfg):
    trades, open_tr, seen = [], None, set()
    tf = m15.tf
    for i in range(WARM, len(m15)):
        t, close_t = m15.t[i], m15.t[i] + tf
        if open_tr:
            core.step_trade(open_tr, t, m15.h[i], m15.l[i], m15.c[i], tf, cfg)
            if open_tr["status"] in ("closed", "expired", "cancelled"):
                trades.append(open_tr)
                open_tr = None
            continue
        win = m15.slice(i - WARM + 1, i + 1)
        hw = h1.upto(close_t, cfg["h1_bars"])
        s = core.find_setup(coin, win, hw, cfg)
        if not s or s["id"] in seen:
            continue
        seen.add(s["id"])
        sess = core.session_of(close_t, cfg)
        if sess not in cfg["trade_sessions"]:
            continue
        weekend = core.is_weekend(close_t)
        if weekend and (cfg["weekend_mode"] == "off" or (cfg["weekend_mode"] == "strict" and s["rr"] < 3)):
            continue
        d = s["dir"]
        bm = btc_m15.upto(close_t, WARM)
        bh = btc_h1.upto(close_t, cfg["h1_bars"])
        btc = core.btc_context(bm, bh, cfg)
        corr, rs = (1.0, 0.0) if coin == "BTC" else core.btc_relation(win, bm, cfg)
        h1_ok = coin == "BTC" or btc["h1"] in (0, d)
        m15_ok = coin == "BTC" or btc["m15"] in (0, d)
        if cfg["require_btc_alignment"] and not h1_ok:
            continue
        if btc["shock"] == -d and corr >= 0.5:
            continue
        score = core.base_score(s) + max(0.0, corr) * ((1.5 if h1_ok else -2.0) + (0.5 if m15_ok else -0.5)) \
            + 0.6 * (rs * d > 0)
        if score < cfg["min_score"]:
            continue
        open_tr = core.new_trade(s)
        open_tr.update(score=round(score, 2), session=sess, setup="+".join(s["tags"]))
    if open_tr:
        trades.append(open_tr)
    return trades


def line(title, trades):
    s = core.stats(trades)
    if not s["n"]:
        return f"{title}: 0 trade"
    pf = "∞" if s["pf"] == float("inf") else f"{s['pf']:.2f}"
    return (f"{title}: {s['n']} trade · win {s['win_rate']:.0f}% · rata2 {s['avg_r']:+.2f}R · "
            f"total {s['total_r']:+.1f}R · PF {pf} · DD {s['max_dd']:.1f}R")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=45)
    ap.add_argument("--coins", type=int, default=CONFIG["top_n_by_volume"])
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--no-telegram", action="store_true")
    a = ap.parse_args()
    cfg = dict(CONFIG, top_n_by_volume=a.coins)
    days = min(a.days, 50)
    client = core.DemoClient(history_days=days + 8) if a.demo else core.HyperliquidClient(cfg["request_pause"])
    t0 = time.time()

    uni = client.universe(cfg)
    m15_bars = days * 96 + WARM
    h1_bars = days * 24 + cfg["h1_bars"] + 24
    btc_m15 = client.candles("BTC", "15m", m15_bars)
    btc_h1 = client.candles("BTC", "1h", h1_bars)
    all_trades = []
    for u in uni:
        coin = u["coin"]
        try:
            m15 = btc_m15 if coin == "BTC" else client.candles(coin, "15m", m15_bars)
            h1 = btc_h1 if coin == "BTC" else client.candles(coin, "1h", h1_bars)
            if len(m15) < WARM + 100:
                continue
            tr = backtest_coin(coin, m15, h1, btc_m15, btc_h1, cfg)
            all_trades += tr
            print(line(f"{coin:>6}", tr))
        except Exception as ex:
            print(f"[skip] {coin}: {ex}")

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, "backtest_trades.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["coin", "side", "created_wib", "fill_wib", "exit_wib", "entry", "sl", "tp", "rr_plan",
                    "result", "r", "score", "session", "setup"])
        for t in sorted(all_trades, key=lambda x: x["created_t"]):
            w.writerow([t["coin"], "LONG" if t["dir"] == 1 else "SHORT", fmt_wib(t["created_t"]),
                        fmt_wib(t.get("fill_t")), fmt_wib(t.get("exit_t")), core.fp(t["entry"]), core.fp(t["sl0"]),
                        core.fp(t["tp"]), f"{t['rr']:.2f}", t.get("result") or t["status"].upper(),
                        "" if t.get("r") is None else t["r"], t["score"], t["session"], t["setup"]])

    done = [t for t in all_trades if t.get("result")]
    unfilled = sum(t["status"] in ("expired", "cancelled") for t in all_trades)
    s = core.stats(done)
    groups = defaultdict(list)
    for t in done:
        groups[("sesi", t["session"])].append(t)
        groups[("arah", "LONG" if t["dir"] == 1 else "SHORT")].append(t)
        groups[("FVG", "dengan FVG" if "FVG" in t["setup"] else "tanpa FVG")].append(t)
        groups[("Sweep", "dengan sweep" if "Sweep" in t["setup"] else "tanpa sweep")].append(t)
    best = sorted({t["coin"] for t in done}, key=lambda c: -sum(x["r"] for x in done if x["coin"] == c))

    rep = [
        f"<b>🧪 BACKTEST SMC v2 — {days} hari, {len(uni)} koin{' (DEMO)' if a.demo else ''}</b>",
        line("Total", done),
        f"Sinyal tidak terisi/batal: {unfilled} · TP {s.get('tp', 0)} · SL {s.get('sl', 0)} · "
        f"BE {s.get('be', 0)} · Time {s.get('time', 0)}",
        "",
        *[line(f"{k[0]} {k[1]}", v) for k, v in sorted(groups.items())],
        "",
        "Terbaik: " + ", ".join(f"{c} {sum(x['r'] for x in done if x['coin'] == c):+.1f}R" for c in best[:3]),
        "Terburuk: " + ", ".join(f"{c} {sum(x['r'] for x in done if x['coin'] == c):+.1f}R" for c in best[-3:][::-1]),
        "",
    ]
    if s.get("n", 0) < 30:
        rep.append("⚠️ Sampel < 30 trade — belum bisa disimpulkan.")
    elif s["avg_r"] > 0.15:
        rep.append("✅ Ekspektansi positif. Lanjut paper trade untuk konfirmasi di kondisi live.")
    elif s["avg_r"] > 0:
        rep.append("🟡 Ekspektansi tipis — rawan habis oleh slippage. Perketat filter (min_score, sesi).")
    else:
        rep.append("❌ Ekspektansi negatif dengan aturan ini. Jangan dipakai live; ubah config lalu uji ulang.")
    rep.append(f"<i>Durasi {time.time() - t0:.0f} detik. Detail per trade: backtest_trades.csv</i>")
    text = "\n".join(rep)
    with open(os.path.join(OUT_DIR, "backtest_report.txt"), "w") as f:
        f.write(text.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", ""))
    Notifier(not a.no_telegram).send(text)


if __name__ == "__main__":
    main()
