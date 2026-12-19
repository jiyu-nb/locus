import { useEffect, useRef, useState } from 'react';
import { ArrowUp, FileText, Loader2, Paperclip, Square, X } from 'lucide-react';
import type { HealthData } from '../types';

export interface PendingAttachment {
  localId: string;
  id?: string;
  name: string;
  status: 'uploading' | 'ok' | 'failed';
  chars?: number;
  error?: string;
}

interface ComposerProps {
  draft: string;
  onDraftChange: (value: string) => void;
  attachments: PendingAttachment[];
  onUploadFiles: (files: File[]) => void;
  onRemoveAttachment: (localId: string) => void;
  onSend: () => void;
  onStop: () => void;
  onOpenSettings: () => void;
  busy: boolean;
  sending: boolean;
  hint: string;
  health: HealthData | null;
  centered?: boolean;
}

export function Composer({
  draft,
  onDraftChange,
  attachments,
  onUploadFiles,
  onRemoveAttachment,
  onSend,
  onStop,
  onOpenSettings,
  busy,
  sending,
  hint,
  health,
  centered,
}: ComposerProps) {
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [dragging, setDragging] = useState(false);
  const composingRef = useRef(false);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  }, [draft]);

  const canSend = draft.trim().length > 0 && !sending;
  const modelOk = health?.model?.ok;
  const modelName = health?.model?.model || '未连接';
  const isLocal = health?.deployment?.mode !== 'remote';
  const footerNote = hint
    ? hint
    : busy
      ? '可继续输入，当前轮完成后按序处理'
      : isLocal
        ? '本机处理 · 支持 Word / PDF / PPT / Excel · Enter 发送'
        : `服务 ${health?.deployment?.host ?? ''}:${health?.deployment?.port ?? ''} · Enter 发送`;

  return (
    <div
      className={
        centered
          ? 'locus-fade-up-d1 mx-auto w-full max-w-[700px] px-4'
          : 'mx-auto w-full max-w-[740px] px-4 pt-2 pb-3'
      }
    >
      <form
        id="composer"
        onSubmit={(e) => {
          e.preventDefault();
          if (canSend) onSend();
        }}
        onDragEnter={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={(e) => {
          e.preventDefault();
          if (!e.currentTarget.contains(e.relatedTarget as Node)) setDragging(false);
        }}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          const files = Array.from(e.dataTransfer?.files || []);
          if (files.length > 0) onUploadFiles(files);
        }}
        className="relative rounded-[20px] border px-3.5 pt-3 pb-2.5 transition-all duration-150 focus-within:border-[var(--brand-border)] focus-within:shadow-[0_0_0_3px_var(--brand-soft),var(--shadow-composer)]"
        style={{
          background: 'var(--bg-elev)',
          borderColor: dragging ? 'var(--brand)' : 'var(--border-strong)',
          boxShadow: 'var(--shadow-composer)',
        }}
      >
        {dragging && (
          <div
            className="pointer-events-none absolute inset-1 z-10 flex items-center justify-center rounded-[16px] border border-dashed text-[13px] font-medium backdrop-blur-[3px]"
            style={{
              background: 'var(--glass)',
              borderColor: 'var(--brand)',
              color: 'var(--brand)',
            }}
          >
            松开即可添加参考材料
          </div>
        )}

        {attachments.length > 0 && (
          <div className="mb-2.5 flex flex-wrap gap-1.5">
            {attachments.map((att) => {
              const bad = att.status === 'failed';
              return (
                <span
                  key={att.localId}
                  className="inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[12px]"
                  style={{
                    background: 'var(--bg-subtle)',
                    borderColor: 'var(--border)',
                    color: bad ? 'var(--dot-bad)' : 'var(--ink-soft)',
                  }}
                  title={att.error || att.name}
                >
                  {att.status === 'uploading' ? (
                    <Loader2 className="h-3 w-3 animate-spin" style={{ color: 'var(--brand)' }} />
                  ) : (
                    <FileText className="h-3 w-3 shrink-0" strokeWidth={1.75} />
                  )}
                  <span className="max-w-[160px] truncate font-medium" style={{ color: 'var(--ink)' }}>
                    {att.name}
                  </span>
                  <span className="font-mono-num text-[11px]">
                    {att.status === 'ok'
                      ? `${att.chars} 字`
                      : att.status === 'failed'
                        ? att.error || '读取失败'
                        : '解析中'}
                  </span>
                  <button
                    type="button"
                    onClick={() => onRemoveAttachment(att.localId)}
                    className="rounded p-0.5 hover:bg-[var(--bg-hover)] cursor-pointer"
                    aria-label="移除附件"
                  >
                    <X className="h-3 w-3" />
                  </button>
                </span>
              );
            })}
          </div>
        )}

        <textarea
          id="input"
          ref={textareaRef}
          rows={centered ? 2 : 1}
          value={draft}
          onChange={(e) => onDraftChange(e.target.value)}
          onCompositionStart={() => {
            composingRef.current = true;
          }}
          onCompositionEnd={() => {
            composingRef.current = false;
          }}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !composingRef.current && !e.nativeEvent.isComposing) {
              e.preventDefault();
              if (canSend) onSend();
            }
          }}
          onPaste={(e) => {
            const files = Array.from(e.clipboardData?.files || []);
            if (files.length > 0) {
              e.preventDefault();
              onUploadFiles(files);
            }
          }}
          placeholder="输入问题，或拖入材料…"
          className="w-full resize-none border-0 bg-transparent text-[14.5px] leading-relaxed outline-none placeholder:text-[var(--ink-muted)]"
          style={{ color: 'var(--ink)', maxHeight: '180px' }}
        />

        <div className="mt-2 flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <input
              id="fileInput"
              ref={fileInputRef}
              type="file"
              multiple
              hidden
              onChange={(e) => {
                const files = Array.from(e.target.files || []);
                if (files.length > 0) onUploadFiles(files);
                e.target.value = '';
              }}
            />
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              className="flex h-7 w-7 items-center justify-center rounded-lg transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--ink)] cursor-pointer"
              style={{ color: 'var(--ink-soft)' }}
              title="上传文件"
              aria-label="上传文件"
            >
              <Paperclip className="h-4 w-4" strokeWidth={1.75} />
            </button>

            <button
              type="button"
              onClick={onOpenSettings}
              className="inline-flex h-7 items-center gap-1.5 rounded-lg px-2 text-[12px] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--ink)] cursor-pointer"
              style={{ color: 'var(--ink-soft)' }}
              title="切换模型或测试连接"
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${modelOk ? 'locus-pulse-dot' : ''}`}
                style={{ background: modelOk ? 'var(--dot-ok)' : 'var(--dot-bad)' }}
              />
              <span className="font-mono-num">{modelName}</span>
            </button>
          </div>

          <div className="flex items-center gap-1.5">
            {busy && (
              <button
                id="stop"
                type="button"
                onClick={onStop}
                className="inline-flex h-8 items-center gap-1.5 rounded-full border px-3 text-[12px] font-medium transition-colors hover:bg-[var(--bg-hover)] cursor-pointer"
                style={{
                  borderColor: 'var(--border-strong)',
                  color: 'var(--ink)',
                }}
              >
                <Square className="h-2.5 w-2.5 fill-current" />
                <span>停止</span>
              </button>
            )}
            <button
              id="send"
              type="submit"
              disabled={!canSend}
              aria-label="发送"
              className="inline-flex h-8 w-8 items-center justify-center rounded-full transition-all duration-150 cursor-pointer hover:scale-[1.04] hover:bg-[var(--brand)] hover:text-white active:scale-[0.95] disabled:cursor-not-allowed disabled:opacity-25 disabled:hover:scale-100"
              style={{
                background: 'var(--accent)',
                color: 'var(--accent-ink)',
              }}
            >
              {sending ? <Loader2 className="h-4 w-4 animate-spin" /> : <ArrowUp className="h-4 w-4" strokeWidth={2} />}
            </button>
          </div>
        </div>
      </form>

      <p className="mt-1.5 truncate text-center text-[11px]" style={{ color: 'var(--ink-muted)' }}>
        {footerNote}
      </p>
    </div>
  );
}
