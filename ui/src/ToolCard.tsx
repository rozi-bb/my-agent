import { useMessages, useToolCalls, type AnyStream, type SubagentDiscoverySnapshot } from "@langchain/react";
import {
  BotIcon,
  FileTextIcon,
  FilePenIcon,
  FilePlusIcon,
  FolderOpenIcon,
  FolderSearchIcon,
  GlobeIcon,
  LinkIcon,
  ListTodoIcon,
  SparklesIcon,
  TerminalIcon,
  TextSearchIcon,
  WrenchIcon,
  type LucideIcon,
} from "lucide-react";
import { useState } from "react";
import {
  Trace,
  TraceCollapsible,
  TraceCollapsibleContent,
  TraceCollapsibleTrigger,
  TraceDescription,
  TraceIcon,
  TraceLine,
  TraceTitle,
} from "@/components/ui/trace";
import { CodeView } from "./CodeView";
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

const TOOL_ICON: Record<string, LucideIcon> = {
  web_search: GlobeIcon,
  fetch_url: LinkIcon,
  write_todos: ListTodoIcon,
  write_file: FilePlusIcon,
  edit_file: FilePenIcon,
  read_file: FileTextIcon,
  ls: FolderOpenIcon,
  glob: FolderSearchIcon,
  grep: TextSearchIcon,
  task: BotIcon,
  execute: TerminalIcon,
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

export function toolIcon(call: Pick<ToolCallView, "name" | "args">): LucideIcon {
  if (skillName(call)) return SparklesIcon;
  return TOOL_ICON[call.name] ?? WrenchIcon;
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

/** Status kartu → status garis trace shadcn (warna + efek berkilau saat berjalan). */
export function traceStatus(status: ToolCallView["status"]): "running" | "error" | "pending" | undefined {
  if (status === "running") return "running";
  if (status === "error") return "error";
  if (status === "waiting") return "pending";
  return undefined;
}

export function ToolCard({ stream, call }: { stream: AnyStream; call: ToolCallView }) {
  const [open, setOpen] = useState(false);
  const isTask = call.name === "task";
  const sub = call.subagent;
  const status = isTask && sub ? (sub.status === "complete" ? "done" : sub.status === "error" ? "error" : call.status) : call.status;
  const title = isTask ? `Subagent ${String(call.args.subagent_type ?? sub?.name ?? "")}` : toolTitle(call);
  const summary = toolSummary(call);
  const Icon = toolIcon(call);

  return (
    <TraceCollapsible open={open} onOpenChange={setOpen}>
      <TraceCollapsibleTrigger>
        <TraceLine status={traceStatus(status)}>
          <TraceIcon>
            <Icon />
          </TraceIcon>
          <TraceTitle>
            <span className="font-medium">{title}</span>
            {summary && <span className="text-muted-foreground/80"> · {summary}</span>}
          </TraceTitle>
          {status !== "done" && <TraceDescription>{STATUS_LABEL[status]}</TraceDescription>}
        </TraceLine>
      </TraceCollapsibleTrigger>
      <TraceCollapsibleContent className="flex flex-col gap-2">
        {/* Isi subagent hanya di-subscribe saat kartunya dibuka. */}
        {open &&
          (isTask && sub && status === "running" ? (
            <SubagentLive stream={stream} subagent={sub} />
          ) : (
            <>
              {!isTask && <CodeView code={JSON.stringify(call.args, null, 2)} language="json" title="Input" size="sm" wrap className="max-h-64" />}
              {call.output != null &&
                (isTask ? (
                  <div className="text-foreground">
                    <Markdown text={call.output} />
                  </div>
                ) : (
                  <CodeView
                    code={call.output}
                    title="Hasil"
                    size="sm"
                    wrap
                    className="max-h-64"
                    variant={status === "error" ? "destructive" : "default"}
                  />
                ))}
              {call.output == null && isTask && <p className="text-sm">Tugas: {String(call.args.description ?? "")}</p>}
            </>
          ))}
      </TraceCollapsibleContent>
    </TraceCollapsible>
  );
}

function SubagentLive({ stream, subagent }: { stream: AnyStream; subagent: SubagentDiscoverySnapshot }) {
  const messages = useMessages(stream, subagent);
  const tools = useToolCalls(stream, subagent);
  const lastText = [...messages].reverse().find((m) => kind(m) === "ai" && textOf(m));
  return (
    <div className="flex flex-col gap-2">
      {subagent.taskInput && <p className="text-sm">Tugas: {subagent.taskInput}</p>}
      {tools.length > 0 && (
        <Trace>
          {tools.map((t) => {
            const view = { name: t.name, args: (t.input ?? {}) as Record<string, unknown> };
            const Icon = toolIcon(view);
            const summary = toolSummary(view);
            return (
              <TraceLine key={t.callId ?? t.id} status={t.status === "running" ? "running" : t.status === "error" ? "error" : undefined}>
                <TraceIcon>
                  <Icon />
                </TraceIcon>
                <TraceTitle>
                  {toolTitle(view)}
                  {summary && <span className="text-muted-foreground/80"> · {summary}</span>}
                </TraceTitle>
              </TraceLine>
            );
          })}
        </Trace>
      )}
      {lastText ? (
        <div className="text-foreground">
          <Markdown text={textOf(lastText)} />
        </div>
      ) : (
        <TraceLine status="running">
          <TraceTitle>Subagent sedang bekerja…</TraceTitle>
        </TraceLine>
      )}
    </div>
  );
}
