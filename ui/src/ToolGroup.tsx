import type { AnyStream } from "@langchain/react";
import { ListChecksIcon } from "lucide-react";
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
import { STATUS_LABEL, ToolCard, toolTitle, traceStatus, type ToolCallView } from "./ToolCard";

/** Mulai berapa langkah kartu-kartu tool dilipat jadi satu baris setelah selesai. */
const COLLAPSE_FROM = 3;

/** "Cari di web ×4 · Buka halaman ×3 · Tulis file" — urut sesuai kemunculan pertama. */
function breakdown(calls: ToolCallView[]): string {
  const counts = new Map<string, number>();
  for (const c of calls) {
    const title = c.name === "task" ? "Subagent" : toolTitle(c);
    counts.set(title, (counts.get(title) ?? 0) + 1);
  }
  return [...counts].map(([title, n]) => (n > 1 ? `${title} ×${n}` : title)).join(" · ");
}

/**
 * Kartu-kartu tool yang berurutan (tanpa teks di antaranya) dikumpulkan jadi satu grup.
 * Selama ada yang berjalan atau menunggu izin, grup terbuka; setelah semua selesai, grup
 * dilipat jadi satu baris "15 langkah" supaya jawaban agent langsung kelihatan.
 */
export function ToolGroup({ stream, calls }: { stream: AnyStream; calls: ToolCallView[] }) {
  // undefined = user belum menyentuh grup ini, jadi ikut status (terbuka saat aktif).
  const [userOpen, setUserOpen] = useState<boolean>();
  const cards = calls.map((c) => <ToolCard key={c.id} stream={stream} call={c} />);
  if (calls.length < COLLAPSE_FROM) return <Trace>{cards}</Trace>;

  const active = calls.some((c) => c.status === "running" || c.status === "waiting");
  const failed = calls.filter((c) => c.status === "error").length;
  const stopped = calls.some((c) => c.status === "stopped");
  const status: ToolCallView["status"] = active ? "running" : stopped ? "stopped" : failed ? "error" : "done";
  const statusText = active ? STATUS_LABEL.running : stopped ? STATUS_LABEL.stopped : failed ? `${failed} gagal` : null;

  return (
    <TraceCollapsible open={userOpen ?? active} onOpenChange={setUserOpen}>
      <TraceCollapsibleTrigger>
        <TraceLine status={traceStatus(status)}>
          <TraceIcon>
            <ListChecksIcon />
          </TraceIcon>
          <TraceTitle>
            <span className="font-medium">{calls.length} langkah</span>
            <span className="text-muted-foreground/80"> · {breakdown(calls)}</span>
          </TraceTitle>
          {statusText && <TraceDescription>{statusText}</TraceDescription>}
        </TraceLine>
      </TraceCollapsibleTrigger>
      <TraceCollapsibleContent>
        <Trace>{cards}</Trace>
      </TraceCollapsibleContent>
    </TraceCollapsible>
  );
}
