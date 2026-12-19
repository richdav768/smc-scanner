# SMC Scanner — Hyperliquid Perp

Bot yang scan 35 perp Hyperliquid paling ramai tiap 3 jam, mencari setup Smart Money Concept,
lalu kirim 3 setup terbaik (RR minimal 1:2.5) ke Telegram lengkap dengan chart.

## Cara kerja
1. **Bias** — struktur H1 (BOS terakhir) koin itu sendiri.
   **Filter BTC**: bias BTC H1 & M15, pergerakan BTC 1 jam terakhir, korelasi tiap koin ke BTC,
   kekuatan relatif koin vs BTC (6 jam), dan dominance BTC. Kalau BTC pump/dump tajam (≥2× ATR dalam 1 jam),
   setup yang melawan arah BTC di koin yang berkorelasi tinggi otomatis dilewati.
2. **Setup M15** — BOS/CHoCH searah H1 → cari Order Block (candle berlawanan terakhir sebelum impuls),
   FVG yang belum terisi, liquidity sweep, dan displacement.
3. **Entry** — tengah area tumpang-tindih OB+FVG (kalau ada), kalau tidak di sisi dekat OB.
   **SL** di luar OB + buffer 0.15×ATR. **TP** di level likuiditas pertama (swing M15/H1) yang memberi RR ≥ 2.5.
4. **Trigger M5** — kalau harga sudah di zona, cek CHoCH M5 searah setup → status AKTIF.
5. Setup dibuang jika: OB sudah pernah disentuh, ditembus close, SL terlalu sempit/lebar,
   harga terlalu jauh, atau harga sudah >50% jalan ke TP.
6. Skor = RR + konfluensi (FVG, sweep, displacement, konfirmasi M5) + faktor BTC (diperkuat sesuai korelasi) − jarak.
7. Opsional: peringatan rilis data ekonomi berdampak tinggi (USD/CNY/GBP/EUR/JPY) 3 jam ke depan.

## Pasang (gratis, jalan walau laptop mati)
1. **Bot Telegram**: chat @BotFather → `/newbot` → simpan token.
   Kirim pesan apa saja ke bot-mu, lalu buka `https://api.telegram.org/bot<TOKEN>/getUpdates`
   dan catat angka `chat.id`.
2. **GitHub**: buat repo baru (Private). Upload `smc_scanner.py`, `requirements.txt`, `README.md`.
   Untuk workflow: *Add file → Create new file*, ketik nama `.github/workflows/scan.yml`, tempel isinya.
3. **Secrets**: Settings → Secrets and variables → Actions → New repository secret:
   `TELEGRAM_BOT_TOKEN` dan `TELEGRAM_CHAT_ID`.
4. **Tes**: tab Actions → SMC Scanner Hyperliquid → Run workflow. Setelah itu jalan otomatis tiap 3 jam
   (jadwal GitHub kadang telat 5–15 menit).

Di laptop: `pip install -r requirements.txt` lalu `python smc_scanner.py --demo --no-telegram` untuk uji coba.

## Atur sendiri
Semua parameter ada di `CONFIG` bagian atas `smc_scanner.py`: jumlah koin, RR minimal, risiko per trade,
`require_btc_alignment`, dll.

## Penting
- Ini alat bantu berbasis aturan, **bukan saran keuangan**. Hasilnya belum di-backtest.
- Paper trade minimal 2–4 minggu, catat hasil dari `signals_log.csv` (ada di artifact tiap run).
- Baris "leverage efektif" menunjukkan leverage yang cukup untuk risiko 1% akun —
  biasanya jauh lebih kecil dari yang orang kira. Jangan naikkan leverage sampai likuidasi lebih dekat dari SL.
