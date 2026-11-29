import { DownloadIcon } from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { CodeView } from "./CodeView";

type Props = {
  text: string;
  /** Path file di thread → URL download; null kalau bukan file yang ada. */
  fileHref?: (path: string) => string | null;
};

/** Node HAST seminimal yang dibutuhkan untuk membaca isi blok kode. */
type HastNode = { type?: string; tagName?: string; value?: string; properties?: { className?: unknown }; children?: HastNode[] };

function hastText(node: HastNode | undefined): string {
  if (!node) return "";
  if (node.type === "text") return node.value ?? "";
  return (node.children ?? []).map(hastText).join("");
}

/** `<pre><code class="language-py">…</code></pre>` → { bahasa, isi }. */
function codeOfPre(pre: HastNode | undefined): { language: string; code: string } {
  const code = pre?.children?.find((c) => c.tagName === "code");
  const classes = code?.properties?.className;
  const list = Array.isArray(classes) ? classes.map(String) : [];
  const language = list.find((c) => c.startsWith("language-"))?.slice("language-".length) ?? "";
  return { language, code: hastText(code).replace(/\n$/, "") };
}

// HTML mentah dari model TIDAK dirender (react-markdown default), dan link
// `javascript:` dibuang oleh `urlTransform` bawaan. Link luar dibuka di tab baru.
// Path file yang ada di thread (sebagai `kode` atau link) jadi link download.
export function Markdown({ text, fileHref }: Props) {
  return (
    <div className="markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          // Tabel dibungkus supaya bersudut membulat dan bisa digeser ke samping di layar sempit.
          table: ({ node: _node, ...props }) => (
            <div className="table-wrap">
              <table {...props} />
            </div>
          ),
          pre: ({ node }) => {
            const { language, code } = codeOfPre(node as HastNode | undefined);
            return <CodeView code={code} language={language} title={language || undefined} />;
          },
          a: ({ node: _node, href, children, ...props }) => {
            const download = href ? fileHref?.(href) : null;
            if (download)
              return (
                <a {...props} href={download} download title="Download file">
                  {children}
                  <DownloadIcon className="ml-1 inline size-3.5 align-[-2px]" aria-hidden />
                </a>
              );
            return (
              <a {...props} href={href} target="_blank" rel="noopener noreferrer">
                {children}
              </a>
            );
          },
          code: ({ node: _node, className, children, ...props }) => {
            const raw = typeof children === "string" ? children : "";
            // Hanya kode inline satu baris; blok kode ditangani `pre` di atas.
            const download = !className && raw && !raw.includes("\n") ? fileHref?.(raw) : null;
            if (download)
              return (
                <a
                  href={download}
                  download
                  title="Download file"
                  className="inline-flex items-center gap-1 rounded-md border bg-muted px-1.5 py-0.5 font-mono text-[0.85em] no-underline hover:border-foreground/30"
                >
                  {raw}
                  <DownloadIcon className="size-3" aria-hidden />
                </a>
              );
            return (
              <code className={className} {...props}>
                {children}
              </code>
            );
          },
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
