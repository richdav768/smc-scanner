"""
SMC CORE v2 — data, struktur pasar, deteksi setup, manajemen trade, chart.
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
                         min(o, c) * (1 - abs(rng.gauss(0, vol / 2))), c, rng.uniform(100, 1000)))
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
def btc_context(btc_m15: Candles, btc_h1: Candles, cfg):
    a = atr(btc_m15)[-1]
    move = btc_m15.c[-1] - btc_m15.c[-5]
    shock = 0
    if abs(move) >= cfg["btc_shock_atr"] * a:
        shock = 1 if move > 0 else -1
    return dict(h1=bias(btc_h1, cfg["swing_len"]), m15=bias(btc_m15, cfg["swing_len"]),
                move_pct=move / btc_m15.c[-5] * 100, shock=shock)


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
# DETEKSI SETUP (aturan lengkap ada di STRATEGI.md)
# =============================================================================
def find_setup(coin, m15: Candles, h1: Candles, cfg):
    n = len(m15)
    if n < 150 or len(h1) < 100:
        return None
    k = cfg["swing_len"]
    a = atr(m15)
    events, sh15, sl15 = structure_breaks(m15, k, cfg["breakout_by"])
    if not events:
        return None
    e = events[-1]
    d, b = e["dir"], e["idx"]
    if n - 1 - b > cfg["max_bos_age_m15"]:
        return None

    # 1) Bias H1 harus searah
    if bias(h1, k, cfg["breakout_by"]) != d:
        return None

    # 2) Titik awal impuls & Order Block
    seg = range(e["swing"], b + 1)
    L = min(seg, key=lambda i: m15.l[i]) if d == 1 else max(seg, key=lambda i: m15.h[i])
    ob = L
    for i in range(L, max(L - cfg["ob_lookback"], -1), -1):
        if (d == 1 and m15.c[i] < m15.o[i]) or (d == -1 and m15.c[i] > m15.o[i]):
            ob = i
            break
    body_hi, body_lo = max(m15.o[ob], m15.c[ob]), min(m15.o[ob], m15.c[ob])
    if d == 1:
        distal = min(m15.l[ob], m15.l[L])
        proximal = m15.h[ob] if cfg["ob_mode"] == "wick" else body_hi
        zone = (distal, proximal)
    else:
        distal = max(m15.h[ob], m15.h[L])
        proximal = m15.l[ob] if cfg["ob_mode"] == "wick" else body_lo
        zone = (proximal, distal)
    if zone[1] <= zone[0]:
        return None

    after = range(b + 1, n)
    # OB batal jika ada CLOSE melewati sisi jauh
    if any((d == 1 and m15.c[j] < distal) or (d == -1 and m15.c[j] > distal) for j in after):
        return None
    # Hanya first touch: OB belum pernah disentuh sebelum 3 candle terakhir
    touch = [j for j in after if (d == 1 and m15.l[j] <= proximal) or (d == -1 and m15.h[j] >= proximal)]
    if touch and touch[0] < n - 3:
        return None

    # 3) FVG di dalam kaki impuls, belum terisi > fvg_max_fill
    fvgs = []
    for i in range(L + 2, min(b + 3, n)):
        if d == 1 and m15.l[i] > m15.h[i - 2]:
            bot, top = m15.h[i - 2], m15.l[i]
        elif d == -1 and m15.h[i] < m15.l[i - 2]:
            bot, top = m15.h[i], m15.l[i - 2]
        else:
            continue
        size = top - bot
        if size < cfg["fvg_min_atr"] * a[i]:
            continue
        hist = range(i + 1, max(i + 1, n - 3))
        if d == 1:
            deepest = min((m15.l[j] for j in hist), default=top)
            fill = (top - min(deepest, top)) / size
        else:
            deepest = max((m15.h[j] for j in hist), default=bot)
            fill = (max(deepest, bot) - bot) / size
        if fill <= cfg["fvg_max_fill"]:
            fvgs.append((bot, top, i))
    fvg = None
    if fvgs:
        fvg = min(fvgs, key=lambda f: f[0]) if d == 1 else max(fvgs, key=lambda f: f[1])

    leg = range(L + 1, b + 1)
    displacement = bool(fvgs) or any(m15.h[i] - m15.l[i] >= cfg["displacement_atr"] * a[i] for i in leg)
    if not displacement:
        return None                         # tanpa impuls kuat = bukan smart money

    prior = [p for p in (sl15 if d == 1 else sh15) if L - 40 <= p < L - 1]
    sweep = False
    if prior:
        if d == 1:
            lvl = min(m15.l[p] for p in prior)
            sweep = m15.l[L] < lvl and max(m15.c[L], m15.c[min(L + 1, n - 1)]) > lvl
        else:
            lvl = max(m15.h[p] for p in prior)
            sweep = m15.h[L] > lvl and min(m15.c[L], m15.c[min(L + 1, n - 1)]) < lvl

    if cfg.get("require_sweep") and not sweep:
        return None

    # 4) Entry & SL
    atr_now = a[-1]
    confluence = bool(fvg and fvg[0] <= zone[1] + 0.5 * atr_now and fvg[1] >= zone[0] - 0.5 * atr_now)
    entry = proximal
    if confluence:
        ov_lo, ov_hi = max(zone[0], fvg[0]), min(zone[1], fvg[1])
        if ov_hi > ov_lo:
            entry = (ov_lo + ov_hi) / 2
    sl = distal - d * cfg["sl_buffer_atr"] * atr_now
    risk = abs(entry - sl)
    if not (cfg["min_risk_atr"] * atr_now <= risk <= cfg["max_risk_atr"] * atr_now):
        return None

    # 5) Premium / discount di range H4
    h4 = h1.resample(MS["4h"])
    rng = h4.slice(max(0, len(h4) - cfg["pd_range_h4_bars"]), len(h4))
    r_hi, r_lo = max(rng.h), min(rng.l)
    pd_pos = (entry - r_lo) / (r_hi - r_lo) if r_hi > r_lo else 0.5
    if cfg["use_premium_discount"] and ((d == 1 and pd_pos > 0.5) or (d == -1 and pd_pos < 0.5)):
        return None

    # 6) Target likuiditas + rintangan level HTF
    d1 = h1.resample(MS["1d"])
    h4_sh, h4_sl = swings(h4, 2)
    strong, minor = set(), set()
    leg_ext = max(m15.h[L:]) if d == 1 else min(m15.l[L:])
    minor.add(leg_ext)
    if d == 1:
        minor.update(m15.h[i] for i in sh15)
        strong.update(h4.h[i] for i in h4_sh)
        if len(d1):
            strong.add(d1.h[-1])            # PDH
        strong.add(r_hi)
    else:
        minor.update(m15.l[i] for i in sl15)
        strong.update(h4.l[i] for i in h4_sl)
        if len(d1):
            strong.add(d1.l[-1])            # PDL
        strong.add(r_lo)
    levels = sorted((x for x in strong | minor if (x - entry) * d > 0), key=lambda x: (x - entry) * d)
    tp = rr = None
    fee_r = 2 * cfg["maker_fee"] * entry / risk   # entry & TP limit (maker)
    for lvl in levels:
        t = lvl - d * 0.05 * atr_now        # TP sedikit sebelum level (front-run)
        r = (t - entry) * d / risk - fee_r  # RR BERSIH setelah fee
        if r >= cfg["min_rr"]:
            tp, rr = t, r
            break
        if cfg["block_htf_obstacle"] and lvl in strong and (lvl - entry) * d > 0.5 * risk:
            return None                     # level HTF menghalangi sebelum RR tercapai
    if tp is None:
        return None

    # 7) Posisi harga sekarang
    price = m15.c[-1]
    if (price - sl) * d <= 0 or (price - tp) * d >= 0:
        return None
    if (price - entry) / (tp - entry) > 0.5:
        return None
    in_zone = (d == 1 and min(m15.l[-3:]) <= proximal) or (d == -1 and max(m15.h[-3:]) >= proximal)
    dist_atr = max(0.0, (price - entry) * d / atr_now)
    if not in_zone and dist_atr > cfg["max_entry_distance_atr"]:
        return None

    tags = [f"{e['kind']} M15", "OB"]
    if fvg:
        tags.append("FVG")
    if sweep:
        tags.append("Sweep")
    tags.append("Discount" if d == 1 else "Premium")

    return dict(
        id=f"{coin}-{'L' if d == 1 else 'S'}-{m15.t[ob]}", coin=coin, dir=d,
        entry=entry, sl=sl, tp=tp, rr=rr, risk=risk, price=price, atr=atr_now,
        zone=zone, fvg=(fvg[0], fvg[1]) if fvg else None,
        bos_level=m15.h[e["swing"]] if d == 1 else m15.l[e["swing"]], bos_t=m15.t[b], ob_t=m15.t[ob],
        in_zone=in_zone, dist_atr=dist_atr, confluence=confluence, sweep=sweep, pd_pos=pd_pos,
        tags=tags, created_t=m15.t[-1] + m15.tf, m5_confirmed=False,
    )


def m5_confirmation(s, m5: Candles, cfg):
    """CHoCH/BOS M5 searah setup SETELAH harga menyentuh zona."""
    if len(m5) < 50:
        return False
    d = s["dir"]
    lo, hi = s["zone"]
    touch = [i for i in range(max(0, len(m5) - 36), len(m5))
             if (d == 1 and m5.l[i] <= hi) or (d == -1 and m5.h[i] >= lo)]
    if not touch:
        return False
    events, _, _ = structure_breaks(m5, cfg["swing_len_m5"], cfg["breakout_by"])
    return any(ev["dir"] == d and ev["idx"] > touch[0] for ev in events)


def base_score(s):
    return (min(s["rr"], 5.0)
            + 1.5 * s["confluence"]
            + 1.0 * s["sweep"]
            + 0.5 * ((s["dir"] == 1 and s["pd_pos"] < 0.3) or (s["dir"] == -1 and s["pd_pos"] > 0.7))
            + 2.0 * s["m5_confirmed"]
            - 0.4 * s["dist_atr"])


# =============================================================================
# MANAJEMEN TRADE (fungsi yang sama untuk live tracker & backtest)
# =============================================================================
def new_trade(s):
    return dict(id=s["id"], coin=s["coin"], dir=s["dir"], entry=s["entry"], sl=s["sl"], sl0=s["sl"],
                tp=s["tp"], risk=s["risk"], rr=s["rr"], created_t=s["created_t"], status="pending",
                fill_t=None, exit_t=None, exit=None, result=None, r=None, last_t=s["created_t"] - 1)


def _close(tr, price, t, result, cfg):
    d = tr["dir"]
    exit_fee = cfg["maker_fee"] if result == "TP" else cfg["taker_fee"]
    fee_r = (cfg["maker_fee"] + exit_fee) * tr["entry"] / tr["risk"]
    tr.update(status="closed", exit=price, exit_t=t, result=result,
              r=round((price - tr["entry"]) * d / tr["risk"] - fee_r, 3))
    return result


def step_trade(tr, t, h, l, c, bar_ms, cfg):
    """
    Proses satu candle (waktu buka t). Return event: filled / be / TP / SL / BE / TIME / expired / cancelled.
    Asumsi konservatif: jika SL & TP tersentuh di candle yang sama -> dianggap SL.
    """
    if tr["status"] == "closed" or tr["status"] in ("expired", "cancelled"):
        return []
    d, ev = tr["dir"], []
    tr["last_t"] = t
    end_t = t + bar_ms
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
        if end_t - tr["created_t"] >= cfg["entry_expiry_min"] * 60_000:
            tr["status"] = "expired"
            return ["expired"]
        return ev
    sl_hit = (l <= tr["sl"]) if d == 1 else (h >= tr["sl"])
    tp_hit = (h >= tr["tp"]) if d == 1 else (l <= tr["tp"])
    if sl_hit:
        ev.append(_close(tr, tr["sl"], end_t, "BE" if tr["status"] == "be" else "SL", cfg))
    elif tp_hit:
        ev.append(_close(tr, tr["tp"], end_t, "TP", cfg))
    else:
        fav = h if d == 1 else l
        if tr["status"] == "open" and cfg["be_at_r"] > 0 and (fav - tr["entry"]) * d >= cfg["be_at_r"] * tr["risk"]:
            tr.update(status="be", sl=tr["entry"])
            ev.append("be")
        if end_t - tr["fill_t"] >= cfg["max_trade_min"] * 60_000:
            ev.append(_close(tr, c, end_t, "TIME", cfg))
    return ev


def stats(trades):
    closed = [t for t in trades if t.get("result") in ("TP", "SL", "BE", "TIME")]
    n = len(closed)
    if not n:
        return dict(n=0)
    rs = [t["r"] for t in closed]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    eq, peak, dd = 0.0, 0.0, 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    gl = -sum(losses)
    return dict(n=n, win_rate=len(wins) / n * 100, avg_r=sum(rs) / n, total_r=sum(rs),
                pf=(sum(wins) / gl) if gl > 0 else float("inf"), max_dd=dd,
                tp=sum(t["result"] == "TP" for t in closed), sl=sum(t["result"] == "SL" for t in closed),
                be=sum(t["result"] == "BE" for t in closed), time=sum(t["result"] == "TIME" for t in closed))


# =============================================================================
# FORMAT & CHART
# =============================================================================
def fp(x):
    if not x:
        return "0"
    dec = max(0, 4 - int(math.floor(math.log10(abs(x)))))
    return f"{x:,.{dec}f}"


def chart(s, m15: Candles, path):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import Rectangle
    except ImportError:
        return None
    n = len(m15)
    ob_i = bisect.bisect_left(m15.t, s["ob_t"])
    bos_i = bisect.bisect_left(m15.t, s["bos_t"])
    start = max(0, min(ob_i - 15, n - 110))
    idx = range(start, n)
    fig, ax = plt.subplots(figsize=(10, 5.6), dpi=110)
    fig.patch.set_facecolor("#0b0b0f")
    ax.set_facecolor("#0b0b0f")
    for x, i in enumerate(idx):
        col = "#26a69a" if m15.c[i] >= m15.o[i] else "#ef5350"
        ax.vlines(x, m15.l[i], m15.h[i], color=col, linewidth=0.8)
        ax.add_patch(Rectangle((x - 0.35, min(m15.o[i], m15.c[i])), 0.7,
                               max(abs(m15.c[i] - m15.o[i]), 1e-12), color=col))
    right = len(idx) + 12
    x_ob = ob_i - start
    lo, hi = s["zone"]
    ax.add_patch(Rectangle((x_ob, lo), right - x_ob, hi - lo, facecolor="#7b3fe4", alpha=0.28, edgecolor="#b48cff"))
    ax.text(right - 1, (lo + hi) / 2, "ORDER BLOCK", color="#d7c4ff", fontsize=8, ha="right", va="center")
    if s["fvg"]:
        ax.add_patch(Rectangle((x_ob, s["fvg"][0]), right - x_ob, s["fvg"][1] - s["fvg"][0],
                               facecolor="#3fa7e4", alpha=0.18, edgecolor="none"))
        ax.text(x_ob + 1, s["fvg"][1], "FVG", color="#9fd6ff", fontsize=7, va="bottom")
    x_bos = bos_i - start
    ax.hlines(s["bos_level"], max(0, x_bos - 25), x_bos, color="#bbbbbb", linestyles="dotted", linewidth=1)
    ax.text(x_bos, s["bos_level"], " BOS", color="#bbbbbb", fontsize=7, va="bottom")
    for lvl, col, lab in ((s["entry"], "#f5c542", "ENTRY"), (s["sl"], "#ef5350", "SL"), (s["tp"], "#26a69a", "TP")):
        ax.hlines(lvl, x_ob, right, color=col, linewidth=1.1)
        ax.text(right + 0.5, lvl, f"{lab} {fp(lvl)}", color=col, fontsize=8, va="center")
    ax.set_xlim(-1, right + 14)
    ax.set_title(f"{s['coin']}-PERP · M15 · {'LONG' if s['dir'] == 1 else 'SHORT'} · RR 1:{s['rr']:.1f}",
                 color="white", fontsize=12)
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
