import { useEffect, useRef, useState } from 'react';
import {
  Check,
  Moon,
  MoreHorizontal,
  Pencil,
  Search,
  Settings,
  SquarePen,
  Sun,
  Trash2,
  X,
} from 'lucide-react';
import type { SessionSummary } from '../types';
import { LocusMark } from './LocusMark';

interface SidebarProps {
  sessions: SessionSummary[];
  activeSid: string | null;
  open: boolean;
  drawerOpen: boolean;
  theme: 'light' | 'dark';
  onToggleTheme: () => void;
  onNewChat: () => void;
  onSelectSession: (sid: string) => void;
  onRenameSession: (sid: string, title: string) => Promise<void>;
  onDeleteSession: (sid: string) => Promise<void>;
  onOpenSettings: () => void;
  onCloseDrawer: () => void;
}

function dayGroup(iso: string): string {
  if (!iso) return '更早';
  const date = new Date(iso).getTime();
  const now = new Date();
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  if (date >= startToday) return '今天';
  if (date >= startToday - 86400000) return '昨天';
  return '更早';
}

export function Sidebar({
  sessions,
  activeSid,
  open,
  drawerOpen,
  theme,
  onToggleTheme,
  onNewChat,
  onSelectSession,
  onRenameSession,
  onDeleteSession,
  onOpenSettings,
  onCloseDrawer,
}: SidebarProps) {
  const [query, setQuery] = useState('');
  const [menuSid, setMenuSid] = useState<string | null>(null);
  const [editingSid, setEditingSid] = useState<string | null>(null);
  const [editingTitle, setEditingTitle] = useState('');
  const [confirmDelete, setConfirmDelete] = useState<SessionSummary | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setMenuSid(null);
      }
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, []);

  const kw = query.trim().toLowerCase();
  const filtered = sessions.filter(
    (s) =>
      !kw ||
      (s.title || '').toLowerCase().includes(kw) ||
      (s.preview || '').toLowerCase().includes(kw),
  );

  let lastGroup = '';

  return (
    <>
      {drawerOpen && (
        <div
          className="fixed inset-0 z-30 bg-black/25 backdrop-blur-[2px] lg:hidden"
          onClick={onCloseDrawer}
        />
      )}
      <aside
        className={[
          'fixed inset-y-0 left-0 z-40 flex h-full w-[248px] shrink-0 flex-col border-r transition-transform duration-200 lg:static lg:z-auto',
          drawerOpen ? 'translate-x-0' : '-translate-x-full lg:translate-x-0',
          !open ? 'lg:hidden' : '',
        ].join(' ')}
        style={{
          background: 'var(--bg-side)',
          borderColor: 'var(--border)',
        }}
      >
        {/* Top brand bar */}
        <div className="flex h-12 shrink-0 items-center justify-between px-3">
          <button
            type="button"
            onClick={onNewChat}
            className="flex items-center gap-2 rounded-lg px-1.5 py-1 transition-colors hover:bg-[var(--bg-hover)] cursor-pointer"
            style={{ color: 'var(--ink)' }}
            title="回到起始页"
          >
            <LocusMark size={19} />
            <span className="text-[14.5px] font-semibold tracking-[-0.025em]">Locus</span>
          </button>
          <div className="flex items-center gap-0.5">
            <button
              id="newChat"
              type="button"
              onClick={onNewChat}
              className="flex h-7 w-7 items-center justify-center rounded-lg transition-all hover:bg-[var(--bg-hover)] hover:text-[var(--ink)] active:scale-95 cursor-pointer"
              style={{ color: 'var(--ink-soft)' }}
              title="新对话"
              aria-label="新对话"
            >
              <SquarePen className="h-4 w-4" strokeWidth={1.75} />
            </button>
            <button
              type="button"
              onClick={onCloseDrawer}
              className="flex h-7 w-7 items-center justify-center rounded-lg hover:bg-[var(--bg-hover)] lg:hidden cursor-pointer"
              style={{ color: 'var(--ink-soft)' }}
              aria-label="关闭侧栏"
            >
              <X className="h-4 w-4" strokeWidth={1.75} />
            </button>
          </div>
        </div>

        {/* Recessed search */}
        <div className="px-3 pb-2">
          <div className="relative">
            <Search
              className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2"
              strokeWidth={1.75}
              style={{ color: 'var(--ink-muted)' }}
            />
            <input
              id="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索对话"
              className="h-8 w-full rounded-lg border border-transparent pr-7 pl-8 text-[12.5px] outline-none transition-colors focus:border-[var(--brand-border)]"
              style={{
                background: 'var(--bg-subtle)',
                color: 'var(--ink)',
              }}
            />
            {query && (
              <button
                type="button"
                onClick={() => setQuery('')}
                className="absolute top-1/2 right-2 -translate-y-1/2 cursor-pointer"
                aria-label="清空搜索"
              >
                <X className="h-3.5 w-3.5" style={{ color: 'var(--ink-muted)' }} />
              </button>
            )}
          </div>
        </div>

        {/* History list */}
        <nav aria-label="历史对话" className="flex-1 overflow-y-auto px-2 pb-3">
          {filtered.length === 0 ? (
            <div className="px-3 py-10 text-center text-[12px]" style={{ color: 'var(--ink-muted)' }}>
              {kw ? '无匹配对话' : '暂无历史记录'}
            </div>
          ) : (
            filtered.map((item) => {
              const g = dayGroup(item.updated_at);
              const showGroup = g !== lastGroup;
              lastGroup = g;
              const isActive = item.id === activeSid;
              const isEditing = editingSid === item.id;

              return (
                <div key={item.id}>
                  {showGroup && (
                    <div
                      className="px-2.5 pt-3.5 pb-1 text-[11px] font-medium tracking-wider"
                      style={{ color: 'var(--ink-muted)' }}
                    >
                      {g}
                    </div>
                  )}
                  <div
                    className="group relative flex h-8 items-center gap-1.5 rounded-lg pr-2 pl-3 text-[13px] transition-colors cursor-pointer hover:bg-[var(--bg-hover)]"
                    style={{
                      background: isActive ? 'var(--bg-active)' : undefined,
                      color: isActive ? 'var(--ink)' : 'var(--ink-soft)',
                    }}
                    onClick={() => {
                      if (!isEditing) onSelectSession(item.id);
                    }}
                  >
                    {isActive && (
                      <span
                        className="absolute top-1.5 bottom-1.5 left-1 w-[2.5px] rounded-full"
                        style={{ background: 'var(--brand)' }}
                      />
                    )}
                    {isEditing ? (
                      <form
                        className="flex flex-1 items-center gap-1"
                        onSubmit={async (e) => {
                          e.preventDefault();
                          const next = editingTitle.trim();
                          setEditingSid(null);
                          if (next && next !== item.title) {
                            await onRenameSession(item.id, next);
                          }
                        }}
                        onClick={(e) => e.stopPropagation()}
                      >
                        <input
                          autoFocus
                          value={editingTitle}
                          onChange={(e) => setEditingTitle(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Escape') setEditingSid(null);
                          }}
                          className="w-full rounded border px-1.5 py-0.5 text-[12.5px] outline-none"
                          style={{
                            background: 'var(--bg-elev)',
                            borderColor: 'var(--brand-border)',
                            color: 'var(--ink)',
                          }}
                        />
                        <button type="submit" className="p-0.5 cursor-pointer" title="保存">
                          <Check className="h-3.5 w-3.5" style={{ color: 'var(--brand)' }} />
                        </button>
                      </form>
                    ) : (
                      <>
                        <span className={`flex-1 truncate ${isActive ? 'font-medium' : ''}`}>
                          {item.title || '新对话'}
                        </span>
                        {item.artifacts > 0 && (
                          <span
                            className="font-mono-num shrink-0 text-[11px]"
                            style={{ color: isActive ? 'var(--ink-soft)' : 'var(--ink-muted)' }}
                          >
                            {item.artifacts}
                          </span>
                        )}
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setMenuSid(menuSid === item.id ? null : item.id);
                          }}
                          className="shrink-0 rounded p-0.5 opacity-0 transition-opacity group-hover:opacity-100 focus:opacity-100 hover:bg-[var(--bg-hover)] cursor-pointer"
                          aria-label="会话操作"
                        >
                          <MoreHorizontal className="h-3.5 w-3.5" style={{ color: 'var(--ink-soft)' }} />
                        </button>
                      </>
                    )}

                    {menuSid === item.id && (
                      <div
                        ref={menuRef}
                        onClick={(e) => e.stopPropagation()}
                        className="locus-modal-pop absolute top-8 right-1 z-50 w-32 rounded-xl border p-1"
                        style={{
                          background: 'var(--bg-elev)',
                          borderColor: 'var(--border)',
                          boxShadow: 'var(--shadow-modal)',
                        }}
                      >
                        <button
                          type="button"
                          className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-[12.5px] hover:bg-[var(--bg-hover)] cursor-pointer"
                          style={{ color: 'var(--ink)' }}
                          onClick={() => {
                            setMenuSid(null);
                            setEditingSid(item.id);
                            setEditingTitle(item.title || '');
                          }}
                        >
                          <Pencil className="h-3.5 w-3.5" strokeWidth={1.75} /> 重命名
                        </button>
                        <button
                          type="button"
                          className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-[12.5px] hover:bg-[var(--bg-hover)] cursor-pointer"
                          style={{ color: 'var(--dot-bad)' }}
                          onClick={() => {
                            setMenuSid(null);
                            setConfirmDelete(item);
                          }}
                        >
                          <Trash2 className="h-3.5 w-3.5" strokeWidth={1.75} /> 删除
                        </button>
                      </div>
                    )}
                  </div>
                </div>
              );
            })
          )}
        </nav>

        {/* Minimal footer */}
        <div
          className="flex h-11 shrink-0 items-center justify-between border-t px-3"
          style={{ borderColor: 'var(--border)' }}
        >
          <button
            id="settingsBtn"
            type="button"
            onClick={onOpenSettings}
            className="flex items-center gap-1.5 rounded-lg px-2 py-1 text-[12.5px] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--ink)] cursor-pointer"
            style={{ color: 'var(--ink-soft)' }}
          >
            <Settings className="h-3.5 w-3.5" strokeWidth={1.75} />
            <span>设置</span>
          </button>
          <button
            type="button"
            onClick={onToggleTheme}
            className="flex h-7 w-7 items-center justify-center rounded-lg transition-all hover:bg-[var(--bg-hover)] hover:text-[var(--ink)] active:scale-95 cursor-pointer"
            style={{ color: 'var(--ink-soft)' }}
            title={theme === 'light' ? '切换深色' : '切换浅色'}
            aria-label="切换主题"
          >
            {theme === 'light' ? (
              <Moon className="h-3.5 w-3.5" strokeWidth={1.75} />
            ) : (
              <Sun className="h-3.5 w-3.5" strokeWidth={1.75} />
            )}
          </button>
        </div>
      </aside>

      {/* Delete confirmation modal */}
      {confirmDelete && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4 backdrop-blur-[2px]"
          onClick={() => setConfirmDelete(null)}
        >
          <div
            className="locus-modal-pop w-full max-w-[360px] rounded-2xl border p-5"
            style={{
              background: 'var(--bg-elev)',
              borderColor: 'var(--border)',
              boxShadow: 'var(--shadow-modal)',
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <h3 className="text-[15px] font-semibold tracking-[-0.015em]" style={{ color: 'var(--ink)' }}>
              删除对话
            </h3>
            <p className="mt-1.5 text-[13px] leading-relaxed" style={{ color: 'var(--ink-soft)' }}>
              确定删除「{confirmDelete.title || '新对话'}」？相关附件与生成文件将一并移除。
            </p>
            <div className="mt-4 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setConfirmDelete(null)}
                className="rounded-lg border px-3 py-1.5 text-[12.5px] font-medium hover:bg-[var(--bg-hover)] cursor-pointer"
                style={{ borderColor: 'var(--border)', color: 'var(--ink)' }}
              >
                取消
              </button>
              <button
                type="button"
                onClick={async () => {
                  const target = confirmDelete;
                  setConfirmDelete(null);
                  await onDeleteSession(target.id);
                }}
                className="rounded-lg px-3 py-1.5 text-[12.5px] font-medium text-white cursor-pointer"
                style={{ background: 'var(--dot-bad)' }}
              >
                删除
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
