export interface SessionSummary {
  id: string;
  title: string;
  updated_at: string;
  created_at: string;
  count: number;
  messages: number;
  artifacts: number;
  preview: string;
}

export interface FileRecord {
  id: string;
  name: string;
  size: number;
  path: string;
  status: 'stored' | 'ok' | 'failed';
  kind: string;
  chars: number;
  locator: string;
  error: string;
  created_at: string;
}

export interface GateCheck {
  name: string;
  status: 'pass' | 'fail' | 'not_checked';
  detail: string;
}

export interface ArtifactRecord {
  id: string;
  name: string;
  kind: 'pptx' | 'docx' | 'xlsx' | 'chart' | string;
  version: number;
  path: string;
  size: number;
  sha256: string;
  created_at: string;
  job_id?: string;
  deliverable?: boolean;
  quality?: {
    deliverable?: boolean;
    mode?: 'grounded' | 'draft';
    status?: 'passed' | 'draft' | 'failed' | 'not_run';
    items?: Array<{
      id?: string;
      kind?: string;
      status?: string;
      deliverable?: boolean;
      gate_fails?: string[];
    }>;
  };
  quality_mode?: 'grounded' | 'draft';
  quality_status?: 'passed' | 'draft' | 'failed' | 'not_run';
  gate_fails?: string[];
  gate_not_checked?: string[];
  checks?: GateCheck[];
  stats?: Record<string, string | number>;
  changes_summary?: string;
  actual_pages?: number | null;
  constraints?: Record<string, unknown>;
  note?: string;
  parent?: string;
  source_name?: string;
}

export interface MessageBlock {
  id: string;
  type: 'text' | 'activity' | 'progress' | 'artifact';
  text?: string;
  label?: string;
  state?: 'running' | 'done' | 'failed';
  detail?: string;
  phase?: string;
  items_total?: number;
  items_done?: number;
  log?: string;
  artifact_id?: string;
  name?: string;
  kind?: string;
  version?: number;
}

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  text: string;
  files?: FileRecord[];
  blocks?: MessageBlock[];
  ts: string;
  status: 'done' | 'running' | 'queued' | 'unsent' | 'interrupted' | 'stopped';
  route?: {
    action?: string;
    kind?: string;
    reason?: string;
  };
}

export interface SessionDetail {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  messages: ChatMessage[];
  files: FileRecord[];
  artifacts: ArtifactRecord[];
  running?: boolean;
}

export interface ModelPreset {
  id: string;
  label: string;
  chat_api: string;
  chat_model: string;
}

export interface EngineSpec {
  key: string;
  label: string;
  device: string;
}

export interface HealthData {
  model: {
    ok: boolean;
    base: string;
    model: string;
    served: string[];
    ms: number;
    error?: string;
  };
  engines: EngineSpec[];
  default_engine: string;
  generator: string;
  libreoffice: boolean;
  kinds: string[];
  presets: ModelPreset[];
  deployment?: {
    host: string;
    port: number;
    mode: 'local' | 'remote';
  };
}

export interface SettingsData {
  settings: {
    chat_api?: string;
    chat_model?: string;
    generator?: string;
    engine_key?: string;
    assets_root?: string;
  };
  effective: {
    chat_api: string;
    chat_model: string;
    generator: string;
    engine_key: string;
  };
  engines: EngineSpec[];
  model: HealthData['model'];
  presets: ModelPreset[];
}

export interface ArtifactViewPayload {
  type: 'images' | 'html' | 'file' | 'unsupported';
  kind: string;
  count: number;
  pages?: string[];
  html?: string;
  url?: string;
  artifact?: ArtifactRecord;
}
