# Strategi & Perintah — Breakout Scanner v3.2

Dokumen ini punya tiga isi:
1. **Riwayat hasil uji**, supaya jelas kenapa strateginya seperti sekarang.
2. **Perintah (prompt) versi terbaru**, kalau ingin meminta AI mana pun membangun atau mengubah bot ini.
3. **Aturan persis** yang dijalankan kode. Semua angkanya bisa diubah di `config.py`.

---

## 1. Riwayat hasil uji

| Versi | Ide | Hasil backtest |
|---|---|---|
| v2 | Entry limit di Order Block (SMC) | Semua 10 variasi rugi, win rate 7–13%, sekitar −0,5R/trade |
| v3 | **Breakout** sebagai pemicu, FVG/OB sebagai skor | 1 dari 10 positif dan stabil: **M15 · limit di retest**, 126 trade, +0,24R, PF 1,38 (tanpa batas portofolio) |
| v3.1 | Kandidat v3 + simulasi portofolio, uji data baru 70/30, partial/trailing, filter rezim, risiko ikut skor, 30 koin | 7 variasi ✅. Dipilih **partial 50% + trailing**: sekitar 100 trade/50 hari, win 27%, +0,39R/trade, PF 1,66, DD −12R |
| v3.2 | **Grade A/AA/AAA** + 1 paragraf analisis & alasan entry di setiap sinyal. Logika sinyal tidak berubah | Grade baru label, belum terbukti. Cek bagian "Apakah grade berguna?" di backtest normal |

Pelajaran yang dipegang:
- Pilih pengaturan berdasarkan data latihan (IS).
- Percaya hanya jika data ujian (OOS) juga positif.
- Jangan mengutak-atik angka sampai hijau, karena itu overfitting.

---

## 2. Perintah versi terbaru (siap pakai)

> Bangun scanner sinyal trading untuk perpetual futures di Hyperliquid. **Setiap sinyal wajib
> berasal dari breakout.** FVG, Order Block, liquidity sweep, kompresi, dan equal highs/lows hanya
> boleh menambah skor. Tulis semua aturan sebagai kode yang bisa diuji. Live dan backtest harus memakai
> fungsi deteksi dan manajemen trade yang sama.
>
> **Breakout (pemicu utama)**
> - Level = high/low tertinggi/terendah 48 candle sebelumnya, minimal berumur 6 candle.
> - Candle breakout harus close melewati level, panjangnya ≥1,2×ATR, body ≥50%, dan volume ≥1,5×
>   rata-rata 20 candle.
> - Breakout gagal jika ada close kembali lebih dari 0,5×ATR ke dalam range.
> - Struktur di timeframe bias harus searah (H1 untuk setup M15, H4 untuk setup H1).
>
> **Entry (default: limit di retest)**
> - Retest: limit di level + 0,15×ATR, SL 1×ATR di balik level, limit batal setelah 4 jam atau jika
>   harga sampai TP tanpa menyentuh entry.
> - Alternatif yang bisa diuji: konfirmasi (retest lalu candle menolak → entry market) dan momentum
>   (entry market saat breakout).
>
> **Exit (pilih lewat config, buktikan lewat backtest)**
> - Fixed: tutup semua di TP = level likuiditas pertama dengan RR bersih ≥2.5 (maksimal 6R).
> - Partial: tutup 50% di TP, SL sisa minimal di entry, lalu trailing stop 1,5×ATR dari harga terbaik.
> - Trail: tanpa TP tetap, trailing stop 1,5×ATR mulai saat +1,5R.
> - Semua mode: SL ke breakeven di +1,5R, dan tutup paksa setelah 24 jam (setup H1: 72 jam).
>
> **Filter**
> - Rezim pasar (opsional): trading hanya jika efficiency ratio H4 ≥0,30 (trending) dan ATR saat ini
>   ≥ rata-rata ATR 200 candle (volatilitas mengembang).
> - BTC: bias, korelasi, kekuatan relatif, dominance 24 jam. Lewati setup yang melawan BTC saat BTC shock.
> - Perp: funding crowded mengurangi skor, OI sebagai konfirmasi, spread dan kedalaman orderbook dicek.
> - Sesi London dan New York saja. Akhir pekan lebih ketat. Tidak ada sinyal ±30 menit di sekitar rilis data.
>
> **Grade & penjelasan (v3.2, hanya label, tidak memfilter sinyal)**
> - Setiap sinyal diberi grade: AAA (skor ≥7, ≥2 konfluensi, searah BTC, tanpa peringatan),
>   AA (skor ≥5,5), A (sisanya). Melawan BTC dengan korelasi ≥0,5 → maksimal A. Ada peringatan → maksimal AA.
> - Di bawah setiap sinyal, tulis SATU paragraf ringkas berisi inti analisis: breakout & konfluensi, konteks
>   penting (tren, BTC, funding/OI, rintangan HTF), alasan entry/SL/TP, alasan grade, dan peringatan.
>
> **Risiko**
> - Risiko 1% per trade. Opsional: risiko mengikuti skor (0,5× / 1× / 1,5×), tapi hanya jika backtest
>   membuktikan sinyal skor tinggi memang lebih untung.
> - Maksimal 3 sinyal aktif, maksimal 2 searah pada koin berkorelasi tinggi, berhenti setelah 3× SL per hari.
>
> **Pembuktian**
> - Backtest portofolio: semua koin disimulasikan bersamaan dengan batasan risiko di atas.
> - Data dibagi 70% latihan dan 30% ujian. Tampilkan t-statistik, hasil per bulan, apakah skor berguna,
>   rincian per kelompok, dan grafik equity.
> - Mode eksperimen membandingkan variasi exit, filter, risiko, dan jumlah koin.
> - Setiap sinyal live dilacak sampai selesai dan dicatat di jurnal, plus ringkasan harian.

---

## 3. Aturan yang dijalankan kode

| Langkah | Aturan | Config |
|---|---|---|
| Universe | Top 20 berdasarkan volume, minimal $5 juta/hari | `top_n_by_volume`, `min_day_volume_usd` |
| Timeframe | Setup M15 (bias H1) atau H1 (bias H4) | `setup_tf` |
| **Breakout** | Close melewati high/low 48 candle, level berumur ≥6 candle | `brk_lookback`, `brk_level_age` |
| Kualitas breakout | Candle ≥1,2×ATR, body ≥50%, volume ≥1,5× | `brk_min_atr`, `brk_body_ratio`, `brk_vol_mult` |
| Breakout gagal | Close kembali >0,5×ATR ke dalam range | `brk_fail_atr` |
| Bias | Struktur TF bias searah | `require_htf_bias` |
| Entry | `retest` (default) / `confirm` / `momentum` | `entry_mode`, `retest_tol_atr`, `retest_sl_atr` |
| TP | Level likuiditas pertama dengan RR bersih ≥2.5, maksimal 6R | `min_rr`, `max_rr` |
| Exit | `partial` (dipakai sejak v3.1) / `fixed` / `trail` | `exit_mode`, `partial_pct`, `trail_atr` |
| Rezim pasar | ER H4 ≥0,30 dan ATR ≥ rata-rata 200 (jika aktif) | `use_regime_filter`, `regime_*` |
| Skor sekunder | FVG +1 · OB +0,5 · sweep +1 · kompresi +0,5 · equal highs/lows +0,5 · volume +≤0,5 | — |
| BTC | ± dikali korelasi · kekuatan relatif · dominance · blok saat shock | `btc_*`, `require_btc_alignment` |
| Funding/OI/likuiditas | Crowded −1,5 · OI ±0,5 · spread ≤0,10% · kedalaman ≥ $25 ribu | `funding_crowded`, `max_spread_pct` |
| Sesi & berita | London/NY · blok ±30 menit rilis data | `trade_sessions`, `news_*` |
| Skor minimal | 4,5 (akhir pekan +1) | `min_score` |
| Grade (label) | AAA: skor ≥7 + ≥2 konfluensi + searah BTC + tanpa ⚠️ · AA: skor ≥5,5 · A: sisanya | `grade_aa_score`, `grade_aaa_score`, `grade_aaa_min_confluence`, `grade_btc_corr_cap` |
| Risiko | 1% (opsional ikut skor) · maksimal 3 aktif · maksimal 2 searah berkorelasi · stop setelah 3× SL/hari | `risk_pct`, `risk_by_score`, `score_risk_tiers`, … |

**Urutan pengecekan dalam satu candle (konservatif):**
1. SL dicek lebih dulu daripada TP.
2. Trailing stop baru digeser setelah candle selesai.
3. Kalau entry dan SL tersentuh di candle yang sama, dihitung kalah.

## 4. Grade & paragraf analisis (v3.2)

**Grade hanya label kualitas.** Sinyal yang dikirim tetap sama persis dengan v3.1 (sudah dicek: deteksi setup
v3.1 dan v3.2 identik di ribuan titik data simulasi). Grade tidak memfilter apa pun.

| Grade | Syarat | Arti |
|---|---|---|
| 🥇 **AAA** | Skor ≥ 7,0 **dan** ≥ 2 konfluensi (FVG/OB/Sweep/Kompresi/Equal) **dan** searah bias BTC **dan** tanpa peringatan ⚠️ | Kualitas tertinggi |
| 🥈 **AA** | Skor ≥ 5,5 (atau memenuhi skor AAA tapi ada syarat lain yang kurang) | Di atas rata-rata |
| 🥉 **A** | Lolos semua filter & skor minimal 4,5, tapi skornya di bawah 5,5 | Standar |

Batas atas: melawan bias BTC dengan korelasi ≥ 0,5 → maksimal **A**. Ada peringatan (funding crowded,
dominance melawan) → maksimal **AA**.

**Pesan di Telegram:** format sinyal lama + chart tetap sama (baris pertama kini juga menampilkan grade).
Di bawahnya ada **satu paragraf 📝 Analisis** berisi intinya saja: breakout & konfluensi, konteks penting
(tren, BTC, funding/OI, rintangan HTF), alasan entry/SL/TP, alasan grade, dan peringatan (akhir pekan/berita).
Kalau masih muat di caption foto (maksimal 1024 karakter), paragraf ini ditempel di pesan yang sama. Kalau tidak,
dikirim sebagai balasan tepat di bawah sinyal.
Grade tiap sinyal dicatat di `state/grades.csv`. `journal.csv` tidak diubah supaya rekam jejak tetap utuh.

**Cara membuktikan grade berguna:** jalankan backtest mode **normal**, lalu lihat bagian
"Apakah grade berguna?". Idealnya AAA > AA > A dalam rata-rata R. Di backtest, grade dihitung tanpa
funding/OI/dominance (tidak ada data historis), jadi sedikit berbeda dari live. Setelah ≥30 trade live,
gabungkan `grades.csv` dengan `journal.csv` (kolom `id`) untuk cek hasil per grade.

## 5. Batasan yang tetap ada

- Order limit dianggap terisi begitu harga menyentuh entry. Ini sedikit optimis, dan sengaja dibiarkan.
- Backtest tidak menguji funding/OI/orderbook, dominance, dan filter berita (tidak ada data historis gratis).
- Data Hyperliquid terbatas: M15 sekitar 50 hari, H1 sekitar 185 hari. Sampel masih kecil.
- Hasil masa lalu tidak menjamin hasil ke depan. Ini alat bantu, **bukan saran keuangan**.
