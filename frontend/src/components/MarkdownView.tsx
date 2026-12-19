import { useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Check, Copy } from 'lucide-react';

function CodeBlock({ className, children }: { className?: string; children: React.ReactNode }) {
  const [copied, setCopied] = useState(false);
  const raw = String(children ?? '').replace(/\n$/, '');
  const lang = (className || '').replace('language-', '').trim();

  if (!className && !raw.includes('\n')) {
    return <code>{children}</code>;
  }

  return (
    <div
      className="my-2.5 overflow-hidden rounded-xl border"
      style={{ borderColor: 'var(--border)', background: 'var(--bg-side)' }}
    >
      <div
        className="flex items-center justify-between border-b px-3 py-1.5 text-[11.5px]"
        style={{ borderColor: 'var(--border)', color: 'var(--ink-soft)' }}
      >
        <span>{lang || 'text'}</span>
        <button
          type="button"
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(raw);
              setCopied(true);
              setTimeout(() => setCopied(false), 1500);
            } catch {
              /* ignore clipboard errors */
            }
          }}
          className="flex items-center gap-1 rounded px-1.5 py-0.5 hover:bg-black/5 cursor-pointer"
        >
          {copied ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
          <span>{copied ? '已复制' : '复制'}</span>
        </button>
      </div>
      <pre className="overflow-x-auto p-3 text-[13px] leading-relaxed">
        <code>{raw}</code>
      </pre>
    </div>
  );
}

export function MarkdownView({ text }: { text: string }) {
  return (
    <div className="bonsai-prose">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          code: ({ className, children }) => (
            <CodeBlock className={className}>{children}</CodeBlock>
          ),
          table: ({ children }) => (
            <div className="overflow-x-auto">
              <table>{children}</table>
            </div>
          ),
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
