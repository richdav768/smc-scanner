#!/usr/bin/env python3
"""
SMC SCANNER — Hyperliquid Perpetuals
====================================
Scan otomatis perp Hyperliquid dengan konsep Smart Money Concept:
  - Bias      : struktur H1 (BOS terakhir) + bias BTC
  - Setup     : BOS M15 + Order Block + Fair Value Gap + liquidity sweep + displacement
  - Trigger   : CHoCH di M5 saat harga masuk zona
  - Filter    : Risk:Reward minimal 1:2.5 ke level likuiditas berikutnya
  - Output    : 3 setup skor tertinggi -> Telegram (teks + chart), juga disimpan di folder out/

Ini alat bantu analisa berbasis aturan, BUKAN saran keuangan.
Selalu paper trade / backtest dulu sebelum pakai uang sungguhan.

Pemakaian:
  python smc_scanner.py            # scan live (butuh akses ke api.hyperliquid.xyz)
  python smc_scanner.py --demo     # pakai data sintetis untuk uji coba
  python smc_scanner.py --no-telegram
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import math
import os
import random
import time

import requests

# ----------------------------------------------------------------------------
# KONFIGURASI — ubah sesuai gaya tradingmu
# ----------------------------------------------------------------------------
CONFIG = dict(
    top_n_by_volume=35,          # scan N perp dengan volume 24 jam terbesar
    min_day_volume_usd=15e6,     # abaikan koin sepi (slippage & manipulasi)
    m15_bars=500,                # ~5 hari M15 (H1 dibentuk dari sini)
    m5_bars=288,                 # ~1 hari M5
    swing_len_m15=3,             # fractal kiri/kanan untuk swing M15/H1
    swing_len_m5=2,
    max_bos_age_m15=48,          # BOS M15 maksimal 12 jam lalu
    max_entry_distance_atr=3.0,  # entry maksimal 3x ATR M15 dari harga sekarang
    min_rr=2.5,                  # syarat RR minimal
    sl_buffer_atr=0.15,          # buffer SL di luar order block
    min_risk_atr=0.3,            # SL terlalu sempit = gampang kena noise
    max_risk_atr=3.0,            # SL terlalu lebar = RR palsu
    risk_pct=1.0,                # risiko per trade (% akun) untuk hitung leverage efektif
    picks=3,
    require_btc_alignment=False, # True = altcoin wajib searah bias BTC H1
    btc_shock_atr=2.0,           # BTC bergerak >= 2x ATR M15 dalam 1 jam = "shock"
    btc_corr_bars=192,           # korelasi return M15 vs BTC (~2 hari)
    rs_bars=24,                  # kekuatan relatif vs BTC (~6 jam)
    news_filter=True,            # cek kalender rilis data ekonomi berdampak tinggi
    request_pause=0.5,           # jeda antar request (rate limit Hyperliquid)
    valid_hours=3,
)

API = "https://api.hyperliquid.xyz/info"
DOMINANCE_API = "https://api.coingecko.com/api/v3/global"
NEWS_FEED = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
WIB = dt.timezone(dt.timedelta(hours=7))
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
BULAN = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]
INTERVAL_MS = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000}


# ----------------------------------------------------------------------------
# DATA
# ----------------------------------------------------------------------------
class Candles:
    """Deret OHLCV sebagai list paralel (cepat & tanpa pandas)."""

    def __init__(self, rows):
        rows = sorted(rows, key=lambda r: r[0])
        self.t = [r[0] for r in rows]
        self.o = [r[1] for r in rows]
        self.h = [r[2] for r in rows]
        self.l = [r[3] for r in rows]
        self.c = [r[4] for r in rows]
        self.v = [r[5] for r in rows]

    def __len__(self):
        return len(self.t)

    def resample(self, ms_new, ms_old):
        """Gabungkan candle kecil jadi TF besar (hanya grup yang lengkap)."""
        per = ms_new // ms_old
        groups = {}
        for i, t in enumerate(self.t):
            groups.setdefault(t // ms_new, []).append(i)
        rows = []
        for key in sorted(groups):
            idx = groups[key]
            if len(idx) < per:
                continue
            rows.append((key * ms_new, self.o[idx[0]], max(self.h[i] for i in idx),
                         min(self.l[i] for i in idx), self.c[idx[-1]], sum(self.v[i] for i in idx)))
        return Candles(rows)


class HyperliquidClient:
    def __init__(self, pause):
        self.pause = pause
        self.s = requests.Session()

    def _post(self, payload, retries=4):
        for attempt in range(retries):
            try:
                r = self.s.post(API, json=payload, timeout=20)
                if r.status_code == 429:
                    time.sleep(5 * (attempt + 1))
                    continue
                r.raise_for_status()
                time.sleep(self.pause)
                return r.json()
            except requests.RequestException:
                if attempt == retries - 1:
                    raise
                time.sleep(2 * (attempt + 1))
        raise RuntimeError("Rate limit Hyperliquid terus-menerus")

    def universe(self):
        meta, ctxs = self._post({"type": "metaAndAssetCtxs"})
        rows = []
        for asset, ctx in zip(meta["universe"], ctxs):
            if asset.get("isDelisted"):
                continue
            rows.append(dict(
                coin=asset["name"],
                max_lev=int(asset.get("maxLeverage", 1)),
                vol=float(ctx.get("dayNtlVlm") or 0),
                funding=float(ctx.get("funding") or 0),
            ))
        rows.sort(key=lambda r: r["vol"], reverse=True)
        rows = [r for r in rows if r["vol"] >= CONFIG["min_day_volume_usd"]]
        return rows[: CONFIG["top_n_by_volume"]]

    def candles(self, coin, interval, bars):
        ms = INTERVAL_MS[interval]
        end = int(time.time() * 1000)
        data = self._post({"type": "candleSnapshot", "req": {
            "coin": coin, "interval": interval, "startTime": end - ms * (bars + 2), "endTime": end}})
        rows = [(int(d["t"]), float(d["o"]), float(d["h"]), float(d["l"]), float(d["c"]), float(d["v"]))
                for d in data if int(d["T"]) < end]          # buang candle yang belum close
        return Candles(rows)


class DemoClient:
    """Data sintetis (random walk dengan tren & impuls) untuk uji coba offline."""

    def __init__(self, seed=7):
        self.seed = seed
        self._cache = {}

    def universe(self):
        coins = ["BTC", "ETH", "SOL", "HYPE", "XRP", "DOGE", "SUI", "LINK", "AVAX", "LDO",
                 "ENA", "WIF", "kPEPE", "ARB", "OP", "TIA", "INJ", "SEI", "APT", "NEAR"]
        return [dict(coin=c, max_lev=random.Random(c).choice([3, 5, 10, 20, 40]),
                     vol=1e9 / (i + 1), funding=0.00001) for i, c in enumerate(coins)]

    def _m5(self, coin):
        if coin not in self._cache:
            rng = random.Random(f"{self.seed}-{coin}")
            n = 500 * 3 + 300
            price = {"BTC": 95000, "ETH": 3400, "kPEPE": 0.012}.get(coin, rng.uniform(0.5, 150))
            drift = rng.choice([-1, 1]) * rng.uniform(0.00002, 0.00012)
            vol = rng.uniform(0.0015, 0.004)
            end = (int(time.time() * 1000) // 900_000) * 900_000
            t0 = end - n * 300_000
            rows = []
            for i in range(n):
                shock = rng.gauss(drift, vol)
                if rng.random() < 0.01:
                    shock += rng.choice([-1, 1]) * vol * rng.uniform(3, 6)
                o = price
                c = price * (1 + shock)
                h = max(o, c) * (1 + abs(rng.gauss(0, vol / 2)))
                low = min(o, c) * (1 - abs(rng.gauss(0, vol / 2)))
                rows.append((t0 + i * 300_000, o, h, low, c, rng.uniform(100, 1000)))
                price = c
            self._cache[coin] = Candles(rows)
        return self._cache[coin]

    def candles(self, coin, interval, bars):
        m5 = self._m5(coin)
        c = m5 if interval == "5m" else m5.resample(INTERVAL_MS[interval], 300_000)
        k = len(c) - bars
        return Candles(list(zip(c.t, c.o, c.h, c.l, c.c, c.v))[max(k, 0):])


# ----------------------------------------------------------------------------
# INDIKATOR & STRUKTUR
# ----------------------------------------------------------------------------
def atr(c: Candles, n=14):
    out, trs = [], []
    for i in range(len(c)):
        pc = c.c[i - 1] if i else c.c[i]
        trs.append(max(c.h[i] - c.l[i], abs(c.h[i] - pc), abs(c.l[i] - pc)))
        w = trs[max(0, i - n + 1): i + 1]
        out.append(sum(w) / len(w))
    return out


def swings(c: Candles, k):
    """Fractal swing high/low (terkonfirmasi setelah k candle di kanannya)."""
    highs, lows = [], []
    for i in range(k, len(c) - k):
        win_h = c.h[i - k: i + k + 1]
        win_l = c.l[i - k: i + k + 1]
        if c.h[i] == max(win_h) and c.h[i] > max(c.h[i - k: i]):
            highs.append(i)
        if c.l[i] == min(win_l) and c.l[i] < min(c.l[i - k: i]):
            lows.append(i)
    return highs, lows


def structure_breaks(c: Candles, k):
    """
    Deteksi BOS/CHoCH berdasarkan CLOSE yang menembus swing terakhir.
    Return: (events, swing_highs, swing_lows)
      event = dict(dir=+1/-1, idx=candle penembus, swing=index swing yang ditembus, kind='BOS'/'CHoCH')
    """
    sh, sl = swings(c, k)
    conf_h = {i + k: i for i in sh}
    conf_l = {i + k: i for i in sl}
    events = []
    last_h = last_l = None
    used_h = used_l = True
    for j in range(len(c)):
        if j in conf_h:
            last_h, used_h = conf_h[j], False
        if j in conf_l:
            last_l, used_l = conf_l[j], False
        if last_h is not None and not used_h and c.c[j] > c.h[last_h]:
            kind = "BOS" if (events and events[-1]["dir"] == 1) else "CHoCH"
            events.append(dict(dir=1, idx=j, swing=last_h, kind=kind))
            used_h = True
        if last_l is not None and not used_l and c.c[j] < c.l[last_l]:
            kind = "BOS" if (events and events[-1]["dir"] == -1) else "CHoCH"
            events.append(dict(dir=-1, idx=j, swing=last_l, kind=kind))
            used_l = True
    return events, sh, sl


def bias(c: Candles, k):
    ev, _, _ = structure_breaks(c, k)
    return ev[-1]["dir"] if ev else 0


# ----------------------------------------------------------------------------
# KONTEKS BTC
# ----------------------------------------------------------------------------
def btc_context(btc_m15: Candles):
    """Bias BTC H1 & M15, pergerakan 1 jam terakhir, dan deteksi shock (pump/dump tajam)."""
    h1 = btc_m15.resample(INTERVAL_MS["1h"], INTERVAL_MS["15m"])
    a = atr(btc_m15)[-1]
    move = btc_m15.c[-1] - btc_m15.c[-5]            # 4 candle M15 = 1 jam
    shock = 0
    if abs(move) >= CONFIG["btc_shock_atr"] * a:
        shock = 1 if move > 0 else -1
    return dict(
        h1=bias(h1, CONFIG["swing_len_m15"]),
        m15=bias(btc_m15, CONFIG["swing_len_m15"]),
        move_pct=move / btc_m15.c[-5] * 100,
        shock=shock,
        m15_candles=btc_m15,
    )


def _returns_by_time(c: Candles):
    return {c.t[i]: c.c[i] / c.c[i - 1] - 1 for i in range(1, len(c))}


def btc_relation(m15: Candles, btc_m15: Candles):
    """Korelasi return M15 dengan BTC + kekuatan relatif (selisih % naik/turun vs BTC)."""
    ra, rb = _returns_by_time(m15), _returns_by_time(btc_m15)
    ts = sorted(set(ra) & set(rb))[-CONFIG["btc_corr_bars"]:]
    corr = 0.0
    if len(ts) > 30:
        x = [ra[t] for t in ts]
        y = [rb[t] for t in ts]
        mx, my = sum(x) / len(x), sum(y) / len(y)
        cov = sum((a - mx) * (b - my) for a, b in zip(x, y))
        vx = sum((a - mx) ** 2 for a in x) ** 0.5
        vy = sum((b - my) ** 2 for b in y) ** 0.5
        corr = cov / (vx * vy) if vx and vy else 0.0
    k = CONFIG["rs_bars"]
    coin_ret = m15.c[-1] / m15.c[-1 - k] - 1
    btc_ret = btc_m15.c[-1] / btc_m15.c[-1 - k] - 1
    return corr, (coin_ret - btc_ret) * 100


def btc_dominance():
    try:
        d = requests.get(DOMINANCE_API, timeout=15).json()["data"]
        return d["market_cap_percentage"]["btc"]
    except Exception:
        return None


# ----------------------------------------------------------------------------
# DETEKSI SETUP SMC
# ----------------------------------------------------------------------------
def find_setup(coin, m15: Candles, h1: Candles, btc, info):
    cfg = CONFIG
    n = len(m15)
    if n < 100 or len(h1) < 30:
        return None
    a = atr(m15)
    events, sh15, sl15 = structure_breaks(m15, cfg["swing_len_m15"])
    if not events:
        return None
    e = events[-1]
    d = e["dir"]
    b = e["idx"]
    if n - 1 - b > cfg["max_bos_age_m15"]:
        return None

    h1_bias = bias(h1, cfg["swing_len_m15"])
    if h1_bias != d:                      # setup M15 harus searah struktur H1
        return None
    btc_bias = btc["h1"]
    if cfg["require_btc_alignment"] and coin != "BTC" and btc_bias not in (0, d):
        return None

    # --- origin impuls (titik terendah/tertinggi antara swing yang ditembus & candle BOS)
    rng_idx = range(e["swing"], b + 1)
    L = min(rng_idx, key=lambda i: m15.l[i]) if d == 1 else max(rng_idx, key=lambda i: m15.h[i])

    # --- order block: candle berlawanan terakhir sebelum impuls
    ob = None
    for i in range(L, max(L - 6, 0), -1):
        if (d == 1 and m15.c[i] < m15.o[i]) or (d == -1 and m15.c[i] > m15.o[i]):
            ob = i
            break
    if ob is None:
        ob = L
    if d == 1:
        ob_lo, ob_hi = min(m15.l[ob], m15.l[L]), m15.h[ob]
    else:
        ob_lo, ob_hi = m15.l[ob], max(m15.h[ob], m15.h[L])

    # OB batal jika ada close menembus sisi jauhnya setelah BOS
    after = range(b + 1, n)
    if any((d == 1 and m15.c[j] < ob_lo) or (d == -1 and m15.c[j] > ob_hi) for j in after):
        return None
    # OB sudah pernah disentuh lalu ditinggal (bukan first touch) -> lewati
    touches = [j for j in after if (d == 1 and m15.l[j] <= ob_hi) or (d == -1 and m15.h[j] >= ob_lo)]
    if touches and touches[0] < n - 4:
        return None

    # --- fair value gap di dalam kaki impuls (belum termitigasi penuh)
    fvgs = []
    for i in range(L + 2, min(b + 3, n)):
        if d == 1 and m15.l[i] > m15.h[i - 2]:
            bot, top = m15.h[i - 2], m15.l[i]
        elif d == -1 and m15.h[i] < m15.l[i - 2]:
            bot, top = m15.h[i], m15.l[i - 2]
        else:
            continue
        if top - bot < 0.1 * a[i]:
            continue
        filled = any((d == 1 and m15.l[j] <= bot) or (d == -1 and m15.h[j] >= top) for j in range(i + 1, n))
        if not filled:
            fvgs.append((bot, top, i))
    fvg = None
    if fvgs:   # FVG terdekat ke OB = konfluensi terkuat
        fvg = min(fvgs, key=lambda f: f[0]) if d == 1 else max(fvgs, key=lambda f: f[1])

    # --- displacement & liquidity sweep
    leg = range(L + 1, b + 1)
    displacement = any(m15.h[i] - m15.l[i] >= 1.5 * a[i] for i in leg) or bool(fvgs)
    prior_l = [p for p in sl15 if L - 40 <= p < L - 1] if d == 1 else [p for p in sh15 if L - 40 <= p < L - 1]
    sweep = False
    if d == 1 and prior_l:
        lvl = min(m15.l[p] for p in prior_l)
        sweep = m15.l[L] < lvl and m15.c[L] > lvl or (m15.l[L] < lvl and m15.c[min(L + 1, n - 1)] > lvl)
    if d == -1 and prior_l:
        lvl = max(m15.h[p] for p in prior_l)
        sweep = m15.h[L] > lvl and m15.c[L] < lvl or (m15.h[L] > lvl and m15.c[min(L + 1, n - 1)] < lvl)

    # --- entry, SL
    atr_now = a[-1]
    confluence = False
    if fvg and fvg[0] <= ob_hi + 0.5 * atr_now and fvg[1] >= ob_lo - 0.5 * atr_now:
        confluence = True
    if confluence:
        ov_lo, ov_hi = max(ob_lo, fvg[0]), min(ob_hi, fvg[1])
        entry = (ov_lo + ov_hi) / 2 if ov_hi > ov_lo else (ob_hi if d == 1 else ob_lo)
    else:
        entry = ob_hi if d == 1 else ob_lo
    sl = ob_lo - cfg["sl_buffer_atr"] * atr_now if d == 1 else ob_hi + cfg["sl_buffer_atr"] * atr_now
    risk = abs(entry - sl)
    if not (cfg["min_risk_atr"] * atr_now <= risk <= cfg["max_risk_atr"] * atr_now):
        return None

    # --- target likuiditas: high/low kaki impuls, lalu swing M15 & H1 berikutnya
    if d == 1:
        leg_ext = max(m15.h[L:])
        h1_sh, _ = swings(h1, cfg["swing_len_m15"])
        levels = sorted({leg_ext, *[m15.h[i] for i in sh15], *[h1.h[i] for i in h1_sh]})
        levels = [x for x in levels if x > entry]
    else:
        leg_ext = min(m15.l[L:])
        _, h1_sl = swings(h1, cfg["swing_len_m15"])
        levels = sorted({leg_ext, *[m15.l[i] for i in sl15], *[h1.l[i] for i in h1_sl]}, reverse=True)
        levels = [x for x in levels if x < entry]
    tp, rr = None, 0.0
    for lvl in levels:
        t = lvl - 0.05 * atr_now * d          # TP sedikit sebelum level (front-run likuiditas)
        r = (t - entry) * d / risk
        if r >= cfg["min_rr"]:
            tp, rr = t, r
            break
    if tp is None:
        return None

    # --- posisi harga sekarang
    price = m15.c[-1]
    if (d == 1 and price <= sl) or (d == -1 and price >= sl):
        return None
    if (d == 1 and price >= tp) or (d == -1 and price <= tp):
        return None
    if (price - entry) / (tp - entry) > 0.5:   # harga sudah >50% jalan ke TP -> setup basi
        return None
    in_zone = (d == 1 and min(m15.l[-3:]) <= ob_hi) or (d == -1 and max(m15.h[-3:]) >= ob_lo)
    dist_atr = max(0.0, (price - entry) * d / atr_now)
    if not in_zone and dist_atr > cfg["max_entry_distance_atr"]:
        return None

    tags = [f"{e['kind']} M15", "Order Block"]
    if fvg:
        tags.append("FVG")
    if sweep:
        tags.append("Liquidity Sweep")
    if displacement:
        tags.append("Displacement")

    return dict(
        coin=coin, dir=d, entry=entry, sl=sl, tp=tp, rr=rr, price=price,
        ob=(ob_lo, ob_hi), fvg=(fvg[0], fvg[1]) if fvg else None, bos_level=m15.h[e["swing"]] if d == 1 else m15.l[e["swing"]],
        bos_idx=b, ob_idx=ob, in_zone=in_zone, dist_atr=dist_atr, confluence=confluence,
        sweep=sweep, displacement=displacement, tags=tags, atr=atr_now,
        btc_aligned=(coin == "BTC" or btc_bias in (0, d)),
        btc_m15_aligned=(coin == "BTC" or btc["m15"] in (0, d)), max_lev=info["max_lev"],
        funding=info["funding"], vol=info["vol"], m5_confirmed=False, m15=m15,
    )


def m5_confirmation(s, m5: Candles):
    """Saat harga di zona: cari CHoCH/BOS M5 searah setup setelah harga menyentuh OB."""
    if len(m5) < 50:
        return False
    d = s["dir"]
    lo, hi = s["ob"]
    touch = [i for i in range(len(m5) - 36, len(m5))
             if (d == 1 and m5.l[i] <= hi) or (d == -1 and m5.h[i] >= lo)]
    if not touch:
        return False
    first = touch[0]
    events, _, _ = structure_breaks(m5, CONFIG["swing_len_m5"])
    return any(ev["dir"] == d and ev["idx"] > first for ev in events)


def score(s):
    corr = max(0.0, s.get("corr", 1.0))        # pengaruh BTC diskalakan dengan korelasi koin ke BTC
    btc = (1.5 if s["btc_aligned"] else -2.0) + (0.5 if s["btc_m15_aligned"] else -0.5)
    rs_ok = (s.get("rs", 0) * s["dir"]) > 0    # long: lebih kuat dari BTC, short: lebih lemah dari BTC
    return (min(s["rr"], 5.0)
            + 1.5 * s["confluence"]
            + 1.0 * s["sweep"]
            + 0.8 * s["displacement"]
            + corr * btc
            + 0.6 * rs_ok
            + 2.0 * s["m5_confirmed"]
            - 0.4 * s["dist_atr"])


# ----------------------------------------------------------------------------
# BERITA (opsional): rilis data ekonomi berdampak tinggi dalam 3 jam ke depan
# ----------------------------------------------------------------------------
def upcoming_news(hours=3):
    try:
        data = requests.get(NEWS_FEED, timeout=15).json()
    except Exception:
        return None
    now = dt.datetime.now(dt.timezone.utc)
    out = []
    for ev in data:
        if ev.get("impact") != "High" or ev.get("country") not in ("USD", "CNY", "GBP", "EUR", "JPY"):
            continue
        try:
            t = dt.datetime.fromisoformat(ev["date"])
        except Exception:
            continue
        if now - dt.timedelta(minutes=30) <= t <= now + dt.timedelta(hours=hours):
            out.append(f"{t.astimezone(WIB):%H:%M} WIB · {ev['country']} {ev['title']}")
    return out


# ----------------------------------------------------------------------------
# OUTPUT
# ----------------------------------------------------------------------------
def fp(x):
    """Format harga 5 angka penting (seperti Hyperliquid)."""
    if x == 0:
        return "0"
    dec = max(0, 4 - int(math.floor(math.log10(abs(x)))))
    return f"{x:,.{dec}f}"


def sizing(s):
    sl_frac = abs(s["entry"] - s["sl"]) / s["entry"]
    eff_lev = (CONFIG["risk_pct"] / 100) / sl_frac
    mm = 1 / (2 * s["max_lev"])                             # perkiraan maintenance margin
    safe = int(1 / (1.5 * sl_frac + mm))                     # likuidasi tetap jauh di luar SL
    return sl_frac * 100, eff_lev, max(1, min(safe, s["max_lev"]))


def block(i, s, valid_until):
    side = "LONG 🟢" if s["dir"] == 1 else "SHORT 🔴"
    sl_pct, eff, safe = sizing(s)
    tp_pct = abs(s["tp"] - s["entry"]) / s["entry"] * 100
    if s["in_zone"] and s["m5_confirmed"]:
        status = "AKTIF — harga di zona + CHoCH M5 ✅"
        rr_now = (s["tp"] - s["price"]) * s["dir"] / abs(s["price"] - s["sl"])
        if rr_now < CONFIG["min_rr"]:
            status += f" (RR dari harga kini 1:{rr_now:.1f}, tunggu retest ke entry)"
    elif s["in_zone"]:
        status = "DI ZONA — tunggu CHoCH M5 sebelum entry"
    else:
        status = f"PENDING — limit di entry (harga {s['dist_atr']:.1f}× ATR dari zona)"
    lines = [
        f"<b>{i}) ${s['coin']} PERP — {side}</b>",
        f"🔍 Setup: {' + '.join(s['tags'])}",
        f"📦 Zona OB: {fp(s['ob'][0])} – {fp(s['ob'][1])}" + (f" · FVG {fp(s['fvg'][0])} – {fp(s['fvg'][1])}" if s["fvg"] else ""),
        f"📍 Entry: <b>{fp(s['entry'])}</b>  (harga kini {fp(s['price'])})",
        f"🛑 SL: {fp(s['sl'])}  (−{sl_pct:.2f}%)",
        f"🎯 TP: {fp(s['tp'])}  (+{tp_pct:.2f}%) · <b>RR 1:{s['rr']:.1f}</b>",
        f"📌 {status}",
        f"⚖️ Risiko {CONFIG['risk_pct']:g}% akun ≈ leverage efektif {eff:.1f}× · batas aman ≤{safe}× (maks HL {s['max_lev']}×)",
    ]
    if s["coin"] != "BTC":
        rs_txt = f"{s['rs']:+.2f}%"
        lines.append(f"₿ Korelasi BTC {s['corr']:.2f} · kekuatan vs BTC (6 jam) {rs_txt}")
    if not s["btc_aligned"]:
        lines.append("⚠️ Melawan bias BTC H1 — risiko lebih tinggi")
    elif not s["btc_m15_aligned"]:
        lines.append("⚠️ BTC M15 sedang berlawanan — tunggu konfirmasi M5")
    lines.append(f"⏳ Berlaku s/d {valid_until:%H:%M} WIB · batal jika M15 close melewati SL")
    return "\n".join(lines)


def chart(s, path):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import Rectangle
    except ImportError:
        return None
    c = s["m15"]
    n = len(c)
    start = max(0, min(s["ob_idx"] - 15, n - 110))
    idx = range(start, n)
    fig, ax = plt.subplots(figsize=(10, 5.6), dpi=110)
    fig.patch.set_facecolor("#0b0b0f")
    ax.set_facecolor("#0b0b0f")
    for k, i in enumerate(idx):
        col = "#26a69a" if c.c[i] >= c.o[i] else "#ef5350"
        ax.vlines(k, c.l[i], c.h[i], color=col, linewidth=0.8)
        ax.add_patch(Rectangle((k - 0.35, min(c.o[i], c.c[i])), 0.7, max(abs(c.c[i] - c.o[i]), 1e-12), color=col))
    right = len(idx) + 12
    x_ob = s["ob_idx"] - start
    ax.add_patch(Rectangle((x_ob, s["ob"][0]), right - x_ob, s["ob"][1] - s["ob"][0],
                           facecolor="#7b3fe4", alpha=0.28, edgecolor="#b48cff"))
    ax.text(right - 1, (s["ob"][0] + s["ob"][1]) / 2, "ORDER BLOCK", color="#d7c4ff", fontsize=8, ha="right", va="center")
    if s["fvg"]:
        ax.add_patch(Rectangle((x_ob, s["fvg"][0]), right - x_ob, s["fvg"][1] - s["fvg"][0],
                               facecolor="#3fa7e4", alpha=0.18, edgecolor="none"))
        ax.text(x_ob + 1, s["fvg"][1], "FVG", color="#9fd6ff", fontsize=7, va="bottom")
    x_bos = s["bos_idx"] - start
    ax.hlines(s["bos_level"], max(0, x_bos - 25), x_bos, color="#bbbbbb", linestyles="dotted", linewidth=1)
    ax.text(x_bos, s["bos_level"], " BOS", color="#bbbbbb", fontsize=7, va="bottom")
    for lvl, col, lab in ((s["entry"], "#f5c542", "ENTRY"), (s["sl"], "#ef5350", "SL"), (s["tp"], "#26a69a", "TP")):
        ax.hlines(lvl, x_ob, right, color=col, linewidth=1.1)
        ax.text(right + 0.5, lvl, f"{lab} {fp(lvl)}", color=col, fontsize=8, va="center")
    ax.set_xlim(-1, right + 14)
    side = "LONG" if s["dir"] == 1 else "SHORT"
    ax.set_title(f"{s['coin']}-PERP · M15 · {side} · RR 1:{s['rr']:.1f}", color="white", fontsize=12)
    ax.text(0.5, 0.94, "Not Financial Advice", transform=ax.transAxes, color="#ff6b6b", fontsize=7, ha="center")
    ax.tick_params(colors="#888888", labelsize=7)
    ax.set_xticks([])
    for sp in ax.spines.values():
        sp.set_color("#222")
    ax.yaxis.tick_right()
    fig.tight_layout()
    fig.savefig(path, facecolor=fig.get_facecolor())
    plt.close(fig)
    return path


def send_telegram(text, photo=None):
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return False
    base = f"https://api.telegram.org/bot{token}"
    try:
        if photo and len(text) <= 1024:
            with open(photo, "rb") as f:
                r = requests.post(f"{base}/sendPhoto", data={"chat_id": chat, "caption": text, "parse_mode": "HTML"},
                                  files={"photo": f}, timeout=30)
        else:
            r = requests.post(f"{base}/sendMessage", data={"chat_id": chat, "text": text, "parse_mode": "HTML",
                                                           "disable_web_page_preview": True}, timeout=30)
        return r.ok
    except requests.RequestException:
        return False


def log_csv(picks, now):
    path = os.path.join(OUT_DIR, "signals_log.csv")
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time_wib", "coin", "side", "entry", "sl", "tp", "rr", "status_in_zone", "m5_confirmed", "setup"])
        for s in picks:
            w.writerow([f"{now:%Y-%m-%d %H:%M}", s["coin"], "LONG" if s["dir"] == 1 else "SHORT",
                        fp(s["entry"]), fp(s["sl"]), fp(s["tp"]), f"{s['rr']:.2f}", s["in_zone"], s["m5_confirmed"],
                        "+".join(s["tags"])])


# ----------------------------------------------------------------------------
# MAIN
# ----------------------------------------------------------------------------
def run(demo=False, telegram=True):
    os.makedirs(OUT_DIR, exist_ok=True)
    client = DemoClient() if demo else HyperliquidClient(CONFIG["request_pause"])
    now = dt.datetime.now(WIB)
    valid_until = now + dt.timedelta(hours=CONFIG["valid_hours"])

    uni = client.universe()
    btc_m15 = client.candles("BTC", "15m", CONFIG["m15_bars"])
    btc = btc_context(btc_m15)
    btc_bias = btc["h1"]

    setups = []
    for info in uni:
        coin = info["coin"]
        try:
            m15 = btc_m15 if coin == "BTC" else client.candles(coin, "15m", CONFIG["m15_bars"])
            h1 = m15.resample(INTERVAL_MS["1h"], INTERVAL_MS["15m"])
            s = find_setup(coin, m15, h1, btc, info)
            if not s:
                continue
            s["corr"], s["rs"] = (1.0, 0.0) if coin == "BTC" else btc_relation(m15, btc_m15)
            # BTC sedang pump/dump tajam melawan arah setup -> koin yang ikut BTC dilewati
            if btc["shock"] == -s["dir"] and s["corr"] >= 0.5:
                continue
            if s["in_zone"] or s["dist_atr"] < 0.5:
                s["m5_confirmed"] = m5_confirmation(s, client.candles(coin, "5m", CONFIG["m5_bars"]))
            s["score"] = score(s)
            setups.append(s)
        except Exception as ex:  # satu koin error jangan hentikan scan
            print(f"[skip] {coin}: {ex}")

    setups.sort(key=lambda s: s["score"], reverse=True)
    picks = setups[: CONFIG["picks"]]

    lbl = {1: "BULLISH 🟢", -1: "BEARISH 🔴", 0: "RANGE ⚪"}
    btc_txt = f"H1 {lbl[btc['h1']]} · M15 {lbl[btc['m15']]} · 1 jam {btc['move_pct']:+.2f}%"
    header = [
        "<b>📊 SMC SCANNER — Hyperliquid Perp</b>",
        f"🕒 {now.day} {BULAN[now.month - 1]} {now.year} {now:%H:%M} WIB · TF M15 (setup) / M5 (trigger)",
        f"₿ BTC: {btc_txt}",
        f"🔎 {len(uni)} koin discan · {len(setups)} setup lolos RR ≥ 1:{CONFIG['min_rr']:g}",
    ]
    if btc["shock"]:
        header.append(f"🚨 BTC {'PUMP' if btc['shock'] > 0 else 'DUMP'} tajam 1 jam terakhir — "
                      f"setup {'SHORT' if btc['shock'] > 0 else 'LONG'} di koin yang mengikuti BTC dilewati")
    if not demo:
        dom = btc_dominance()
        if dom:
            header.append(f"👑 Dominance BTC: {dom:.1f}%")
    if CONFIG["news_filter"] and not demo:
        news = upcoming_news(CONFIG["valid_hours"])
        if news:
            header.append("📰 <b>Rilis data berdampak tinggi:</b>\n" + "\n".join(f"  • {x}" for x in news))
            header.append("⚠️ Hindari entry ±30 menit di sekitar rilis.")
    if demo:
        header.append("🧪 MODE DEMO — data sintetis, bukan harga asli")
    if not picks:
        header.append("\nTidak ada setup yang memenuhi syarat. Tidak entry juga keputusan. 🧘")
    header.append("<i>Not Financial Advice — DYOR, selalu pasang SL.</i>")
    header_txt = "\n".join(header)

    print(header_txt.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", ""))
    if telegram:
        send_telegram(header_txt)
    for i, s in enumerate(picks, 1):
        txt = block(i, s, valid_until)
        png = chart(s, os.path.join(OUT_DIR, f"{now:%Y%m%d_%H%M}_{s['coin']}.png"))
        print("\n" + txt.replace("<b>", "").replace("</b>", ""))
        if telegram:
            send_telegram(txt, png)
    if picks:
        log_csv(picks, now)
    return picks


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="SMC scanner untuk perp Hyperliquid")
    ap.add_argument("--demo", action="store_true", help="pakai data sintetis (uji offline)")
    ap.add_argument("--no-telegram", action="store_true", help="jangan kirim ke Telegram")
    args = ap.parse_args()
    run(demo=args.demo, telegram=not args.no_telegram)
