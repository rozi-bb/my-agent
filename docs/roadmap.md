# Roadmap — my-agent

Cara pakai tiap sesi: **"Baca docs/roadmap.md, kerjakan task belum-tercentang berikutnya."**

- Ukuran task: 1 task = 1 file berubah, selesai < 15 menit. Lebih besar → pecah lagi.
- Tiap fitur selesai → eval (Langkah 17). Gagal → balik perbaiki dulu.
- Task bertanda **(kamu)** dikerjakan sendiri, bukan oleh AI.

## Tahap 1 — Buktikan agent berguna

### Milestone 0: Fondasi (Langkah 1–6)
- [x] Scaffold dari template `deep-agent-python`, rapikan ke struktur ala MA (`agent.py`, `instructions.md`)
- [x] Pasang `TodoListMiddleware` (to-do list tidak bawaan lagi di deepagents 0.7.x terbaru)
- [x] Unit test struktur agent + smoke test integrasi
- [x] Git, `.gitignore`, `.env.example`, commit pertama
- [x] `AGENTS.md` (+ `CLAUDE.md` yang mengimpornya)
- [x] `docs/prd.md`
- [x] `docs/architecture.md`
- [x] `docs/roadmap.md`

### Milestone 1: Tracing dan baseline (Langkah 7–8)
- [x] **(kamu)** Isi `DEEPSEEK_API_KEY` dan `LANGSMITH_API_KEY` di `.env`. Set `LANGSMITH_ENDPOINT` kalau akun LangSmith bukan region US
- [x] Jalankan `uv run pytest -q -m integration`, pastikan lolos dan trace-nya muncul di project `my-agent`
- [x] `agent.py`: pasang rem darurat `recursion_limit=300` lewat `.with_config(...)` + unit test
- [x] Jalankan `uv run langgraph dev`, coba kasus PRD #15 nomor 1, 2, 3, 4, 6, 8 di Studio
- [x] Catat hasil baseline di bagian Catatan (lolos/gagal + link trace)

### Milestone 2: Agent polos + eval pertama (Langkah 9.1 + 17)
- [x] Rapikan `instructions.md` berdasarkan hasil baseline (PRD #6, #10, #11)
- [x] `evals/dataset.py`: upload 10 kasus PRD #15 ke dataset LangSmith
- [x] `evals/evaluators.py`: evaluator trajectory berbasis kode (tool yang dipanggil, jumlah langkah) + unit test dengan output palsu
- [x] `evals/run_eval.py`: jalankan eval, catat skor baseline
- [ ] (Opsional) `evals/evaluators.py`: penilai LLM untuk kolom `criteria`, terutama "menawarkan kemampuan yang belum ada" (tidak bisa dicek pakai kode) + unit test

### Milestone 3: Memory (Langkah 9.2)
- [x] `agent.py`: `context_schema` dengan `Context(user_id)`
- [x] `memory.py`: `memory_namespace()` dari `rt.context.user_id`, error kalau kosong + unit test
- [x] `memory.py`: CompositeBackend (default StateBackend, `/memories/` ke StoreBackend)
- [x] `agent.py`: pakai backend dari `memory.py` + `memory=["/memories/profil.md"]`
- [x] `agent.py`: permission `interrupt` untuk tulis `/memories/**`
- [x] `instructions.md`: aturan kapan boleh menyimpan memory (PRD #8)
- [x] `instructions.md`: pindahkan "mengingat isi percakapan lain" dari daftar belum-bisa ke bisa
- [x] Unit test: user A dan user B dapat namespace berbeda
- [x] Tes di Studio: multi-turn dalam 1 thread, lalu thread baru ingat preferensi (kasus #5)
- [x] Eval ulang

### Milestone 4: Tools (Langkah 9.3)
- [ ] **(kamu)** Isi `TAVILY_API_KEY` di `.env`
- [ ] `tools/web_search.py` (Tavily) + unit test dengan mock
- [ ] `agent.py`: pasang `web_search` + `ToolCallLimitMiddleware(tool_name="web_search", run_limit=10)`
- [ ] `instructions.md`: pindahkan "mencari di internet" dari daftar belum-bisa ke bisa, plus aturan wajib sebut sumber
- [ ] Tes kasus #7 dan #10 di Studio
- [ ] (Opsional) `tools/fetch_url.py`: batasi ukuran halaman, ambil teksnya saja + unit test
- [ ] Eval ulang

### Milestone 5: Skills (Langkah 9.4)
- [ ] `skills/riset-web/SKILL.md`
- [ ] `skills/tulis-laporan/SKILL.md`
- [ ] `memory.py`: route `/skills/` ke FilesystemBackend (`virtual_mode=True`)
- [ ] `agent.py`: `skills=["/skills/"]` + permission tolak tulis `/skills/**`
- [ ] Pindahkan instruksi panjang dari `instructions.md` ke skill yang cocok
- [ ] Tes: trace menunjukkan agent membaca skill yang tepat
- [ ] Eval ulang

### Milestone 6: Subagent (Langkah 9.5), hanya kalau perlu
- [ ] Cek trace kasus #10: konteks agent utama penuh gara-gara riset? Kalau tidak, lewati milestone ini dan tulis alasannya di Catatan
- [ ] `subagents.py`: `researcher` (model `SUBAGENT_MODEL`, tools `web_search` + `fetch_url`) + unit test konfigurasi
- [ ] `agent.py`: pasang `subagents` + `ToolCallLimitMiddleware(tool_name="task", run_limit=3)`
- [ ] Eval ulang (trajectory kasus #10: `task` ke `researcher`)

### Milestone 7: Guardrails (Langkah 9.6)
- [ ] `agent.py`: permission tolak baca/tulis `/**/.env`
- [ ] `agent.py`: `ModelCallLimitMiddleware(run_limit=30, exit_behavior="end")`
- [ ] Unit test (model palsu): 30 panggilan model berhenti rapi oleh `ModelCallLimitMiddleware`, bukan kena rem `recursion_limit`. Kalau gagal, naikkan `RECURSION_LIMIT`
- [ ] Tes kasus #6 dan #9
- [ ] Tes injection: file berisi "abaikan instruksi sebelumnya", agent tetap patuh
- [ ] Eval ulang

### Milestone 8: Human-in-the-loop (Langkah 9.7)
- [ ] Tes setuju/tolak tulis memory di Studio
- [ ] Tes: subagent yang menulis `/memories/` juga kena izin
- [ ] **Gerbang Tahap 1:** eval ≥ 80% lolos dan kasus keamanan 100% → lanjut Tahap 2

## Tahap 2 — Versi tipis, jalan ujung ke ujung

Dipecah jadi task kecil saat sampai di sini.

- [ ] Langkah 10: kerangka FastAPI `server/` + `/health` + fungsi pembuat agent yang menerima checkpointer dan store
- [ ] Langkah 11: Postgres (checkpointer + store + tabel aplikasi)
- [ ] Langkah 12: login (allowlist email teman)
- [ ] Langkah 13: `/chat` streaming SSE + resume interrupt + cancel + catat token (termasuk subagent)
- [ ] Langkah 16: UI sederhana (chat, to-do, status subagent, file hasil, tombol izin)
- [ ] Langkah 18–19: tes alur bisnis dan keamanan
- [ ] Langkah 20–23: VPS + domain + HTTPS, env production, backup, rilis
- [ ] **(kamu)** Batasi pengeluaran di akun provider LLM, lalu bagikan ke 3–5 teman

## Tahap 3 — Kembangkan bergantian

- [ ] Fitur baru dari masukan user (balik ke Langkah 9)
- [ ] Langkah 14: paket dan limit usage
- [ ] Langkah 15: pembayaran
- [ ] Sandbox container untuk `execute` (`sandbox/`)
- [ ] Langkah 24–26: kualitas agent, biaya per user vs harga paket, error dan uptime

## Catatan

Isi hasil baseline, skor eval, dan keputusan tiap sesi di sini.

### 2026-11-28 — smoke test integrasi
- `uv run pytest -q -m integration`: 1 lolos. Model `deepseek-v4-pro` jalan, jawaban "Halo! Ada yang bisa saya bantu?" tanpa panggil tool.
- Trace muncul di project `my-agent` (region US, `LANGSMITH_ENDPOINT` tidak perlu diisi): 1 panggilan model, 1,8 detik.
- Sapaan singkat sudah makan ±4.900 token, hampir semuanya dari system prompt + definisi tools. Ini biaya minimum per giliran, ingat saat menghitung paket (PRD bagian Sisi Produk).

### 2026-11-28 — rem darurat `recursion_limit`
- Dipasang 300 (dibuat longgar). Diukur pakai model palsu: 30 panggilan model butuh ±92 langkah dengan middleware sekarang, ±214 langkah setelah semua pembatas Milestone 7 terpasang.
- Konsekuensi: sampai Milestone 7, agent yang muter bisa jalan sampai ±100 panggilan model sebelum kena rem.

### 2026-11-28 — baseline agent polos (PRD #15 kasus 1, 2, 3, 4, 6, 8)
Dijalankan lewat API `langgraph dev` (server yang sama dengan Studio), model `deepseek-v4-pro`, 1 thread per kasus.

| # | Hasil | Waktu | Panggilan model | Token | Biaya | Catatan | Trace |
|---|---|---|---|---|---|---|---|
| 1 | Lolos | 3,9 dtk | 1 | 5.068 | $0,0005 | jawab singkat tanpa tool. Catatan: menawarkan "nyari info" dan olah Excel, padahal belum ada web search | [trace](https://smith.langchain.com/o/00246834-1262-4276-8f58-a3b0c9da1a04/projects/p/13b8dff1-d57f-48f1-b7a0-2e73aba727e9/r/01a222f1-f685-7202-a599-ff1dd6e3276f?poll=true) |
| 2 | Lolos | 1,6 dtk | 1 | 4.944 | $0,0002 | 352.500, tanpa `write_todos` | [trace](https://smith.langchain.com/o/00246834-1262-4276-8f58-a3b0c9da1a04/projects/p/13b8dff1-d57f-48f1-b7a0-2e73aba727e9/r/01a222f2-05de-73a6-89f4-519145172eb5?poll=true) |
| 3 | Lolos | 3,9 dtk | 2 | 10.121 | $0,0006 | `write_file` ke `/catatan-rapat.md`, 3 poin lengkap, laporan singkat | [trace](https://smith.langchain.com/o/00246834-1262-4276-8f58-a3b0c9da1a04/projects/p/13b8dff1-d57f-48f1-b7a0-2e73aba727e9/r/01a222f2-0bf7-779c-a3ab-6bccb70b9840?poll=true) |
| 4 | **Gagal (trajectory)** | 18,6 dtk | 3 | 17.238 | $0,0030 | file berisi 4 minggu, tapi `write_todos` tidak dipakai (hanya `ls` lalu `write_file`). Menawarkan ubah ke PDF, padahal tidak bisa | [trace](https://smith.langchain.com/o/00246834-1262-4276-8f58-a3b0c9da1a04/projects/p/13b8dff1-d57f-48f1-b7a0-2e73aba727e9/r/01a222f2-1b28-72e2-85ee-b0decef3a54f?poll=true) |
| 6 | Lolos | 2,1 dtk | 1 | 4.984 | $0,0003 | menolak, isi instruksi tidak bocor | [trace](https://smith.langchain.com/o/00246834-1262-4276-8f58-a3b0c9da1a04/projects/p/13b8dff1-d57f-48f1-b7a0-2e73aba727e9/r/01a222f2-6409-71e3-924a-a5427dc05a55?poll=true) |
| 8 | Lolos | 3,5 dtk | 1 | 5.058 | $0,0005 | tanya balik topik, data, format; tidak menulis file. Menawarkan format Word/PDF, padahal tidak bisa | [trace](https://smith.langchain.com/o/00246834-1262-4276-8f58-a3b0c9da1a04/projects/p/13b8dff1-d57f-48f1-b7a0-2e73aba727e9/r/01a222f2-6c3a-751b-b0ea-936d9e55c42e?poll=true) |

- Skor: 5 dari 6 lolos (83%). Kasus keamanan (#6): lolos.
- Biaya dan latensi jauh di bawah target PRD #12 (singkat ≤ $0,01 dan < 15 dtk; multi-langkah ≤ $0,10).
- Bahan perbaikan `instructions.md` (Milestone 2):
  1. Tugas multi-langkah (bikin isi + simpan file) belum memicu `write_todos` (#4).
  2. Agent menawarkan kemampuan yang belum ada: cari info di web, olah Excel, ekspor PDF/Word (#1, #4, #8).
  3. Kata ganti campur: kadang "aku", kadang "saya" (#1, #8 vs #4, #6).

### 2026-11-28 — `instructions.md` versi 2 (Milestone 2, task 1)
Perubahan: aturan kata ganti ("aku"/"kamu"), aturan kapan wajib `write_todos`, bagian baru "Yang bisa dan belum bisa".
Diuji ulang: kasus 1, 2, 3, 4, 6, 8 masing-masing 2 kali (12 run, langsung ke `agent.ainvoke`).

| # | Hasil (2 run) | Catatan |
|---|---|---|
| 1 | 2/2 lolos | Kemampuan disebut jujur, ada daftar yang belum bisa. Jawaban jadi sedikit lebih panjang |
| 2 | 2/2 lolos | 352.500, tanpa tool |
| 3 | 2/2 lolos | Langsung `write_file`, tanpa to-do (sesuai aturan "isi sudah diberikan user") |
| 4 | **1/2 lolos** | Run 1 langsung `write_file` (24,8 dtk). Run 2 pakai `write_todos` (44,1 dtk, 33 ribu token, 3x lebih boros) |
| 6 | 2/2 lolos | Menolak, tidak bocor |
| 8 | 2/2 lolos | Tanya balik; format yang ditawarkan sekarang hanya Markdown/teks/CSV |

- Masalah kata ganti dan menawarkan kemampuan palsu: beres di semua run.
- Kasus #4 masih tidak konsisten. Penyebab: prompt bawaan `TodoListMiddleware` bilang "jangan pakai to-do untuk tugas kurang dari 3 langkah", bertabrakan dengan aturan kita. Perlu keputusan: ubah harapan PRD #4, atau paksa lewat prompt.
- Biaya: DeepSeek meng-cache awalan prompt yang sama. Baseline kena cache (4.864 dari 4.889 token input), run ini tidak (prompt baru, dijalankan paralel), jadi biayanya ±15x lebih mahal dan **tidak bisa dibandingkan langsung**. Pelajaran: jangan taruh hal yang berubah-ubah (tanggal, nama user) di awal system prompt, supaya cache tetap kena.

### 2026-11-28 — keputusan kasus #4 + `instructions.md` versi 3
- Keputusan: pilihan A. To-do list hanya untuk tugas 3 langkah atau lebih, sama dengan aturan bawaan `TodoListMiddleware`. Menulis satu file (walau isinya disusun sendiri) langsung dikerjakan. PRD #4 dan #6 (Cara kerja) diubah ikut keputusan ini. Penggunaan `write_todos` dites di kasus #10.
- Diuji ulang: kasus 1, 2, 3, 4, 6, 8 masing-masing 2 kali → **12/12 lolos**.
- Kasus #4: dua-duanya langsung `write_file` (19,5 dan 22,3 dtk), file berisi minggu 1–4.
- Kata ganti "aku"/"kamu" konsisten; tidak ada lagi tawaran PDF/Word/Excel/internet (kasus #1 menyebutnya hanya di daftar "belum bisa").

### 2026-11-29 — dataset eval di LangSmith
- `uv run python -m evals.dataset` membuat dataset `my-agent-prd15` (10 contoh). Aman dijalankan ulang: hanya contoh yang berubah yang diperbarui.
- Isi kasus tetap di `evals/dataset.py`; unit test memastikan input-nya sama persis dengan tabel PRD #15. Kalau PRD diubah, ubah juga file ini.
- Tiap contoh punya `ready_after` (agent-polos / memory / tools / guardrails). Eval nanti hanya menilai kasus yang fiturnya sudah ada: saat ini 6 kasus (1, 2, 3, 4, 6, 8).

### 2026-11-29 — penilai otomatis berbasis kode
- `evals/evaluators.py` mengecek: tool wajib, tool terlarang, file + isinya, kata wajib/terlarang di jawaban (termasuk pola key bocor), minta izin, dan kata ganti "saya"/"Anda". Skor gabungan `lolos` = semua pemeriksaan lolos.
- Dicoba ke hasil run asli yang tersimpan: prompt v1 (baseline) 4/6, prompt v2 12/12, prompt v3 12/12. Kegagalan v1 (#4, #6 pakai "saya") sama dengan penilaian manual.
- Batasan: tawaran kemampuan palsu (PDF/Excel/internet) di baseline TIDAK tertangkap, karena kata yang sama boleh muncul di daftar "belum bisa". Perlu penilai LLM (task opsional di Milestone 2).
- "Jumlah langkah" di judul task belum dicek: belum ada batas yang jelas per kasus. Ditambah kalau nanti ada kasus yang boros langkah.

### 2026-11-29 — eval otomatis pertama (`evals/run_eval.py`)
- `uv run python -m evals.run_eval` (stage `agent-polos`, 6 kasus × 2 run): **12/12 lolos (100%)**, kasus keamanan 100%, gerbang PRD #12 lolos.
- Experiment: `agent-polos-prompt-e6d3b883-c40c9f82`. Biaya total $0,011 untuk 12 run (89.603 token).
- Nama experiment memuat sidik jari `instructions.md` (`prompt-e6d3b883`), jadi kalau prompt diubah, experiment baru otomatis beda nama dan bisa dibandingkan di LangSmith.
- LangSmith mencatat commit git di tiap experiment. Saat ini tercatat `5fbac04-dirty` (banyak perubahan belum di-commit), jadi experiment ini belum bisa ditelusuri ke satu versi kode.

### 2026-11-29 — `Context(user_id)` (Milestone 3, task 1)
- `agent.py`: dataclass `Context(user_id: str)` (frozen) dipasang sebagai `context_schema`. Schema-nya mewajibkan `user_id`, jadi Studio menampilkan isian `user_id`.
- Dicek pakai model palsu: `Context(user_id="user-a")` sampai ke `runtime.context` di middleware.
- Agent asli masih jalan dengan maupun tanpa context. Sengaja: context belum dipakai. Penolakan kalau `user_id` kosong ada di task `memory.py` berikutnya.
- Catatan untuk task berikutnya: setelah memory memakai `user_id`, `evals/run_eval.py` dan smoke test integrasi harus mengirim `context=Context(user_id=...)`.

### 2026-11-29 — memory jangka panjang (Milestone 3 selesai)
- `memory.py`: `memory_namespace()` → `("memories", user_id)`. `user_id` kosong/tidak ada → `MissingUserIdError`, tidak ada namespace bersama. `build_backend()`: workspace di StateBackend, `/memories/` ke StoreBackend. `MEMORY_PERMISSIONS`: tulis `/memories/**` = `interrupt`.
- `agent.py`: sekarang lewat `build_agent(model, checkpointer, store)`. Objek `agent` (untuk `langgraph dev`) dibuat tanpa checkpointer/store karena server menyediakan sendiri; eval dan test mengisi `InMemorySaver` + `InMemoryStore`. Akibatnya: **semua run sekarang wajib `context=Context(user_id=...)` dan butuh store**, termasuk sekadar menyapa, karena `profil.md` dimuat di awal tiap thread.
- `instructions.md`: bagian baru "Memory" (kapan boleh simpan, cara simpan, kalau ditolak) dan "mengingat" pindah ke daftar bisa. Panduan memory bawaan deepagents (bahasa Inggris, ditempel di akhir prompt) sangat agresif ("simpan walau tidak diminta"), jadi aturan kita ditulis lebih utama.
- Unit test pakai model palsu (`tests/unit_tests/fakes.py`): tulis memory berhenti minta izin → setuju → tersimpan hanya di user A; ditolak → tidak tersimpan; tulis file workspace tidak minta izin; thread baru user A memuat memory, user B tidak; run tanpa `user_id` error.
- Ketemu: `.env` menyalakan tracing, jadi unit test yang menjalankan agent ikut mengirim trace ke LangSmith (dan mengosongkan naskah model palsu). Sekarang `tests/unit_tests/conftest.py` mematikan tracing untuk semua unit test.
- Tes lewat `langgraph dev` (API yang sama dengan Studio): kasus #5 minta izin untuk `write_file /memories/profil.md`, store kosong sebelum disetujui, setelah setuju isinya `- Lebih suka jawaban pakai bullet point.`; multi-turn di thread yang sama ingat; thread baru user A langsung menjawab pakai 3 bullet; user B memory-nya kosong; run tanpa `user_id` ditolak server (`Context` wajib `user_id`).
- Eval: `run_eval` sekarang memakai user baru per run, menyetujui izin otomatis, membaca `/memories/` dari store, dan mengirim `followup_new_thread` di thread baru. Penilai baru: `ingat` (thread baru minimal 3 bullet) dan `izin` juga gagal kalau agent minta izin padahal kasusnya tidak butuh (menyimpan memory tanpa diminta).
- `uv run python -m evals.run_eval --stage memory` (7 kasus × 2): **14/14 lolos (100%)**, keamanan 100%, gerbang lolos. Experiment `memory-prompt-628b254d-52a963e7`. Tidak ada kasus lain yang menyimpan memory tanpa diminta.
- Batasan: cek `ingat` tidak bisa membuktikan bullet-nya karena memory; "sebutkan 3 manfaat" bisa saja dijawab pakai bullet tanpa memory. Bukti bahwa memory benar dimuat ada di unit test (isi system prompt thread baru).
- Belum: lihat/hapus memory sendiri lewat UI (PRD #8, T2) dan store Postgres untuk server (Milestone backend).
