import { useCallback, useEffect, useRef, useState } from 'react';
import { PanelLeft } from 'lucide-react';
import { api } from './api';
import { Composer, type PendingAttachment } from './components/Composer';
import { EmptyState, StarterChips } from './components/EmptyState';
import { InspectorPanel } from './components/InspectorPanel';
import { MessageStream } from './components/MessageStream';
import { SettingsModal } from './components/SettingsModal';
import { Sidebar } from './components/Sidebar';
import type {
  ArtifactRecord,
  ArtifactViewPayload,
  HealthData,
  SessionDetail,
  SessionSummary,
} from './types';

function draftKey(sid: string | null) {
  return `locus-draft:${sid || 'new'}`;
}

function sameFamily(a: ArtifactRecord, b: ArtifactRecord) {
  return a.kind === b.kind && (a.name === b.name || (a.source_name && a.source_name === b.source_name));
}

export function App() {
  const [theme, setTheme] = useState<'light' | 'dark'>(() => {
    const saved = localStorage.getItem('locus-theme') || localStorage.getItem('bonsai-theme');
    return saved === 'dark' ? 'dark' : 'light';
  });
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);

  const [health, setHealth] = useState<HealthData | null>(null);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [sid, setSid] = useState<string | null>(null);
  const [session, setSession] = useState<SessionDetail | null>(null);
  const [draft, setDraft] = useState<string>(
    () => localStorage.getItem(draftKey(null)) || localStorage.getItem('bonsai-draft:new') || '',
  );
  const [attachments, setAttachments] = useState<PendingAttachment[]>([]);
  const [sending, setSending] = useState(false);
  const [hint, setHint] = useState('');
  const [subStatus, setSubStatus] = useState('');

  const [previewAid, setPreviewAid] = useState<string | null>(null);
  const [previewData, setPreviewData] = useState<ArtifactViewPayload | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState('');

  const esRef = useRef<EventSource | null>(null);
  const sinceRef = useRef(0);
  const sidRef = useRef<string | null>(null);
  const streamRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('locus-theme', theme);
  }, [theme]);

  useEffect(() => {
    sidRef.current = sid;
  }, [sid]);

  const updateDraft = useCallback((val: string) => {
    setDraft(val);
    localStorage.setItem(draftKey(sidRef.current), val);
  }, []);

  const scrollBottom = useCallback((smooth = true) => {
    const node = streamRef.current;
    if (!node) return;
    requestAnimationFrame(() => {
      node.scrollTo({ top: node.scrollHeight, behavior: smooth ? 'smooth' : 'auto' });
    });
  }, []);

  const isNearBottom = () => {
    const node = streamRef.current;
    if (!node) return true;
    return node.scrollHeight - node.scrollTop - node.clientHeight < 140;
  };

  const refreshHealth = useCallback(async () => {
    try {
      const h = await api.health();
      setHealth(h);
    } catch {
      setHealth(null);
    }
  }, []);

  const refreshSessions = useCallback(async () => {
    try {
      const data = await api.listSessions();
      setSessions(data.sessions || []);
    } catch {
      /* ignore */
    }
  }, []);

  const closeStream = useCallback(() => {
    if (esRef.current) {
      esRef.current.close();
      esRef.current = null;
    }
  }, []);

  const connectStream = useCallback(
    (targetSid: string) => {
      closeStream();
      const source = new EventSource(`/api/events?sid=${encodeURIComponent(targetSid)}&since=${sinceRef.current}`);
      esRef.current = source;

      source.onmessage = (evt) => {
        let payload: Record<string, unknown>;
        try {
          payload = JSON.parse(evt.data);
        } catch {
          return;
        }
        if (payload.sid && payload.sid !== sidRef.current) return;
        sinceRef.current = Math.max(sinceRef.current, Number(payload.seq || 0));
        const shouldScroll = isNearBottom();

        const etype = payload.type;
        if (etype === 'job') {
          setSubStatus(payload.state === 'running' ? '正在执行…' : '');
          return;
        }
        if (etype === 'session_sync' || etype === 'done') {
          if (etype === 'done') setSubStatus('');
          const curSid = sidRef.current;
          if (curSid) {
            api
              .getSession(curSid)
              .then((res) => {
                if (sidRef.current !== curSid) return;
                setSession(res.session);
                refreshSessions();
                if (shouldScroll) scrollBottom(false);
              })
              .catch(() => {});
          }
          return;
        }

        setSession((prev) => {
          if (!prev) return prev;
          const msgs = [...(prev.messages || [])];
          if (etype === 'message') {
            const incoming = payload.message as SessionDetail['messages'][number];
            const idx = msgs.findIndex((m) => m.id === incoming.id);
            if (idx >= 0) msgs[idx] = incoming;
            else msgs.push(incoming);
            const running = msgs.some((m) => m.role === 'assistant' && m.status === 'running');
            return { ...prev, messages: msgs, running };
          }
          if (etype === 'message_fields') {
            const mid = String(payload.mid || '');
            const fields = (payload.fields || {}) as Record<string, unknown>;
            const idx = msgs.findIndex((m) => m.id === mid);
            if (idx >= 0) msgs[idx] = { ...msgs[idx], ...fields };
            return { ...prev, messages: msgs };
          }
          if (etype === 'block') {
            const mid = String(payload.mid || '');
            const block = payload.block as NonNullable<SessionDetail['messages'][number]['blocks']>[number];
            const idx = msgs.findIndex((m) => m.id === mid);
            if (idx >= 0) {
              const blocks = [...(msgs[idx].blocks || [])];
              if (!blocks.some((b) => b.id === block.id)) blocks.push(block);
              msgs[idx] = { ...msgs[idx], blocks };
            }
            return { ...prev, messages: msgs };
          }
          if (etype === 'patch') {
            const mid = String(payload.mid || '');
            const bid = String(payload.block_id || '');
            const fields = (payload.fields || {}) as Record<string, unknown>;
            const idx = msgs.findIndex((m) => m.id === mid);
            if (idx >= 0) {
              const blocks = (msgs[idx].blocks || []).map((b) => (b.id === bid ? { ...b, ...fields } : b));
              msgs[idx] = { ...msgs[idx], blocks };
            }
            return { ...prev, messages: msgs };
          }
          return prev;
        });

        if (shouldScroll) scrollBottom(false);
      };
    },
    [closeStream, refreshSessions, scrollBottom],
  );

  const openSession = useCallback(
    async (targetSid: string) => {
      closeStream();
      sinceRef.current = 0;
      setSid(targetSid);
      sidRef.current = targetSid;
      setPreviewAid(null);
      setPreviewData(null);
      setAttachments([]);
      setHint('');
      setSubStatus('');
      setDrawerOpen(false);
      window.location.hash = `s=${targetSid}`;
      setDraft(localStorage.getItem(draftKey(targetSid)) || '');

      const data = await api.getSession(targetSid);
      setSession(data.session);
      connectStream(targetSid);
      scrollBottom(false);
    },
    [closeStream, connectStream, scrollBottom],
  );

  const handleNewChat = useCallback(() => {
    closeStream();
    sinceRef.current = 0;
    setSid(null);
    sidRef.current = null;
    setSession(null);
    setAttachments([]);
    setPreviewAid(null);
    setPreviewData(null);
    setHint('');
    setSubStatus('');
    setDrawerOpen(false);
    window.history.replaceState(null, '', window.location.pathname);
    setDraft(localStorage.getItem(draftKey(null)) || '');
  }, [closeStream]);

  useEffect(() => {
    refreshHealth();
    refreshSessions();
    const match = window.location.hash.match(/^#s=(s-[0-9]{8}-[0-9]{6}-[0-9a-f]{4})$/);
    if (match) {
      openSession(match[1]).catch(() => {
        setSid(null);
        setSession(null);
      });
    }
    const onUnload = () => closeStream();
    window.addEventListener('beforeunload', onUnload);
    const timer = setInterval(refreshHealth, 45000);
    return () => {
      window.removeEventListener('beforeunload', onUnload);
      clearInterval(timer);
      closeStream();
    };
  }, [closeStream, openSession, refreshHealth, refreshSessions]);

  const ensureSession = async (): Promise<string> => {
    if (sidRef.current) return sidRef.current;
    const prevDraft = draft;
    const data = await api.createSession();
    const newSid = data.session.id;
    sinceRef.current = 0;
    setSid(newSid);
    sidRef.current = newSid;
    setSession(data.session);
    window.location.hash = `s=${newSid}`;
    localStorage.setItem(draftKey(newSid), prevDraft);
    localStorage.removeItem(draftKey(null));
    connectStream(newSid);
    return newSid;
  };

  const handleUploadFiles = async (files: File[]) => {
    if (!files.length) return;
    setHint('');
    const targetSid = await ensureSession();
    for (const file of files) {
      const localId = `tmp-${Math.random().toString(16).slice(2)}`;
      setAttachments((prev) => [...prev, { localId, name: file.name, status: 'uploading' }]);
      try {
        const rec = await api.uploadFile(targetSid, file);
        setAttachments((prev) =>
          prev.map((att) =>
            att.localId === localId
              ? {
                  localId,
                  id: rec.id,
                  name: rec.name,
                  status: rec.status === 'ok' ? 'ok' : 'failed',
                  chars: rec.chars,
                  error: rec.error,
                }
              : att,
          ),
        );
      } catch (err) {
        setAttachments((prev) =>
          prev.map((att) =>
            att.localId === localId
              ? {
                  localId,
                  name: file.name,
                  status: 'failed',
                  error: err instanceof Error ? err.message : '上传失败',
                }
              : att,
          ),
        );
      }
    }
    refreshSessions();
  };

  const handleSend = async () => {
    const text = draft.trim();
    if (!text || sending) return;
    setSending(true);
    setHint('');
    const okIds = attachments.filter((a) => a.status === 'ok' && a.id).map((a) => a.id as string);
    try {
      const targetSid = await ensureSession();
      const res = await api.sendMessage(targetSid, text, okIds);
      setSession(res.session);
      updateDraft('');
      setAttachments((prev) => prev.filter((a) => a.status !== 'ok'));
      scrollBottom(true);
      refreshSessions();
    } catch (err) {
      setHint(`发送失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setSending(false);
    }
  };

  const handleStop = async () => {
    if (!sidRef.current) return;
    try {
      await api.cancelTurn(sidRef.current);
      setHint('正在停止…');
    } catch (err) {
      setHint(`停止失败：${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const handleCancelQueued = async (mid: string) => {
    if (!sidRef.current) return;
    try {
      await api.cancelQueued(sidRef.current, mid);
      const res = await api.getSession(sidRef.current);
      setSession(res.session);
    } catch (err) {
      setHint(`取消失败：${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const handleRegenerate = async () => {
    if (!sidRef.current) return;
    try {
      const res = await api.regenerate(sidRef.current);
      setSession(res.session);
      scrollBottom(true);
    } catch (err) {
      setHint(`重试失败：${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const handleOpenPreview = async (aid: string) => {
    if (!sidRef.current) return;
    setPreviewAid(aid);
    setPreviewLoading(true);
    setPreviewError('');
    try {
      const res = await api.viewArtifact(sidRef.current, aid);
      setPreviewData(res);
      if (res.artifact) {
        setSession((prev) =>
          prev
            ? {
                ...prev,
                artifacts: prev.artifacts.map((a) => (a.id === res.artifact!.id ? res.artifact! : a)),
              }
            : prev,
        );
      }
    } catch (err) {
      setPreviewError(err instanceof Error ? err.message : '预览加载失败');
    } finally {
      setPreviewLoading(false);
    }
  };

  const messages = session?.messages || [];
  const artifacts = session?.artifacts || [];
  const busy = Boolean(session?.running || messages.some((m) => m.role === 'assistant' && m.status === 'running'));
  const hasMessages = messages.length > 0;
  const activeArtifact = previewAid ? artifacts.find((a) => a.id === previewAid) || previewData?.artifact || null : null;
  const artifactVersions = activeArtifact ? artifacts.filter((a) => sameFamily(a, activeArtifact)) : [];

  return (
    <div className="flex h-full w-full overflow-hidden" style={{ background: 'var(--bg)' }}>
      <Sidebar
        sessions={sessions}
        activeSid={sid}
        open={sidebarOpen}
        drawerOpen={drawerOpen}
        theme={theme}
        onToggleTheme={() => setTheme((t) => (t === 'light' ? 'dark' : 'light'))}
        onNewChat={handleNewChat}
        onSelectSession={openSession}
        onRenameSession={async (targetSid, title) => {
          await api.renameSession(targetSid, title);
          if (sid === targetSid) {
            setSession((prev) => (prev ? { ...prev, title } : prev));
          }
          refreshSessions();
        }}
        onDeleteSession={async (targetSid) => {
          await api.deleteSession(targetSid);
          if (sid === targetSid) handleNewChat();
          refreshSessions();
        }}
        onOpenSettings={() => setSettingsOpen(true)}
        onCloseDrawer={() => setDrawerOpen(false)}
      />

      <main className="relative flex min-w-0 flex-1 flex-col overflow-hidden">
        <header
          className="relative z-10 flex h-12 shrink-0 items-center justify-between gap-2 border-b px-3.5 backdrop-blur-md"
          style={{
            background: hasMessages ? 'var(--glass)' : 'transparent',
            borderColor: hasMessages ? 'var(--border)' : 'transparent',
          }}
        >
          <div className="flex min-w-0 items-center gap-2">
            <button
              id="menuBtn"
              type="button"
              onClick={() => {
                if (window.innerWidth < 1024) {
                  setDrawerOpen((d) => !d);
                } else {
                  setSidebarOpen((o) => !o);
                }
              }}
              className="flex h-7 w-7 items-center justify-center rounded-lg transition-colors hover:bg-[var(--bg-hover)] cursor-pointer"
              aria-label="切换侧栏"
            >
              <PanelLeft className="h-4 w-4" strokeWidth={1.75} style={{ color: 'var(--ink-soft)' }} />
            </button>
            {hasMessages && (
              <h1
                id="chatTitle"
                className="truncate text-[13.5px] font-medium tracking-[-0.01em]"
                style={{ color: 'var(--ink)' }}
              >
                {session?.title || '新对话'}
              </h1>
            )}
            {subStatus && (
              <span className="text-[12px]" style={{ color: 'var(--ink-muted)' }}>
                · {subStatus}
              </span>
            )}
          </div>
          <span
            className="hidden items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] sm:inline-flex"
            style={{
              borderColor: 'var(--border)',
              color: 'var(--ink-muted)',
              background: 'var(--bg-elev)',
            }}
          >
            <span className="h-1.5 w-1.5 rounded-full" style={{ background: 'var(--brand)' }} />
            <span>{health?.deployment?.mode === 'remote' ? '远端工作台' : '本机私有'}</span>
          </span>
        </header>

        {!hasMessages ? (
          <div className="locus-grid-bg flex flex-1 flex-col items-center justify-center overflow-y-auto pb-12">
            <EmptyState />
            <Composer
              centered
              draft={draft}
              onDraftChange={updateDraft}
              attachments={attachments}
              onUploadFiles={handleUploadFiles}
              onRemoveAttachment={(lid) => setAttachments((prev) => prev.filter((a) => a.localId !== lid))}
              onSend={handleSend}
              onStop={handleStop}
              onOpenSettings={() => setSettingsOpen(true)}
              busy={busy}
              sending={sending}
              hint={hint}
              health={health}
            />
            <StarterChips
              onPickPrompt={(prompt) => {
                updateDraft(prompt);
                document.getElementById('input')?.focus();
              }}
            />
          </div>
        ) : (
          <>
            <div ref={streamRef} id="stream" className="flex-1 overflow-y-auto">
              <MessageStream
                sid={sid || ''}
                messages={messages}
                artifacts={artifacts}
                busy={busy}
                activeArtifactId={previewAid}
                onOpenPreview={handleOpenPreview}
                onCancelQueued={handleCancelQueued}
                onRegenerate={handleRegenerate}
              />
            </div>
            <div className="shrink-0" style={{ background: 'var(--bg)' }}>
              <Composer
                draft={draft}
                onDraftChange={updateDraft}
                attachments={attachments}
                onUploadFiles={handleUploadFiles}
                onRemoveAttachment={(lid) => setAttachments((prev) => prev.filter((a) => a.localId !== lid))}
                onSend={handleSend}
                onStop={handleStop}
                onOpenSettings={() => setSettingsOpen(true)}
                busy={busy}
                sending={sending}
                hint={hint}
                health={health}
              />
            </div>
          </>
        )}
      </main>

      {sid && activeArtifact && (
        <InspectorPanel
          sid={sid}
          artifact={activeArtifact}
          versions={artifactVersions}
          view={previewData}
          loading={previewLoading}
          error={previewError}
          onSelectVersion={handleOpenPreview}
          onClose={() => {
            setPreviewAid(null);
            setPreviewData(null);
          }}
        />
      )}

      <SettingsModal
        open={settingsOpen}
        theme={theme}
        onThemeChange={setTheme}
        onClose={() => setSettingsOpen(false)}
        onSaved={async () => {
          await refreshHealth();
        }}
      />
    </div>
  );
}

export default App;
