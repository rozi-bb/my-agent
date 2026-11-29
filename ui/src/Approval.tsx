import { useState } from "react";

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
  write_file: "menulis file",
  edit_file: "mengubah file",
  execute: "menjalankan perintah",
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
    <div className="approval" role="group" aria-label="Permintaan izin">
      <div className="approval-title">Agent minta izin</div>
      {requests.map((r, i) => (
        <div key={i} className="approval-action">
          <div>
            <strong>{ACTION_LABEL[r.name] ?? r.name}</strong>
            {typeof r.args.file_path === "string" && <code className="path">{r.args.file_path}</code>}
          </div>
          <ActionArgs request={r} />
        </div>
      ))}
      {rejecting && (
        <textarea
          className="reason"
          placeholder="Alasan menolak (opsional, dikirim ke agent)"
          value={reason}
          maxLength={2000}
          onChange={(e) => setReason(e.target.value)}
          rows={2}
        />
      )}
      {error && <p className="error">{error}</p>}
      <div className="approval-buttons">
        {!rejecting ? (
          <>
            {canApprove && (
              <button className="primary" disabled={sent} onClick={() => answer({ type: "approve" })}>
                Setujui
              </button>
            )}
            {canReject && (
              <button className="ghost" disabled={sent} onClick={() => setRejecting(true)}>
                Tolak…
              </button>
            )}
          </>
        ) : (
          <>
            <button
              className="danger"
              disabled={sent}
              onClick={() => answer(reason.trim() ? { type: "reject", message: reason.trim() } : { type: "reject" })}
            >
              Kirim penolakan
            </button>
            <button className="ghost" disabled={sent} onClick={() => setRejecting(false)}>
              Batal
            </button>
          </>
        )}
      </div>
    </div>
  );
}

function ActionArgs({ request }: { request: ActionRequest }) {
  const { file_path: _path, ...rest } = request.args;
  const content = rest.content ?? rest.new_string ?? rest.command;
  if (typeof content === "string") return <pre>{content}</pre>;
  return <pre>{JSON.stringify(rest, null, 2)}</pre>;
}
