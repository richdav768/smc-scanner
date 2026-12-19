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
SETUP_KEYS = ("swing_len", "breakout_by", "max_bos_age_m15", "ob_mode", "ob_lookback", "fvg_min_atr", "fvg_max_fill",
              "displacement_atr", "require_sweep", "sl_buffer_atr", "min_risk_atr", "max_risk_atr", "min_rr",
              "use_premium_discount", "pd_range_h4_bars", "block_htf_obstacle", "max_entry_distance_atr", "h1_bars")
_CACHE = {}


def cached_setup(coin, i, m15, h1, close_t, cfg):
    """Hasil find_setup disimpan agar varian yang tidak mengubah deteksi setup tidak dihitung ulang."""
    key = (coin, i, tuple(cfg.get(k) for k in SETUP_KEYS))
    if key not in _CACHE:
        _CACHE[key] = core.find_setup(coin, m15.slice(i - WARM + 1, i + 1), h1.upto(close_t, cfg["h1_bars"]), cfg)
    return _CACHE[key]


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
        s = cached_setup(coin, i, m15, h1, close_t, cfg)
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
        corr, rs = (1.0, 0.0) if coin == "BTC" else core.btc_relation(m15.slice(i - WARM + 1, i + 1), bm, cfg)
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


# Mode eksperimen: tiap varian hanya mengubah SATU hal dari config (kecuali "kombinasi").
EXPERIMENTS = [
    ("Baseline (config sekarang)", {}),
    ("SL lebih lebar (min 1xATR, buffer 0.3)", dict(min_risk_atr=1.0, sl_buffer_atr=0.3)),
    ("Wajib searah BTC H1", dict(require_btc_alignment=True)),
    ("Tanpa breakeven", dict(be_at_r=0)),
    ("Breakeven lebih awal (+1R)", dict(be_at_r=1.0)),
    ("Hanya sesi London", dict(trade_sessions=["london"])),
    ("Skor minimal 7", dict(min_score=7.0)),
    ("Zona OB = body candle", dict(ob_mode="body")),
    ("Wajib ada liquidity sweep", dict(require_sweep=True)),
    ("Kombinasi: SL lebar + searah BTC", dict(min_risk_atr=1.0, sl_buffer_atr=0.3, require_btc_alignment=True)),
]


def run_experiments(data, base_cfg, days):
    rows = []
    for name, over in EXPERIMENTS:
        cfg = dict(base_cfg, **over)
        trades = []
        for coin, (m15, h1) in data["coins"].items():
            trades += backtest_coin(coin, m15, h1, data["btc_m15"], data["btc_h1"], cfg)
        done = sorted([t for t in trades if t.get("result")], key=lambda t: t["created_t"])
        st = core.stats(done)
        mid = data["start_t"] + (data["end_t"] - data["start_t"]) / 2
        h1s = core.stats([t for t in done if t["created_t"] < mid])
        h2s = core.stats([t for t in done if t["created_t"] >= mid])
        rows.append((name, st, h1s.get("avg_r"), h2s.get("avg_r")))
        print(f"[eksperimen] {name}: {st.get('n', 0)} trade, {st.get('avg_r', 0):+.2f}R")
    rows.sort(key=lambda r: r[1].get("avg_r", -9) if r[1].get("n", 0) >= 15 else -9, reverse=True)
    out = [f"<b>🔬 EKSPERIMEN BACKTEST — {days} hari, {len(data['coins'])} koin</b>",
           "Urut dari rata-rata R terbaik (min 15 trade). P1/P2 = rata2 R paruh pertama/kedua.", ""]
    for name, st, a, b in rows:
        if not st.get("n"):
            out.append(f"• {name}: 0 trade")
            continue
        pf = "∞" if st["pf"] == float("inf") else f"{st['pf']:.2f}"
        stable = "✅" if (a is not None and b is not None and a > 0 and b > 0) else "⚠️"
        p1 = "-" if a is None else f"{a:+.2f}"
        p2 = "-" if b is None else f"{b:+.2f}"
        out.append(f"• <b>{name}</b>\n   {st['n']} trade · win {st['win_rate']:.0f}% · {st['avg_r']:+.2f}R · "
                   f"PF {pf} · DD {st['max_dd']:.1f}R · P1 {p1} / P2 {p2} {stable}")
    out += ["", "✅ = positif di kedua paruh data (lebih bisa dipercaya).",
            "<i>Pilih perubahan yang masuk akal DAN stabil, bukan sekadar angka tertinggi.</i>"]
    return "\n".join(out)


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
    ap.add_argument("--experiments", action="store_true", help="uji beberapa varian config sekaligus")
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
    data = dict(btc_m15=btc_m15, btc_h1=btc_h1, coins={},
                start_t=btc_m15.t[min(WARM, len(btc_m15) - 1)], end_t=btc_m15.t[-1])
    for u in uni:
        coin = u["coin"]
        try:
            m15 = btc_m15 if coin == "BTC" else client.candles(coin, "15m", m15_bars)
            h1 = btc_h1 if coin == "BTC" else client.candles(coin, "1h", h1_bars)
            if len(m15) >= WARM + 100:
                data["coins"][coin] = (m15, h1)
        except Exception as ex:
            print(f"[skip] {coin}: {ex}")
    if a.experiments:
        text = run_experiments(data, cfg, days)
        os.makedirs(OUT_DIR, exist_ok=True)
        with open(os.path.join(OUT_DIR, "experiments_report.txt"), "w") as f:
            f.write(text.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", ""))
        Notifier(not a.no_telegram).send(text)
        return

    all_trades = []
    for coin, (m15, h1) in data["coins"].items():
        try:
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
