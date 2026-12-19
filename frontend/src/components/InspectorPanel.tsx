import { useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  Download,
  HelpCircle,
  Loader2,
  X,
} from 'lucide-react';
import type { ArtifactRecord, ArtifactViewPayload, GateCheck } from '../types';

interface InspectorPanelProps {
  sid: string;
  artifact: ArtifactRecord;
  versions: ArtifactRecord[];
  view: ArtifactViewPayload | null;
  loading: boolean;
  error: string;
  onSelectVersion: (aid: string) => void;
  onClose: () => void;
}

const GATE_LABEL: Record<string, string> = {
  content_amount: '每页/每节内容充实度',
  repeated_slide: '页间/节间内容去重',
  outline_scaffold: '正文提纲标记清理',
  placeholder: '占位符/空模板检查',
  placeholder_text: '占位符/空模板检查',
  instruction_echo: '指令回声检查',
  template_residue: '模板残留检查',
  count_semantics: '请求页数一致性',
  render_readback: '排版渲染回读',
  provenance: '数字与材料溯源',
  arithmetic: '表格算术校验',
  total_section: '合计节结构检查',
  total_section_summary: '合计节结构检查',
  real_table: '真表格/真图形对象',
  chart_data_points: '图表数据点数检查',
  cross_artifact_consistency: '跨产物数字一致性',
};

function kindPillStyle(kind: string) {
  const k = kind.toLowerCase();
  if (k === 'pptx') return { label: 'PPTX', ink: 'var(--doc-pptx-ink)', bg: 'var(--doc-pptx-bg)' };
  if (k === 'docx') return { label: 'DOCX', ink: 'var(--doc-docx-ink)', bg: 'var(--doc-docx-bg)' };
  if (k === 'xlsx') return { label: 'XLSX', ink: 'var(--doc-xlsx-ink)', bg: 'var(--doc-xlsx-bg)' };
  return { label: 'SVG', ink: 'var(--doc-svg-ink)', bg: 'var(--doc-svg-bg)' };
}

function statBadges(art: ArtifactRecord): Array<{ label: string; value: string }> {
  const out: Array<{ label: string; value: string }> = [];
  const stats = art.stats || {};
  if (art.actual_pages || stats.pages) {
    out.push({ label: '实测页数', value: `${art.actual_pages || stats.pages} 页` });
  }
  if (stats.sections) {
    out.push({ label: '章节数', value: `${stats.sections} 节` });
  }
  if (stats.sheets) {
    out.push({ label: '工作表', value: `${stats.sheets} 张 · ${stats.rows || 0} 行` });
  }
  if (stats.chart_type) {
    const map: Record<string, string> = { bar: '柱状图', line: '折线图', pie: '饼图' };
    out.push({
      label: '图表形态',
      value: `${map[String(stats.chart_type)] || stats.chart_type} · ${stats.points || 0} 点`,
    });
  }
  if (art.sha256) {
    out.push({ label: 'SHA-256', value: art.sha256.slice(0, 12) });
  }
  return out;
}

function GateRow({ item }: { item: GateCheck }) {
  const label = GATE_LABEL[item.name] || item.name;
  const isPass = item.status === 'pass';
  const isFail = item.status === 'fail';

  return (
    <div className="border-b py-2.5 last:border-b-0" style={{ borderColor: 'var(--border)' }}>
      <div className="flex items-center gap-2 text-[12.5px]">
        {isPass ? (
          <CheckCircle2 className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--dot-ok)' }} />
        ) : isFail ? (
          <AlertCircle className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--dot-bad)' }} />
        ) : (
          <HelpCircle className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--ink-muted)' }} />
        )}
        <span className="flex-1 font-medium" style={{ color: 'var(--ink)' }}>
          {label}
        </span>
        <span
          className="text-[11px]"
          style={{
            color: isPass ? 'var(--ink-soft)' : isFail ? 'var(--dot-bad)' : 'var(--ink-muted)',
          }}
        >
          {isPass ? '通过' : isFail ? '未通过' : '未检查'}
        </span>
      </div>
      {item.detail && !isPass && (
        <p className="mt-1 pl-5.5 text-[11.5px] leading-relaxed" style={{ color: 'var(--ink-soft)' }}>
          {item.detail.replace(/\*\*/g, '')}
        </p>
      )}
    </div>
  );
}

export function InspectorPanel({
  sid,
  artifact,
  versions,
  view,
  loading,
  error,
  onSelectVersion,
  onClose,
}: InspectorPanelProps) {
  const [tab, setTab] = useState<'preview' | 'quality'>('preview');
  const sortedVersions = [...versions].sort((a, b) => a.version - b.version);

  const checks = artifact.checks || [];
  const failedChecks = checks.filter((c) => c.status === 'fail');
  const passedChecks = checks.filter((c) => c.status === 'pass');
  const skippedChecks = checks.filter((c) => c.status === 'not_checked');
  const orderedChecks = [...failedChecks, ...passedChecks, ...skippedChecks];

  const qStatus = artifact.quality_status || artifact.quality?.status;
  const isPass = qStatus === 'passed' || artifact.quality?.deliverable === true || artifact.deliverable === true;
  const isDraft =
    qStatus === 'draft' ||
    artifact.quality_mode === 'draft' ||
    ((artifact.gate_fails || []).length === 1 && artifact.gate_fails?.[0] === 'generated_content_unverified');
  const pill = kindPillStyle(artifact.kind);

  return (
    <section
      id="preview"
      className="locus-panel-in fixed inset-y-0 right-0 z-40 flex h-full w-full max-w-[480px] shrink-0 flex-col border-l xl:static xl:z-auto xl:w-[480px]"
      style={{
        background: 'var(--bg-side)',
        borderColor: 'var(--border)',
      }}
    >
      {/* Streamlined Frosted Header */}
      <header
        className="flex h-12 shrink-0 items-center justify-between gap-2 border-b px-3.5 backdrop-blur-md"
        style={{
          background: 'var(--glass)',
          borderColor: 'var(--border)',
        }}
      >
        <div className="flex min-w-0 items-center gap-2">
          <span
            className="font-mono-num shrink-0 rounded px-1.5 py-0.5 text-[10px] font-semibold"
            style={{ background: pill.bg, color: pill.ink }}
          >
            {pill.label}
          </span>
          <span className="truncate text-[13px] font-medium" style={{ color: 'var(--ink)' }}>
            {artifact.name}
          </span>
          {sortedVersions.length > 0 && (
            <select
              id="pvVersion"
              aria-label="选择版本"
              value={artifact.id}
              onChange={(e) => onSelectVersion(e.target.value)}
              className="font-mono-num shrink-0 rounded-md border px-1.5 py-0.5 text-[11.5px] outline-none cursor-pointer"
              style={{
                background: 'var(--bg-elev)',
                borderColor: 'var(--border)',
                color: 'var(--ink-soft)',
              }}
            >
              {sortedVersions.map((v) => (
                <option key={v.id} value={v.id}>
                  v{v.version}
                </option>
              ))}
            </select>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          <div
            className="flex items-center rounded-lg p-0.5"
            style={{ background: 'var(--bg-subtle)' }}
          >
            <button
              type="button"
              onClick={() => setTab('preview')}
              className="rounded-md px-2.5 py-1 text-[12px] font-medium transition-all cursor-pointer"
              style={{
                background: tab === 'preview' ? 'var(--bg-elev)' : 'transparent',
                color: tab === 'preview' ? 'var(--ink)' : 'var(--ink-soft)',
                boxShadow: tab === 'preview' ? 'var(--shadow-card)' : 'none',
              }}
            >
              预览
            </button>
            <button
              type="button"
              onClick={() => setTab('quality')}
              className="inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[12px] font-medium transition-all cursor-pointer"
              style={{
                background: tab === 'quality' ? 'var(--bg-elev)' : 'transparent',
                color: tab === 'quality' ? 'var(--ink)' : 'var(--ink-soft)',
                boxShadow: tab === 'quality' ? 'var(--shadow-card)' : 'none',
              }}
            >
              <span>质检</span>
              {failedChecks.length > 0 && (
                <span
                  className="font-mono-num inline-flex h-4 min-w-4 items-center justify-center rounded-full px-1 text-[10px] text-white"
                  style={{ background: 'var(--dot-bad)' }}
                >
                  {failedChecks.length}
                </span>
              )}
            </button>
          </div>

          <a
            id="pvDownload"
            href={`/api/sessions/${sid}/artifacts/${artifact.id}/download`}
            download
            title="下载文件"
            aria-label="下载文件"
            className="flex h-7 w-7 items-center justify-center rounded-lg hover:bg-[var(--bg-hover)]"
            style={{ color: 'var(--ink-soft)' }}
          >
            <Download className="h-3.5 w-3.5" strokeWidth={1.75} />
          </a>
          <button
            id="pvClose"
            type="button"
            onClick={onClose}
            className="flex h-7 w-7 items-center justify-center rounded-lg hover:bg-[var(--bg-hover)] cursor-pointer"
            aria-label="关闭预览"
          >
            <X className="h-4 w-4" strokeWidth={1.75} style={{ color: 'var(--ink-soft)' }} />
          </button>
        </div>
      </header>

      {/* Body */}
      <div className="flex-1 overflow-y-auto p-4">
        {tab === 'preview' ? (
          loading ? (
            <div className="flex h-48 items-center justify-center gap-2 text-[12.5px]" style={{ color: 'var(--ink-soft)' }}>
              <Loader2 className="h-4 w-4 animate-spin" style={{ color: 'var(--brand)' }} />
              <span className="locus-shimmer-text">正在渲染页面…</span>
            </div>
          ) : error ? (
            <div
              className="rounded-xl border p-4 text-[13px]"
              style={{ background: 'var(--bg-elev)', borderColor: 'var(--border)', color: 'var(--ink-soft)' }}
            >
              预览失败：{error}。仍可点击右上角下载原文件。
            </div>
          ) : !view || view.type === 'unsupported' ? (
            <div
              className="rounded-xl border p-4 text-[13px]"
              style={{ background: 'var(--bg-elev)', borderColor: 'var(--border)', color: 'var(--ink-soft)' }}
            >
              该格式暂不支持在线分页预览，请直接下载到本地打开。
            </div>
          ) : view.type === 'images' ? (
            <div className="flex flex-col gap-4">
              {(view.pages || []).map((url, idx) => (
                <div key={url} className="flex flex-col items-center gap-1.5">
                  <img
                    src={url}
                    alt={`第 ${idx + 1} 页`}
                    className="w-full rounded-xl border bg-white transition-shadow duration-150 hover:shadow-md"
                    style={{
                      borderColor: 'var(--border)',
                      boxShadow: '0 4px 16px rgba(0, 0, 0, 0.06)',
                    }}
                  />
                  <span className="font-mono-num text-[11px]" style={{ color: 'var(--ink-muted)' }}>
                    {String(idx + 1).padStart(2, '0')} / {String(view.count).padStart(2, '0')}
                  </span>
                </div>
              ))}
            </div>
          ) : view.type === 'html' ? (
            <iframe
              title="表格预览"
              srcDoc={view.html || ''}
              className="h-[calc(100vh-110px)] w-full rounded-xl border bg-white"
              style={{ borderColor: 'var(--border)', boxShadow: 'var(--shadow-card)' }}
            />
          ) : view.type === 'file' && ['png', 'jpg', 'jpeg', 'svg'].includes(view.kind) ? (
            <div
              className="flex items-center justify-center rounded-xl border bg-white p-4"
              style={{ borderColor: 'var(--border)', boxShadow: 'var(--shadow-card)' }}
            >
              <img src={view.url} alt={artifact.name} className="max-w-full rounded" />
            </div>
          ) : (
            <iframe
              title="文件预览"
              src={view.url}
              className="h-[calc(100vh-110px)] w-full rounded-xl border bg-white"
              style={{ borderColor: 'var(--border)' }}
            />
          )
        ) : (
          <div className="flex flex-col gap-4">
            <div
              className="rounded-2xl border p-4"
              style={{
                background: 'var(--bg-elev)',
                borderColor: 'var(--border)',
                boxShadow: 'var(--shadow-card)',
              }}
            >
              <div className="flex items-center gap-2">
                <span
                  className="h-2 w-2 rounded-full"
                  style={{
                    background: isPass ? 'var(--dot-ok)' : isDraft ? 'var(--dot-warn)' : 'var(--dot-bad)',
                  }}
                />
                <span className="text-[13.5px] font-semibold" style={{ color: 'var(--ink)' }}>
                  {isPass ? '质量检查通过' : isDraft ? '模型草稿 · 事实待核对' : '未通过全部质检项'}
                </span>
              </div>
              <p className="mt-1.5 text-[12px] leading-relaxed" style={{ color: 'var(--ink-soft)' }}>
                {isPass
                  ? '结构、排版与材料数值溯源检查均已通过。'
                  : isDraft
                    ? '由本地模型直接起草，结构和排版检查正常，但无原始材料可供核验数字。'
                    : `未通过项：${(artifact.gate_fails || []).map((k) => GATE_LABEL[k] || k).join('、') || '请查看下方明细'}`}
              </p>

              <div className="mt-3 border-t pt-3 text-[12px]" style={{ borderColor: 'var(--border)', color: 'var(--ink-soft)' }}>
                {artifact.changes_summary || artifact.note || '无附加版本说明'}
              </div>

              <div className="mt-3 grid grid-cols-2 gap-2">
                {statBadges(artifact).map((s) => (
                  <div
                    key={s.label}
                    className="rounded-xl px-3 py-2"
                    style={{ background: 'var(--bg-subtle)' }}
                  >
                    <div className="text-[10.5px]" style={{ color: 'var(--ink-muted)' }}>
                      {s.label}
                    </div>
                    <div className="font-mono-num mt-0.5 text-[12px] font-medium" style={{ color: 'var(--ink)' }}>
                      {s.value}
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div
              className="rounded-2xl border px-4 py-2"
              style={{
                background: 'var(--bg-elev)',
                borderColor: 'var(--border)',
                boxShadow: 'var(--shadow-card)',
              }}
            >
              <div
                className="border-b py-2 text-[11.5px] font-medium"
                style={{ borderColor: 'var(--border)', color: 'var(--ink-soft)' }}
              >
                门禁明细 ·{' '}
                <span className="font-mono-num">
                  {passedChecks.length} 通过 / {failedChecks.length} 未过 / {skippedChecks.length} 未检查
                </span>
              </div>
              {orderedChecks.length === 0 ? (
                <div className="py-4 text-[12.5px]" style={{ color: 'var(--ink-muted)' }}>
                  暂无检查明细
                </div>
              ) : (
                orderedChecks.map((item) => <GateRow key={item.name} item={item} />)
              )}
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
