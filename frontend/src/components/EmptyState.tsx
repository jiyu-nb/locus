import { BarChart2, FileSearch, Presentation, Table2 } from 'lucide-react';
import { LocusMark } from './LocusMark';

const PROMPTS = [
  {
    icon: FileSearch,
    label: '读材料找风险',
    prompt: '请先读这份材料，找出三个最核心的风险，并标出每一条的依据位置。',
  },
  {
    icon: Presentation,
    label: '制作 6 页汇报 PPT',
    prompt: '帮我做一份 6 页的项目复盘汇报 PPT，结构清晰、重点突出。',
  },
  {
    icon: Table2,
    label: '整理 Excel 数据表',
    prompt: '把材料中的关键指标整理成 Excel 表格，保留原始数字，不要改动数值。',
  },
  {
    icon: BarChart2,
    label: '绘制数据柱状图',
    prompt: '把关键指标数据提取出来，画一张清晰的柱状图。',
  },
];

export function EmptyState() {
  return (
    <div className="locus-fade-up mx-auto flex w-full max-w-[680px] flex-col items-center px-4 pb-6 text-center">
      <div
        className="mb-4 flex h-12 w-12 items-center justify-center rounded-[15px] border"
        style={{
          background: 'var(--bg-elev)',
          borderColor: 'var(--border-strong)',
          color: 'var(--ink)',
          boxShadow: '0 6px 20px var(--brand-glow), var(--shadow-card)',
        }}
      >
        <LocusMark size={26} />
      </div>
      <h2
        className="text-[25px] font-semibold tracking-[-0.03em] sm:text-[28px]"
        style={{ color: 'var(--ink)' }}
      >
        本地办公，从一句指令开始
      </h2>
      <p className="mt-2 text-[12.5px] tracking-wide" style={{ color: 'var(--ink-muted)' }}>
        材料解析 · 问答核验 · PPT / Word / Excel / 图表 · 版本修订
      </p>
    </div>
  );
}

export function StarterChips({ onPickPrompt }: { onPickPrompt: (prompt: string) => void }) {
  return (
    <div className="locus-fade-up-d2 mx-auto mt-4 flex w-full max-w-[700px] flex-wrap items-center justify-center gap-2 px-4">
      {PROMPTS.map((item) => {
        const Icon = item.icon;
        return (
          <button
            key={item.label}
            type="button"
            onClick={() => onPickPrompt(item.prompt)}
            className="inline-flex items-center gap-1.5 rounded-full border px-3.5 py-1.5 text-[12.5px] transition-all duration-150 hover:-translate-y-[1px] hover:border-[var(--brand-border)] hover:bg-[var(--brand-soft)] hover:text-[var(--ink)] active:translate-y-0 cursor-pointer"
            style={{
              borderColor: 'var(--border)',
              color: 'var(--ink-soft)',
              background: 'var(--bg-elev)',
            }}
          >
            <Icon className="h-3.5 w-3.5 opacity-75" strokeWidth={1.75} style={{ color: 'var(--brand)' }} />
            <span>{item.label}</span>
          </button>
        );
      })}
    </div>
  );
}
