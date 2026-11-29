import { useMessages, useToolCalls, type AnyStream, type SubagentDiscoverySnapshot } from "@langchain/react";
import { useState } from "react";
import { Markdown } from "./Markdown";
import { kind, textOf } from "./messages";

export type ToolCallView = {
  id: string;
  name: string;
  args: Record<string, unknown>;
  status: "running" | "done" | "error" | "waiting" | "stopped";
  output?: string;
  subagent?: SubagentDiscoverySnapshot;
};

export const STATUS_LABEL: Record<ToolCallView["status"], string> = {
  running: "berjalan",
  done: "selesai",
  error: "gagal",
  waiting: "menunggu izin",
  stopped: "berhenti",
};

const TOOL_LABEL: Record<string, string> = {
  web_search: "Cari di web",
  fetch_url: "Buka halaman",
  write_todos: "Update to-do",
  write_file: "Tulis file",
  edit_file: "Edit file",
  read_file: "Baca file",
  ls: "Lihat folder",
  glob: "Cari file",
  grep: "Cari isi file",
  task: "Subagent",
  execute: "Jalankan perintah",
};

/** Nama skill kalau tool ini membaca `/skills/<nama>/...`, selain itu null. */
function skillName(call: Pick<ToolCallView, "name" | "args">): string | null {
  const path = call.args.file_path;
  if (call.name !== "read_file" || typeof path !== "string") return null;
  return /^\/skills\/([^/]+)\//.exec(path)?.[1] ?? null;
}

/** Judul pendek tool untuk user, misalnya "Cari di web" atau "Pakai skill". */
export function toolTitle(call: Pick<ToolCallView, "name" | "args">): string {
  if (skillName(call)) return "Pakai skill";
  return TOOL_LABEL[call.name] ?? call.name;
}

/** Ringkasan satu baris argumen tool, misalnya query pencarian atau path file. */
export function toolSummary(call: Pick<ToolCallView, "name" | "args">): string {
  const skill = skillName(call);
  if (skill) return skill;
  const a = call.args;
  const pick = a.query ?? a.url ?? a.file_path ?? a.path ?? a.pattern ?? a.description;
  if (typeof pick === "string") return pick;
  if (typeof a.command === "string") return a.command.split("\n")[0];
  if (call.name === "write_todos" && Array.isArray(a.todos)) return `${a.todos.length} item`;
  return "";
}

export function ToolCard({ stream, call }: { stream: AnyStream; call: ToolCallView }) {
  const [open, setOpen] = useState(false);
  const isTask = call.name === "task";
  const sub = call.subagent;
  const status = isTask && sub ? (sub.status === "complete" ? "done" : sub.status === "error" ? "error" : call.status) : call.status;
  const title = isTask ? `Subagent ${String(call.args.subagent_type ?? sub?.name ?? "")}` : toolTitle(call);

  return (
    <details className={`tool ${status}${isTask ? " subagent" : ""}`} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>
        <span className={`dot ${status}`} aria-hidden />
        <strong>{title}</strong>
        <span className="tool-summary">{toolSummary(call)}</span>
        <span className="tool-status">{STATUS_LABEL[status]}</span>
      </summary>
      {open && (
        <div className="tool-body">
          {/* Isi subagent hanya di-subscribe saat kartunya dibuka. */}
          {isTask && sub && status === "running" ? (
            <SubagentLive stream={stream} subagent={sub} />
          ) : (
            <>
              {!isTask && (
                <>
                  <div className="label">Input</div>
                  <pre>{JSON.stringify(call.args, null, 2)}</pre>
                </>
              )}
              {call.output != null && (
                <>
                  <div className="label">{isTask ? "Hasil subagent" : "Hasil"}</div>
                  {isTask ? <Markdown text={call.output} /> : <pre>{call.output}</pre>}
                </>
              )}
            </>
          )}
        </div>
      )}
    </details>
  );
}

function SubagentLive({ stream, subagent }: { stream: AnyStream; subagent: SubagentDiscoverySnapshot }) {
  const messages = useMessages(stream, subagent);
  const tools = useToolCalls(stream, subagent);
  const lastText = [...messages].reverse().find((m) => kind(m) === "ai" && textOf(m));
  return (
    <div>
      {subagent.taskInput && <p className="muted small">Tugas: {subagent.taskInput}</p>}
      {tools.length > 0 && (
        <ul className="sub-tools">
          {tools.map((t) => (
            <li key={t.callId ?? t.id}>
              {TOOL_LABEL[t.name] ?? t.name} · <span className="muted">{t.status === "running" ? "berjalan" : t.status === "error" ? "gagal" : "selesai"}</span>
            </li>
          ))}
        </ul>
      )}
      {lastText ? <Markdown text={textOf(lastText)} /> : <p className="muted small">Subagent sedang bekerja…</p>}
    </div>
  );
}
