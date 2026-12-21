#!/usr/bin/env python3
"""
BACKTEST v3.3 — strategi BREAKOUT, simulasi PORTOFOLIO
======================================================
Menguji aturan yang sama dengan scanner live (smc_core.find_breakout + step_trade), candle demi candle,
tanpa melihat masa depan, dan SEMUA KOIN BERSAMAAN seperti di live:
  - maksimal `max_open_signals` sinyal aktif (termasuk limit yang belum terisi),
  - maksimal `max_same_dir_correlated` sinyal searah pada koin berkorelasi tinggi ke BTC,
  - rem harian setelah `daily_max_losses` SL,
  - satu sinyal aktif per koin; jika beberapa sinyal muncul bersamaan, skor tertinggi didahulukan.

Uji data baru (out-of-sample): 70% awal = data "latihan" (IS), 30% akhir = data "ujian" (OOS).
Pilih pengaturan berdasarkan IS, lalu percaya hanya jika OOS juga positif.

Tidak diuji: funding/OI/orderbook, dominance, filter berita (tidak ada data historis gratis).
Pelacakan: backtest pakai candle TF setup (M15/H1); live pakai M5.
Data: Hyperliquid hanya menyimpan 5000 candle terakhir → M15 ±50 hari, H1 ±185 hari.

  python backtest.py                    # config sekarang, laporan lengkap + grafik equity
  python backtest.py --experiments      # bandingkan 11 varian (eksperimen lama, fitur v3.3 dimatikan)
  python backtest.py --experiments v33  # v3.3: uji konfirmasi close, SMT, dan SL struktur satu per satu
  python backtest.py --demo --experiments
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import time
from collections import defaultdict

from config import CONFIG
import smc_core as core
from scanner import Notifier, fmt_wib

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
WARM = 500
IS_FRACTION = 0.7
SETUP_KEYS = ("setup_tf", "entry_mode", "brk_lookback", "brk_level_age", "brk_min_atr", "brk_body_ratio",
              "brk_vol_mult", "brk_max_age", "brk_fail_atr", "retest_tol_atr", "retest_sl_atr", "confirm_window",
              "require_htf_bias", "swing_len", "breakout_by", "fvg_min_atr", "compression_atr", "pd_range_h4_bars",
              "block_htf_obstacle", "min_rr", "max_rr", "sl_buffer_atr", "min_risk_atr", "max_risk_atr",
              "max_entry_distance_atr", "maker_fee", "taker_fee", "h1_bars", "regime_er_bars", "regime_vol_bars",
              "confirm_closes", "smt_mode", "smt_min_corr", "btc_corr_bars", "sl_mode", "sl_sweep_buffer_atr")
_CACHE = {}

M15R = dict(setup_tf="15m", entry_mode="retest")
EXPERIMENTS = [
    ("Kandidat M15 retest · TANPA batas portofolio (pembanding)", dict(M15R, _portfolio=False)),
    ("Kandidat M15 retest · exit tetap (baseline)", dict(M15R)),
    ("+ Partial 50% di TP, sisa trailing", dict(M15R, exit_mode="partial")),
    ("+ Full trailing (tanpa TP tetap)", dict(M15R, exit_mode="trail")),
    ("+ Filter rezim (tren & volatilitas)", dict(M15R, use_regime_filter=True)),
    ("+ Filter rezim + partial trailing", dict(M15R, use_regime_filter=True, exit_mode="partial")),
    ("+ Risiko ikut skor (0.5×/1×/1.5×)", dict(M15R, risk_by_score=True)),
    ("+ 30 koin", dict(M15R, top_n_by_volume=30)),
    ("+ Tanpa breakeven", dict(M15R, be_at_r=0)),
    ("Alternatif: M15 konfirmasi + searah BTC + partial", dict(setup_tf="15m", entry_mode="confirm",
                                                                require_btc_alignment=True, exit_mode="partial")),
    ("Kombinasi: rezim + partial + risiko skor + 30 koin", dict(M15R, use_regime_filter=True, exit_mode="partial",
                                                                 risk_by_score=True, top_n_by_volume=30)),
]

# v3.3: fitur anti false-break dimatikan → perilaku v3.2. Dipakai di eksperimen lama supaya artinya tidak berubah.
OFF33 = dict(confirm_closes=0, smt_mode="off", sl_mode="atr")
# v3.3: uji tiap fitur baru satu per satu (di atas pengaturan config sekarang, termasuk exit partial)
EXPERIMENTS_V33 = [
    ("v3.2 · tanpa fitur baru (pembanding)", dict(OFF33)),
    ("+ Konfirmasi 1 close", dict(OFF33, confirm_closes=1)),
    ("+ Konfirmasi 2 close", dict(OFF33, confirm_closes=2)),
    ("+ SMT filter (BTC/ETH)", dict(OFF33, smt_mode="filter")),
    ("+ SL di balik struktur + buffer anti-sweep", dict(OFF33, sl_mode="structure")),
    ("v3.3 lengkap (konfirmasi 2 + SMT + SL struktur)", dict(confirm_closes=2, smt_mode="filter", sl_mode="structure")),
    ("v3.3 ringan (konfirmasi 1 + SMT + SL struktur)", dict(confirm_closes=1, smt_mode="filter", sl_mode="structure")),
]


# -----------------------------------------------------------------------------
# Simulasi
# -----------------------------------------------------------------------------
def _bias_series(h1, cfg):
    return h1 if cfg["setup_tf"] == "15m" else h1.resample(core.MS["4h"])


def cached_setup(coin, i, ltf, h1, close_t, cfg, ref=None):
    """find_breakout tanpa filter rezim (filter rezim dicek terpisah agar cache bisa dipakai ulang).
    ref = deret penuh koin pembanding SMT; find_breakout hanya membaca candle <= candle terakhir koin."""
    key = (coin, i, tuple(cfg.get(k) for k in SETUP_KEYS))
    if key not in _CACHE:
        ctx = h1.upto(close_t, cfg["h1_bars"])
        _CACHE[key] = core.find_breakout(coin, ltf.slice(i - WARM + 1, i + 1), _bias_series(ctx, cfg), ctx,
                                         dict(cfg, use_regime_filter=False), ref=ref)
    return _CACHE[key]


def wib_date(ms):
    return dt.datetime.fromtimestamp(ms / 1000, core.WIB).date()


def simulate(data, cfg, portfolio=True):
    tf15 = cfg["setup_tf"] == "15m"
    coins = [c for c in data["order"] if c in data["coins"]][: cfg["top_n_by_volume"]]
    series = {}
    for coin in coins:
        m15, h1 = data["coins"][coin]
        ltf = m15 if tf15 else h1
        if ltf is None or len(ltf) < WARM + 100:
            continue
        series[coin] = (ltf, h1, {t: i for i, t in enumerate(ltf.t)})
    if not series:
        return [], (0, 0)
    btc_ltf = data["btc_m15"] if tf15 else data["btc_h1"]
    btc_h1 = data["btc_h1"]
    eth = data["coins"].get("ETH")                       # v3.3: pembanding SMT untuk BTC
    eth_ltf = (eth[0] if tf15 else eth[1]) if eth else None
    tf = core.MS["15m"] if tf15 else core.MS["1h"]
    timeline = sorted({t for ltf, _, _ in series.values() for t in ltf.t[WARM:]})
    open_tr, done, seen = {}, [], set()
    losses = defaultdict(int)
    for t in timeline:
        close_t = t + tf
        # 1) jalankan trade yang aktif
        for coin, tr in list(open_tr.items()):
            ltf, _, idx = series[coin]
            i = idx.get(t)
            if i is None:
                continue
            core.step_trade(tr, t, ltf.h[i], ltf.l[i], ltf.c[i], tf, cfg)
            if tr["status"] in ("closed", "expired", "cancelled"):
                if tr.get("result") == "SL":
                    losses[wib_date(tr["exit_t"])] += 1
                done.append(tr)
                del open_tr[coin]
        # 2) rem: sesi, akhir pekan, kerugian harian, slot
        sess = core.session_of(close_t, cfg)
        if sess not in cfg["trade_sessions"]:
            continue
        weekend = core.is_weekend(close_t)
        if weekend and cfg["weekend_mode"] == "off":
            continue
        strict = weekend and cfg["weekend_mode"] == "strict"
        if portfolio and (losses[wib_date(close_t)] >= cfg["daily_max_losses"]
                          or len(open_tr) >= cfg["max_open_signals"]):
            continue
        # 3) kandidat sinyal
        cands, btc = [], None
        for coin, (ltf, h1, idx) in series.items():
            if coin in open_tr:
                continue
            i = idx.get(t)
            if i is None or i < WARM:
                continue
            s = cached_setup(coin, i, ltf, h1, close_t, cfg, ref=eth_ltf if coin == "BTC" else btc_ltf)
            if not s or s["id"] in seen:
                continue
            if cfg["use_regime_filter"] and (s["er"] < cfg["regime_er_min"] or s["vol_ratio"] < cfg["regime_vol_min"]):
                continue
            if strict and s["rr"] < 3:
                continue
            d = s["dir"]
            if btc is None:
                bl = btc_ltf.upto(close_t, WARM)
                btc = (core.btc_context(bl, _bias_series(btc_h1.upto(close_t, cfg["h1_bars"]), cfg), cfg), bl)
            ctx_btc, bl = btc
            corr, rs = (1.0, 0.0) if coin == "BTC" else core.btc_relation(ltf.slice(i - WARM + 1, i + 1), bl, cfg)
            h_ok = coin == "BTC" or ctx_btc["h1"] in (0, d)
            l_ok = coin == "BTC" or ctx_btc["m15"] in (0, d)
            if cfg["require_btc_alignment"] and not h_ok:
                continue
            if ctx_btc["shock"] == -d and corr >= 0.5:
                continue
            score = core.base_score(s) + max(0.0, corr) * ((1.5 if h_ok else -2.0) + (0.5 if l_ok else -0.5)) \
                + 0.6 * (rs * d > 0)
            if score < cfg["min_score"] + (1 if strict else 0):
                continue
            # v3.2: grade (tanpa funding/OI/dominance karena data historisnya tidak tersedia)
            g, _ = core.grade(dict(s, score=score, corr=corr, btc_h1_ok=h_ok, notes=[]), cfg)
            cands.append((score, coin, s, corr, h_ok, g))
        cands.sort(key=lambda x: x[0], reverse=True)
        for score, coin, s, corr, h_ok, g in cands:
            if portfolio:
                if len(open_tr) >= cfg["max_open_signals"]:
                    break
                same = [x for x in open_tr.values() if x["dir"] == s["dir"] and x["corr"] >= 0.6]
                if corr >= 0.6 and len(same) >= cfg["max_same_dir_correlated"]:
                    continue
            tr = core.new_trade(s, cfg)
            tr.update(score=round(score, 2), session=sess, setup="+".join(s["tags"]), corr=round(corr, 2),
                      risk_mult=core.risk_mult(score, cfg), btc_ok=h_ok, er=round(s["er"], 2),
                      vol_ratio=round(s["vol_ratio"], 2), grade=g)
            open_tr[coin] = tr
            seen.add(s["id"])
    done += list(open_tr.values())
    return done, (timeline[0], timeline[-1])


# -----------------------------------------------------------------------------
# Laporan
# -----------------------------------------------------------------------------
def conf_label(t):
    """Seberapa yakin hasilnya bukan kebetulan (t-statistik rata-rata R)."""
    if t < 0:
        return "negatif"
    return "kuat" if t >= 2 else "sedang" if t >= 1 else "lemah"


def summarize(trades, span, cfg):
    done = sorted([t for t in trades if t.get("result")], key=lambda t: t["created_t"])
    w = bool(cfg.get("risk_by_score"))
    split = span[0] + IS_FRACTION * (span[1] - span[0])
    is_tr = [t for t in done if t["created_t"] < split]
    oos_tr = [t for t in done if t["created_t"] >= split]
    days = max((span[1] - span[0]) / 86_400_000, 1)
    st = core.stats(done, w)
    return dict(all=st, is_=core.stats(is_tr, w), oos=core.stats(oos_tr, w), done=done, split=split,
                per_month=(st.get("total_r", 0) / days * 30) if st.get("n") else 0.0, days=days,
                unfilled=sum(t["status"] in ("expired", "cancelled") for t in trades))


def fmt_line(title, st):
    if not st.get("n"):
        return f"{title}: 0 trade"
    pf = "∞" if st["pf"] == float("inf") else f"{st['pf']:.2f}"
    return (f"{title}: {st['n']} trade · win {st['win_rate']:.0f}% · rata2 {st['avg_r']:+.2f}R · "
            f"total {st['total_r']:+.1f}R · PF {pf} · DD {st['max_dd']:.1f}R")


def run_experiments(data, base_cfg, days, which="lama"):
    rows = []
    exps, pre = (EXPERIMENTS_V33, {}) if which == "v33" else (EXPERIMENTS, OFF33)
    for name, over in exps:
        over = dict(over)
        portfolio = over.pop("_portfolio", True)
        cfg = dict(base_cfg)
        cfg.update(pre)
        cfg.update(over)
        trades, span = simulate(data, cfg, portfolio)
        sm = summarize(trades, span, cfg)
        rows.append((name, sm, portfolio))
        print(f"[eksperimen] {name}: {sm['all'].get('n', 0)} trade, {sm['all'].get('avg_r', 0):+.2f}R")
    ref = rows[0]
    ranked = sorted(rows[1:], key=lambda r: r[1]["is_"].get("avg_r", -9) if r[1]["is_"].get("n", 0) >= 20 else -9,
                    reverse=True)
    title = "anti false-break v3.3" if which == "v33" else "M15"
    out = [f"<b>🔬 EKSPERIMEN v3.3 — {title} {days} hari · simulasi portofolio</b>",
           f"IS = {IS_FRACTION:.0%} data awal (latihan) · OOS = {1 - IS_FRACTION:.0%} data akhir (ujian).",
           "Diurutkan dari rata-rata R di IS. ✅ = positif di IS DAN OOS (OOS ≥ 10 trade).", ""]
    for name, sm, _ in [ref] + ranked:
        a, i, o = sm["all"], sm["is_"], sm["oos"]
        if not a.get("n"):
            out.append(f"• {name}: 0 trade")
            continue
        ok = i.get("avg_r", -1) > 0 and o.get("avg_r", -1) > 0 and o.get("n", 0) >= 10
        pf = "∞" if a["pf"] == float("inf") else f"{a['pf']:.2f}"
        out.append(
            f"• <b>{name}</b> {'✅' if ok else '⚠️'}\n"
            f"   {a['n']} trade · win {a['win_rate']:.0f}% · {a['avg_r']:+.2f}R · PF {pf} · DD {a['max_dd']:.1f}R\n"
            f"   IS {i.get('avg_r', 0):+.2f}R ({i.get('n', 0)}) · OOS {o.get('avg_r', 0):+.2f}R ({o.get('n', 0)}) · "
            f"keyakinan {conf_label(a['t_stat'])} (t={a['t_stat']:.1f}) · ≈{sm['per_month']:+.1f}R/bulan")
    out += ["",
            "R/bulan × risiko% = perkiraan % modal per bulan (mis. +10R × 1% ≈ +10%), sebelum slippage live.",
            "<i>Pilih yang ✅ dan masuk akal. Keyakinan 'lemah' = bisa jadi kebetulan → wajib paper trade.</i>"]
    return "\n".join(out)


def equity_chart(sm, cfg, path):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None
    done = sm["done"]
    if not done:
        return None
    w = bool(cfg.get("risk_by_score"))
    xs, ys, eq = [], [], 0.0
    for t in done:
        eq += t["r"] * (t.get("risk_mult", 1.0) if w else 1.0)
        xs.append(dt.datetime.fromtimestamp(t["created_t"] / 1000, core.WIB))
        ys.append(eq)
    fig, ax = plt.subplots(figsize=(10, 4.8), dpi=110)
    fig.patch.set_facecolor("#0b0b0f")
    ax.set_facecolor("#0b0b0f")
    col = "#26a69a" if ys[-1] >= 0 else "#ef5350"
    ax.plot(xs, ys, color=col, linewidth=1.6)
    ax.fill_between(xs, ys, 0, color=col, alpha=0.12)
    ax.axhline(0, color="#555", linewidth=0.8)
    sp = dt.datetime.fromtimestamp(sm["split"] / 1000, core.WIB)
    ax.axvline(sp, color="#f5c542", linestyle="--", linewidth=1)
    ax.text(sp, max(ys + [0]), "  OOS (data ujian) →", color="#f5c542", fontsize=8, va="top")
    ax.set_title(f"Equity backtest (R) · {cfg['setup_tf']} · {cfg['entry_mode']} · exit {cfg['exit_mode']}",
                 color="white", fontsize=11)
    ax.tick_params(colors="#888", labelsize=7)
    for s in ax.spines.values():
        s.set_color("#222")
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(path, facecolor=fig.get_facecolor())
    plt.close(fig)
    return path


def full_report(trades, span, cfg, n_coins, demo, t0):
    sm = summarize(trades, span, cfg)
    a, i, o, done = sm["all"], sm["is_"], sm["oos"], sm["done"]
    w = bool(cfg.get("risk_by_score"))
    R = lambda t: t["r"] * (t.get("risk_mult", 1.0) if w else 1.0)
    lines = [f"<b>🧪 BACKTEST v3.3 — {cfg['setup_tf']} · entry {cfg['entry_mode']} · exit {cfg['exit_mode']} · "
             f"{sm['days']:.0f} hari · {n_coins} koin{' (DEMO)' if demo else ''}</b>",
             "Simulasi portofolio (maks slot, korelasi, rem harian)" + (" · R tertimbang skor" if w else ""), "",
             fmt_line("Total", a)]
    if a.get("n"):
        lines += [f"Keyakinan statistik: {conf_label(a['t_stat'])} (t={a['t_stat']:.1f}) · "
                  f"≈{sm['per_month']:+.1f}R/bulan ≈ {sm['per_month'] * cfg['risk_pct']:+.1f}% modal/bulan "
                  f"@ risiko {cfg['risk_pct']:g}%",
                  f"Hasil: TP {a['tp']} · SL {a['sl']} · BE {a['be']} · Trailing {a['trail']} · Waktu {a['time']} · "
                  f"tidak terisi/batal {sm['unfilled']}",
                  f"Trade terbaik {a['best']:+.2f}R · terburuk {a['worst']:+.2f}R", "",
                  fmt_line(f"IS (latihan {IS_FRACTION:.0%})", i), fmt_line(f"OOS (ujian {1 - IS_FRACTION:.0%})", o), ""]
        # per bulan
        months = defaultdict(list)
        for t in done:
            months[fmt_wib(t["created_t"])[:7]].append(R(t))
        lines.append("<b>Per bulan</b>")
        lines += [f"  {m}: {len(v)} trade · {sum(v):+.1f}R" for m, v in sorted(months.items())]
        # skor
        lines.append("")
        lines.append("<b>Apakah skor berguna?</b> (rata2 R per kelompok skor)")
        by = sorted(done, key=lambda t: t["score"])
        k = max(1, len(by) // 3)
        for name, grp in (("Skor rendah", by[:k]), ("Skor sedang", by[k:2 * k]), ("Skor tinggi", by[2 * k:])):
            if grp:
                lines.append(f"  {name} ({grp[0]['score']:.1f}–{grp[-1]['score']:.1f}): {len(grp)} trade · "
                             f"{sum(t['r'] for t in grp) / len(grp):+.2f}R")
        # v3.2: grade
        lines.append("")
        lines.append("<b>Apakah grade berguna?</b> (tanpa funding/OI/dominance)")
        for g in core.GRADES:
            grp = [t for t in done if t.get("grade") == g]
            if grp:
                lines.append(f"  Grade {g}: {len(grp)} trade · win {sum(R(t) > 0 for t in grp) / len(grp) * 100:.0f}% · "
                             f"rata2 {sum(R(t) for t in grp) / len(grp):+.2f}R · total {sum(R(t) for t in grp):+.1f}R")
            else:
                lines.append(f"  Grade {g}: belum ada trade")
        # kelompok
        groups = defaultdict(list)
        for t in done:
            groups["Arah " + ("LONG" if t["dir"] == 1 else "SHORT")].append(t)
            groups["Sesi " + t["session"]].append(t)
            groups["Searah BTC" if t.get("btc_ok") else "Melawan BTC"].append(t)
            groups["Pasar trending (ER≥0.3)" if t.get("er", 0) >= 0.3 else "Pasar choppy (ER<0.3)"].append(t)
            for tag in ("FVG", "OB", "Sweep", "Kompresi", "SMT✓"):
                groups[f"{tag} {'ada' if tag in t['setup'] else 'tidak'}"].append(t)
        lines += ["", "<b>Rincian kelompok</b>"]
        for name in sorted(groups):
            g = groups[name]
            lines.append(f"  {name}: {len(g)} trade · win {sum(R(t) > 0 for t in g) / len(g) * 100:.0f}% · "
                         f"{sum(R(t) for t in g) / len(g):+.2f}R")
        per_coin = defaultdict(float)
        for t in done:
            per_coin[t["coin"]] += R(t)
        rank = sorted(per_coin.items(), key=lambda x: -x[1])
        lines += ["", "Koin terbaik: " + ", ".join(f"{c} {v:+.1f}R" for c, v in rank[:4]),
                  "Koin terburuk: " + ", ".join(f"{c} {v:+.1f}R" for c, v in rank[-4:][::-1]), ""]
        if a["n"] < 30:
            lines.append("⚠️ Sampel < 30 trade — belum bisa disimpulkan.")
        elif i.get("avg_r", -1) > 0 and o.get("avg_r", -1) > 0:
            lines.append("✅ Positif di data latihan & ujian. Lanjut paper trade 2–4 minggu sebelum uang sungguhan.")
        elif a["avg_r"] > 0:
            lines.append("🟡 Positif total, tapi tidak konsisten di data ujian. Belum layak dipakai.")
        else:
            lines.append("❌ Ekspektansi negatif. Jangan dipakai live.")
    lines.append(f"<i>Durasi {time.time() - t0:.0f} detik. Detail: backtest_trades.csv (Artifacts)</i>")
    return "\n".join(lines), sm


# -----------------------------------------------------------------------------
# MAIN
# -----------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=50, help="hari data M15 (maks 50)")
    ap.add_argument("--days-h1", type=int, default=180, help="hari data H1 (maks 185), dipakai jika setup_tf=1h")
    ap.add_argument("--coins", type=int, default=CONFIG["top_n_by_volume"])
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--no-telegram", action="store_true")
    ap.add_argument("--experiments", nargs="?", const="lama", default=None,
                    help="tanpa nilai = eksperimen lama · v33 = uji fitur anti false-break v3.3")
    a = ap.parse_args()
    cfg = dict(CONFIG, top_n_by_volume=a.coins)
    days, days_h1 = min(a.days, 50), min(a.days_h1, 185)
    tf15 = a.experiments or cfg["setup_tf"] == "15m"
    n_fetch = max([a.coins] + ([o.get("top_n_by_volume", 0) for _, o in EXPERIMENTS] if a.experiments else []))
    h1_days = days if tf15 else days_h1
    client = core.DemoClient(history_days=h1_days + 25) if a.demo else core.HyperliquidClient(cfg["request_pause"])
    t0 = time.time()

    uni = client.universe(dict(cfg, top_n_by_volume=n_fetch))
    m15_bars, h1_bars = days * 96 + WARM, h1_days * 24 + WARM + 24
    btc_m15 = client.candles("BTC", "15m", m15_bars) if tf15 else None
    btc_h1 = client.candles("BTC", "1h", h1_bars)
    data = dict(btc_m15=btc_m15, btc_h1=btc_h1, coins={}, order=[u["coin"] for u in uni])
    for u in uni:
        coin = u["coin"]
        try:
            m15 = (btc_m15 if coin == "BTC" else client.candles(coin, "15m", m15_bars)) if tf15 else None
            h1 = btc_h1 if coin == "BTC" else client.candles(coin, "1h", h1_bars)
            data["coins"][coin] = (m15, h1)
        except Exception as ex:
            print(f"[skip] {coin}: {ex}")
    print(f"[data] {len(data['coins'])} koin dalam {time.time() - t0:.0f} detik")

    os.makedirs(OUT_DIR, exist_ok=True)
    notifier = Notifier(not a.no_telegram)
    if a.experiments:
        text = run_experiments(data, cfg, days, a.experiments) + f"\n<i>Durasi {time.time() - t0:.0f} detik.</i>"
        with open(os.path.join(OUT_DIR, "experiments_report.txt"), "w") as f:
            f.write(text.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", ""))
        notifier.send(text)
        return

    trades, span = simulate(data, cfg, True)
    with open(os.path.join(OUT_DIR, "backtest_trades.csv"), "w", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["coin", "side", "mode", "exit_mode", "created_wib", "fill_wib", "exit_wib", "entry", "sl", "tp",
                     "rr_plan", "result", "r", "risk_mult", "score", "session", "corr", "btc_searah", "er",
                     "vol_ratio", "setup", "grade"])
        for t in sorted(trades, key=lambda x: x["created_t"]):
            wr.writerow([t["coin"], "LONG" if t["dir"] == 1 else "SHORT", t["mode"], t["exit_mode"],
                         fmt_wib(t["created_t"]), fmt_wib(t.get("fill_t")), fmt_wib(t.get("exit_t")),
                         core.fp(t["entry"]), core.fp(t["sl0"]), core.fp(t["tp"]), f"{t['rr']:.2f}",
                         t.get("result") or t["status"].upper(), "" if t.get("r") is None else t["r"],
                         t["risk_mult"], t["score"], t["session"], t["corr"], t["btc_ok"], t["er"], t["vol_ratio"],
                         t["setup"], t.get("grade", "")])
    text, sm = full_report(trades, span, cfg, min(len(data["coins"]), cfg["top_n_by_volume"]), a.demo, t0)
    with open(os.path.join(OUT_DIR, "backtest_report.txt"), "w") as f:
        f.write(text.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", ""))
    png = equity_chart(sm, cfg, os.path.join(OUT_DIR, "equity.png"))
    if png:
        notifier.send(f"📈 Grafik equity backtest — {cfg['setup_tf']} · {cfg['entry_mode']} · exit {cfg['exit_mode']}",
                      png)
    notifier.send(text)


if __name__ == "__main__":
    main()
