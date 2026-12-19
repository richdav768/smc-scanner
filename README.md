# SMC Scanner v2 — Hyperliquid Perp

Bot sinyal SMC yang:
- scan tiap 15 menit dan **hanya mengirim setup baru**,
- **melacak setiap sinyal sampai selesai**: entry terisi → BE → TP/SL/kadaluarsa,
- mengirim **ringkasan harian** berisi win rate, R, profit factor, dan drawdown,
- punya **backtest** dengan aturan deteksi setup & manajemen trade yang sama dengan versi live
  (bedanya: backtest pakai candle M15, tanpa funding/OI/orderbook/konfirmasi M5/batas slot).

Aturan lengkap dan perintah versi baru ada di **STRATEGI.md**. Semua angka bisa diatur di **config.py**.

## Isi file
| File | Fungsi |
|---|---|
| `config.py` | Semua pengaturan strategi |
| `smc_core.py` | Mesin analisa (dipakai live & backtest) |
| `scanner.py` | Scanner live + pelacak + Telegram |
| `backtest.py` | Uji strategi ke data historis |
| `requirements.txt` | Library Python |
| `.github/workflows/scan.yml` | Jadwal scan tiap 15 menit |
| `.github/workflows/backtest.yml` | Tombol untuk menjalankan backtest |
| `state/` | Dibuat otomatis: sinyal aktif & `journal.csv` |

## Upgrade dari v1 (repo yang sudah ada)
1. **Hapus** `smc_scanner.py` yang lama (buka file → ikon ⋯ / tempat sampah → Commit).
2. **Upload** `config.py`, `smc_core.py`, `scanner.py`, `backtest.py`, `STRATEGI.md`, `README.md`.
3. Buka `.github/workflows/scan.yml` → ✏️ Edit → hapus semua isinya → tempel isi `scan.yml` baru → Commit.
4. **Add file → Create new file** → nama `.github/workflows/backtest.yml` → tempel isinya → Commit.
5. Secrets Telegram tetap sama, tidak perlu diubah.

## Langkah pertama: backtest dulu
Buka tab **Actions → SMC Backtest → Run workflow** (45 hari, 20 koin). Hasilnya masuk Telegram dalam 3–8 menit.
File detail per trade ada di bagian **Artifacts** di halaman run tersebut.

Cara membaca:
- **rata2 R** = rata-rata untung/rugi per trade dalam satuan risiko. Di atas +0,15R = bagus.
- **PF (profit factor)** = total untung ÷ total rugi. Di atas 1,3 = layak diuji lanjut.
- **DD** = penurunan terdalam (dalam R). Dengan risiko 1%, DD −8R = modal turun sekitar 8%.
- Kurang dari 30 trade = belum bisa disimpulkan.

Kalau hasilnya negatif, ubah `config.py` lalu backtest ulang. Contohnya: naikkan `min_score`, set
`require_btc_alignment=True`, atau ubah `trade_sessions`. Ubah satu hal setiap kali supaya
pengaruhnya kelihatan.

## Jadwal & kuota GitHub
- Repo **private**: jadwal default 14:00–03:59 WIB (sesi London & NY), sekitar 1.700 menit/bulan.
  Masih masuk kuota gratis 2.000 menit.
- Repo **public**: menit gratis tak terbatas, jadi boleh scan 24 jam (ganti cron di `scan.yml` jadi
  `*/15 * * * *`). Token tetap aman di Secrets, tapi kode strategi bisa dilihat orang.
- Di luar jam scan, sinyal aktif tetap dilacak saat run berikutnya (data M5 24 jam), hanya notifnya telat.
- Jadwal GitHub kadang telat 5–15 menit.

## Kalau ada error
- **Push gagal / "Permission denied"**: Settings → Actions → General → Workflow permissions →
  pilih **Read and write permissions** → Save.
- Error lain: buka run yang merah → **scan** → screenshot bagian merah.

## Penting
Bukan saran keuangan. Jalankan paper trade minimal 2–4 minggu, lalu bandingkan ringkasan harian
dengan hasil backtest. Kalau hasil live jauh lebih buruk, berhenti dan evaluasi dulu.
