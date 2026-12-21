"""
SMC CORE v3.3 — data, struktur pasar, deteksi BREAKOUT, rezim pasar, manajemen trade (fixed/partial/trailing), chart, grade A/AA/AAA,
anti false-break (konfirmasi close, SMT divergence, SL di balik struktur).
Dipakai bersama oleh scanner.py (live) dan backtest.py: aturan deteksi setup & manajemen trade sama.
Perbedaan: live melacak pakai candle M5, backtest pakai M15; backtest tidak memakai funding/OI/orderbook/M5.
"""
from __future__ import annotations

import bisect
import datetime as dt
import math
import random
import time

import requests

API = "https://api.hyperliquid.xyz/info"
WIB = dt.timezone(dt.timedelta(hours=7))
MS = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}


# =============================================================================
# DATA
# =============================================================================
class Candles:
    """Deret OHLCV sebagai list paralel. t = waktu BUKA candle (ms, UTC)."""

    def __init__(self, rows, tf_ms):
        rows = sorted(rows, key=lambda r: r[0])
        self.tf = tf_ms
        self.t = [r[0] for r in rows]
        self.o = [r[1] for r in rows]
        self.h = [r[2] for r in rows]
        self.l = [r[3] for r in rows]
        self.c = [r[4] for r in rows]
        self.v = [r[5] for r in rows]

    def __len__(self):
        return len(self.t)

    def rows(self, a=0, b=None):
        return list(zip(self.t[a:b], self.o[a:b], self.h[a:b], self.l[a:b], self.c[a:b], self.v[a:b]))

    def slice(self, a, b):
        return Candles(self.rows(a, b), self.tf)

    def upto(self, close_time, max_bars):
        """Candle yang SUDAH close pada close_time (tanpa melihat masa depan)."""
        k = bisect.bisect_right(self.t, close_time - self.tf)
        return self.slice(max(0, k - max_bars), k)

    def resample(self, tf_new):
        per = tf_new // self.tf
        groups = {}
        for i, t in enumerate(self.t):
            groups.setdefault(t // tf_new, []).append(i)
        rows = []
        for key in sorted(groups):
            idx = groups[key]
            if len(idx) < per:
                continue
            rows.append((key * tf_new, self.o[idx[0]], max(self.h[i] for i in idx),
                         min(self.l[i] for i in idx), self.c[idx[-1]], sum(self.v[i] for i in idx)))
        return Candles(rows, tf_new)


class HyperliquidClient:
    def __init__(self, pause=0.35):
        self.pause = pause
        self.s = requests.Session()

    def post(self, payload, retries=4):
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
        raise RuntimeError("Rate limit Hyperliquid")

    def universe(self, cfg):
        meta, ctxs = self.post({"type": "metaAndAssetCtxs"})
        rows = []
        for asset, ctx in zip(meta["universe"], ctxs):
            if asset.get("isDelisted"):
                continue
            rows.append(dict(
                coin=asset["name"], max_lev=int(asset.get("maxLeverage", 1)),
                vol=float(ctx.get("dayNtlVlm") or 0), funding=float(ctx.get("funding") or 0),
                oi=float(ctx.get("openInterest") or 0), mark=float(ctx.get("markPx") or 0),
            ))
        rows.sort(key=lambda r: r["vol"], reverse=True)
        rows = [r for r in rows if r["vol"] >= cfg["min_day_volume_usd"]]
        return rows[: cfg["top_n_by_volume"]]

    def candles(self, coin, interval, bars, end_ms=None):
        ms = MS[interval]
        end = end_ms or int(time.time() * 1000)
        out = {}
        start = end - ms * (bars + 2)
        while start < end:                       # API maks 5000 candle per request
            chunk_end = min(end, start + ms * 5000)
            data = self.post({"type": "candleSnapshot", "req": {
                "coin": coin, "interval": interval, "startTime": start, "endTime": chunk_end}})
            for d in data:
                if int(d["T"]) < end:            # buang candle yang belum close
                    out[int(d["t"])] = (int(d["t"]), float(d["o"]), float(d["h"]), float(d["l"]),
                                        float(d["c"]), float(d["v"]))
            start = chunk_end
        return Candles(list(out.values()), ms)

    def book(self, coin):
        """Spread (%) dan kedalaman orderbook (USD) dalam ±0.5% dari mid price."""
        data = self.post({"type": "l2Book", "coin": coin})
        bids, asks = data["levels"]
        if not bids or not asks:
            return None, 0
        bb, ba = float(bids[0]["px"]), float(asks[0]["px"])
        mid = (bb + ba) / 2
        depth_b = sum(float(x["px"]) * float(x["sz"]) for x in bids if float(x["px"]) >= mid * 0.995)
        depth_a = sum(float(x["px"]) * float(x["sz"]) for x in asks if float(x["px"]) <= mid * 1.005)
        return (ba - bb) / mid * 100, min(depth_b, depth_a)


class DemoClient:
    """Data sintetis untuk uji coba offline. Semua koin ikut 'faktor BTC' agar ada korelasi."""

    COINS = ["BTC", "ETH", "SOL", "HYPE", "XRP", "DOGE", "SUI", "LINK", "AVAX", "LDO",
             "ENA", "WIF", "kPEPE", "ARB", "OP", "TIA", "INJ", "SEI", "APT", "NEAR"]

    def __init__(self, seed=7, now_ms=None, history_days=40):
        self.seed = seed
        self.now = now_ms or (int(time.time() * 1000) // MS["5m"]) * MS["5m"]
        self.days = history_days
        self._m5 = {}
        self._rs = {}
        self._btc_shocks = None

    def universe(self, cfg):
        return [dict(coin=c, max_lev=random.Random(c).choice([3, 5, 10, 20, 40]), vol=1e9 / (i + 1),
                     funding=random.Random(c + "f").uniform(-0.0001, 0.00015),
                     oi=random.Random(c + "o").uniform(1e6, 1e8), mark=0)
                for i, c in enumerate(self.COINS)][: cfg["top_n_by_volume"]]

    def _series(self, coin):
        if coin in self._m5:
            return self._m5[coin]
        n = self.days * 288
        start = self.now - n * MS["5m"]
        if self._btc_shocks is None:
            r = random.Random(f"{self.seed}-btc")
            self._btc_shocks = [r.gauss(0, 0.0025) + (r.choice([-1, 1]) * 0.012 if r.random() < 0.008 else 0)
                                for _ in range(n)]
        rng = random.Random(f"{self.seed}-{coin}")
        beta = 1.0 if coin == "BTC" else rng.uniform(0.6, 1.4)
        idio = 0 if coin == "BTC" else rng.uniform(0.0015, 0.003)
        price = {"BTC": 95000, "ETH": 3400, "kPEPE": 0.012}.get(coin, rng.uniform(0.5, 150))
        rows = []
        drift_regime = 0.0
        for i in range(n):
            if i % 576 == 0:
                drift_regime = rng.gauss(0, 0.00015)
            shock = beta * self._btc_shocks[i] + rng.gauss(drift_regime, idio)
            o, c = price, price * (1 + shock)
            vol = abs(shock) + 0.001
            rows.append((start + i * MS["5m"], o, max(o, c) * (1 + abs(rng.gauss(0, vol / 2))),
                         min(o, c) * (1 - abs(rng.gauss(0, vol / 2))), c,
                         rng.uniform(300, 600) * (1 + 250 * abs(shock))))   # volume naik saat candle besar
            price = c
        self._m5[coin] = Candles(rows, MS["5m"])
        return self._m5[coin]

    def candles(self, coin, interval, bars, end_ms=None):
        s = self._series(coin)
        if interval != "5m":
            if (coin, interval) not in self._rs:
                self._rs[(coin, interval)] = s.resample(MS[interval])
            s = self._rs[(coin, interval)]
        return s.upto(end_ms or self.now, bars)

    def book(self, coin):
        return 0.02, 1e6


# =============================================================================
# INDIKATOR & STRUKTUR
# =============================================================================
def atr(c: Candles, n=14):
    out, s, trs = [], 0.0, []
    for i in range(len(c)):
        pc = c.c[i - 1] if i else c.c[i]
        tr = max(c.h[i] - c.l[i], abs(c.h[i] - pc), abs(c.l[i] - pc))
        trs.append(tr)
        s += tr
        if len(trs) > n:
            s -= trs[-n - 1]
        out.append(s / min(len(trs), n))
    return out


def swings(c: Candles, k):
    highs, lows = [], []
    h, l = c.h, c.l
    for i in range(k, len(c) - k):
        hi = h[i]
        if hi >= max(h[i - k: i + k + 1]) and hi > max(h[i - k: i]):
            highs.append(i)
        lo = l[i]
        if lo <= min(l[i - k: i + k + 1]) and lo < min(l[i - k: i]):
            lows.append(i)
    return highs, lows


def structure_breaks(c: Candles, k, by="close"):
    """BOS/CHoCH: candle (close atau wick) menembus swing terakhir yang sudah terkonfirmasi."""
    sh, sl = swings(c, k)
    conf_h = {i + k: i for i in sh}
    conf_l = {i + k: i for i in sl}
    up = c.c if by == "close" else c.h
    dn = c.c if by == "close" else c.l
    events, last_h, last_l, used_h, used_l = [], None, None, True, True
    for j in range(len(c)):
        if j in conf_h:
            last_h, used_h = conf_h[j], False
        if j in conf_l:
            last_l, used_l = conf_l[j], False
        if last_h is not None and not used_h and up[j] > c.h[last_h]:
            events.append(dict(dir=1, idx=j, swing=last_h,
                               kind="BOS" if events and events[-1]["dir"] == 1 else "CHoCH"))
            used_h = True
        if last_l is not None and not used_l and dn[j] < c.l[last_l]:
            events.append(dict(dir=-1, idx=j, swing=last_l,
                               kind="BOS" if events and events[-1]["dir"] == -1 else "CHoCH"))
            used_l = True
    return events, sh, sl


def bias(c: Candles, k, by="close"):
    ev, _, _ = structure_breaks(c, k, by)
    return ev[-1]["dir"] if ev else 0


def efficiency_ratio(closes, n):
    """Kaufman ER: 1 = bergerak lurus (trending), mendekati 0 = bolak-balik (choppy)."""
    if len(closes) <= n:
        return 0.0
    seg = closes[-n - 1:]
    path = sum(abs(seg[i] - seg[i - 1]) for i in range(1, len(seg)))
    return abs(seg[-1] - seg[0]) / path if path > 0 else 0.0


def session_of(ts_ms, cfg):
    h = dt.datetime.fromtimestamp(ts_ms / 1000, WIB).hour
    for name, (a, b) in cfg["sessions"].items():
        if a <= h < b or a <= h + 24 < b:
            return name
    return "asia"


def is_weekend(ts_ms):
    return dt.datetime.fromtimestamp(ts_ms / 1000, dt.timezone.utc).weekday() >= 5


# =============================================================================
# KONTEKS BTC
# =============================================================================
def btc_context(btc_ltf: Candles, btc_bias: Candles, cfg):
    """h1 = bias BTC di TF bias (H1 atau H4), m15 = bias BTC di TF setup (M15 atau H1)."""
    a = atr(btc_ltf)[-1]
    k = 4 if btc_ltf.tf == MS["15m"] else 1          # pergerakan ~1 jam
    move = btc_ltf.c[-1] - btc_ltf.c[-1 - k]
    shock = 0
    if abs(move) >= cfg["btc_shock_atr"] * a * (1 if k == 4 else 0.6):
        shock = 1 if move > 0 else -1
    return dict(h1=bias(btc_bias, cfg["swing_len"]), m15=bias(btc_ltf, cfg["swing_len"]),
                move_pct=move / btc_ltf.c[-1 - k] * 100, shock=shock)


def btc_relation(m15: Candles, btc_m15: Candles, cfg):
    ra = {m15.t[i]: m15.c[i] / m15.c[i - 1] - 1 for i in range(1, len(m15))}
    rb = {btc_m15.t[i]: btc_m15.c[i] / btc_m15.c[i - 1] - 1 for i in range(1, len(btc_m15))}
    ts = sorted(set(ra) & set(rb))[-cfg["btc_corr_bars"]:]
    corr = 0.0
    if len(ts) > 30:
        x, y = [ra[t] for t in ts], [rb[t] for t in ts]
        mx, my = sum(x) / len(x), sum(y) / len(y)
        cov = sum((p - mx) * (q - my) for p, q in zip(x, y))
        vx = sum((p - mx) ** 2 for p in x) ** 0.5
        vy = sum((q - my) ** 2 for q in y) ** 0.5
        corr = cov / (vx * vy) if vx and vy else 0.0
    k = cfg["rs_bars"]
    rs = ((m15.c[-1] / m15.c[-1 - k] - 1) - (btc_m15.c[-1] / btc_m15.c[-1 - k] - 1)) * 100
    return corr, rs


# =============================================================================
# STRATEGI BREAKOUT (aturan lengkap di STRATEGI.md)
# Sinyal SELALU berasal dari breakout. FVG / OB / sweep / kompresi hanya menambah skor.
# =============================================================================
def _breakout_at(c: Candles, a, b, cfg):
    """Apakah candle b adalah breakout sah dari range N candle sebelumnya?"""
    N = cfg["brk_lookback"]
    if b < N + 21:
        return None
    win_h, win_l = c.h[b - N:b], c.l[b - N:b]
    hi, lo = max(win_h), min(win_l)
    atr_b = a[b - 1]
    rng = c.h[b] - c.l[b]
    body = abs(c.c[b] - c.o[b])
    if rng < cfg["brk_min_atr"] * atr_b or body < cfg["brk_body_ratio"] * rng:
        return None
    vavg = sum(c.v[b - 20:b]) / 20
    vr = c.v[b] / vavg if vavg > 0 else 1.0
    if vr < cfg["brk_vol_mult"]:
        return None
    if c.c[b] > hi + 0.05 * atr_b and c.c[b] > c.o[b]:
        d, level = 1, hi
        lvl_i = b - N + max(i for i, x in enumerate(win_h) if x == hi)
    elif c.c[b] < lo - 0.05 * atr_b and c.c[b] < c.o[b]:
        d, level = -1, lo
        lvl_i = b - N + max(i for i, x in enumerate(win_l) if x == lo)
    else:
        return None
    if b - lvl_i < cfg["brk_level_age"]:          # level harus sudah terbentuk cukup lama
        return None
    return dict(d=d, level=level, b=b, lvl_i=lvl_i, hi=hi, lo=lo, vr=vr,
                rng_atr=rng / atr_b if atr_b else 0.0, body_pct=body / rng * 100 if rng else 0.0)


def _aligned_corr(ltf: Candles, ref: Candles, bars):
    """Korelasi return candle koin vs pembanding, hanya memakai candle <= candle terakhir koin (tanpa lookahead)."""
    xs, ys = [], []
    for i in range(max(1, len(ltf) - bars), len(ltf)):
        j = bisect.bisect_left(ref.t, ltf.t[i])
        if j < len(ref.t) and ref.t[j] == ltf.t[i] and j > 0 and ref.t[j - 1] == ltf.t[i - 1]:
            xs.append(ltf.c[i] / ltf.c[i - 1] - 1)
            ys.append(ref.c[j] / ref.c[j - 1] - 1)
    if len(xs) < 30:
        return 0.0
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    cov = sum((p - mx) * (q - my) for p, q in zip(xs, ys))
    vx = sum((p - mx) ** 2 for p in xs) ** 0.5
    vy = sum((q - my) ** 2 for q in ys) ** 0.5
    return cov / (vx * vy) if vx and vy else 0.0


def smt_check(ltf: Candles, ref: Candles, b, d, cfg):
    """
    SMT (Smart Money Technique) divergence — v3.3.
    Koin menembus high (long) / low (short) range-nya. Apakah koin pembanding yang berkorelasi tinggi IKUT
    menembus high/low-nya pada periode yang sama?
      "confirm"    = pembanding ikut menembus → breakout didukung pasar (bukan gerakan sendirian)
      "divergence" = pembanding gagal menembus → tanda klasik liquidity sweep / false break
      "na"         = data pembanding tidak cukup
    Hanya memakai candle sampai candle terakhir koin (tanpa melihat masa depan).
    """
    if ref is None or not len(ref):
        return "na", 0.0
    N = cfg["brk_lookback"]
    t_first, t_brk, t_last = ltf.t[b - N], ltf.t[b], ltf.t[-1]
    ra = bisect.bisect_left(ref.t, t_first)
    rb = bisect.bisect_left(ref.t, t_brk)
    re = bisect.bisect_right(ref.t, t_last)
    if rb - ra < 0.9 * N or re <= rb:
        return "na", 0.0
    corr = _aligned_corr(ltf, ref.slice(max(0, re - cfg["btc_corr_bars"] - 2), re), cfg["btc_corr_bars"])
    if d == 1:
        ok = max(ref.h[rb:re]) > max(ref.h[ra:rb])
    else:
        ok = min(ref.l[rb:re]) < min(ref.l[ra:rb])
    return ("confirm" if ok else "divergence"), corr


def structure_sl(ltf: Candles, b, d, sl_std, entry, atr_now, k, cfg):
    """
    SL di balik support/resistance sebelumnya — v3.3.
    Long : swing low terakhir sebelum candle breakout (low yang "melindungi" breakout) − buffer anti-sweep.
    Short: swing high terakhir sebelum candle breakout + buffer anti-sweep.
    Dipakai hanya jika lebih jauh dari SL standar (lebih aman dari sapuan likuiditas) dan masih <= max_risk_atr.
    Mengembalikan (sl, jenis, harga_swing).
    """
    N = cfg["brk_lookback"]
    sh, sl_ = swings(ltf.slice(0, b), k)            # hanya swing yang terbentuk SEBELUM candle breakout
    pts = [i for i in (sl_ if d == 1 else sh) if i >= b - N]
    if not pts:
        return sl_std, "atr", None
    i = pts[-1]
    swing = ltf.l[i] if d == 1 else ltf.h[i]
    cand = swing - d * cfg.get("sl_sweep_buffer_atr", 0.25) * atr_now
    if (sl_std - cand) * d <= 0:                     # SL standar sudah di balik swing → tetap SL standar
        return sl_std, "atr_ok", swing
    if abs(entry - cand) > cfg["max_risk_atr"] * atr_now:
        return sl_std, "atr_far", swing             # struktur terlalu jauh → SL standar
    return cand, "structure", swing


def find_breakout(coin, ltf: Candles, bias_c: Candles, ctx: Candles, cfg, ref=None):
    """
    ltf    = candle setup (M15 atau H1)
    bias_c = candle bias (H1 untuk setup M15, H4 untuk setup H1)
    ctx    = candle H1 (dipakai membentuk H4 & Daily untuk level kuat)
    ref    = (v3.3, opsional) candle koin pembanding untuk SMT: BTC untuk altcoin, ETH untuk BTC.
             Boleh berupa Candles atau fungsi tanpa argumen yang mengembalikan Candles (dipanggil bila perlu).
    """
    n = len(ltf)
    if n < 150 or len(ctx) < 100 or len(bias_c) < 30:
        return None
    a = atr(ltf)
    k = cfg["swing_len"]
    mode = cfg["entry_mode"]
    max_age = 0 if mode == "momentum" else cfg["brk_max_age"]
    bo = None
    for b in range(n - 1, max(0, n - 2 - max_age), -1):
        bo = _breakout_at(ltf, a, b, cfg)
        if bo:
            break
    if not bo:
        return None
    d, level, b = bo["d"], bo["level"], bo["b"]
    atr_now = a[-1]

    # Bias timeframe besar harus searah
    htf_bias = bias(bias_c, k, cfg["breakout_by"])
    if cfg["require_htf_bias"] and htf_bias != d:
        return None
    # Breakout gagal: ada close kembali jauh ke dalam range
    for j in range(b + 1, n):
        if (level - ltf.c[j]) * d > cfg["brk_fail_atr"] * a[j]:
            return None
    # v3.3 KONFIRMASI: N candle setelah breakout harus close tetap di luar range (anti false-break / sweep)
    cc = cfg.get("confirm_closes", 0) if mode != "momentum" else 0
    if cc:
        if n - 1 - b < cc:
            return None                             # belum terkonfirmasi → tunggu candle berikutnya
        if any((ltf.c[j] - level) * d <= 0 for j in range(b + 1, b + 1 + cc)):
            return None                             # close kembali ke dalam range → kemungkinan sweep

    tol = cfg["retest_tol_atr"] * atr_now
    buf = cfg["sl_buffer_atr"] * atr_now
    after = range(b + 1, n)
    if mode == "momentum":
        entry = ltf.c[b]
        mid = (ltf.o[b] + ltf.c[b]) / 2
        sl = min(level - 0.5 * atr_now, mid) if d == 1 else max(level + 0.5 * atr_now, mid)
    elif mode == "retest":
        entry = level + d * tol
        if any((d == 1 and ltf.l[j] <= entry) or (d == -1 and ltf.h[j] >= entry) for j in after):
            return None                         # retest sudah lewat
        sl = level - d * cfg["retest_sl_atr"] * atr_now
    else:                                       # confirm
        if n - 1 <= b:
            return None
        touch = [j for j in after if (d == 1 and ltf.l[j] <= level + tol) or (d == -1 and ltf.h[j] >= level - tol)]
        if not touch or touch[-1] < n - cfg["confirm_window"]:
            return None
        last = n - 1
        rejected = (ltf.c[last] - level) * d > 0 and (ltf.c[last] - ltf.o[last]) * d > 0
        if not rejected:
            return None
        # hanya candle konfirmasi PERTAMA setelah sentuhan pertama
        for j in range(touch[0], last):
            if (ltf.c[j] - level) * d > 0 and (ltf.c[j] - ltf.o[j]) * d > 0:
                return None
        entry = ltf.c[last]
        seg = range(touch[0], n)
        if d == 1:
            sl = min(min(ltf.l[j] for j in seg) - buf, level - 0.2 * atr_now)
        else:
            sl = max(max(ltf.h[j] for j in seg) + buf, level + 0.2 * atr_now)

    # v3.3 SL di balik support/resistance sebelumnya + buffer anti-sweep
    sl_type, sl_swing, sl_std = "atr", None, sl
    if cfg.get("sl_mode", "atr") == "structure":
        sl, sl_type, sl_swing = structure_sl(ltf, b, d, sl, entry, atr_now, k, cfg)

    risk = abs(entry - sl)
    if (entry - sl) * d <= 0 or not (cfg["min_risk_atr"] * atr_now <= risk <= cfg["max_risk_atr"] * atr_now):
        return None

    # ---- Konfluensi sekunder (hanya skor) ----
    fvg = None
    for i in range(max(2, b - 4), min(b + 3, n)):
        if d == 1 and ltf.l[i] > ltf.h[i - 2]:
            bot, top = ltf.h[i - 2], ltf.l[i]
        elif d == -1 and ltf.h[i] < ltf.l[i - 2]:
            bot, top = ltf.h[i], ltf.l[i - 2]
        else:
            continue
        if top - bot >= cfg["fvg_min_atr"] * a[i]:
            fvg = (bot, top)
    ob_zone, ob_t = None, None
    for i in range(b - 1, max(b - 7, 0), -1):
        if (d == 1 and ltf.c[i] < ltf.o[i]) or (d == -1 and ltf.c[i] > ltf.o[i]):
            z = (ltf.l[i], ltf.h[i])
            if z[0] <= level + 0.5 * atr_now and z[1] >= level - 1.0 * atr_now:
                ob_zone, ob_t = z, ltf.t[i]
            break
    N = cfg["brk_lookback"]
    prior = ltf.l[b - N - 20:b - N] if d == 1 else ltf.h[b - N - 20:b - N]
    sweep = False
    if prior:
        if d == 1:
            p = min(prior)
            jmin = min(range(b - N, b), key=lambda j: ltf.l[j])
            sweep = ltf.l[jmin] < p and ltf.c[jmin] > p
        else:
            p = max(prior)
            jmax = max(range(b - N, b), key=lambda j: ltf.h[j])
            sweep = ltf.h[jmax] > p and ltf.c[jmax] < p
    compression = (bo["hi"] - bo["lo"]) <= cfg["compression_atr"] * a[b - 1]
    side = ltf.h[b - N:b] if d == 1 else ltf.l[b - N:b]
    equal_n = sum(abs(x - level) <= 0.15 * a[b - 1] for x in side)
    equal = equal_n >= 2

    # ---- Target likuiditas + rintangan HTF ----
    h4 = ctx.resample(MS["4h"])
    d1 = ctx.resample(MS["1d"])
    h4_sh, h4_sl = swings(h4, 2)
    sh, sl_ = swings(ltf, k)
    strong, minor = set(), set()
    rng_h4 = h4.slice(max(0, len(h4) - cfg["pd_range_h4_bars"]), len(h4))
    measured = level + d * (bo["hi"] - bo["lo"])
    minor.add(measured)                                   # measured move
    if d == 1:
        minor.update(ltf.h[i] for i in sh)
        strong.update(h4.h[i] for i in h4_sh)
        strong.add(max(rng_h4.h))
        if len(d1):
            strong.add(d1.h[-1])
    else:
        minor.update(ltf.l[i] for i in sl_)
        strong.update(h4.l[i] for i in h4_sl)
        strong.add(min(rng_h4.l))
        if len(d1):
            strong.add(d1.l[-1])
    market = mode in ("momentum", "confirm")
    fee_r = ((cfg["taker_fee"] if market else cfg["maker_fee"]) + cfg["maker_fee"]) * entry / risk
    levels = sorted((x for x in strong | minor if (x - entry) * d > 0), key=lambda x: (x - entry) * d)
    tp = rr = None
    tp_src = None
    for lv in levels:
        t = lv - d * 0.05 * atr_now
        r = (t - entry) * d / risk - fee_r
        if r >= cfg["min_rr"]:
            tp, rr = t, r
            tp_src = "htf" if lv in strong else "measured" if lv == measured else "swing"
            break
        if cfg["block_htf_obstacle"] and lv in strong and (lv - entry) * d > 0.5 * risk:
            return None
    if tp is None:
        return None
    if rr > cfg["max_rr"]:                       # batasi target yang terlalu jauh
        rr = cfg["max_rr"]
        tp = entry + d * (rr + fee_r) * risk
        tp_src = "cap"

    price = ltf.c[-1]
    dist_atr = max(0.0, (price - entry) * d / atr_now)
    if mode == "retest":
        if dist_atr > cfg["max_entry_distance_atr"] or (price - entry) / (tp - entry) > 0.5:
            return None

    # ---- Rezim pasar: tren (efficiency ratio H4) & ekspansi volatilitas ----
    er = efficiency_ratio(h4.c, cfg["regime_er_bars"])
    base = a[-cfg["regime_vol_bars"]:]
    vol_ratio = atr_now / (sum(base) / len(base)) if base else 1.0
    if cfg["use_regime_filter"] and (er < cfg["regime_er_min"] or vol_ratio < cfg["regime_vol_min"]):
        return None

    # v3.3 SMT divergence vs pembanding (dicek terakhir karena paling mahal)
    smt, smt_corr = "off", 0.0
    if cfg.get("smt_mode", "off") != "off":
        ref_c = ref() if callable(ref) else ref
        smt, smt_corr = smt_check(ltf, ref_c, b, d, cfg)
        if (cfg["smt_mode"] == "filter" and smt == "divergence"
                and smt_corr >= cfg.get("smt_min_corr", 0.7)):
            return None

    tf_lbl = "M15" if ltf.tf == MS["15m"] else "H1"
    tags = [f"Breakout {tf_lbl} (vol {bo['vr']:.1f}×)"]
    if fvg:
        tags.append("FVG")
    if ob_zone:
        tags.append("OB")
    if sweep:
        tags.append("Sweep")
    if compression:
        tags.append("Kompresi")
    if equal:
        tags.append("Equal " + ("highs" if d == 1 else "lows"))
    if cc:
        tags.append(f"Konfirmasi {cc} close")
    if smt == "confirm":
        tags.append("SMT✓")

    return dict(
        id=f"{coin}-{'L' if d == 1 else 'S'}-{ltf.t[b]}", coin=coin, dir=d, mode=mode, tf=tf_lbl,
        entry=entry, sl=sl, tp=tp, rr=rr, risk=risk, price=price, atr=atr_now, level=level,
        brk_t=ltf.t[b], lvl_t=ltf.t[bo["lvl_i"]], fvg=fvg, ob_zone=ob_zone, ob_t=ob_t,
        sweep=sweep, compression=compression, equal=equal, vr=bo["vr"], dist_atr=dist_atr, er=er, vol_ratio=vol_ratio,
        tags=tags, created_t=ltf.t[-1] + ltf.tf,
        # --- data tambahan untuk grade & paragraf analisis (v3.2, tidak mengubah logika sinyal) ---
        range_hi=bo["hi"], range_lo=bo["lo"], range_atr=(bo["hi"] - bo["lo"]) / a[b - 1] if a[b - 1] else 0.0,
        brk_rng_atr=bo["rng_atr"], brk_body_pct=bo["body_pct"], level_age_bars=b - bo["lvl_i"],
        bars_since_brk=n - 1 - b, equal_n=equal_n, htf_bias=htf_bias, tp_src=tp_src, fee_r=fee_r,
        tf_ms=ltf.tf,
        # --- v3.3: anti false-break ---
        confirm_n=cc, smt=smt, smt_corr=smt_corr, sl_type=sl_type, sl_swing=sl_swing, sl_std=sl_std,
    )


def base_score(s):
    return (min(s["rr"], 5.0)
            + 1.0 * bool(s["fvg"])
            + 0.5 * bool(s["ob_zone"])
            + 1.0 * s["sweep"]
            + 0.5 * s["compression"]
            + 0.5 * s["equal"]
            + 0.5 * min(max(s["vr"] - 1, 0), 1)
            - 0.3 * s["dist_atr"])


# =============================================================================
# GRADE SINYAL (A / AA / AAA) — v3.2
# Grade = label kualitas untuk sinyal yang SUDAH lolos semua filter. Tidak mengubah sinyal mana yang dikirim.
# =============================================================================
GRADES = ("A", "AA", "AAA")


def confluences(s):
    """Konfluensi SMC yang ada pada setup (penambah skor, bukan pemicu)."""
    return [name for name, ok in (("FVG", s.get("fvg")), ("OB", s.get("ob_zone")), ("Sweep", s.get("sweep")),
                                  ("Kompresi", s.get("compression")), ("Equal " + ("highs" if s["dir"] == 1 else "lows"),
                                                                        s.get("equal"))) if ok]


def grade(s, cfg):
    """
    Mengembalikan (grade, alasan[]).
      AAA : skor >= grade_aaa_score, >= grade_aaa_min_confluence konfluensi, searah BTC, tanpa peringatan
      AA  : skor >= grade_aa_score
      A   : lolos semua filter & skor minimal, tapi kualitasnya standar
    Batas atas:
      - melawan bias BTC dengan korelasi tinggi → maksimal A
      - ada peringatan (funding crowded / dominance melawan) → maksimal AA
    """
    sc = s.get("score", 0.0)
    conf = confluences(s)
    notes = s.get("notes") or []
    btc_ok = s["coin"] == "BTC" or s.get("btc_h1_ok", True)
    corr = s.get("corr", 0.0) or 0.0
    aa, aaa, need = cfg["grade_aa_score"], cfg["grade_aaa_score"], cfg["grade_aaa_min_confluence"]

    g = "AAA" if sc >= aaa else "AA" if sc >= aa else "A"
    num = lambda x, nd=1: f"{x:.{nd}f}".replace(".", ",")
    why = [f"skor {num(sc)} ({'≥' if sc >= aa else '<'} {num(aa)} untuk AA, {'≥' if sc >= aaa else '<'} {num(aaa)} untuk AAA)"]
    if g == "AAA" and len(conf) < need:
        g = "AA"
        why.append(f"konfluensi baru {len(conf)} dari minimal {need} untuk AAA")
    if g == "AAA" and not btc_ok:
        g = "AA"
        why.append("tidak searah bias BTC, jadi tidak bisa AAA")
    if g == "AAA" and notes:
        g = "AA"
        why.append("ada peringatan (lihat ⚠️), jadi tidak bisa AAA")
    if not btc_ok and corr >= cfg["grade_btc_corr_cap"] and g != "A":
        g = "A"
        why.append(f"melawan bias BTC padahal korelasinya tinggi ({num(corr, 2)}), jadi dibatasi A")
    if g == "AAA":
        why.append(f"{len(conf)} konfluensi ({', '.join(conf)}), searah BTC, tanpa peringatan")
    elif conf:
        why.append("konfluensi: " + ", ".join(conf))
    else:
        why.append("tanpa konfluensi tambahan (murni breakout + tren)")
    return g, why


# =============================================================================
# MANAJEMEN TRADE (fungsi yang sama untuk live tracker & backtest)
# =============================================================================
def new_trade(s, cfg):
    d = s["dir"]
    market = s["mode"] in ("momentum", "confirm")
    entry = s["entry"] * (1 + d * cfg["slippage_pct"] / 100) if market else s["entry"]
    tr = dict(id=s["id"], coin=s["coin"], dir=d, entry=entry, sl=s["sl"], sl0=s["sl"], tp=s["tp"],
              risk=abs(entry - s["sl"]), rr=s["rr"], created_t=s["created_t"], status="pending",
              fill_t=None, exit_t=None, exit=None, result=None, r=None, last_t=s["created_t"] - 1,
              entry_fee=cfg["taker_fee"] if market else cfg["maker_fee"], mode=s["mode"],
              time_mult=cfg["h1_time_mult"] if s.get("tf") == "H1" else 1,
              exit_mode=cfg["exit_mode"], rem=1.0, realized=0.0, runner=False, peak=None,
              trail_dist=cfg["trail_atr"] * s["atr"], risk_mult=1.0)
    if market:
        tr.update(status="open", fill_t=s["created_t"])
    return tr


def _close(tr, price, t, result, cfg):
    """Tutup sisa posisi. R bersih = bagian yang sudah direalisasi + sisa posisi − semua fee."""
    d, rem = tr["dir"], tr.get("rem", 1.0)
    exit_fee = cfg["maker_fee"] if result == "TP" else cfg["taker_fee"]
    unit = tr["entry"] / tr["risk"]
    move = (price - tr["entry"]) * d / tr["risk"]
    r = tr.get("realized", 0.0) + rem * (move - exit_fee * unit) - tr.get("entry_fee", cfg["maker_fee"]) * unit
    tr.update(status="closed", exit=price, exit_t=t, result=result, r=round(r, 3), rem=0.0)
    return result


def _start_runner(tr, peak):
    d = tr["dir"]
    tr.update(runner=True, peak=peak)
    trail = peak - d * tr["trail_dist"]
    tr["sl"] = max(tr["sl"], tr["entry"], trail) if d == 1 else min(tr["sl"], tr["entry"], trail)


def step_trade(tr, t, h, l, c, bar_ms, cfg):
    """
    Proses satu candle (waktu buka t).
    Event: filled / be / partial / TP / SL / BE / TRAIL / TIME / expired / cancelled.
    Asumsi konservatif: stop selalu dicek lebih dulu daripada target di candle yang sama,
    dan trailing stop baru digeser SETELAH candle itu selesai.
    exit_mode: "fixed"   = tutup semua di TP
               "partial" = tutup partial_pct di TP, sisanya trailing stop (SL minimal di entry)
               "trail"   = tanpa TP tetap; setelah +be_at_r mulai trailing stop
    """
    if tr["status"] in ("closed", "expired", "cancelled"):
        return []
    d, ev = tr["dir"], []
    tr["last_t"] = t
    end_t = t + bar_ms
    mode = tr.get("exit_mode", "fixed")
    if tr["status"] == "pending":
        touched = (l <= tr["entry"]) if d == 1 else (h >= tr["entry"])
        if touched:
            tr.update(status="open", fill_t=t)
            ev.append("filled")
            if (l <= tr["sl"]) if d == 1 else (h >= tr["sl"]):
                ev.append(_close(tr, tr["sl"], end_t, "SL", cfg))
            return ev
        if (h >= tr["tp"]) if d == 1 else (l <= tr["tp"]):
            tr["status"] = "cancelled"
            return ["cancelled"]
        if end_t - tr["created_t"] >= cfg["entry_expiry_min"] * 60_000 * tr.get("time_mult", 1):
            tr["status"] = "expired"
            return ["expired"]
        return ev

    fav = h if d == 1 else l
    sl_hit = (l <= tr["sl"]) if d == 1 else (h >= tr["sl"])
    if tr.get("runner"):
        if sl_hit:
            ev.append(_close(tr, tr["sl"], end_t, "TRAIL", cfg))
            return ev
        if (fav - tr["peak"]) * d > 0:
            _start_runner(tr, fav)              # geser trailing stop mengikuti harga
    else:
        tp_hit = mode != "trail" and ((h >= tr["tp"]) if d == 1 else (l <= tr["tp"]))
        if sl_hit:
            ev.append(_close(tr, tr["sl"], end_t, "BE" if tr["status"] == "be" else "SL", cfg))
            return ev
        if tp_hit:
            if mode == "fixed":
                ev.append(_close(tr, tr["tp"], end_t, "TP", cfg))
                return ev
            p = cfg["partial_pct"]
            unit = tr["entry"] / tr["risk"]
            tr["realized"] += p * ((tr["tp"] - tr["entry"]) * d / tr["risk"] - cfg["maker_fee"] * unit)
            tr["rem"] = 1.0 - p
            tr["status"] = "be"
            _start_runner(tr, tr["tp"])
            ev.append("partial")
        else:
            be_r = cfg["be_at_r"] if cfg["be_at_r"] > 0 else 1.5
            reached = (fav - tr["entry"]) * d >= be_r * tr["risk"]
            if mode == "trail" and reached:
                tr["status"] = "be"
                _start_runner(tr, fav)
                ev.append("be")
            elif tr["status"] == "open" and cfg["be_at_r"] > 0 and reached:
                tr.update(status="be", sl=tr["entry"])
                ev.append("be")
    if end_t - tr["fill_t"] >= cfg["max_trade_min"] * 60_000 * tr.get("time_mult", 1):
        ev.append(_close(tr, c, end_t, "TIME", cfg))
    return ev


def risk_mult(score, cfg):
    """Pengali risiko berdasarkan skor (hanya aktif jika risk_by_score=True)."""
    if not cfg.get("risk_by_score"):
        return 1.0
    mult = 1.0
    for thr, m in cfg["score_risk_tiers"]:
        if score >= thr:
            mult = m
    return mult


def stats(trades, weighted=False):
    """weighted=True: R dikali risk_mult tiap trade (untuk mode risiko ikut skor)."""
    closed = [t for t in trades if t.get("result") in ("TP", "SL", "BE", "TIME", "TRAIL")]
    n = len(closed)
    if not n:
        return dict(n=0)
    rs = [t["r"] * (t.get("risk_mult", 1.0) if weighted else 1.0) for t in closed]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    eq, peak, dd = 0.0, 0.0, 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    gl = -sum(losses)
    avg = sum(rs) / n
    sd = (sum((r - avg) ** 2 for r in rs) / (n - 1)) ** 0.5 if n > 1 else 0.0
    count = lambda k: sum(t["result"] == k for t in closed)
    return dict(n=n, win_rate=len(wins) / n * 100, avg_r=avg, total_r=sum(rs),
                pf=(sum(wins) / gl) if gl > 0 else float("inf"), max_dd=dd,
                t_stat=(avg / (sd / n ** 0.5)) if sd > 0 else 0.0, best=max(rs), worst=min(rs),
                tp=count("TP"), sl=count("SL"), be=count("BE"), time=count("TIME"), trail=count("TRAIL"))


# =============================================================================
# FORMAT & CHART
# =============================================================================
def fp(x):
    if not x:
        return "0"
    dec = max(0, 4 - int(math.floor(math.log10(abs(x)))))
    return f"{x:,.{dec}f}"


def chart(s, c: Candles, path):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import Rectangle
    except ImportError:
        return None
    n = len(c)
    lvl_i = bisect.bisect_left(c.t, s["lvl_t"])
    brk_i = bisect.bisect_left(c.t, s["brk_t"])
    start = max(0, min(lvl_i - 10, n - 110))
    idx = range(start, n)
    fig, ax = plt.subplots(figsize=(10, 5.6), dpi=110)
    fig.patch.set_facecolor("#0b0b0f")
    ax.set_facecolor("#0b0b0f")
    for x, i in enumerate(idx):
        col = "#26a69a" if c.c[i] >= c.o[i] else "#ef5350"
        ax.vlines(x, c.l[i], c.h[i], color=col, linewidth=0.8)
        ax.add_patch(Rectangle((x - 0.35, min(c.o[i], c.c[i])), 0.7, max(abs(c.c[i] - c.o[i]), 1e-12), color=col))
    right = len(idx) + 12
    xb = brk_i - start
    ax.hlines(s["level"], max(0, lvl_i - start), right, color="#f0f0f0", linestyles="dashed", linewidth=1.2)
    ax.text(max(0, lvl_i - start), s["level"], " LEVEL BREAKOUT", color="#f0f0f0", fontsize=7,
            va="bottom" if s["dir"] == 1 else "top")
    y = c.l[brk_i] if s["dir"] == 1 else c.h[brk_i]
    ax.annotate("BREAKOUT", (xb, y), xytext=(xb, y - s["dir"] * 1.2 * s["atr"]), color="#ffd166", fontsize=7,
                ha="center", arrowprops=dict(arrowstyle="->", color="#ffd166"))
    if s.get("ob_zone"):
        xo = bisect.bisect_left(c.t, s["ob_t"]) - start
        z = s["ob_zone"]
        ax.add_patch(Rectangle((xo, z[0]), right - xo, z[1] - z[0], facecolor="#7b3fe4", alpha=0.22, edgecolor="none"))
        ax.text(right - 1, z[0], "OB", color="#d7c4ff", fontsize=7, ha="right", va="bottom")
    if s.get("fvg"):
        ax.add_patch(Rectangle((xb - 1, s["fvg"][0]), right - xb + 1, s["fvg"][1] - s["fvg"][0],
                               facecolor="#3fa7e4", alpha=0.18, edgecolor="none"))
        ax.text(xb, s["fvg"][1], " FVG", color="#9fd6ff", fontsize=7, va="bottom")
    x0 = n - start - 1
    for lvl, col, lab in ((s["entry"], "#f5c542", "ENTRY"), (s["sl"], "#ef5350", "SL"), (s["tp"], "#26a69a", "TP")):
        ax.hlines(lvl, x0 if s["mode"] != "retest" else xb, right, color=col, linewidth=1.1)
        ax.text(right + 0.5, lvl, f"{lab} {fp(lvl)}", color=col, fontsize=8, va="center")
    ax.set_xlim(-1, right + 14)
    ax.set_title(f"{s['coin']}-PERP · {s['tf']} · BREAKOUT {'LONG' if s['dir'] == 1 else 'SHORT'} · "
                 f"RR 1:{s['rr']:.1f}", color="white", fontsize=12)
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
