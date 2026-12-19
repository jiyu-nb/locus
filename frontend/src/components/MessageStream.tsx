import { useState } from 'react';
import {
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  Download,
  FileSpreadsheet,
  FileText,
  Loader2,
  PieChart,
  Presentation,
  RotateCcw,
  X,
  XCircle,
} from 'lucide-react';
import type { ArtifactRecord, ChatMessage, FileRecord, MessageBlock } from '../types';
import { LocusMark } from './LocusMark';
import { MarkdownView } from './MarkdownView';

interface MessageStreamProps {
  sid: string;
  messages: ChatMessage[];
  artifacts: ArtifactRecord[];
  busy: boolean;
  activeArtifactId: string | null;
  onOpenPreview: (aid: string) => void;
  onCancelQueued: (mid: string) => void;
  onRegenerate: () => void;
}

function FileChip({ file }: { file: FileRecord }) {
  const bad = file.status === 'failed';
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[12px]"
      style={{
        background: 'var(--bg-subtle)',
        borderColor: 'var(--border)',
        color: bad ? 'var(--dot-bad)' : 'var(--ink-soft)',
      }}
      title={bad ? file.error : `${file.kind || '文件'} · ${file.chars} 字`}
    >
      <FileText className="h-3 w-3 shrink-0" strokeWidth={1.75} />
      <span className="max-w-[160px] truncate font-medium" style={{ color: 'var(--ink)' }}>
        {file.name}
      </span>
      <span className="font-mono-num text-[11px]">
        {file.status === 'ok' ? `${file.chars} 字` : bad ? file.error || '读取失败' : '解析中'}
      </span>
    </span>
  );
}

function qualityMeta(art?: ArtifactRecord) {
  if (!art) return null;
  const qStatus = art.quality_status || art.quality?.status;
  if (qStatus === 'passed' || art.quality?.deliverable === true || art.deliverable === true) {
    return { label: '质检通过', dot: 'var(--dot-ok)' };
  }
  const fails = art.gate_fails || [];
  if (
    qStatus === 'draft' ||
    art.quality_mode === 'draft' ||
    (fails.length === 1 && fails[0] === 'generated_content_unverified')
  ) {
    return { label: '模型草稿 · 待核对', dot: 'var(--dot-warn)' };
  }
  if (qStatus === 'failed' || art.quality?.deliverable === false) {
    return { label: '质检未通过', dot: 'var(--dot-bad)' };
  }
  return null;
}

function kindMeta(kind: string) {
  const k = kind.toLowerCase();
  if (k === 'pptx') return { ext: 'PPTX', Icon: Presentation, ink: 'var(--doc-pptx-ink)', bg: 'var(--doc-pptx-bg)' };
  if (k === 'docx') return { ext: 'DOCX', Icon: FileText, ink: 'var(--doc-docx-ink)', bg: 'var(--doc-docx-bg)' };
  if (k === 'xlsx') return { ext: 'XLSX', Icon: FileSpreadsheet, ink: 'var(--doc-xlsx-ink)', bg: 'var(--doc-xlsx-bg)' };
  return { ext: 'SVG', Icon: PieChart, ink: 'var(--doc-svg-ink)', bg: 'var(--doc-svg-bg)' };
}

function ArtifactCard({
  sid,
  block,
  artifact,
  active,
  onOpenPreview,
}: {
  sid: string;
  block: MessageBlock;
  artifact?: ArtifactRecord;
  active: boolean;
  onOpenPreview: (aid: string) => void;
}) {
  const aid = artifact?.id || block.artifact_id || '';
  const name = artifact?.name || block.name || '产物';
  const kind = (artifact?.kind || block.kind || '').toLowerCase();
  const version = artifact?.version || block.version || 1;
  const status = qualityMeta(artifact);
  const { ext, Icon, ink, bg } = kindMeta(kind);

  return (
    <div
      role="button"
      tabIndex={0}
      onClick={() => onOpenPreview(aid)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          onOpenPreview(aid);
        }
      }}
      className="group/card my-2 flex items-center gap-3 rounded-2xl border px-3.5 py-3 transition-all duration-150 hover:-translate-y-[1px] hover:border-[var(--border-strong)] cursor-pointer"
      style={{
        background: 'var(--bg-elev)',
        borderColor: active ? 'var(--brand)' : 'var(--border)',
        boxShadow: active ? '0 0 0 3px var(--brand-soft), var(--shadow-card)' : 'var(--shadow-card)',
      }}
    >
      <div
        className="flex h-10 w-10 shrink-0 flex-col items-center justify-center rounded-xl border"
        style={{
          background: bg,
          borderColor: 'var(--border)',
          color: ink,
        }}
      >
        <Icon className="h-4 w-4" strokeWidth={1.75} />
        <span className="font-mono-num mt-0.5 text-[8.5px] font-semibold leading-none tracking-wider opacity-85">
          {ext}
        </span>
      </div>

      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="truncate text-[13.5px] font-medium" style={{ color: 'var(--ink)' }}>
            {name}
          </span>
          <span
            className="font-mono-num rounded px-1.5 py-0.5 text-[11px]"
            style={{ background: 'var(--bg-subtle)', color: 'var(--ink-soft)' }}
          >
            v{version}
          </span>
          {status && (
            <span className="inline-flex items-center gap-1.5 text-[11.5px]" style={{ color: 'var(--ink-soft)' }}>
              <span className="h-1.5 w-1.5 rounded-full" style={{ background: status.dot }} />
              <span>{status.label}</span>
            </span>
          )}
        </div>
        <div className="mt-0.5 truncate text-[12px]" style={{ color: 'var(--ink-muted)' }}>
          {artifact?.changes_summary || artifact?.note || '点击打开右侧预览与质检详情'}
        </div>
      </div>

      <div className="flex shrink-0 items-center gap-1">
        <a
          href={`/api/sessions/${sid}/artifacts/${aid}/download`}
          download
          onClick={(e) => e.stopPropagation()}
          title="下载文件"
          aria-label="下载文件"
          className="flex h-8 w-8 items-center justify-center rounded-lg transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--ink)]"
          style={{ color: 'var(--ink-soft)' }}
        >
          <Download className="h-4 w-4" strokeWidth={1.75} />
        </a>
        <ChevronRight
          className="h-4 w-4 transition-transform duration-150 group-hover/card:translate-x-0.5"
          strokeWidth={1.75}
          style={{ color: 'var(--ink-muted)' }}
        />
      </div>
    </div>
  );
}

function ExecutionTrace({ blocks }: { blocks: MessageBlock[] }) {
  const [expanded, setExpanded] = useState(false);
  const [showLog, setShowLog] = useState(false);

  const activities = blocks.filter((b) => b.type === 'activity');
  const progress = [...blocks].reverse().find((b) => b.type === 'progress');
  const isRunning =
    activities.some((a) => a.state === 'running') || (progress && progress.phase !== '已完成');
  const hasFailed = activities.some(
    (a) => a.state === 'failed' || (a.detail || '').startsWith('未通过'),
  );

  const lastActivity = activities[activities.length - 1];
  const summaryText = isRunning
    ? `${lastActivity?.label || progress?.phase || '正在执行'}${lastActivity?.detail ? ` · ${lastActivity.detail}` : ''}`
    : lastActivity
      ? `${lastActivity.label}${lastActivity.detail ? ` · ${lastActivity.detail}` : ''}`
      : '执行完成';

  const total = progress?.items_total || 0;
  const done = progress?.items_done || 0;
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 24;

  return (
    <div className="my-1">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="inline-flex max-w-full items-center gap-2 rounded-lg py-1 pr-2 text-left text-[12px] transition-colors hover:text-[var(--ink)] cursor-pointer"
        style={{ color: 'var(--ink-soft)' }}
      >
        {isRunning ? (
          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" style={{ color: 'var(--brand)' }} />
        ) : hasFailed ? (
          <XCircle className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--dot-bad)' }} />
        ) : (
          <CheckCircle2 className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--dot-ok)' }} />
        )}
        <span className={`truncate font-medium ${isRunning ? 'locus-shimmer-text' : ''}`}>
          {summaryText}
        </span>
        {activities.length > 1 && (
          <span className="font-mono-num shrink-0 text-[11px]" style={{ color: 'var(--ink-muted)' }}>
            ({activities.length})
          </span>
        )}
        {expanded ? (
          <ChevronDown className="h-3 w-3 shrink-0" style={{ color: 'var(--ink-muted)' }} />
        ) : (
          <ChevronRight className="h-3 w-3 shrink-0" style={{ color: 'var(--ink-muted)' }} />
        )}
      </button>

      {isRunning && progress && progress.phase !== '已完成' && (
        <div className="mt-1 mb-1.5 flex items-center gap-2.5 pl-5.5">
          <div className="h-[2.5px] w-44 overflow-hidden rounded-full" style={{ background: 'var(--bg-subtle)' }}>
            <div
              className="locus-shimmer-bar h-full rounded-full transition-all duration-300"
              style={{ width: `${pct}%` }}
            />
          </div>
          {total > 0 && (
            <span className="font-mono-num text-[11px]" style={{ color: 'var(--ink-muted)' }}>
              {done}/{total}
            </span>
          )}
        </div>
      )}

      {expanded && (
        <div
          className="locus-msg-in mt-1 mb-2 ml-1.5 flex flex-col gap-1.5 border-l pl-3.5 text-[12px]"
          style={{ borderColor: 'var(--border)' }}
        >
          {activities.map((a) => (
            <div key={a.id} className="flex items-center gap-2" style={{ color: 'var(--ink-soft)' }}>
              <span
                className="h-1.5 w-1.5 shrink-0 rounded-full"
                style={{
                  background:
                    a.state === 'running'
                      ? 'var(--brand)'
                      : a.state === 'failed' || (a.detail || '').startsWith('未通过')
                        ? 'var(--dot-bad)'
                        : 'var(--dot-ok)',
                }}
              />
              <span className="font-medium" style={{ color: 'var(--ink)' }}>
                {a.label}
              </span>
              {a.detail && <span className="truncate">{a.detail}</span>}
            </div>
          ))}
          {progress?.log && (
            <div>
              <button
                type="button"
                onClick={() => setShowLog((v) => !v)}
                className="text-[11px] underline underline-offset-2 cursor-pointer"
                style={{ color: 'var(--ink-muted)' }}
              >
                {showLog ? '收起日志' : '查看日志'}
              </button>
              {showLog && (
                <pre
                  className="font-mono-num mt-1 max-h-36 overflow-auto rounded-lg border p-2 text-[11px] leading-relaxed"
                  style={{
                    background: 'var(--bg-side)',
                    borderColor: 'var(--border)',
                    color: 'var(--ink-soft)',
                  }}
                >
                  {progress.log}
                </pre>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

type Segment =
  | { kind: 'trace'; id: string; blocks: MessageBlock[] }
  | { kind: 'block'; block: MessageBlock };

function groupBlocks(blocks: MessageBlock[]): Segment[] {
  const segments: Segment[] = [];
  for (const b of blocks) {
    if (b.type === 'activity' || b.type === 'progress') {
      const prev = segments[segments.length - 1];
      if (prev && prev.kind === 'trace') {
        prev.blocks.push(b);
      } else {
        segments.push({ kind: 'trace', id: b.id, blocks: [b] });
      }
    } else {
      segments.push({ kind: 'block', block: b });
    }
  }
  return segments;
}

export function MessageStream({
  sid,
  messages,
  artifacts,
  busy,
  activeArtifactId,
  onOpenPreview,
  onCancelQueued,
  onRegenerate,
}: MessageStreamProps) {
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const artMap = new Map(artifacts.map((a) => [a.id, a]));
  const lastAssistantIdx = (() => {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      if (messages[i].role === 'assistant') return i;
    }
    return -1;
  })();

  return (
    <div className="mx-auto flex w-full max-w-[740px] flex-col gap-6 px-4 pt-6 pb-8">
      {messages.map((msg, idx) => {
        if (msg.role === 'user') {
          return (
            <div key={msg.id} data-mid={msg.id} className="locus-msg-in flex flex-col items-end gap-1.5">
              <div
                className="max-w-[82%] rounded-[18px] rounded-br-[5px] px-4 py-2.5 text-[14.5px] leading-relaxed whitespace-pre-wrap break-words"
                style={{ background: 'var(--bg-subtle)', color: 'var(--ink)' }}
              >
                {msg.text}
              </div>

              {msg.files && msg.files.length > 0 && (
                <div className="flex flex-wrap justify-end gap-1.5">
                  {msg.files.map((f) => (
                    <FileChip key={f.id} file={f} />
                  ))}
                </div>
              )}

              {msg.status === 'queued' && (
                <div className="flex items-center gap-2 text-[11.5px]" style={{ color: 'var(--ink-soft)' }}>
                  <span>排队中 · 本轮完成后执行</span>
                  <button
                    type="button"
                    onClick={() => onCancelQueued(msg.id)}
                    className="inline-flex items-center gap-0.5 rounded-md border px-1.5 py-0.5 hover:bg-[var(--bg-hover)] cursor-pointer"
                    style={{ borderColor: 'var(--border)', color: 'var(--ink-soft)' }}
                  >
                    <X className="h-3 w-3" /> 取消
                  </button>
                </div>
              )}

              {msg.status === 'unsent' && (
                <span className="text-[11.5px]" style={{ color: 'var(--dot-warn)' }}>
                  已中断 · 未执行
                </span>
              )}
            </div>
          );
        }

        const blocks = msg.blocks || [];
        const segments = groupBlocks(blocks);
        const fullText = blocks
          .filter((b) => b.type === 'text' && b.text)
          .map((b) => b.text)
          .join('\n\n');
        const isLastAssistant = idx === lastAssistantIdx;

        return (
          <div key={msg.id} data-mid={msg.id} className="locus-msg-in group flex flex-col gap-1.5">
            {msg.status === 'running' && blocks.length === 0 && (
              <div className="flex items-center gap-2 py-1 text-[13px]" style={{ color: 'var(--ink-soft)' }}>
                <span className="animate-pulse" style={{ color: 'var(--ink)' }}>
                  <LocusMark size={15} />
                </span>
                <span className="locus-shimmer-text font-medium">正在思考与整理…</span>
              </div>
            )}

            {segments.map((seg) => {
              if (seg.kind === 'trace') {
                return <ExecutionTrace key={seg.id} blocks={seg.blocks} />;
              }
              const block = seg.block;
              if (block.type === 'text') {
                return <MarkdownView key={block.id} text={block.text || ''} />;
              }
              if (block.type === 'artifact') {
                const art = block.artifact_id ? artMap.get(block.artifact_id) : undefined;
                return (
                  <ArtifactCard
                    key={block.id}
                    sid={sid}
                    block={block}
                    artifact={art}
                    active={Boolean(block.artifact_id && block.artifact_id === activeArtifactId)}
                    onOpenPreview={onOpenPreview}
                  />
                );
              }
              return null;
            })}

            {msg.status !== 'running' && (fullText || isLastAssistant) && (
              <div className="mt-1 flex items-center gap-1 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100">
                {fullText && (
                  <button
                    type="button"
                    onClick={async () => {
                      try {
                        await navigator.clipboard.writeText(fullText);
                        setCopiedId(msg.id);
                        setTimeout(() => setCopiedId(null), 1500);
                      } catch {
                        /* ignore */
                      }
                    }}
                    className="inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-[11.5px] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--ink)] cursor-pointer"
                    style={{ color: 'var(--ink-muted)' }}
                    title="复制"
                  >
                    {copiedId === msg.id ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                    <span>{copiedId === msg.id ? '已复制' : '复制'}</span>
                  </button>
                )}
                {isLastAssistant && !busy && (
                  <button
                    type="button"
                    onClick={onRegenerate}
                    className="inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-[11.5px] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--ink)] cursor-pointer"
                    style={{ color: 'var(--ink-muted)' }}
                    title="重新生成"
                  >
                    <RotateCcw className="h-3.5 w-3.5" />
                    <span>重试</span>
                  </button>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
