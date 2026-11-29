import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

// HTML mentah dari model TIDAK dirender (react-markdown default), dan link
// `javascript:` dibuang oleh `urlTransform` bawaan. Link luar dibuka di tab baru.
export function Markdown({ text }: { text: string }) {
  return (
    <div className="markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ node: _node, ...props }) => <a {...props} target="_blank" rel="noopener noreferrer" />,
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
