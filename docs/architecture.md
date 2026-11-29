# Arsitektur — my-agent

> Status: draf v0.1 (28 Nov 2026). Dasar: `docs/prd.md`. Versi library saat ditulis: deepagents 0.7.42, langchain 1.5, langgraph 1.2.
> Potongan kode di sini adalah desain. Yang sudah jalan baru `agent.py` (agent polos + to-do list).

## Ringkasan keputusan

| # | Keputusan | Pilihan | Alasan singkat |
|---|---|---|---|
| 1 | Deep agent atau agent biasa | **Deep agent** | intinya tugas panjang banyak langkah |
| 2 | Bentuk agent | **Deep agent murni** | alurnya bebas; cek login/limit dilakukan backend sebelum agent jalan |
| 3 | Agent dijalankan lewat apa | **A: graph dipanggil langsung di FastAPI** | gratis di production; Agent Server butuh license |
| 4 | Backend file | **CompositeBackend** | workspace per thread, memory per user, skills hanya-baca |
| 5 | Model | DeepSeek `deepseek-v4-pro` (agent utama dan subagent) | murah; bisa diganti lewat env |
| 6 | Human-in-the-loop | tulis `/memories/` dan `execute` | cegah memory diracuni; efek nyata |
| 7 | Eksekusi kode | sandbox Docker sendiri, satu container per thread (bagian 6.10) | menjalankan kode di laptop/server berbahaya |
| 8 | Database | Postgres: checkpointer + store + tabel aplikasi | satu database untuk semua |
| 9 | UI | React + `useStream` (`@langchain/react`) | server FastAPI kita bicara Agent Streaming Protocol v2, jadi hook bawaan bisa dipakai apa adanya |

## 1. Perlu deep agent?

| Kebutuhan di PRD | Cocoknya |
|---|---|
| Riset → rangkum → tulis jadi file | deep agent (rencana + file + subagent) |
| Tugas yang langkahnya tidak bisa ditebak dari awal | deep agent (loop bebas) |
| Pertanyaan singkat | agent biasa sudah cukup |

Sebagian besar nilai produk ada di tugas panjang, jadi **pakai deep agent**.

Konsekuensinya lebih lambat dan lebih boros token. Mitigasinya:

- `instructions.md` menyuruh agent menjawab pertanyaan singkat langsung, tanpa to-do dan tanpa file.
- Batas per run (bagian 6.8).

## 2. Bentuk agent: deep agent murni

Tidak ada langkah yang harus selalu terjadi dengan urutan pasti di dalam agent. Cek login, kepemilikan thread, dan kuota dikerjakan **di FastAPI sebelum agent dipanggil**, bukan sebagai node graph.

Pindah ke "flow LangGraph + deep agent sebagai 1 node" kalau nanti muncul langkah wajib di dalam percakapan, misalnya triage atau routing ke model berbeda.

## 3. Agent dijalankan lewat apa: pilihan A

| | Development | Production |
|---|---|---|
| Server | `langgraph dev` (Studio di browser) | FastAPI di `server/` |
| Memanggil agent | otomatis oleh `langgraph dev` | `import agent` lalu `agent.astream(...)` |
| Checkpointer + store | disediakan `langgraph dev` | `AsyncPostgresSaver` + `AsyncPostgresStore`, diatur sendiri |
| Biaya | gratis (hanya untuk development) | gratis (server sendiri) |

Konsekuensi pilihan A:

- **Async subagent tidak dipakai**, karena butuh Agent Server. Pakai subagent biasa.
- Thread, run, streaming, interrupt, dan pembatalan run diatur sendiri di FastAPI.
- `user_id` dikirim lewat **`context`** saat memanggil agent. `rt.server_info.user` dari contoh docs hanya ada di Agent Server.
- `agent.py` nanti perlu fungsi pembuat agent yang menerima `checkpointer` dan `store`, karena FastAPI yang menyediakannya. Objek `agent` untuk `langgraph dev` tetap ada.

## 4. Gambaran komponen

Dua gambar, dibaca dari atas ke bawah. Kotak garis putus-putus artinya belum dibuat.

**Gambar 1: sistem utuh**

![Arsitektur my-agent: sistem utuh](diagrams/arsitektur-sistem.svg)

**Gambar 2: isi deep agent**

![Arsitektur my-agent: isi deep agent](diagrams/arsitektur-agent.svg)

Versi HTML (bisa dibuka di browser): [`diagrams/arsitektur-sistem.html`](diagrams/arsitektur-sistem.html) dan [`diagrams/arsitektur-agent.html`](diagrams/arsitektur-agent.html). Dibuat dengan skill `diagram-design`; kalau komponen berubah, perbarui HTML-nya lalu ekspor ulang SVG-nya.

## 5. Alur satu permintaan

1. UI (`useStream`) membuat `thread_id` sendiri, membuka `POST /threads/{id}/stream/events` (SSE), lalu mengirim pesan lewat `POST /threads/{id}/commands` (`run.start`).
2. FastAPI cek login → cek `thread_id` milik user ini → cek sisa kuota paket. Kalau kuota habis, ditolak **sebelum** agent jalan.
3. FastAPI memanggil agent:

   ```python
   agent.astream_events(
       {"messages": [{"role": "user", "content": text}]},
       # recursion_limit tidak perlu diisi: rem 300 sudah dipasang di agent.py
       config={"configurable": {"thread_id": thread_id}, "run_id": run_id},
       context=Context(user_id=user.id),
       version="v3",  # event sudah per channel + namespace (subagent ikut)
   )
   ```

4. `server/protocol.py` menerjemahkan event v3 jadi event protokol (`messages`, `tools`, `values`, `lifecycle`, `input`), menyimpannya di penampung per thread, dan mengirimnya ke semua stream yang membuka thread itu. Menutup tab tidak menghentikan run; buka lagi → event diputar ulang.
5. Kalau agent minta izin (interrupt): event `input.requested` → UI menampilkan tombol setuju/tolak → `run.input.respond` di `/commands` → agent dilanjutkan dengan `Command(resume={interrupt_id: {"decisions": [...]}})`. Izin yang belum dijawab dikirim ulang setelah server restart.
6. Selesai: jumlahkan token **semua** pesan AI (agent utama + subagent), lalu catat ke `usage_events`.

Durasi run dibatasi 5 menit di server. Timeout Nginx dibuat lebih panjang dari itu (Langkah 20).

## 6. Desain deep agent

Di deep agent, loop berpikir → panggil tool → ulang sudah bawaan. Yang didesain adalah lima hal di bawah, ditambah batas per run.

### 6.1 Tools

| Tool | Sumber | File | Tahap |
|---|---|---|---|
| `write_todos` | `TodoListMiddleware` (dipasang manual, tidak bawaan lagi di deepagents 0.7.x terbaru) | `agent.py` | T1 ✅ |
| `ls`, `read_file`, `write_file`, `edit_file`, `glob`, `grep`, `delete` | bawaan deep agent | — | T1 ✅ |
| `task` | bawaan deep agent | — | T1 ✅ |
| `web_search` | Tavily | `tools/web_search.py` | T1 |
| `fetch_url` | httpx + ekstrak teks | `tools/fetch_url.py` | T1, opsional |
| `execute` | backend sandbox (Docker) | `sandbox/` | T3 ✅ |

`execute` hanya muncul ke model kalau backend default-nya sandbox. Server memasang sandbox Docker kalau Docker jalan dan image sudah di-build (`make sandbox`); kalau tidak, backend default StateBackend dan agent tidak bisa menjalankan perintah apa pun. `langgraph dev`, eval, dan unit test jalan tanpa sandbox.

### 6.2 Subagent

| Nama | Model | Tools | Hasil yang dikembalikan |
|---|---|---|---|
| `general-purpose` | sama dengan agent utama | sama dengan agent utama | otomatis ada (bawaan) |

- Subagent mewarisi `interrupt_on` dan `permissions` agent utama kalau tidak diatur sendiri. Jadi aturan izin tetap berlaku walaupun tugas dilempar ke subagent. Tetap dites di Langkah 19.

### 6.3 Skills

Folder `skills/<nama>/SKILL.md`, dibaca agent hanya saat tugasnya cocok. Awalnya dua: `riset-web` dan `tulis-laporan`.

Skills dipakai untuk memindahkan instruksi panjang keluar dari `instructions.md`, supaya prompt utama tetap pendek.

### 6.4 Backend file

| Path di agent | Backend | Isi | Umur |
|---|---|---|---|
| `/` (default) | `DockerSandbox` (server, kalau Docker siap) | filesystem container; folder kerja `/workspace` = `data/sandboxes/<thread_id>/` di laptop | file di `/workspace` permanen, sisanya sampai container dihapus |
| `/` (cadangan) | StateBackend | workspace di state (tanpa sandbox, dan chat lama sebelum sandbox) | selama thread ada |
| `/memories/` | StoreBackend, namespace `("memories", user_id)` | `profil.md`: preferensi dan fakta user | permanen, per user |
| `/skills/` | FilesystemBackend ke folder `skills/`, `virtual_mode=True` | `SKILL.md` | ikut kode |

```python
backend = CompositeBackend(
    default=sandbox or StateBackend(),  # sandbox: DockerSandbox, lihat 6.10
    routes={
        "/memories/": StoreBackend(namespace=memory_namespace),  # wajib ada user_id
        "/skills/": FilesystemBackend(root_dir=HERE / "skills", virtual_mode=True),
    },
)
agent = create_deep_agent(
    ..., backend=backend, memory=["/memories/profil.md"], skills=["/skills/"]
)
```

- `memory_namespace` mengambil `rt.context.user_id`. Kalau kosong, **lempar error**. Jangan fallback ke namespace bersama, karena itu membuat memory semua user tercampur.
- `memory=[...]` memuat `profil.md` ke system prompt tiap run. Kalau file belum ada (user baru), dilewati.
- FilesystemBackend di sini hanya menunjuk folder `skills/` dan dibuat hanya-baca lewat permission. Alternatif tanpa disk sama sekali: salin skills ke store saat server start.
- Route `/memories/` dan `/skills/` dilepas prefix-nya sebelum diteruskan ke backend tujuan, jadi `/skills/riset-web/SKILL.md` dibaca dari `skills/riset-web/SKILL.md`.

### 6.5 Permissions

```python
permissions = [
    FilesystemPermission(
        operations=["read", "write"], paths=["/**/.env", "/**/.env.*"], mode="deny"
    ),
    FilesystemPermission(operations=["write"], paths=["/skills/**"], mode="deny"),
    FilesystemPermission(
        operations=["write"], paths=["/memories/**"], mode="interrupt"
    ),
]
```

Aturan dicek berurutan, aturan pertama yang cocok yang dipakai. Mode `interrupt` butuh checkpointer.

Dengan sandbox, deepagents menolak aturan yang berlaku ke backend default (aturan path tidak ada artinya kalau `cat` lewat `execute` bisa membaca apa saja). Jadi `memory.SANDBOX_FILE_PERMISSIONS` membatasi aturan `.env` ke `/memories/` dan `/skills/` saja. Workspace sandbox tetap aman dari kebocoran rahasia karena container-nya memang tidak berisi `.env` atau env apa pun.

### 6.6 Human-in-the-loop

| Aksi | Mekanisme | Pilihan user |
|---|---|---|
| Tulis/edit `/memories/**` | `FilesystemPermission(mode="interrupt")` | setuju / tolak |
| `execute` | `interrupt_on={"execute": True}` (hanya kalau sandbox dipasang; subagent `general-purpose` ikut) | setuju / tolak |

Tulis file di workspace tidak butuh izin: workspace terpisah per thread dan tidak menyentuh apa pun di luar.

### 6.7 State dan context

- State bawaan: `messages`, `todos` (dari `TodoListMiddleware`), `files` (dari StateBackend).
- Context, dikirim tiap run:

  ```python
  @dataclass
  class Context:
      user_id: str
  ```

  Dipasang lewat `create_deep_agent(..., context_schema=Context)`. Di `langgraph dev`, `user_id` diisi dari Studio saat testing.

### 6.8 Batas per run

| Batas | Mekanisme | Nilai |
|---|---|---|
| Panggilan model agent utama | `ModelCallLimitMiddleware(run_limit=30, exit_behavior="end")` | 30, berhenti dengan rapi |
| Panggilan subagent | `ToolCallLimitMiddleware(tool_name="task", run_limit=3)` | 3 |
| Pencarian web | `ToolCallLimitMiddleware(tool_name="web_search", run_limit=10)` | 10 |
| Rem darurat | `recursion_limit` lewat `.with_config()` di `agent.py` | 300 (default bawaan 9999). 30 panggilan model butuh ±92 langkah sekarang, ±214 setelah semua pembatas Milestone 7 terpasang |
| Durasi | timeout di FastAPI | 5 menit |

Peringkas percakapan bawaan aktif saat konteks mencapai 85% context window model dan menyisakan 10% pesan terbaru. Ambang ini butuh profil model yang tahu ukuran context window. Cek di trace apakah DeepSeek terdeteksi; kalau tidak, deepagents memakai ambang token/pesan tetap.

### 6.9 Model

- `AGENT_MODEL` (default `deepseek:deepseek-v4-pro`) untuk agent utama dan subagent `general-purpose`.
- Ganti provider cukup ubah env + tambah paket integrasinya, tanpa ubah kode.

### 6.10 Sandbox (`sandbox/`)

`DockerSandbox` (`sandbox/docker_sandbox.py`) adalah `BaseSandbox` deepagents di atas CLI `docker` (tanpa dependency Python baru). File tools bawaan (`read_file`, `write_file`, `ls`, …) dan `execute` sama-sama bekerja di filesystem container, jadi skrip yang ditulis agent langsung bisa dijalankan.

| Hal | Isi |
|---|---|
| Container | satu per thread, nama `my-agent-sb-<thread_id>`, dibuat saat pertama dipakai. Thread diambil dari config run, jadi subagent memakai container thread-nya |
| Image | `my-agent-sandbox:1` dari `sandbox/Dockerfile` (`python:3.13-slim`, user `sandbox` uid 1000). Build: `make sandbox` |
| File | `/workspace` di-mount dari `data/sandboxes/<thread_id>/` (di-ignore git). Tetap ada walaupun container dihapus atau server restart; daftar + download di UI membaca folder ini tanpa mengikuti symlink |
| Pengaman | `--network none`, `--read-only` (yang bisa ditulis hanya `/workspace` dan `/tmp` 64 MB), `--cap-drop ALL`, `no-new-privileges`, bukan root, env hanya `HOME`, RAM 512 MB, 1 CPU, maks 256 proses |
| Per perintah | izin user dulu; `timeout -s KILL` 60 detik (maks 300) di dalam container; output dipotong 30.000 karakter |
| Umur | container dihapus saat server mati dan saat server start (sisa dari crash); `make sandbox-clean` menghapus manual |
| Kalau tidak siap | `SANDBOX=off`, Docker mati, atau image belum ada → peringatan di log, server jalan tanpa `execute` |

Batasan: tanpa internet, jadi `pip install` tidak bisa (hanya library bawaan Python). Belum ada pembersihan folder `data/sandboxes/` untuk thread lama.

## 7. Backend dan data (Langkah 10–15)

### 7.1 Endpoint

| Method | Path | Fungsi | Langkah |
|---|---|---|---|
| GET | `/health` | cek server hidup | 10 |
| POST | `/auth/login`, `/auth/logout` · GET `/auth/me` | login email + password (allowlist), sesi di tabel `sessions` | 12 |
| GET | `/threads` | daftar chat milik user | 13 |
| POST | `/threads/{id}/commands` | `run.start` (kirim pesan) · `run.input.respond` (setuju/tolak izin) | 13 |
| POST | `/threads/{id}/stream/events` | stream SSE per thread (filter channel/namespace, replay `since`) | 13 |
| GET | `/threads/{id}/state` | riwayat pesan + to-do + izin yang menunggu | 13 |
| POST | `/threads/{id}/runs/{run_id}/cancel` | tombol stop | 13 |
| GET | `/threads/{id}/files` · `/threads/{id}/files/content?path=` | daftar + download file hasil (lewat endpoint, bukan lewat agent) | 16 |
| GET | `/` | UI React (hasil build `ui/dist`, dipasang paling akhir) | 16 |
| GET | `/usage` | sisa kuota | 14 |
| POST | `/billing/webhook` | notifikasi dari payment gateway | 15 |

### 7.2 Database (Postgres)

| Tabel | Isi | Diurus oleh |
|---|---|---|
| tabel checkpoint | state per thread | `AsyncPostgresSaver.setup()` |
| tabel store | memory jangka panjang | `AsyncPostgresStore.setup()` |
| `users` | akun + hash password (scrypt) | kita |
| `sessions` | hash token sesi, `user_id`, kedaluwarsa | kita |
| `threads` | `thread_id`, `user_id`, judul, waktu dibuat | kita, untuk cek kepemilikan |
| `usage_events` | `user_id`, `thread_id`, `run_id`, token masuk/keluar, biaya, waktu | kita |
| `plans`, `subscriptions` | paket dan masa aktif | kita |
| `payments` | transaksi dari gateway | kita |

Backup (Langkah 22) mencakup semua tabel, termasuk checkpoint dan store.

### 7.3 Cek limit sebelum agent jalan

```python
async def check_quota(user) -> None:
    plan = await get_active_plan(user.id)
    used = await count_runs(user.id, since=plan.period_start)
    if used >= plan.run_quota:
        raise HTTPException(status_code=429, detail="Kuota habis")
```

Satu run dihitung saat agent mulai dipanggil. Token dan biaya dicatat setelah run selesai, termasuk token subagent.

### 7.4 Pembayaran

Payment gateway lokal (misal Midtrans atau Xendit) → webhook ke `/billing/webhook` → verifikasi signature → update `subscriptions`. Detailnya di Langkah 15.

## 8. Keamanan (ringkas, detail di Langkah 19)

- API key hanya di server (`.env`), tidak pernah dikirim ke frontend.
- Isolasi user: `thread_id` selalu dicek kepemilikannya, memory dipisah per `user_id`.
- Agent tidak punya akses ke disk server, kecuali folder `skills/` yang hanya-baca.
- `execute` hanya di sandbox: container terpisah per thread, tanpa secret, tanpa jaringan sama sekali, CPU/RAM/waktu dibatasi (bagian 6.10). `LocalShellBackend` tidak dipakai.
- Prompt injection: guardrails di `instructions.md`, izin user untuk tulis memory, dan tes injection dari file dan hasil web.

## 9. Observability dan eval

- Tracing LangSmith sejak hari pertama (Langkah 7), project `my-agent`.
- Eval (Langkah 17): dataset dari PRD #15. Evaluator berbasis kode untuk trajectory (tool yang dipanggil, jumlah langkah, isi file hasil), LLM-as-judge untuk kualitas jawaban.

## 10. Referensi

- Docs Deep Agents: [backends](https://docs.langchain.com/oss/python/deepagents/backends), [memory](https://docs.langchain.com/oss/python/deepagents/memory), [permissions](https://docs.langchain.com/oss/python/deepagents/permissions), [human-in-the-loop](https://docs.langchain.com/oss/python/deepagents/human-in-the-loop), [sandboxes](https://docs.langchain.com/oss/python/deepagents/sandboxes).
- Paket `deepagents-code` (sudah ter-install di venv course): agent terminal ala Claude Code buatan tim LangChain di atas Deep Agents SDK. Bagus dicontek polanya.
- Capstone m5 course (`lca-deepagents/python/m5/sales_assistant`): contoh `agent.py` di root, subagent, skills, dan izin.
