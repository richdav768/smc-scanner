# Breakout Scanner v3.3 — Hyperliquid Perp

Bot sinyal **breakout** (FVG/OB hanya penambah skor) yang:
- scan tiap 15 menit dan hanya mengirim setup baru, dengan chart,
- memberi setiap sinyal **grade A / AA / AAA** dan **1 paragraf analisis** (inti kenapa layak entry),
- menyaring **false break / liquidity sweep** (v3.3): konfirmasi close, SMT divergence vs BTC/ETH, SL di balik struktur,
- melacak setiap sinyal sampai selesai: entry terisi → BE → partial/trailing → TP/SL/kadaluarsa,
- mengirim ringkasan harian berisi win rate, R, profit factor, dan drawdown,
- punya **backtest portofolio** (semua koin bersamaan, dengan batas risiko) + uji data baru 70/30 + grafik equity.

Strategi lengkap dan perintah versi terbaru ada di **STRATEGI.md**. Semua angka bisa diatur di **config.py**.

## Isi file
| File | Fungsi |
|---|---|
| `config.py` | Semua pengaturan strategi |
| `smc_core.py` | Mesin analisa: breakout, rezim pasar, exit, chart |
| `scanner.py` | Scanner live + pelacak + Telegram |
| `backtest.py` | Backtest portofolio & mode eksperimen |
| `requirements.txt` | Library Python |
| `.github/workflows/scan.yml` | Jadwal scan tiap 15 menit |
| `.github/workflows/backtest.yml` | Tombol untuk menjalankan backtest (mode normal / eksperimen / eksperimen_v33) |
| `state/` | Dibuat otomatis: sinyal aktif, `journal.csv`, dan `grades.csv` (v3.2) |

## Upgrade dari v3.2 ke v3.3 (anti false-break)
1. Hapus dulu file lama di folder Downloads laptop, lalu unduh file baru. Pastikan namanya tanpa `(1)`.
2. Di GitHub, upload `config.py`, `smc_core.py`, `scanner.py`, `backtest.py`, `STRATEGI.md`, `README.md` ke
   halaman utama repo (bukan ke folder).
3. Buka `.github/workflows/backtest.yml` → ✏️ Edit → ganti seluruh isinya dengan `backtest.yml` v3.3 → Commit.
   (Ini menambah pilihan mode `eksperimen_v33`.)
4. **Jangan ubah** `scan.yml`, `requirements.txt`, dan folder `state/`.
5. Tes: **Actions → SMC Scanner v2 → Run workflow** → harus centang hijau.
6. Lalu **Actions → SMC Backtest → Run workflow → mode `eksperimen_v33`** untuk membuktikan fitur baru.

**Mematikan fitur v3.3** (kembali persis ke v3.2) di `config.py`:
```
confirm_closes=0,
smt_mode="off",
sl_mode="atr",
```
Bisa juga dimatikan satu per satu. Detail ada di **STRATEGI.md bagian 5**.

## Upgrade dari v3.1 ke v3.2 (grade + analisis)
1. Di laptop, hapus dulu file lama di folder Downloads, lalu unduh file baru. Pastikan namanya tanpa `(1)`.
2. Di GitHub, upload `config.py`, `smc_core.py`, `scanner.py`, `backtest.py`, `STRATEGI.md`, `README.md`
   ke halaman utama repo (bukan ke folder). File lama akan tertimpa.
3. **Jangan ubah** folder `.github/workflows`, `requirements.txt`, dan folder `state/`.
4. `config.py` v3.2 sudah memakai `exit_mode="partial"` (pengaturan yang kamu pilih). Kalau kamu pernah mengubah
   angka lain di `config.py` GitHub, ubah lagi angka itu setelah upload.
5. Tes: **Actions → SMC Scanner v2 → Run workflow**. Harus centang hijau. Grade & analisis baru terlihat saat ada sinyal.

Detail grade dan isi paragraf analisis ada di **STRATEGI.md bagian 4**.

## Upgrade dari v3 (lama)
1. Di laptop, **hapus dulu file lama di folder Downloads**, lalu unduh file baru. Pastikan namanya tanpa `(1)`.
2. Upload `config.py`, `smc_core.py`, `scanner.py`, `backtest.py`, `STRATEGI.md`, `README.md`. File lama akan tertimpa.
3. Ganti isi `.github/workflows/backtest.yml`. `scan.yml` dan `requirements.txt` tidak berubah.

## Langkah 1 — Eksperimen
**Actions → SMC Backtest → Run workflow → mode `eksperimen`** (50 hari M15, 20 koin). Hasilnya masuk Telegram
dalam 10–30 menit. Semua variasi memakai kandidat **M15 + limit di retest**, lalu masing-masing diberi
satu perbaikan:

| Variasi | Pertanyaan yang dijawab |
|---|---|
| Tanpa batas portofolio vs baseline | Seberapa besar hasil berubah kalau maksimal 3 trade aktif? |
| Partial 50% + trailing / full trailing | Apakah membiarkan profit berjalan menaikkan R? |
| Filter rezim | Apakah absen saat pasar choppy mengurangi kerugian? |
| Risiko ikut skor | Apakah skor tinggi layak diberi risiko lebih besar? |
| 30 koin | Apakah lebih banyak peluang = lebih banyak profit? |
| Tanpa breakeven | Apakah BE justru memotong trade pemenang? |
| Kombinasi | Gabungan beberapa perbaikan |

**Cara membaca:**
- **IS** = 70% data awal (latihan). **OOS** = 30% data akhir (ujian, tidak dipakai untuk memilih).
- ✅ = positif di IS **dan** OOS. Hanya variasi seperti ini yang layak dipakai.
- **Keyakinan** (t-statistik): *kuat* (t≥2) = kecil kemungkinan kebetulan · *sedang* · *lemah* = bisa jadi kebetulan.
- **R/bulan × risiko%** = perkiraan % modal per bulan. Contoh: +10R/bulan dengan risiko 1% ≈ +10%/bulan.

## Langkah 2 — Pasang pengaturan terbaik
Ubah `config.py` sesuai variasi ✅ yang dipilih. Contohnya, untuk "Filter rezim + partial trailing":
```
use_regime_filter=True,
exit_mode="partial",
```
Lalu jalankan backtest mode **normal**. Kamu akan menerima grafik equity dan laporan lengkap
(per bulan, apakah skor berguna, rincian kelompok, koin terbaik/terburuk).

## Langkah 3 — Paper trade
Aktifkan lagi workflow **SMC Scanner v2** (Actions → pilih workflow → **Enable workflow**). Selama 2–4 minggu,
cukup catat sinyalnya tanpa uang sungguhan, lalu bandingkan ringkasan harian dengan hasil backtest.
Pakai uang sungguhan hanya jika hasil live mendekati backtest, dan mulai dengan risiko kecil.

## Jadwal & kuota GitHub
- Jadwal bawaan GitHub (`schedule:`) ternyata tidak jalan di repo ini, jadi scan dipicu dari **cron-job.org**
  tiap 15 menit pukul 14:00–03:45 WIB lewat API `workflow_dispatch`. Token GitHub-nya berlaku 1 tahun:
  perpanjang sebelum habis.
- Repo **private**: scan jalan pukul 14:00–03:59 WIB (sesi London & NY), sekitar 1.700 dari 2.000 menit
  gratis per bulan. Cek durasi run di tab Actions. Kalau lebih dari 1 menit per run, kuotanya bisa habis.
- Repo **public**: menit gratis tak terbatas, jadi boleh scan 24 jam (ganti cron jadi `*/15 * * * *`).
- Backtest eksperimen memakai sekitar 10–30 menit per run.

## Kalau ada error
- **Push gagal / "Permission denied"**: Settings → Actions → General → Workflow permissions → **Read and write** → Save.
- Error lain: buka run yang merah → klik job-nya → screenshot bagian merah.

## Penting
Bukan saran keuangan. Data uji masih terbatas (M15 sekitar 50 hari). Hasil backtest yang bagus belum
menjamin hasil live. Paper trade dulu.
