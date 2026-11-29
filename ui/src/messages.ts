import type { BaseMessage } from "@langchain/core/messages";

/** "human" | "ai" | "tool" | … — aman untuk instance kelas maupun objek biasa. */
export function kind(message: BaseMessage | undefined | null): string {
  if (message == null) return "";
  const m = message as BaseMessage & { getType?: () => string; type?: string };
  return typeof m.getType === "function" ? m.getType() : (m.type ?? "");
}

/** Isi teks pesan. Konten bisa string atau daftar blok `[{type:"text", text}]`. */
export function textOf(message: BaseMessage | undefined | null): string {
  if (message == null) return "";
  const content = (message as { content?: unknown }).content;
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .map((block) => (block && typeof block === "object" && "text" in block && typeof block.text === "string" ? block.text : ""))
    .join("");
}
