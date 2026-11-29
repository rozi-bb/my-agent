// Cek server kita dengan SDK `useStream` asli, tanpa browser.
//
// `useStream` (React) hanya membungkus `StreamController` dari @langchain/langgraph-sdk,
// jadi skrip ini memakai controller + transport yang sama persis dengan yang dipakai UI.
//
// Jalankan (server harus sudah jalan, akun dibuat lewat `server.admin set-password`):
//   API_URL=http://127.0.0.1:8100 CHECK_EMAIL=... CHECK_PASSWORD=... npm run check:protocol
// CHECK_MODE=fake  → naskah model palsu (server tes), cek isi jawaban persis
// CHECK_MODE=real  → LLM asli (DeepSeek), cek bentuk saja + tombol stop
import { Client, HttpAgentServerAdapter } from "@langchain/langgraph-sdk";
import { StreamController } from "@langchain/langgraph-sdk/stream";

const apiUrl = process.env.API_URL ?? "http://127.0.0.1:8100";
const mode = process.env.CHECK_MODE ?? "real";
const email = process.env.CHECK_EMAIL;
const password = process.env.CHECK_PASSWORD;
if (!email || !password) {
  console.error("Isi CHECK_EMAIL dan CHECK_PASSWORD dulu.");
  process.exit(2);
}

let failures = 0;
function check(ok, label, detail) {
  console.log(`${ok ? "OK  " : "GAGAL"} ${label}${detail === undefined ? "" : `: ${detail}`}`);
  if (!ok) failures += 1;
}

async function login() {
  const response = await fetch(`${apiUrl}/auth/login`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
  if (response.status !== 204) throw new Error(`Login gagal: ${response.status}`);
  // Browser menyimpan cookie sendiri; di Node dikirim manual.
  return response.headers.get("set-cookie").split(";")[0];
}

const cookie = await login();
const headers = { cookie };

function makeController(threadId) {
  const ids = [];
  const controller = new StreamController({
    assistantId: "agent",
    client: new Client({ apiUrl, defaultHeaders: headers }),
    threadId,
    transport: new HttpAgentServerAdapter({ apiUrl, threadId: threadId ?? undefined, defaultHeaders: headers }),
    onThreadId: (id) => ids.push(id),
  });
  const release = controller.activate();
  return { controller, ids, release };
}

const snap = (c) => c.rootStore.getSnapshot();
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitFor(controller, predicate, label, timeoutMs = 60_000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    if (predicate(snap(controller))) return true;
    await sleep(50);
  }
  check(false, `menunggu ${label}`, "timeout");
  return false;
}

function text(message) {
  if (message == null) return "";
  if (typeof message.text === "string") return message.text;
  const c = message.content;
  if (typeof c === "string") return c;
  return (c ?? []).map((b) => b.text ?? "").join("");
}

function kind(message) {
  return typeof message?.getType === "function" ? message.getType() : message?.type;
}

/** Kirim satu pesan, catat potongan jawaban yang terlihat selama streaming. */
async function send(controller, content) {
  const partials = new Set();
  const unsubscribe = controller.rootStore.subscribe(() => {
    const last = snap(controller).messages.at(-1);
    if (kind(last) === "ai" && text(last)) partials.add(text(last));
  });
  const started = Date.now();
  await controller.submit({ messages: [{ type: "human", content }] });
  await waitFor(controller, (s) => !s.isLoading, "run selesai");
  unsubscribe();
  return { partials, seconds: (Date.now() - started) / 1000 };
}

// --- 1. pesan pertama: thread baru dibuat browser, token mengalir ---------------------

const first = makeController(null);
const prompt1 = mode === "fake" ? "Halo" : "Halo! Jawab satu kalimat pendek saja.";
const r1 = await send(first.controller, prompt1);
const threadId = first.ids[0] ?? snap(first.controller).threadId;
check(typeof threadId === "string" && threadId.length > 0, "thread id dibuat SDK", threadId);
let s = snap(first.controller);
check(s.error == null, "tanpa error", s.error?.message);
check(kind(s.messages[0]) === "human" && kind(s.messages.at(-1)) === "ai", "urutan pesan human → ai", s.messages.map(kind).join(","));
const answer1 = text(s.messages.at(-1));
if (mode === "fake") check(answer1 === "Halo dari agent.", "isi jawaban", answer1);
else check(answer1.length > 0, "jawaban DeepSeek", JSON.stringify(answer1.slice(0, 80)));
check(mode === "fake" || r1.partials.size > 1, "jawaban datang bertahap", `${r1.partials.size} potongan dalam ${r1.seconds}s`);
check(s.values?.messages?.length === 2, "values.messages", s.values?.messages?.length);

// --- 2. to-do + tool call + subagent (model palsu saja) ------------------------------

if (mode === "fake") {
  await send(first.controller, "Riset X");
  s = snap(first.controller);
  check(s.values?.todos?.length === 1, "to-do list di values", JSON.stringify(s.values?.todos));
  const toolNames = s.toolCalls.map((t) => t.name);
  check(toolNames.includes("write_todos") && toolNames.includes("task"), "tool call terlihat", toolNames.join(","));
  const subagents = [...first.controller.subagentStore.getSnapshot().values()];
  check(subagents.length === 1, "subagent terlihat", subagents.map((a) => `${a.name}:${a.status}`).join(","));
  check(text(s.messages.at(-1)) === "Selesai riset.", "jawaban akhir setelah subagent", text(s.messages.at(-1)));
}

// --- 3. izin tulis memory → muncul, bertahan saat reload, lalu disetujui -------------

const prompt3 =
  mode === "fake"
    ? "Ingat ya"
    : // Fakta baru tiap kali, supaya model memang perlu menulis memory (minta izin).
      `Tolong ingat di memory profilmu: nama kucingku ${["Mochi", "Kopi", "Tahu", "Bakwan", "Cilok"][Math.floor(Math.random() * 5)]}${Math.floor(Math.random() * 100)}.`;
await send(first.controller, prompt3);
s = snap(first.controller);
check(s.interrupts.length === 1, "permintaan izin muncul", s.interrupts.length);
const interrupt = s.interrupts[0];
console.log("      isi izin:", JSON.stringify(interrupt?.value ?? null).slice(0, 200));
first.release?.();
await first.controller.dispose();

// Halaman dibuka ulang: controller baru, thread yang sama.
const reload = makeController(threadId);
await reload.controller.hydrate(threadId);
await waitFor(reload.controller, (x) => !x.isThreadLoading, "hydrate");
// Tombol setuju butuh izin yang sudah datang lewat stream (bukan hanya dari state).
const threadInterrupts = async () => (await reload.controller.getThread())?.interrupts?.length ?? 0;
for (let i = 0; i < 100 && (await threadInterrupts()) === 0; i++) await sleep(50);
s = snap(reload.controller);
check(s.messages.length >= 4, "riwayat muncul lagi setelah reload", s.messages.length);
check(s.interrupts.length === 1 && s.interrupts[0].id === interrupt?.id, "izin masih menunggu setelah reload", s.interrupts.map((i) => i.id).join(","));

if (s.interrupts.length === 1) {
  await reload.controller.respond({ decisions: [{ type: "approve" }] });
  // Run lanjutan baru dianggap selesai setelah jawaban AI terakhir muncul.
  const before = snap(reload.controller).messages.length;
  await waitFor(
    reload.controller,
    (x) => !x.isLoading && x.messages.length > before && kind(x.messages.at(-1)) === "ai" && text(x.messages.at(-1)).length > 0,
    "run setelah izin",
  );
  s = snap(reload.controller);
  check(s.interrupts.length === 0, "izin hilang setelah disetujui");
  const after = text(s.messages.at(-1));
  if (mode === "fake") check(after === "Oke, kuingat.", "jawaban setelah izin", after);
  else check(after.length > 0, "jawaban setelah izin", JSON.stringify(after.slice(0, 80)));
}

// --- 4. tombol stop (LLM asli: jawabannya cukup panjang untuk dihentikan) ------------

if (mode === "real") {
  const c = reload.controller;
  const seen = [];
  const unsubscribe = c.rootStore.subscribe(() => seen.push(text(snap(c).messages.at(-1))));
  // `submit()` baru selesai saat run selesai, jadi tidak ditunggu di sini.
  const pending = c.submit({ messages: [{ type: "human", content: "Tulis esai 400 kata tentang sejarah kopi di Indonesia." }] });
  await waitFor(c, (x) => x.isLoading && kind(x.messages.at(-1)) === "ai" && text(x.messages.at(-1)).length > 50, "token pertama esai");
  const shown = text(snap(c).messages.at(-1)).length;
  await c.stop();
  await pending.catch(() => {});
  unsubscribe();
  await sleep(1500);
  s = snap(c);
  check(!s.isLoading, "stop menghentikan loading", `berhenti di ±${shown} karakter`);
  const state = await (await fetch(`${apiUrl}/threads/${threadId}/state`, { headers })).json();
  check(state.next.length === 0 && state.tasks.length === 0, "run di server ikut berhenti", JSON.stringify(state.next));
  const next = await send(c, "Oke, cukup. Jawab satu kata: siap?");
  check(text(snap(c).messages.at(-1)).length > 0, "pesan baru setelah stop jalan", `${next.seconds}s`);
}

reload.release?.();
await reload.controller.dispose();

const files = await (await fetch(`${apiUrl}/threads/${threadId}/files`, { headers })).json();
console.log("      file workspace:", JSON.stringify(files));
console.log(failures === 0 ? "\nSEMUA CEK LOLOS" : `\n${failures} CEK GAGAL`);
process.exit(failures === 0 ? 0 : 1);
