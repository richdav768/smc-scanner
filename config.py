"""
KONFIGURASI SCANNER v3.3 — BREAKOUT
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

    # ---------------- Strategi BREAKOUT (pemicu utama sinyal) ----------------
    setup_tf="15m",              # "15m" (bias H1) atau "1h" (bias H4)
    entry_mode="retest",         # "retest"   = pasang limit di level yang ditembus (satu-satunya yg ✅ di eksperimen v3)
                                 # "confirm"  = tunggu retest level lalu candle close menolak → entry market
                                 # "momentum" = entry market saat candle breakout close
    brk_lookback=48,             # level = high/low tertinggi/terendah 48 candle sebelumnya (range)
    brk_level_age=6,             # level minimal terbentuk 6 candle sebelum breakout
    brk_min_atr=1.2,             # candle breakout minimal 1.2x ATR (displacement)
    brk_body_ratio=0.5,          # body minimal 50% dari panjang candle (close kuat)
    brk_vol_mult=1.5,            # volume candle breakout minimal 1.5x rata-rata 20 candle
    brk_max_age=16,              # breakout maksimal 16 candle lalu (mode confirm/retest)
    brk_fail_atr=0.5,            # breakout gagal jika close kembali > 0.5x ATR ke dalam range
    retest_tol_atr=0.15,         # harga dianggap retest jika masuk 0.15x ATR dari level
    retest_sl_atr=1.0,           # mode retest: SL 1x ATR di balik level
    confirm_window=3,            # mode confirm: retest harus terjadi dalam 3 candle terakhir
    require_htf_bias=True,       # struktur TF bias harus searah breakout
    swing_len=3,
    swing_len_m5=2,
    breakout_by="close",         # struktur dihitung dari candle CLOSE (bukan wick)

    # ---------------- Anti false-break / liquidity sweep — v3.3 ----------------
    # Semua bisa dimatikan: confirm_closes=0, smt_mode="off", sl_mode="atr" → perilaku sama persis dengan v3.2.
    # Pilihan aktif (hasil eksperimen_v33 21 Des 2026): hanya SMT filter. Konfirmasi close & SL struktur dimatikan.
    confirm_closes=0,            # KONFIRMASI: N candle setelah breakout wajib close tetap di luar range
                                 # (di atas level untuk long / di bawah level untuk short). 0 = nonaktif.
                                 # Sweep biasanya langsung balik masuk range dalam 1-2 candle → tersaring.
    smt_mode="filter",           # SMT divergence vs koin pembanding (BTC untuk altcoin, ETH untuk BTC):
                                 # "filter" = tolak breakout jika pembanding TIDAK ikut menembus high/low-nya
                                 #            (divergence) padahal korelasinya tinggi → kemungkinan cuma sweep
                                 # "info"   = hanya ditampilkan di sinyal, tidak memfilter
                                 # "off"    = nonaktif
    smt_min_corr=0.7,            # SMT hanya dipakai jika korelasi koin ke pembanding >= 0.7
    sl_mode="atr",               # "structure" = SL di balik support/resistance sebelumnya (swing low/high terakhir
                                 #               sebelum breakout) + buffer anti-sweep, jika lebih jauh dari SL standar
                                 # "atr"       = SL standar v3.2 (1x ATR di balik level)
    sl_sweep_buffer_atr=0.25,    # jarak ekstra di balik swing (x ATR) supaya SL tidak kena sapu likuiditas
                                 # jika SL struktur > max_risk_atr, dipakai SL standar (ditandai di sinyal)

    # ---------------- Konfluensi sekunder (hanya menambah skor) ----------------
    fvg_min_atr=0.10,            # FVG yang ditinggalkan candle breakout
    compression_atr=5.0,         # range sebelum breakout <= 5x ATR = kompresi (bonus)

    # ---------------- Filter rezim pasar ----------------
    use_regime_filter=False,     # True = hanya trading saat pasar trending & volatilitas mengembang
    regime_er_bars=20,           # efficiency ratio dihitung dari 20 candle H4 (~3,3 hari)
    regime_er_min=0.30,          # ER >= 0.30 = cukup trending (0 = choppy, 1 = lurus)
    regime_vol_bars=200,
    regime_vol_min=1.0,          # ATR sekarang >= rata-rata ATR 200 candle = volatilitas mengembang

    # ---------------- Konteks HTF ----------------
    pd_range_h4_bars=42,         # range H4 = high-low 7 hari terakhir
    block_htf_obstacle=True,     # tolak jika ada level kuat (PDH/PDL, swing H4) menghalangi sebelum TP

    # ---------------- Entry & exit ----------------
    min_rr=2.5,
    sl_buffer_atr=0.15,          # SL = ujung OB + 0.15x ATR
    min_risk_atr=0.5,            # SL terlalu sempit = gampang kena noise
    max_risk_atr=3.5,
    max_entry_distance_atr=2.0,  # mode retest: harga maksimal 2x ATR dari level saat sinyal dikirim
    max_rr=6.0,                  # target dibatasi maksimal 6R (level yang terlalu jauh jarang tercapai)
    entry_expiry_min=240,        # limit order batal jika tidak terisi dalam 4 jam (setup M15)
    be_at_r=1.5,                 # geser SL ke entry (breakeven) saat profit +1.5R. 0 = nonaktif
    exit_mode="partial",         # "fixed" = tutup semua di TP
                                 # "partial" = tutup sebagian di TP, sisanya ikut trailing stop
                                 # "trail" = tanpa TP tetap, trailing stop mulai setelah +be_at_r
    partial_pct=0.5,             # porsi yang ditutup di TP pada mode partial (50%)
    trail_atr=1.5,               # jarak trailing stop = 1.5x ATR (TF setup) dari harga terbaik
    max_trade_min=1440,          # tutup paksa trade yang berjalan > 24 jam (setup M15)
    h1_time_mult=3,              # setup H1: batas waktu limit & trade dikali 3 (12 jam / 72 jam)
    slippage_pct=0.03,           # perkiraan slippage entry market (%)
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
    weekend_mode="strict",       # "strict" = Sabtu/Minggu hanya RR>=3 & skor +1 | "off" | "normal"

    # ---------------- Manajemen risiko ----------------
    equity_usd=0,                # isi modalmu (USD) agar ukuran posisi dihitung. 0 = tampilkan % saja
    risk_pct=1.0,                # risiko per trade (% modal)
    risk_by_score=False,         # True = risiko mengikuti skor (aktifkan hanya jika backtest membuktikan)
    score_risk_tiers=[(0, 0.5), (5.5, 1.0), (7.0, 1.5)],  # skor <5.5: 0.5x · 5.5-7: 1x · >=7: 1.5x risiko
    max_open_signals=3,          # maksimal sinyal aktif sekaligus
    max_same_dir_correlated=2,   # maksimal sinyal searah pada koin yang berkorelasi tinggi ke BTC
    daily_max_losses=3,          # setelah 3x SL dalam sehari (WIB), sinyal baru dihentikan sampai besok

    # ---------------- Berita ----------------
    news_filter=True,            # berita dipakai untuk MENGHINDARI entry, bukan menentukan arah
    news_block_min=30,           # tidak ada sinyal baru 30 menit sebelum s/d 30 menit sesudah rilis

    # ---------------- Lain-lain ----------------
    min_score=4.5,               # skor minimal agar sinyal dikirim

    # ---------------- Grade sinyal (A / AA / AAA) — v3.2 ----------------
    # Grade hanya LABEL kualitas. Tidak mengubah sinyal mana yang dikirim (itu tetap min_score & filter).
    grade_aa_score=5.5,          # skor akhir >= 5.5 → AA
    grade_aaa_score=7.0,         # skor akhir >= 7.0 → kandidat AAA
    grade_aaa_min_confluence=2,  # AAA wajib punya >= 2 konfluensi (FVG / OB / Sweep / Kompresi / Equal)
    grade_btc_corr_cap=0.5,      # melawan bias BTC & korelasi >= 0.5 → grade maksimal A
    analysis_text=True,          # True = kirim paragraf analisis & alasan entry di bawah setiap sinyal
    request_pause=0.35,          # jeda antar request API
)
