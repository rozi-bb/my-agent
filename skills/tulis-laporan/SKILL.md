---
name: tulis-laporan
description: Format laporan, perbandingan, atau ringkasan riset yang disimpan sebagai file Markdown di workspace. Pakai saat user minta laporan, perbandingan, atau dokumen panjang yang disimpan ke file.
---

# Tulis laporan

## Struktur file

1. Judul (`# ...`).
2. Ringkasan 2–3 kalimat: jawaban inti untuk user.
3. Kalau membandingkan beberapa hal: tabel Markdown. Kolom pertama nama item, lalu kriteria yang relevan (misalnya fungsi utama, kelebihan, kekurangan, cocok untuk siapa, popularitas). Isi sel singkat.
4. Pembahasan singkat per item atau per bagian.
5. Kesimpulan atau rekomendasi, sesuai kebutuhan user.
6. `## Sumber`: daftar link lengkap. Setiap angka atau fakta dari internet harus bisa ditelusuri ke salah satu link ini.

## Aturan

- Nama file pakai yang diminta user. Kalau user tidak menyebut, pakai nama pendek huruf kecil dengan tanda hubung, misalnya `perbandingan-framework.md`.
- Hanya file teks (Markdown, CSV). Jangan menjanjikan Word, PDF, atau Excel.
- Tulis dengan `write_file`. Kalau file sudah ada, `read_file` dulu lalu ubah dengan `edit_file`.
- Setelah menulis, baca ulang file-nya dan cek terhadap permintaan user (jumlah item, kolom, sumber).
- Di chat jangan tempel isi penuh. Sebutkan nama file dan ringkasan 2–4 poin.
