"""
KONFIGURASI SMC SCANNER v2
==========================
Semua aturan strategi bisa diubah di sini tanpa menyentuh kode lain.
Penjelasan tiap aturan ada di STRATEGI.md.
"""

CONFIG = dict(
    # ---------------- Universe koin ----------------
    top_n_by_volume=20,          # scan N perp dengan volume 24 jam terbesar
    min_day_volume_usd=5e6,      # minimal volume harian ($5 juta)
    max_spread_pct=0.10,         # spread bid-ask maksimal (%) saat sinyal dikirim
    min_depth_usd=25_000,        # likuiditas orderbook minimal dalam ±0.5% harga (per sisi)

    # ---------------- Data ----------------
    h1_bars=500,                 # ~21 hari H1 (H4 & Daily dibentuk dari sini)
    m15_bars=500,                # ~5 hari M15
    m5_bars=288,                 # ~1 hari M5

    # ---------------- Definisi struktur ----------------
    swing_len=3,                 # swing = high/low tertinggi/terendah di antara 3 candle kiri & kanan
    swing_len_m5=2,
    breakout_by="close",         # BOS/CHoCH sah hanya jika CANDLE CLOSE menembus swing (bukan wick)
    max_bos_age_m15=32,          # BOS M15 maksimal 32 candle (8 jam) lalu
    ob_mode="wick",              # "wick" = zona OB high-low candle | "body" = open-close candle
    ob_lookback=6,               # cari candle OB maksimal 6 candle sebelum titik awal impuls
    fvg_min_atr=0.10,            # FVG minimal 0.1x ATR (abaikan gap mikro)
    fvg_max_fill=0.5,            # FVG mati jika sudah terisi > 50% sebelum retest sekarang
    displacement_atr=1.5,        # impuls sah jika ada candle >= 1.5x ATR atau meninggalkan FVG
    require_sweep=False,         # True = wajib ada liquidity sweep sebelum impuls

    # ---------------- Konteks HTF ----------------
    use_premium_discount=True,   # long hanya di discount (<50%) range H4, short hanya di premium (>50%)
    pd_range_h4_bars=42,         # range H4 = high-low 7 hari terakhir
    block_htf_obstacle=True,     # tolak jika ada level kuat (PDH/PDL, swing H4) menghalangi sebelum TP

    # ---------------- Entry & exit ----------------
    min_rr=2.5,
    sl_buffer_atr=0.15,          # SL = ujung OB + 0.15x ATR
    min_risk_atr=0.3,            # SL terlalu sempit = gampang kena noise
    max_risk_atr=3.0,
    max_entry_distance_atr=2.0,  # harga maksimal 2x ATR dari entry saat sinyal dikirim
    entry_expiry_min=240,        # limit order batal jika tidak terisi dalam 4 jam
    be_at_r=1.5,                 # geser SL ke entry (breakeven) saat profit +1.5R. 0 = nonaktif
    max_trade_min=1440,          # tutup paksa trade yang berjalan > 24 jam
    require_m5_confirm=False,    # True = hanya kirim jika sudah ada CHoCH M5 di zona
    maker_fee=0.00015,           # fee Hyperliquid (dipakai di hitungan R bersih)
    taker_fee=0.00045,

    # ---------------- Data khas perpetual ----------------
    funding_crowded=0.0001,      # funding > 0.01%/jam = posisi terlalu ramai (crowded)
    oi_lookback_min=60,          # bandingkan open interest dengan ~1 jam lalu

    # ---------------- BTC ----------------
    require_btc_alignment=False, # True = altcoin wajib searah bias BTC H1
    btc_shock_atr=2.0,           # BTC bergerak >= 2x ATR M15 dalam 1 jam = shock
    btc_corr_bars=192,
    rs_bars=24,

    # ---------------- Sesi (jam WIB) ----------------
    sessions={"asia": (7, 14), "london": (14, 19), "newyork": (19, 28)},  # 28 = 04:00 besok
    trade_sessions=["london", "newyork"],
    weekend_mode="strict",       # "strict" = Sabtu/Minggu wajib konfirmasi M5 & RR>=3 | "off" | "normal"

    # ---------------- Manajemen risiko ----------------
    equity_usd=0,                # isi modalmu (USD) agar ukuran posisi dihitung. 0 = tampilkan % saja
    risk_pct=1.0,                # risiko per trade (% modal)
    max_open_signals=3,          # maksimal sinyal aktif sekaligus
    max_same_dir_correlated=2,   # maksimal sinyal searah pada koin yang berkorelasi tinggi ke BTC
    daily_max_losses=3,          # setelah 3x SL dalam sehari (WIB), sinyal baru dihentikan sampai besok

    # ---------------- Berita ----------------
    news_filter=True,            # berita dipakai untuk MENGHINDARI entry, bukan menentukan arah
    news_block_min=30,           # tidak ada sinyal baru 30 menit sebelum s/d 30 menit sesudah rilis

    # ---------------- Lain-lain ----------------
    min_score=5.0,               # skor minimal agar sinyal dikirim
    request_pause=0.35,          # jeda antar request API
)
