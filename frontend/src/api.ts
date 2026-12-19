import type {
  ArtifactViewPayload,
  FileRecord,
  HealthData,
  SessionDetail,
  SessionSummary,
  SettingsData,
} from './types';

async function request<T>(url: string, options?: { method?: string; body?: unknown }): Promise<T> {
  const init: RequestInit = { method: options?.method ?? 'GET', headers: {} };
  if (options?.body !== undefined) {
    init.headers = { 'Content-Type': 'application/json' };
    init.body = JSON.stringify(options.body);
  }
  const resp = await fetch(url, init);
  const ct = resp.headers.get('Content-Type') || '';
  const data = ct.includes('json') ? await resp.json() : null;
  if (!resp.ok) {
    throw new Error((data && data.error) || `请求失败（${resp.status}）`);
  }
  return data as T;
}

export const api = {
  health: () => request<HealthData>('/api/health'),
  listSessions: () => request<{ sessions: SessionSummary[] }>('/api/sessions'),
  createSession: () => request<{ session: SessionDetail }>('/api/sessions', { method: 'POST' }),
  getSession: (sid: string) => request<{ session: SessionDetail }>(`/api/sessions/${sid}`),
  renameSession: (sid: string, title: string) =>
    request<{ session: SessionDetail }>(`/api/sessions/${sid}`, { method: 'PATCH', body: { title } }),
  deleteSession: (sid: string) => request<{ ok: boolean }>(`/api/sessions/${sid}`, { method: 'DELETE' }),

  uploadFile: async (sid: string, file: File): Promise<FileRecord> => {
    const resp = await fetch(`/api/sessions/${sid}/files?name=${encodeURIComponent(file.name)}`, {
      method: 'PUT',
      body: file,
    });
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data.error || '上传失败');
    }
    return data.file as FileRecord;
  },

  sendMessage: (sid: string, text: string, fileIds: string[]) =>
    request<{ message_id: string; queued: boolean; session: SessionDetail }>(
      `/api/sessions/${sid}/messages`,
      { method: 'POST', body: { text, file_ids: fileIds } },
    ),

  cancelTurn: (sid: string) =>
    request<{ ok: boolean }>(`/api/sessions/${sid}/messages/cancel`, { method: 'POST', body: {} }),

  cancelQueued: (sid: string, mid: string) =>
    request<{ ok: boolean }>(`/api/sessions/${sid}/messages/${mid}`, { method: 'DELETE' }),

  regenerate: (sid: string) =>
    request<{ message_id: string; session: SessionDetail }>(
      `/api/sessions/${sid}/messages/regenerate`,
      { method: 'POST', body: {} },
    ),

  viewArtifact: (sid: string, aid: string) =>
    request<ArtifactViewPayload>(`/api/sessions/${sid}/artifacts/${aid}/view`),

  getSettings: () => request<SettingsData>('/api/settings'),
  saveSettings: (payload: Record<string, string>) =>
    request<{ settings: SettingsData['settings']; model: HealthData['model'] }>('/api/settings', {
      method: 'POST',
      body: payload,
    }),
  testModel: (chatApi: string) =>
    request<{ ok: boolean; base: string; served: string[]; ms: number; error?: string }>(
      '/api/settings/test-model',
      { method: 'POST', body: { chat_api: chatApi } },
    ),
};
