import type { BaseMessage } from "@langchain/core/messages";
import { useStream, type AnyStream } from "@langchain/react";
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import {
  ArrowUpIcon,
  CircleAlertIcon,
  FileTextIcon,
  GlobeIcon,
  LinkIcon,
  PenLineIcon,
  SparklesIcon,
  SquareIcon,
  type LucideIcon,
} from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Bubble, BubbleContent } from "@/components/ui/bubble";
import { Button } from "@/components/ui/button";
import { Message, MessageContent, MessageFooter } from "@/components/ui/message";
import {
  MessageScroller,
  MessageScrollerButton,
  MessageScrollerContent,
  MessageScrollerItem,
  MessageScrollerProvider,
  MessageScrollerViewport,
} from "@/components/ui/message-scroller";
import { Separator } from "@/components/ui/separator";
import { SidebarTrigger } from "@/components/ui/sidebar";
import { Spinner } from "@/components/ui/spinner";
import { TraceIcon, TraceLine, TraceTitle } from "@/components/ui/trace";
import { fileUrl, listFiles, type FileInfo } from "./api";
import { ApprovalCard, type HitlRequest } from "./Approval";
import { CopyButton } from "./CopyButton";
import { Files } from "./Files";
import { Markdown } from "./Markdown";
import { Todos, type Todo } from "./Todos";
import { type ToolCallView } from "./ToolCard";
import { ToolGroup } from "./ToolGroup";
import { kind, textOf } from "./messages";

type AgentState = { messages: unknown[]; todos?: Todo[] };

/** Satu baris tampilan chat: pesan user, teks agent, atau sederet tool call berurutan. */
type ChatItem =
  | { type: "human"; key: string; text: string }
  | { type: "text"; key: string; text: string }
  | { type: "tools"; key: string; calls: AiToolCall[] };

type Props = {
  threadId: string | null;
  title: string;
  onThreadId: (id: string) => void;
  onRunEnd: () => void;
};

type ToolMessageLike = BaseMessage & { tool_call_id?: string; status?: string };
type AiToolCall = { id?: string; name: string; args: Record<string, unknown> };

export function Chat({ threadId, title, onThreadId, onRunEnd }: Props) {
  const stream = useStream<AgentState, HitlRequest>({
    assistantId: "agent",
    apiUrl: window.location.origin,
    threadId,
    onThreadId,
  });
  const [draft, setDraft] = useState("");
  const [sendError, setSendError] = useState<string | null>(null);
  const [files, setFiles] = useState<FileInfo[]>([]);
  const inputRef = useRef<HTMLTextAreaElement>(null);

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

  function send() {
    const content = draft.trim();
    if (!content || busy || waitingApproval) return;
    setDraft("");
    setSendError(null);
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
  const error = sendError ?? (stream.error ? errorText(stream.error) : null);
  const empty = !stream.isThreadLoading && stream.messages.length === 0;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="flex h-12 shrink-0 items-center gap-2 border-b px-3">
        <SidebarTrigger />
        <Separator orientation="vertical" className="mr-1 data-[orientation=vertical]:h-4" />
        <h1 className="min-w-0 flex-1 truncate text-sm font-medium">{title}</h1>
        {files.length > 0 && currentThread && <Files threadId={currentThread} files={files} />}
      </header>

      <MessageScrollerProvider autoScroll defaultScrollPosition="end">
        <MessageScroller className="min-h-0 flex-1">
          <MessageScrollerViewport>
            <MessageScrollerContent className="mx-auto w-full max-w-3xl gap-5 px-4 pt-6 pb-10">
              {stream.isThreadLoading && (
                <div className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground">
                  <Spinner /> Memuat riwayat…
                </div>
              )}
              {empty && <Welcome onPick={(text) => { setDraft(text); inputRef.current?.focus(); }} />}
              {items.map((item, i) => (
                <MessageScrollerItem key={item.key} messageId={item.key} scrollAnchor={item.type === "human"}>
                  {item.type === "human" ? (
                    <Message align="end">
                      <MessageContent>
                        <Bubble variant="secondary" align="end">
                          <BubbleContent className="rounded-2xl px-4 py-2.5 text-[15px] whitespace-pre-wrap">{item.text}</BubbleContent>
                        </Bubble>
                      </MessageContent>
                    </Message>
                  ) : item.type === "text" ? (
                    <Message>
                      <MessageContent>
                        <Markdown text={item.text} fileHref={fileHref} />
                        {isAnswerEnd(items, i, stream.isLoading) && (
                          <MessageFooter className="-mt-1 px-0">
                            {/* Jangan geser keluar baris (margin negatif): item scroller pakai
                                content-visibility, jadi yang keluar batas terpotong. */}
                            <CopyButton text={item.text} />
                          </MessageFooter>
                        )}
                      </MessageContent>
                    </Message>
                  ) : (
                    <ToolGroup stream={stream as unknown as AnyStream} calls={item.calls.map(toolView)} />
                  )}
                </MessageScrollerItem>
              ))}
              {stream.isLoading && !lastIsStreamingText(stream.messages) && (
                <TraceLine status="running">
                  <TraceIcon>
                    <SparklesIcon />
                  </TraceIcon>
                  <TraceTitle>Agent sedang bekerja…</TraceTitle>
                </TraceLine>
              )}
              {stream.interrupts.map((intr) => (
                <MessageScrollerItem key={intr.id ?? "interrupt"} messageId={`interrupt-${intr.id ?? ""}`}>
                  <ApprovalCard interrupt={intr} respond={stream.respond} />
                </MessageScrollerItem>
              ))}
            </MessageScrollerContent>
          </MessageScrollerViewport>
          <MessageScrollerButton />
        </MessageScroller>
      </MessageScrollerProvider>

      <div className="mx-auto flex w-full max-w-3xl shrink-0 flex-col gap-2 px-4 pb-4">
        {todos.length > 0 && <Todos todos={todos} />}
        {error && (
          <Alert variant="destructive">
            <CircleAlertIcon />
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        )}
        <div className="rounded-2xl border bg-card shadow-xs transition-[box-shadow,border-color] focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/30">
          <textarea
            ref={inputRef}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={onKey}
            placeholder={waitingApproval ? "Jawab permintaan izin di atas dulu…" : "Tulis pesan…"}
            aria-label="Pesan"
            disabled={waitingApproval}
            rows={1}
            maxLength={20000}
            className="field-sizing-content block max-h-52 min-h-14 w-full resize-none bg-transparent px-4 pt-3.5 text-[15px] outline-none placeholder:text-muted-foreground disabled:cursor-not-allowed"
          />
          <div className="flex items-center gap-2 px-3 pb-2.5">
            <span className="hidden text-xs text-muted-foreground sm:inline">Enter kirim · Shift+Enter baris baru</span>
            {stream.isLoading ? (
              <Button size="icon" variant="secondary" className="ml-auto rounded-full" onClick={() => void stream.stop()} aria-label="Stop">
                <SquareIcon className="fill-current" />
              </Button>
            ) : (
              <Button
                size="icon"
                className="ml-auto rounded-full"
                onClick={send}
                disabled={!draft.trim() || busy || waitingApproval}
                aria-label="Kirim"
              >
                <ArrowUpIcon />
              </Button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

const SUGGESTIONS: { icon: LucideIcon; title: string; prompt: string }[] = [
  { icon: GlobeIcon, title: "Riset topik", prompt: "Riset perkembangan terbaru tentang " },
  { icon: FileTextIcon, title: "Bikin laporan", prompt: "Buatkan laporan singkat dalam file markdown tentang " },
  { icon: LinkIcon, title: "Rangkum halaman web", prompt: "Rangkum isi halaman ini: " },
  { icon: PenLineIcon, title: "Bantu menulis", prompt: "Bantu aku menulis " },
];

/** Layar chat kosong: sapaan + contoh pertanyaan. Klik contoh hanya mengisi kotak ketik, tidak langsung mengirim. */
function Welcome({ onPick }: { onPick: (text: string) => void }) {
  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-6 py-10 text-center">
      <div className="flex flex-col items-center gap-3">
        <span className="flex size-12 items-center justify-center rounded-2xl bg-muted">
          <SparklesIcon className="size-6" />
        </span>
        <h2 className="text-2xl font-semibold tracking-tight">Mau dibantu apa?</h2>
        <p className="max-w-md text-sm text-muted-foreground">
          Riset, menulis, merangkum, atau bikin file. Agent akan minta izin dulu sebelum menyimpan file atau memory.
        </p>
      </div>
      <div className="grid w-full max-w-xl grid-cols-1 gap-2 sm:grid-cols-2">
        {SUGGESTIONS.map(({ icon: Icon, title, prompt }) => (
          <Button
            key={title}
            variant="outline"
            className="h-auto justify-start gap-3 rounded-xl px-4 py-3 text-left font-normal"
            onClick={() => onPick(prompt)}
          >
            <Icon className="text-muted-foreground" />
            <span className="flex flex-col">
              <span className="font-medium">{title}</span>
              <span className="text-xs whitespace-normal text-muted-foreground">{prompt}…</span>
            </span>
          </Button>
        ))}
      </div>
    </div>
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

/**
 * Tombol salin hanya di teks agent terakhir sebelum pesan user berikutnya (bukan teks
 * pengantar di antara tool), dan tidak muncul selama jawaban itu masih ditulis.
 */
function isAnswerEnd(items: ChatItem[], i: number, loading: boolean): boolean {
  const rest = items.slice(i + 1);
  const nextHuman = rest.findIndex((it) => it.type === "human");
  const turnRest = nextHuman === -1 ? rest : rest.slice(0, nextHuman);
  if (turnRest.some((it) => it.type === "text")) return false;
  return !(loading && nextHuman === -1);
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
