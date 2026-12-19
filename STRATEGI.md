# Strategi & Perintah — Breakout Scanner v3

Dokumen ini punya dua isi:
1. **Perintah (prompt) versi terbaru**, kalau ingin meminta AI mana pun membangun atau mengubah bot ini.
2. **Aturan persis** yang dijalankan kode. Semua angkanya bisa diubah di `config.py`.

Riwayat singkat: versi sebelumnya (entry limit di Order Block) sudah diuji 45 hari dengan 10 variasi,
dan semuanya rugi (win rate 7–13%). Karena itu pemicu sinyal diganti menjadi **breakout**.
FVG dan OB sekarang hanya penambah skor.

---

## 1. Perintah versi terbaru (siap pakai)

> Bangun scanner sinyal trading untuk perpetual futures di Hyperliquid. **Setiap sinyal wajib
> berasal dari breakout.** FVG, Order Block, liquidity sweep, kompresi, dan equal highs/lows hanya
> boleh menambah skor, tidak boleh menjadi alasan utama sinyal. Tulis semua aturan sebagai kode
> yang bisa diuji.
>
> **Breakout (pemicu utama)**
> - Level = high (untuk long) atau low (untuk short) tertinggi/terendah dari 48 candle sebelumnya.
>   Level harus sudah terbentuk minimal 6 candle sebelum breakout.
> - Candle breakout harus close melewati level, panjangnya ≥1,2×ATR, body ≥50% dari panjang candle,
>   dan volume ≥1,5× rata-rata 20 candle.
> - Breakout dianggap gagal jika ada close yang kembali lebih dari 0,5×ATR ke dalam range.
> - Struktur di timeframe bias (H1 untuk setup M15, H4 untuk setup H1) harus searah breakout.
>
> **Tiga cara entry (pilih lewat config, bandingkan lewat backtest)**
> - Konfirmasi: tunggu harga retest level (masuk 0,15×ATR dari level), lalu candle close menolak
>   dan kembali searah breakout → entry market. SL di bawah low retest (atau di atas high retest
>   untuk short) + buffer.
> - Momentum: entry market saat candle breakout close. SL di balik level atau di tengah candle breakout.
> - Retest: pasang limit di level. SL 1×ATR di balik level.
>
> **Target & filter**
> - TP di level likuiditas berikutnya (swing, PDH/PDL, swing H4, ujung range 7 hari, measured move).
>   RR minimal 1:2.5 setelah fee dan slippage, maksimal 6R.
> - Tolak setup jika ada level kuat yang menghalangi sebelum RR tercapai.
> - BTC: bias, korelasi tiap koin ke BTC, kekuatan relatif, dominance 24 jam. Lewati setup yang
>   melawan BTC saat BTC sedang shock.
> - Perp: funding crowded mengurangi skor, perubahan open interest dipakai sebagai konfirmasi.
>   Spread dan kedalaman orderbook dicek sebelum sinyal dikirim.
> - Sinyal baru hanya di sesi London dan New York. Akhir pekan lebih ketat. Tidak ada sinyal
>   ±30 menit di sekitar rilis data berdampak tinggi.
>
> **Manajemen & risiko**
> - Geser SL ke entry saat +1,5R. Tutup paksa setelah 24 jam (setup H1: 72 jam).
>   Limit batal setelah 4 jam (setup H1: 12 jam).
> - Risiko 1% per trade, maksimal 3 sinyal aktif, maksimal 2 searah pada koin yang berkorelasi tinggi.
>   Berhenti setelah 3× SL dalam sehari.
>
> **Pembuktian**
> - Backtest candle demi candle dengan aturan yang sama, termasuk fee dan slippage, dengan asumsi
>   konservatif. Mode eksperimen membandingkan TF (M15/H1) × cara entry, dan stabilitas di dua paruh data.
> - Setiap sinyal live dilacak sampai selesai dan dicatat di jurnal, plus ringkasan harian.

---

## 2. Aturan yang dijalankan kode

| Langkah | Aturan | Config |
|---|---|---|
| Universe | Top 20 berdasarkan volume, minimal $5 juta/hari | `top_n_by_volume`, `min_day_volume_usd` |
| Timeframe | Setup M15 (bias H1) atau H1 (bias H4) | `setup_tf` |
| **Breakout** | Close melewati high/low 48 candle, level berumur ≥6 candle | `brk_lookback`, `brk_level_age` |
| Kualitas breakout | Candle ≥1,2×ATR, body ≥50%, volume ≥1,5× | `brk_min_atr`, `brk_body_ratio`, `brk_vol_mult` |
| Breakout gagal | Close kembali >0,5×ATR ke dalam range | `brk_fail_atr` |
| Bias | Struktur TF bias searah | `require_htf_bias` |
| Entry | `confirm` / `momentum` / `retest` | `entry_mode`, `retest_tol_atr`, `confirm_window` |
| SL | Lebar harus 0,5–3,5×ATR | `sl_buffer_atr`, `retest_sl_atr`, `min/max_risk_atr` |
| TP | Level likuiditas pertama dengan RR bersih ≥2.5, maksimal 6R | `min_rr`, `max_rr` |
| Rintangan HTF | Tolak jika ada level kuat sebelum TP | `block_htf_obstacle` |
| Skor sekunder | FVG +1 · OB +0,5 · sweep +1 · kompresi +0,5 · equal highs/lows +0,5 · volume +≤0,5 | `fvg_min_atr`, `compression_atr` |
| BTC | ± dikali korelasi · kekuatan relatif · dominance · blok saat shock | `btc_*`, `require_btc_alignment` |
| Funding/OI | Crowded −1,5 · funding melawan posisi +0,5 · OI ±0,5 | `funding_crowded` |
| Likuiditas | Spread ≤0,10%, kedalaman ±0,5% ≥ $25 ribu | `max_spread_pct`, `min_depth_usd` |
| Sesi & berita | London/NY saja · blok ±30 menit rilis data | `trade_sessions`, `news_*` |
| Skor minimal | 4,5 (akhir pekan +1) | `min_score` |
| Manajemen | BE di +1,5R · tutup paksa 24 jam · slippage 0,03% | `be_at_r`, `max_trade_min`, `slippage_pct` |
| Risiko | 1% · maksimal 3 aktif · maksimal 2 searah berkorelasi · stop setelah 3× SL/hari | `risk_pct`, dst. |

Sinyal entry market (`confirm`/`momentum`) yang sudah lebih dari 20 menit tidak dikirim, karena harganya
sudah basi.

## 3. Batasan yang tetap ada

- Belum ada data area likuidasi, dan berita hanya berupa jadwal rilis (isinya tidak dipahami).
- Backtest tidak menguji funding/OI/orderbook, batas slot, rem harian, dan filter berita.
  Pelacakan di backtest memakai candle TF setup, sedangkan live memakai M5.
- Data Hyperliquid terbatas: M15 sekitar 50 hari, H1 sekitar 185 hari.
- Win rate menghitung keluar di breakeven sebagai bukan menang.
- Hasil masa lalu tidak menjamin hasil ke depan. Ini alat bantu, **bukan saran keuangan**.
