# Panduan Setup Pembayaran QRIS Otomatis (Midtrans)

Dengan integrasi **Midtrans Core API v2 QRIS** di Xinoobie Photobooth:
- Pelanggan bisa bayar QRIS menggunakan **DANA, GoPay, OVO, ShopeePay, LinkAja, maupun semua aplikasi M-Banking (BCA, Mandiri, BRI, BNI, dll.)**.
- Dana masuk ke saldo merchant Midtrans dan dicairkan otomatis (*settlement*) ke **rekening bank** Anda.
- **Tidak wajib punya server/domain publik**: layar `PaymentScreen` melakukan **auto-polling status pembayaran tiap 3 detik** langsung ke Midtrans, sehingga begitu pelanggan selesai bayar, sesi cetak/foto langsung terbuka otomatis.

---

## Langkah 1 — Daftar Akun Midtrans

1. Buka [dashboard.midtrans.com](https://dashboard.midtrans.com) dan daftar akun baru.
2. Untuk uji coba (*Sandbox*), akun bisa langsung dipakai tanpa menunggu verifikasi dokumen.
3. Untuk menerima uang sungguhan (*Production*), lengkapi verifikasi akun merchant (perorangan cukup KTP + buku tabungan/rekening bank) dan aktifkan metode pembayaran **QRIS (GoPay / ShopeePay Acquirer)** di menu *Settings → Payment Channels*.

---

## Langkah 2 — Ambil API Key (Sandbox Dulu)

1. Di Midtrans Dashboard, pastikan switcher di pojok kiri atas berada di mode **Sandbox**.
2. Buka **Settings → Access Keys**.
3. Salin **Server Key** (diawali `SB-Mid-server-...`) dan **Client Key** (`SB-Mid-client-...`).

---

## Langkah 3 — Isi File `.env`

Salin `.env.example` menjadi `.env` di folder root proyek (file `.env` otomatis di-ignore Git agar kunci tidak pernah bocor), lalu isi:

```env
APP_ENV=development
MIDTRANS_SERVER_KEY=SB-Mid-server-XXXXXXXXXXXXXXXX
MIDTRANS_CLIENT_KEY=SB-Mid-client-XXXXXXXXXXXXXXXX
MIDTRANS_IS_PRODUCTION=false
MIDTRANS_QRIS_ACQUIRER=gopay
MIDTRANS_EXPIRY_MINUTES=15
```

> **Catatan**: Pastikan `PAYMENT_TEST_MODE` **tidak** diset ke `1` jika Anda ingin `POST /api/payment/{session_id}/start` langsung menembak Midtrans Sandbox API alih-alih simulasi offline.

---

## Langkah 4 — Uji Coba Gratis dengan Midtrans Payment Simulator

1. Jalankan Xinoobie Photobooth dan pilih paket + metode **QRIS**.
2. Layar akan menampilkan QRIS dinamis asli dari Midtrans dengan teks *"Menunggu pembayaran otomatis..."*.
3. Untuk simulasi bayar tanpa uang sungguhan:
   - Buka [simulator.sandbox.midtrans.com/v2/qris/index](https://simulator.sandbox.midtrans.com/v2/qris/index).
   - Scan/masukkan URL/string QRIS dari transaksi di Midtrans Sandbox Dashboard → klik **Pay**.
4. Dalam 1–3 detik, layar kiosk akan mendeteksi status `settlement` secara otomatis, mencatat transaksi sebagai `paid`, dan langsung lanjut ke tahap berikutnya tanpa perlu klik manual!

---

## Langkah 5 — Pindah ke Mode Production (Terima Uang Asli)

Setelah akun merchant dan channel QRIS disetujui Midtrans:

1. Pindahkan switcher Midtrans Dashboard ke **Production**.
2. Ambil **Server Key** (`Mid-server-...`) dan **Client Key** (`Mid-client-...`) Production.
3. Perbarui `.env` di PC booth:
   ```env
   APP_ENV=production
   MIDTRANS_SERVER_KEY=Mid-server-XXXXXXXXXXXXXXXX
   MIDTRANS_CLIENT_KEY=Mid-client-XXXXXXXXXXXXXXXX
   MIDTRANS_IS_PRODUCTION=true
   MIDTRANS_QRIS_ACQUIRER=gopay
   MIDTRANS_EXPIRY_MINUTES=15
   ```
4. Lakukan **1 tes transaksi nyata** (mis. paket uji Rp1.000) menggunakan DANA atau GoPay untuk memastikan QRIS berhasil discan, auto-polling membuka sesi, dan dana tercatat di Midtrans Dashboard Production.

---

## Ringkasan Endpoint Backend

- `POST /api/payment/{session_id}/start` — membuat order QRIS dinamis di Midtrans (`POST /v2/charge`) dan mengembalikan string EMVCo `qr_code` + `expires_at`.
- `POST /api/payment/{session_id}/poll` — mengecek status transaksi di Midtrans (`GET /v2/{order_id}/status`), memvalidasi nominal & mata uang, lalu menerbitkan entitlement secara idempoten begitu status `settlement`.
- `POST /api/payment/webhook` — endpoint opsional jika Anda menghubungkan Midtrans Payment Notification URL (terproteksi verifikasi `SHA-512(order_id + status_code + gross_amount + server_key)`).
