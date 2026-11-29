import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

type Props = {
  text: string;
  /** Path file di thread → URL download; null kalau bukan file yang ada. */
  fileHref?: (path: string) => string | null;
};

// HTML mentah dari model TIDAK dirender (react-markdown default), dan link
// `javascript:` dibuang oleh `urlTransform` bawaan. Link luar dibuka di tab baru.
// Path file yang ada di thread (sebagai `kode` atau link) jadi link download.
export function Markdown({ text, fileHref }: Props) {
  return (
    <div className="markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          // Bungkus tabel supaya bisa diberi sudut membulat dan digeser ke samping di layar sempit.
          table: ({ node: _node, ...props }) => (
            <div className="table-wrap">
              <table {...props} />
            </div>
          ),
          a: ({ node: _node, href, ...props }) => {
            const download = href ? fileHref?.(href) : null;
            if (download) return <a {...props} href={download} download className="file-link" />;
            return <a {...props} href={href} target="_blank" rel="noopener noreferrer" />;
          },
          code: ({ node: _node, className, children, ...props }) => {
            const raw = typeof children === "string" ? children : "";
            // Hanya kode inline satu baris; blok kode (punya bahasa / baris baru) dibiarkan.
            const download = !className && raw && !raw.includes("\n") ? fileHref?.(raw) : null;
            if (download)
              return (
                <a href={download} download className="file-link" title="Download file">
                  <code {...props}>{raw}</code>
                  <span aria-hidden> ↓</span>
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
