# Strategi & Perintah — SMC Scanner v2

Dokumen ini punya dua isi:
1. **Perintah (prompt) versi baru.** Pakai kalau ingin meminta AI mana pun membangun atau mengubah bot ini.
2. **Aturan persis** yang sekarang dijalankan kode. Semua angkanya bisa diubah di `config.py`.

---

## 1. Perintah versi baru (siap pakai)

> Bangun scanner sinyal trading untuk perpetual futures di Hyperliquid dengan konsep Smart Money Concept.
> Tulis semua aturan sebagai kode yang bisa diuji, bukan opini.
>
> **Tujuan & batasan**
> - Timeframe: bias H1, setup M15, trigger M5. Konteks H4/Daily untuk range dan level kuat.
> - Universe: 20 perp dengan volume 24 jam terbesar, minimal $5 juta/hari. Spread maksimal 0,10% dan
>   kedalaman orderbook minimal $25 ribu dalam ±0,5% harga.
> - Scan tiap 15 menit. Kirim **hanya setup baru** dan jangan pernah mengulang sinyal yang sama.
> - RR minimal 1:2.5 ke level likuiditas nyata, setelah fee. Boleh tidak ada sinyal sama sekali.
>
> **Definisi (wajib persis)**
> - Swing = high/low ekstrem di antara 3 candle kiri dan kanan.
> - BOS/CHoCH = **close** candle menembus swing terakhir yang sudah terkonfirmasi (wick tidak dihitung).
> - Order Block = candle berlawanan arah terakhir (maksimal 6 candle) sebelum titik awal impuls yang
>   menghasilkan BOS. Zona = high–low candle (mode wick). Hanya sentuhan pertama yang sah. OB batal
>   jika ada close melewati sisi jauhnya.
> - FVG = celah 3 candle di dalam kaki impuls, minimal 0,1×ATR, belum terisi lebih dari 50%.
> - Displacement wajib: ada candle ≥1,5×ATR atau impuls meninggalkan FVG.
> - Liquidity sweep = wick menembus swing lama lalu close kembali (dihitung sebagai bonus skor).
>
> **Filter konteks**
> - Struktur H1 searah. Long hanya di area discount (<50% range H4 7 hari), short hanya di premium.
> - Tolak setup jika level kuat (PDH/PDL, swing H4, ujung range) menghalangi sebelum RR 2.5 tercapai.
> - BTC: bias H1 dan M15, korelasi tiap koin ke BTC, kekuatan relatif 6 jam, dan dominance BTC 24 jam
>   (naik = altcoin long dikurangi skornya). Jika BTC bergerak ≥2×ATR
>   dalam 1 jam, lewati setup yang melawan arah BTC.
> - Perp: funding terlalu tinggi searah posisi (>0,01%/jam) mengurangi skor. Perubahan open interest
>   1 jam dipakai sebagai konfirmasi.
> - Sesi: sinyal baru hanya di sesi London dan New York. Akhir pekan hanya setup dengan konfirmasi
>   M5 dan RR ≥3.
> - Berita: tidak ada sinyal baru 30 menit sebelum sampai 30 menit sesudah rilis data berdampak tinggi.
>   Berita hanya dipakai untuk menghindari entry, bukan menentukan arah.
>
> **Manajemen trade & risiko**
> - Entry pakai limit di tumpang-tindih OB+FVG, atau di sisi dekat OB. SL di ujung OB + 0,15×ATR.
> - Limit batal setelah 4 jam, atau jika harga sampai TP tanpa menyentuh entry.
> - Geser SL ke entry saat profit +1,5R. Tutup paksa setelah 24 jam.
> - Risiko 1% modal per trade. Maksimal 3 sinyal aktif, maksimal 2 searah pada koin yang berkorelasi
>   tinggi. Berhenti setelah 3× SL dalam sehari.
>
> **Pembuktian**
> - Backtest dengan aturan deteksi & manajemen yang sama dengan versi live: candle demi candle, tanpa melihat masa depan,
>   pakai fee, dan asumsi konservatif (SL dan TP di candle yang sama dihitung SL).
> - Lacak setiap sinyal live sampai selesai, catat di jurnal, dan kirim ringkasan harian
>   (win rate, rata-rata R, profit factor, drawdown).
>
> **Output**
> Telegram berisi chart M15 (OB, FVG, BOS, entry/SL/TP), alasan setup, skor, ukuran posisi, konteks
> BTC/funding/OI, rencana manajemen, dan update status. Semua parameter ada di satu file konfigurasi.

---

## 2. Aturan yang dijalankan kode

| Langkah | Aturan | Config |
|---|---|---|
| Universe | Top 20 berdasarkan volume, minimal $5 juta | `top_n_by_volume`, `min_day_volume_usd` |
| Bias | BOS/CHoCH terakhir di H1 harus searah setup | — |
| Setup | BOS/CHoCH M15 (close) dalam 8 jam terakhir | `breakout_by`, `max_bos_age_m15` |
| Order Block | Candle berlawanan terakhir sebelum impuls, hanya sentuhan pertama | `ob_mode`, `ob_lookback` |
| FVG | Di dalam impuls, ≥0,1×ATR, terisi ≤50% | `fvg_min_atr`, `fvg_max_fill` |
| Displacement | Wajib | `displacement_atr` |
| Premium/Discount | Long <50%, short >50% range H4 7 hari | `use_premium_discount`, `pd_range_h4_bars` |
| Rintangan HTF | Tolak jika PDH/PDL/swing H4 ada di antara entry dan TP | `block_htf_obstacle` |
| Entry | Tengah tumpang-tindih OB+FVG, atau sisi dekat OB | — |
| SL | Ujung jauh OB + 0,15×ATR, lebar 0,3–3×ATR | `sl_buffer_atr`, `min/max_risk_atr` |
| TP | Level likuiditas pertama dengan RR ≥2.5 (dikurangi 0,05×ATR) | `min_rr` |
| Jarak | Harga maksimal 2×ATR dari entry dan belum lewat 50% ke TP | `max_entry_distance_atr` |
| Trigger M5 | CHoCH M5 setelah harga menyentuh zona (bonus +2, atau wajib) | `require_m5_confirm` |
| BTC | Skor ± dikalikan korelasi. Shock 2×ATR/jam memblokir arah berlawanan | `btc_*`, `require_btc_alignment` |
| Funding/OI | Crowded −1,5 · funding melawan posisi +0,5 · OI ±0,5 | `funding_crowded`, `oi_lookback_min` |
| Likuiditas | Spread ≤0,10%, kedalaman ±0,5% ≥ $25 ribu | `max_spread_pct`, `min_depth_usd` |
| Sesi | Sinyal baru hanya London (14–19 WIB) dan New York (19–04 WIB) | `trade_sessions`, `weekend_mode` |
| Berita | Blok ±30 menit di sekitar rilis berdampak tinggi | `news_filter`, `news_block_min` |
| Skor | Minimal 5,0 | `min_score` |
| Manajemen | Limit 4 jam · BE di +1,5R · tutup paksa 24 jam · fee maker/taker | `entry_expiry_min`, `be_at_r`, `max_trade_min` |
| Risiko | 1%/trade · maksimal 3 aktif · maksimal 2 searah berkorelasi · stop setelah 3× SL/hari | `risk_pct`, `max_open_signals`, … |

**Rumus skor:**
RR (maksimal 5) + 1,5 konfluensi OB+FVG + 1 sweep + 0,5 discount/premium dalam + 2 konfirmasi M5
− 0,4×jarak(ATR) + korelasi×(±BTC) + 0,6 kekuatan relatif + faktor funding/OI.

## 3. Batasan yang tetap ada

- **Area likuidasi** tidak dipakai karena tidak ada data gratis yang andal.
- **Berita** hanya dari kalender ekonomi, bukan pemahaman isi berita.
- **Backtest** tidak menguji funding/OI/orderbook dan konfirmasi M5, karena data historisnya terbatas.
  Data M15 hanya tersedia sekitar 50 hari.
- **Win rate** menghitung keluar di breakeven sebagai bukan menang.
- Hasil masa lalu tidak menjamin hasil ke depan. Ini alat bantu, **bukan saran keuangan**.
