import type { AnyStream } from "@langchain/react";
import { ToolCard, STATUS_LABEL, toolTitle, type ToolCallView } from "./ToolCard";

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
  const cards = calls.map((c) => <ToolCard key={c.id} stream={stream} call={c} />);
  if (calls.length < COLLAPSE_FROM) return <div className="tool-group">{cards}</div>;

  const active = calls.some((c) => c.status === "running" || c.status === "waiting");
  const failed = calls.filter((c) => c.status === "error").length;
  const stopped = calls.some((c) => c.status === "stopped");
  const status: ToolCallView["status"] = active ? "running" : stopped ? "stopped" : failed ? "error" : "done";
  const statusText = active
    ? STATUS_LABEL.running
    : stopped
      ? STATUS_LABEL.stopped
      : failed
        ? `selesai, ${failed} gagal`
        : STATUS_LABEL.done;

  // `key` berganti saat grup selesai → <details> dipasang ulang dalam keadaan terlipat.
  return (
    <details key={active ? "active" : "idle"} className="tool-group collapsible" open={active}>
      <summary>
        <span className="chev" aria-hidden>
          ▸
        </span>
        <span className={`dot ${status}`} aria-hidden />
        <strong>{calls.length} langkah</strong>
        <span className="tool-summary">{breakdown(calls)}</span>
        <span className="tool-status">{statusText}</span>
      </summary>
      <div className="tool-group-list">{cards}</div>
    </details>
  );
}
