import { useEffect, useState } from 'react';
import { Check, Loader2, PlugZap, X } from 'lucide-react';
import { api } from '../api';
import type { EngineSpec, ModelPreset } from '../types';

interface SettingsModalProps {
  open: boolean;
  theme: 'light' | 'dark';
  onThemeChange: (theme: 'light' | 'dark') => void;
  onClose: () => void;
  onSaved: () => Promise<void>;
}

export function SettingsModal({ open, theme, onThemeChange, onClose, onSaved }: SettingsModalProps) {
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [chatApi, setChatApi] = useState('');
  const [chatModel, setChatModel] = useState('');
  const [generator, setGenerator] = useState('planner');
  const [engineKey, setEngineKey] = useState('');
  const [engines, setEngines] = useState<EngineSpec[]>([]);
  const [presets, setPresets] = useState<ModelPreset[]>([]);
  const [testResult, setTestResult] = useState<{
    ok: boolean;
    served: string[];
    ms: number;
    error?: string;
  } | null>(null);

  useEffect(() => {
    if (!open) return;
    setLoading(true);
    setTestResult(null);
    api
      .getSettings()
      .then((data) => {
        setChatApi(data.effective?.chat_api || '');
        setChatModel(data.effective?.chat_model || '');
        setGenerator(data.effective?.generator || 'planner');
        setEngineKey(data.effective?.engine_key || '');
        setEngines(data.engines || []);
        setPresets(data.presets || []);
      })
      .finally(() => setLoading(false));
  }, [open]);

  if (!open) return null;

  const handleTest = async () => {
    setTesting(true);
    try {
      const res = await api.testModel(chatApi);
      setTestResult(res);
      if (res.ok && res.served.length > 0 && !res.served.includes(chatModel)) {
        setChatModel(res.served[0]);
      }
    } catch (err) {
      setTestResult({
        ok: false,
        served: [],
        ms: 0,
        error: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setTesting(false);
    }
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      await api.saveSettings({
        chat_api: chatApi.trim(),
        chat_model: chatModel.trim(),
        generator,
        engine_key: engineKey,
      });
      await onSaved();
      onClose();
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4 backdrop-blur-[2px]"
      onClick={onClose}
    >
      <div
        className="locus-modal-pop flex max-h-[88vh] w-full max-w-[460px] flex-col overflow-hidden rounded-2xl border"
        style={{
          background: 'var(--bg-elev)',
          borderColor: 'var(--border)',
          boxShadow: 'var(--shadow-modal)',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <div
          className="flex h-12 shrink-0 items-center justify-between border-b px-5"
          style={{ borderColor: 'var(--border)' }}
        >
          <h2 className="text-[14.5px] font-semibold tracking-[-0.015em]" style={{ color: 'var(--ink)' }}>
            Locus 偏好设置
          </h2>
          <button
            type="button"
            onClick={onClose}
            className="flex h-7 w-7 items-center justify-center rounded-lg hover:bg-[var(--bg-hover)] cursor-pointer"
            aria-label="关闭设置"
          >
            <X className="h-4 w-4" strokeWidth={1.75} style={{ color: 'var(--ink-soft)' }} />
          </button>
        </div>

        <div className="flex-1 space-y-5 overflow-y-auto p-5">
          {loading ? (
            <div className="flex items-center justify-center py-8 text-[13px]" style={{ color: 'var(--ink-soft)' }}>
              <Loader2 className="mr-2 h-4 w-4 animate-spin" /> 读取配置…
            </div>
          ) : (
            <>
              {presets.length > 0 && (
                <div>
                  <label className="block text-[12px] font-medium" style={{ color: 'var(--ink-soft)' }}>
                    本机模型预设
                  </label>
                  <div className="mt-2 flex flex-col gap-1.5">
                    {presets.map((p) => {
                      const active = chatApi.trim() === p.chat_api && chatModel.trim() === p.chat_model;
                      return (
                        <button
                          key={p.id}
                          type="button"
                          onClick={() => {
                            setChatApi(p.chat_api);
                            setChatModel(p.chat_model);
                            setTestResult(null);
                          }}
                          className="flex items-center justify-between rounded-xl border px-3.5 py-2.5 text-left transition-colors hover:bg-[var(--bg-hover)] cursor-pointer"
                          style={{
                            background: active ? 'var(--brand-soft)' : 'var(--bg)',
                            borderColor: active ? 'var(--brand-border)' : 'var(--border)',
                            color: 'var(--ink)',
                          }}
                        >
                          <div className="min-w-0">
                            <div className="text-[13px] font-medium">{p.label}</div>
                            <div className="font-mono-num mt-0.5 truncate text-[11px]" style={{ color: 'var(--ink-muted)' }}>
                              {p.chat_api}
                            </div>
                          </div>
                          {active && <Check className="h-4 w-4 shrink-0" strokeWidth={2} style={{ color: 'var(--brand)' }} />}
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              <div className="space-y-3">
                <div>
                  <label className="block text-[12px] font-medium" style={{ color: 'var(--ink-soft)' }}>
                    OpenAI 兼容接口地址
                  </label>
                  <div className="mt-1.5 flex gap-2">
                    <input
                      value={chatApi}
                      onChange={(e) => setChatApi(e.target.value)}
                      placeholder="http://127.0.0.1:8818/v1"
                      className="font-mono-num h-9 flex-1 rounded-xl border px-3 text-[12.5px] outline-none focus:border-[var(--brand-border)]"
                      style={{
                        background: 'var(--bg)',
                        borderColor: 'var(--border)',
                        color: 'var(--ink)',
                      }}
                    />
                    <button
                      type="button"
                      onClick={handleTest}
                      disabled={testing}
                      className="inline-flex h-9 items-center gap-1.5 rounded-xl border px-3 text-[12.5px] font-medium transition-colors hover:bg-[var(--bg-hover)] cursor-pointer"
                      style={{
                        background: 'var(--bg)',
                        borderColor: 'var(--border)',
                        color: 'var(--ink)',
                      }}
                    >
                      {testing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <PlugZap className="h-3.5 w-3.5" />}
                      <span>测试</span>
                    </button>
                  </div>

                  {testResult && (
                    <div
                      className="mt-2 flex items-start gap-2 rounded-xl border px-3 py-2 text-[12px]"
                      style={{
                        background: 'var(--bg-subtle)',
                        borderColor: 'var(--border)',
                        color: 'var(--ink-soft)',
                      }}
                    >
                      <span
                        className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full"
                        style={{ background: testResult.ok ? 'var(--dot-ok)' : 'var(--dot-bad)' }}
                      />
                      <div className="min-w-0 flex-1">
                        {testResult.ok ? (
                          <div>
                            <span style={{ color: 'var(--ink)' }}>已连通</span>{' '}
                            <span className="font-mono-num">({testResult.ms} ms)</span>
                            {testResult.served.length > 0 && (
                              <div className="mt-1.5 flex flex-wrap gap-1.5">
                                {testResult.served.map((name) => (
                                  <button
                                    key={name}
                                    type="button"
                                    onClick={() => setChatModel(name)}
                                    className="font-mono-num rounded-md border px-2 py-0.5 text-[11px] hover:bg-[var(--bg-hover)] cursor-pointer"
                                    style={{
                                      borderColor: chatModel === name ? 'var(--brand)' : 'var(--border)',
                                      color: 'var(--ink)',
                                    }}
                                  >
                                    {name}
                                  </button>
                                ))}
                              </div>
                            )}
                          </div>
                        ) : (
                          <div>连接失败：{testResult.error || '服务不可达'}</div>
                        )}
                      </div>
                    </div>
                  )}
                </div>

                <div>
                  <label className="block text-[12px] font-medium" style={{ color: 'var(--ink-soft)' }}>
                    模型标识
                  </label>
                  <input
                    value={chatModel}
                    onChange={(e) => setChatModel(e.target.value)}
                    placeholder="minicpm5"
                    className="font-mono-num mt-1.5 h-9 w-full rounded-xl border px-3 text-[12.5px] outline-none focus:border-[var(--brand-border)]"
                    style={{
                      background: 'var(--bg)',
                      borderColor: 'var(--border)',
                      color: 'var(--ink)',
                    }}
                  />
                </div>
              </div>

              <div>
                <label className="block text-[12px] font-medium" style={{ color: 'var(--ink-soft)' }}>
                  办公生成方式
                </label>
                <div className="mt-1.5 grid grid-cols-2 gap-1 rounded-xl p-1" style={{ background: 'var(--bg-subtle)' }}>
                  {[
                    { id: 'planner', label: '常驻工作流（推荐）' },
                    { id: 'engine', label: '传统离线引擎' },
                  ].map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      onClick={() => setGenerator(opt.id)}
                      className="rounded-lg py-1.5 text-[12.5px] font-medium transition-all cursor-pointer"
                      style={{
                        background: generator === opt.id ? 'var(--bg-elev)' : 'transparent',
                        color: generator === opt.id ? 'var(--ink)' : 'var(--ink-soft)',
                        boxShadow: generator === opt.id ? 'var(--shadow-card)' : 'none',
                      }}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              </div>

              {generator === 'engine' && (
                <div>
                  <label className="block text-[12px] font-medium" style={{ color: 'var(--ink-soft)' }}>
                    传统引擎后端
                  </label>
                  <select
                    value={engineKey}
                    onChange={(e) => setEngineKey(e.target.value)}
                    className="mt-1.5 h-9 w-full rounded-xl border px-3 text-[12.5px] outline-none"
                    style={{
                      background: 'var(--bg)',
                      borderColor: 'var(--border)',
                      color: 'var(--ink)',
                    }}
                  >
                    <option value="">默认（按安装环境选择）</option>
                    {engines.map((e) => (
                      <option key={e.key} value={e.key}>
                        {e.label}
                      </option>
                    ))}
                  </select>
                </div>
              )}

              <div>
                <label className="block text-[12px] font-medium" style={{ color: 'var(--ink-soft)' }}>
                  外观主题
                </label>
                <div className="mt-1.5 grid grid-cols-2 gap-1 rounded-xl p-1" style={{ background: 'var(--bg-subtle)' }}>
                  {(['light', 'dark'] as const).map((mode) => (
                    <button
                      key={mode}
                      type="button"
                      onClick={() => onThemeChange(mode)}
                      className="rounded-lg py-1.5 text-[12.5px] font-medium transition-all cursor-pointer"
                      style={{
                        background: theme === mode ? 'var(--bg-elev)' : 'transparent',
                        color: theme === mode ? 'var(--ink)' : 'var(--ink-soft)',
                        boxShadow: theme === mode ? 'var(--shadow-card)' : 'none',
                      }}
                    >
                      {mode === 'light' ? '浅色' : '深色'}
                    </button>
                  ))}
                </div>
              </div>
            </>
          )}
        </div>

        <div
          className="flex items-center justify-end gap-2 border-t px-5 py-3"
          style={{ borderColor: 'var(--border)' }}
        >
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl border px-3.5 py-1.5 text-[12.5px] font-medium hover:bg-[var(--bg-hover)] cursor-pointer"
            style={{ borderColor: 'var(--border)', color: 'var(--ink-soft)' }}
          >
            取消
          </button>
          <button
            type="button"
            disabled={saving || loading}
            onClick={handleSave}
            className="inline-flex items-center gap-1.5 rounded-xl px-4 py-1.5 text-[12.5px] font-medium transition-opacity cursor-pointer hover:opacity-90 disabled:opacity-50"
            style={{ background: 'var(--brand)', color: '#ffffff' }}
          >
            {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            <span>保存</span>
          </button>
        </div>
      </div>
    </div>
  );
}
