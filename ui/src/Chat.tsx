import type { BaseMessage } from "@langchain/core/messages";
import { useStream, type AnyStream } from "@langchain/react";
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { fileUrl, listFiles, type FileInfo } from "./api";
import { Markdown } from "./Markdown";
import { ApprovalCard, type HitlRequest } from "./Approval";
import { type ToolCallView } from "./ToolCard";
import { ToolGroup } from "./ToolGroup";
import { kind, textOf } from "./messages";

type Todo = { content: string; status: "pending" | "in_progress" | "completed" };
type AgentState = { messages: unknown[]; todos?: Todo[] };

/** Satu baris tampilan chat: pesan user, teks agent, atau sederet tool call berurutan. */
type ChatItem =
  | { type: "human"; key: string; text: string }
  | { type: "text"; key: string; text: string }
  | { type: "tools"; key: string; calls: AiToolCall[] };

type Props = {
  threadId: string | null;
  onThreadId: (id: string) => void;
  onRunEnd: () => void;
  onMenu: () => void;
};

type ToolMessageLike = BaseMessage & { tool_call_id?: string; status?: string };
type AiToolCall = { id?: string; name: string; args: Record<string, unknown> };

export function Chat({ threadId, onThreadId, onRunEnd, onMenu }: Props) {
  const stream = useStream<AgentState, HitlRequest>({
    assistantId: "agent",
    apiUrl: window.location.origin,
    threadId,
    onThreadId,
  });
  const [draft, setDraft] = useState("");
  const [sendError, setSendError] = useState<string | null>(null);
  const [files, setFiles] = useState<FileInfo[]>([]);
  const listRef = useRef<HTMLDivElement>(null);
  const stickToBottom = useRef(true);

  const currentThread = stream.threadId;
  const waitingApproval = stream.interrupts.length > 0;
  const busy = stream.isLoading || stream.isThreadLoading;

  // Selesai satu run → judul thread + daftar file mungkin berubah.
  const wasLoading = useRef(false);
  useEffect(() => {
    if (wasLoading.current && !stream.isLoading) onRunEnd();
    wasLoading.current = stream.isLoading;
  }, [stream.isLoading, onRunEnd]);

  useEffect(() => {
    if (!currentThread || stream.isLoading || stream.isThreadLoading) return;
    let alive = true;
    listFiles(currentThread)
      .then((f) => alive && setFiles(f))
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [currentThread, stream.isLoading, stream.isThreadLoading]);

  // Hasil tool (ToolMessage) per tool_call_id, supaya kartu tool tetap benar setelah reload.
  const results = useMemo(() => {
    const map = new Map<string, ToolMessageLike>();
    for (const m of stream.messages as ToolMessageLike[]) {
      if (kind(m) === "tool" && m.tool_call_id) map.set(m.tool_call_id, m);
    }
    return map;
  }, [stream.messages]);

  const live = useMemo(() => new Map(stream.toolCalls.map((t) => [t.callId ?? t.id, t])), [stream.toolCalls]);

  const items = useMemo(() => chatItems(stream.messages), [stream.messages]);

  // Path file yang disebut agent (misalnya `/workspace/laporan.md`) → link download,
  // hanya kalau file itu benar-benar ada di thread ini.
  const fileHref = useCallback(
    (raw: string): string | null => {
      if (!currentThread) return null;
      const path = raw.trim();
      const bare = path.replace(/^\.?\//, "");
      const found = files.find((f) => f.path === path || f.path === `/workspace/${bare}` || f.path === `/${bare}`);
      return found ? fileUrl(currentThread, found.path) : null;
    },
    [files, currentThread],
  );

  function toolView(call: AiToolCall): ToolCallView {
    const id = call.id ?? "";
    const result = results.get(id);
    let status: ToolCallView["status"];
    if (result) status = result.status === "error" ? "error" : "done";
    else if (live.get(id)?.status === "error") status = "error";
    else if (live.get(id)?.status === "finished") status = "done";
    else if (stream.isLoading) status = "running";
    else if (waitingApproval) status = "waiting";
    else status = "stopped";
    const output = result ? textOf(result) : live.get(id)?.output;
    return {
      id,
      name: call.name,
      args: call.args ?? {},
      status,
      output: output == null ? undefined : typeof output === "string" ? output : JSON.stringify(output, null, 2),
      subagent: stream.subagents.get(id),
    };
  }

  useEffect(() => {
    const el = listRef.current;
    if (el && stickToBottom.current) el.scrollTop = el.scrollHeight;
  }, [stream.messages, stream.interrupts, stream.values]);

  function send() {
    const content = draft.trim();
    if (!content || busy || waitingApproval) return;
    setDraft("");
    setSendError(null);
    stickToBottom.current = true;
    // `submit()` baru selesai saat run selesai, jadi tidak ditunggu.
    stream.submit({ messages: [{ type: "human", content }] }).catch((e: unknown) => {
      setSendError(errorText(e));
    });
  }

  function onKey(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      send();
    }
  }

  const todos = stream.values?.todos ?? [];
  const todosCompleted = todos.filter((t) => t.status === "completed").length;
  const todosDone = todos.length > 0 && todosCompleted === todos.length;
  const error = sendError ?? (stream.error ? errorText(stream.error) : null);

  return (
    <section className="chat">
      <header className="chat-header">
        <button className="ghost menu" onClick={onMenu} aria-label="Buka daftar chat">
          ☰
        </button>
        <span className="chat-title">{currentThread ? "Chat" : "Chat baru"}</span>
        {files.length > 0 && currentThread && (
          <details className="files">
            <summary>File ({files.length})</summary>
            <ul>
              {files.map((f) => (
                <li key={f.path}>
                  <a href={fileUrl(currentThread, f.path)} download>
                    {f.path}
                  </a>
                  <span className="muted small"> {formatSize(f.size)}</span>
                </li>
              ))}
            </ul>
          </details>
        )}
      </header>

      <div
        className="messages"
        ref={listRef}
        onScroll={(e) => {
          const el = e.currentTarget;
          stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
        }}
      >
        {stream.isThreadLoading && <p className="muted center">Memuat riwayat…</p>}
        {!stream.isThreadLoading && stream.messages.length === 0 && (
          <div className="empty">
            <h2>Mau dibantu apa?</h2>
            <p className="muted">Riset, menulis, merangkum, atau bikin file. Agent akan minta izin dulu sebelum menyimpan memory.</p>
          </div>
        )}
        {items.map((item) => {
          if (item.type === "human")
            return (
              <div key={item.key} className="msg human">
                <div className="bubble">{item.text}</div>
              </div>
            );
          if (item.type === "text")
            return (
              <div key={item.key} className="msg ai">
                <Markdown text={item.text} fileHref={fileHref} />
              </div>
            );
          return <ToolGroup key={item.key} stream={stream as unknown as AnyStream} calls={item.calls.map(toolView)} />;
        })}
        {stream.isLoading && !lastIsStreamingText(stream.messages) && <div className="typing">Agent sedang bekerja…</div>}
        {stream.interrupts.map((intr) => (
          <ApprovalCard key={intr.id} interrupt={intr} respond={stream.respond} />
        ))}
      </div>

      {todos.length > 0 && (
        // Semua selesai → dilipat jadi satu baris (`key` berganti supaya <details> dipasang ulang).
        <details key={todosDone ? "done" : "active"} className={`todos${todosDone ? " done" : ""}`} open={!todosDone}>
          <summary>
            {todosDone ? `To-do selesai (${todosCompleted}/${todos.length}) ✓` : `To-do (${todosCompleted}/${todos.length})`}
          </summary>
          <ul>
            {todos.map((t, i) => (
              <li key={i} className={`todo ${t.status}`}>
                <span aria-hidden>{t.status === "completed" ? "✓" : t.status === "in_progress" ? "▸" : "○"}</span> {t.content}
              </li>
            ))}
          </ul>
        </details>
      )}

      {error && <p className="error banner">{error}</p>}

      <footer className="composer">
        <textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKey}
          placeholder={waitingApproval ? "Jawab permintaan izin di atas dulu…" : "Tulis pesan… (Enter kirim, Shift+Enter baris baru)"}
          disabled={waitingApproval}
          rows={2}
          maxLength={20000}
        />
        {stream.isLoading ? (
          <button className="danger" onClick={() => void stream.stop()}>
            Stop
          </button>
        ) : (
          <button className="primary" onClick={send} disabled={!draft.trim() || busy || waitingApproval}>
            Kirim
          </button>
        )}
      </footer>
    </section>
  );
}

/**
 * Pesan → baris tampilan. Tool call dari beberapa pesan AI berturut-turut digabung jadi
 * satu grup; teks agent atau pesan user memutus grup. ToolMessage (hasil tool) tidak
 * ditampilkan sendiri, hasilnya dibaca kartu tool lewat `tool_call_id`.
 */
function chatItems(messages: BaseMessage[]): ChatItem[] {
  const items: ChatItem[] = [];
  messages.forEach((m, i) => {
    const type = kind(m);
    const key = m.id ?? String(i);
    if (type === "human") {
      items.push({ type: "human", key, text: textOf(m) });
      return;
    }
    if (type !== "ai") return;
    const text = textOf(m);
    if (text) items.push({ type: "text", key, text });
    const calls = ((m as BaseMessage & { tool_calls?: AiToolCall[] }).tool_calls ?? []).filter((c) => c.name);
    if (calls.length === 0) return;
    const last = items.at(-1);
    if (last?.type === "tools") last.calls.push(...calls);
    else items.push({ type: "tools", key: `tools-${key}`, calls: [...calls] });
  });
  return items;
}

function lastIsStreamingText(messages: BaseMessage[]): boolean {
  const last = messages.at(-1);
  return last != null && kind(last) === "ai" && textOf(last).length > 0;
}

function errorText(e: unknown): string {
  const message = e instanceof Error ? e.message : typeof e === "string" ? e : "";
  if (/\b409\b/.test(message)) return "Masih ada run yang jalan atau izin yang belum dijawab.";
  if (/\b401\b/.test(message)) return "Sesi login habis. Muat ulang halaman lalu masuk lagi.";
  return message || "Terjadi kesalahan.";
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}
