import { CheckIcon, ShieldAlertIcon, XIcon } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { CodeView } from "./CodeView";

export type ActionRequest = { name: string; args: Record<string, unknown>; description?: string };
export type HitlRequest = {
  action_requests?: ActionRequest[];
  review_configs?: { action_name: string; allowed_decisions: string[] }[];
};
type Decision = { type: "approve" } | { type: "reject"; message?: string };

type Props = {
  interrupt: { id?: string; value?: HitlRequest };
  respond: (response: unknown, options?: { interruptId?: string }) => Promise<void>;
};

const ACTION_LABEL: Record<string, string> = {
  write_file: "Menulis file",
  edit_file: "Mengubah file",
  execute: "Menjalankan perintah",
};

export function ApprovalCard({ interrupt, respond }: Props) {
  const requests = interrupt.value?.action_requests ?? [];
  const [reason, setReason] = useState("");
  const [rejecting, setRejecting] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const allowed = (name: string) =>
    interrupt.value?.review_configs?.find((c) => c.action_name === name)?.allowed_decisions ?? ["approve", "reject"];
  const canReject = requests.every((r) => allowed(r.name).includes("reject"));
  const canApprove = requests.every((r) => allowed(r.name).includes("approve"));

  function answer(decision: Decision) {
    setSent(true);
    setError(null);
    // Satu keputusan untuk tiap aksi di permintaan ini (server mengecek jumlahnya).
    respond({ decisions: requests.map(() => decision) }, { interruptId: interrupt.id }).catch(() => {
      setSent(false);
      setError("Gagal mengirim jawaban. Coba lagi.");
    });
  }

  return (
    <div role="group" aria-label="Permintaan izin" className="flex flex-col gap-3 rounded-xl border bg-card p-4 shadow-xs">
      <div className="flex items-center gap-2 text-sm font-medium">
        <span className="flex size-7 items-center justify-center rounded-lg bg-amber-500/15 text-amber-600 dark:text-amber-400">
          <ShieldAlertIcon className="size-4" />
        </span>
        Agent minta izin
      </div>
      {requests.map((r, i) => (
        <div key={i} className="flex flex-col gap-2">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="font-medium">{ACTION_LABEL[r.name] ?? r.name}</span>
            {typeof r.args.file_path === "string" && (
              <code className="rounded-md bg-muted px-1.5 py-0.5 font-mono text-xs">{r.args.file_path}</code>
            )}
          </div>
          <ActionArgs request={r} />
        </div>
      ))}
      {rejecting && (
        <Textarea
          placeholder="Alasan menolak (opsional, dikirim ke agent)"
          value={reason}
          maxLength={2000}
          onChange={(e) => setReason(e.target.value)}
          rows={2}
          autoFocus
        />
      )}
      {error && <p className="text-sm text-destructive">{error}</p>}
      <div className="flex flex-wrap gap-2">
        {!rejecting ? (
          <>
            {canApprove && (
              <Button disabled={sent} onClick={() => answer({ type: "approve" })}>
                <CheckIcon />
                Setujui
              </Button>
            )}
            {canReject && (
              <Button variant="outline" disabled={sent} onClick={() => setRejecting(true)}>
                <XIcon />
                Tolak…
              </Button>
            )}
          </>
        ) : (
          <>
            <Button
              variant="destructive"
              disabled={sent}
              onClick={() => answer(reason.trim() ? { type: "reject", message: reason.trim() } : { type: "reject" })}
            >
              Kirim penolakan
            </Button>
            <Button variant="ghost" disabled={sent} onClick={() => setRejecting(false)}>
              Batal
            </Button>
          </>
        )}
      </div>
    </div>
  );
}

function ActionArgs({ request }: { request: ActionRequest }) {
  const { file_path: path, ...rest } = request.args;
  const content = rest.content ?? rest.new_string ?? rest.command;
  if (typeof content === "string") {
    const language = request.name === "execute" ? "bash" : typeof path === "string" ? (path.split(".").pop() ?? "") : "";
    return <CodeView code={content} language={language} size="sm" wrap className="max-h-72" />;
  }
  return <CodeView code={JSON.stringify(rest, null, 2)} language="json" size="sm" wrap className="max-h-72" />;
}
