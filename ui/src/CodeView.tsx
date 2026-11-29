import type { ComponentProps } from "react";
import {
  CodeBlock,
  CodeBlockActions,
  CodeBlockContent,
  CodeBlockCopyButton,
  CodeBlockHeader,
  CodeBlockLine,
  CodeBlockTitle,
} from "@/components/ui/code-block";
import { useHighlightedCode } from "@/hooks/use-highlighted-code";

type Props = {
  code: string;
  /** Bahasa untuk pewarnaan (python, json, bash, …). Bahasa yang tidak dikenal tampil polos. */
  language?: string;
  /** Judul di kepala blok. Tanpa judul, tombol copy muncul saat kursor di atas blok. */
  title?: string;
  size?: ComponentProps<typeof CodeBlock>["size"];
  variant?: ComponentProps<typeof CodeBlock>["variant"];
  /** Bungkus baris panjang (untuk teks/log), bukan geser ke samping. */
  wrap?: boolean;
  className?: string;
};

/** Blok kode dengan warna sintaks + tombol copy. */
export function CodeView({ code, language = "", title, size, variant, wrap, className }: Props) {
  const lines = useHighlightedCode(code, language);
  const copy = <CodeBlockCopyButton value={code} />;
  return (
    <CodeBlock size={size} variant={variant}>
      {title ? (
        <CodeBlockHeader>
          <CodeBlockTitle>{title}</CodeBlockTitle>
          <CodeBlockActions>{copy}</CodeBlockActions>
        </CodeBlockHeader>
      ) : (
        <CodeBlockActions>{copy}</CodeBlockActions>
      )}
      <CodeBlockContent wrap={wrap} className={className ?? "max-h-96"}>
        {lines.map((line, i) => (
          <CodeBlockLine key={i}>{line}</CodeBlockLine>
        ))}
      </CodeBlockContent>
    </CodeBlock>
  );
}
