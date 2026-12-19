/* Bonsai Office · Agent 控制台前端（无构建、无外部依赖） */
(() => {
  'use strict';

  const stage = document.getElementById('stage');
  const modal = document.getElementById('modal');
  const modalTitle = document.getElementById('modal-title');
  const modalSub = document.getElementById('modal-sub');
  const modalBody = document.getElementById('modal-body');
  const modalDownload = document.getElementById('modal-download');
  const toasts = document.getElementById('toasts');

  const STATUS = {
    created: { label: '待开始', cls: 'created' },
    queued: { label: '排队中', cls: 'queued' },
    running: { label: '生成中', cls: 'running' },
    delivered: { label: '已交付', cls: 'delivered' },
    rejected: { label: '未通过门禁', cls: 'rejected' },
    input_error: { label: '输入有误', cls: 'input_error' },
    runtime_error: { label: '运行失败', cls: 'runtime_error' },
    cancelled: { label: '已取消', cls: 'cancelled' },
    // 进程被掐断：我们不知道它跑到哪了 ⇒ 不叫「运行失败」，也不叫「已交付」
    interrupted: { label: '已中断', cls: 'interrupted' },
  };
  const KIND = { docx: 'Word', pptx: 'PPT', xlsx: 'Excel', chart: '图表', file: '文件', svg: '图表' };
  const FALLBACK_SAMPLES = [
    {
      key: '',
      label: '季度总结 Word',
      hint: '材料 → 分节报告 + 数字溯源',
      request: '根据这份材料写一份季度工作总结 Word，分四节，最后一节做合计，数字要能溯源到材料。',
      materials: [],
    },
    {
      key: '',
      label: '经营汇报 PPT',
      hint: '材料 → 汇报演示 + 详细要点',
      request: '把这份材料做成汇报演示，最后一页加一页合计，把各季度数字放表格里。',
      materials: [],
    },
    {
      key: '',
      label: '季度对比图',
      hint: 'CSV → 柱状对比图',
      request: '把材料里的各季度营业收入做成一张柱状对比图，纵轴用万元。',
      materials: [],
    },
  ];

  const state = {
    health: null,
    labels: {},
    samples: [],
    jobs: [],
    job: null,
    detail: null,
    report: null,
    artifacts: [],
    logLines: [],
    phases: new Set(),
    //: 真实失败发生在哪个步骤（`generate`/`plan`/…）。一旦确定就不再被后续
    //: 日志改写 —— 失败归因必须稳定，否则用户看到的红叉会随日志抖动。
    failedPhase: '',
    planItems: [],
    itemStatus: {},
    lastSeq: 0,
    es: null,
    pollTimer: null,
    files: [],
    types: new Set(),
    startedAt: null,
    tickTimer: null,
  };

  /* ---------------------------------------------------------------- 工具 */
  // 检查项的人话词条（/api/checks）。未登记的检查项如实显示机器标识 ——
  // 不编造解释：让用户读到一句错话，比读到 content_amount 更糟。
  function checkLabel(id) {
    const entry = state.labels[id];
    if (!entry) return { label: id || '检查项', what: '', how: '' };
    return entry;
  }

  const esc = (value) => String(value == null ? '' : value).replace(/[&<>"']/g, (ch) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
  ));
  const fmtBytes = (bytes) => {
    const n = Number(bytes || 0);
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / 1024 / 1024).toFixed(1)} MB`;
  };
  const parseDate = (iso) => {
    if (!iso) return null;
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? null : d;
  };
  const fmtDate = (iso) => {
    const d = parseDate(iso);
    if (!d) return '';
    const now = new Date();
    const sameDay = d.toDateString() === now.toDateString();
    const hh = String(d.getHours()).padStart(2, '0');
    const mm = String(d.getMinutes()).padStart(2, '0');
    return sameDay ? `${hh}:${mm}` : `${d.getMonth() + 1}/${d.getDate()} ${hh}:${mm}`;
  };
  const fmtDuration = (seconds) => {
    const s = Number(seconds || 0);
    if (!s) return '—';
    if (s < 60) return `${s.toFixed(0)} 秒`;
    const m = Math.floor(s / 60);
    const rest = Math.round(s % 60);
    return `${m} 分 ${rest} 秒`;
  };
  const el = (id) => document.getElementById(id);

  function toast(message, kind = '') {
    const node = document.createElement('div');
    node.className = `toast ${kind}`;
    node.textContent = message;
    toasts.appendChild(node);
    setTimeout(() => node.remove(), 4200);
  }

  async function requestJSON(path, options = {}) {
    const response = await fetch(path, options);
    let payload = null;
    try { payload = await response.json(); } catch (error) { payload = null; }
    if (!response.ok) {
      const message = (payload && payload.error) || `请求失败（HTTP ${response.status}）`;
      throw new Error(message);
    }
    return payload;
  }
  const api = {
    get: (path) => requestJSON(path),
    post: (path, body) => requestJSON(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    }),
    del: (path) => requestJSON(path, { method: 'DELETE' }),
    putRaw: async (path, blob) => {
      const response = await fetch(path, { method: 'PUT', body: blob });
      const payload = await response.json().catch(() => null);
      if (!response.ok) throw new Error((payload && payload.error) || `上传失败（HTTP ${response.status}）`);
      return payload;
    },
  };

  /* ---------------------------------------------------------------- 路由 */
  function currentJobId() {
    const hash = location.hash || '';
    const match = hash.match(/^#\/job\/([A-Za-z0-9._-]+)$/);
    return match ? match[1] : null;
  }
  window.addEventListener('hashchange', () => { route(); });

  function go(hash) {
    if (location.hash === hash) route();
    else location.hash = hash;
  }
  async function route() {
    stopLive();
    const id = currentJobId();
    if (id) await renderJob(id);
    else renderNew();
  }

  /* ---------------------------------------------------------------- 侧栏 */
  function renderJobList() {
    const list = el('job-list');
    if (!state.jobs.length) {
      list.innerHTML = '<div class="job-meta" style="padding:8px 10px">还没有任务</div>';
      return;
    }
    const activeId = currentJobId();
    list.innerHTML = state.jobs.map((job) => {
      const status = STATUS[job.status] || STATUS.created;
      return `
        <button class="job-item ${job.id === activeId ? 'active' : ''}" data-id="${esc(job.id)}">
          <span class="job-dot ${esc(job.status)}"></span>
          <span>
            <span class="job-title">${esc(job.title || job.request || '未命名任务')}</span>
            <span class="job-meta">${esc(status.label)} · ${esc(fmtDate(job.created_at))}</span>
          </span>
        </button>`;
    }).join('');
    list.querySelectorAll('.job-item').forEach((node) => {
      node.addEventListener('click', () => go(`#/job/${node.dataset.id}`));
    });
  }

  async function refreshJobs() {
    try {
      const payload = await api.get('/api/jobs');
      state.jobs = payload.jobs || [];
      renderJobList();
    } catch (error) {
      /* 侧栏失败不阻塞主流程 */
    }
  }

  function updateEngineLine() {
    const line = el('engine-line');
    if (!line) return;
    if (!state.health) { line.textContent = '运行环境未知'; return; }
    const gpu = state.health.gpu ? state.health.gpu.split(',')[0] : '无 GPU（CPU 模式）';
    line.innerHTML = `v${esc(state.health.version)} · ${esc(gpu)}`;
  }

  /* 运行环境提示：GPU 被别的任务占着时，先说清楚会慢，别让用户以为程序坏了 */
  function envNotice() {
    const health = state.health || {};
    const util = health.gpu_util;
    if (health.busy) {
      return `<div class="notice warn"><b>有一个任务正在生成</b>本次会排在它后面，不会并行抢显存。</div>`;
    }
    if (typeof util === 'number' && util >= 60) {
      return `<div class="notice warn"><b>GPU 正被其他任务占用（${util}%）</b>现在提交会明显变慢，可以等它跑完再提交。</div>`;
    }
    if (health.libreoffice === false) {
      return `<div class="notice"><b>本机没有 LibreOffice</b>docx/pptx 不能转图片预览，但产物照常生成、可下载。</div>`;
    }
    return '';
  }

  /* ---------------------------------------------------------------- 新任务 */
  function renderNew() {
    const health = state.health || {};
    const engineOptions = (health.engines || [
      { key: '', label: '自动（推荐）', available: true },
      { key: 'minicpm5-2b-q4km-cuda', label: 'CUDA（NVIDIA GPU）', available: Boolean(health.gpu) },
      { key: 'minicpm5-2b-q4km-cpu', label: 'CPU（兼容模式）', available: true },
    ]);
    const preferred = engineOptions.find((item) => item.recommended && item.available)
      || engineOptions.find((item) => item.available && item.key)
      || engineOptions[0];
    stage.innerHTML = `
      <div class="view">
        <section class="hero">
          <div class="hero-kicker">Local Office Agent</div>
          <h1>把一句话，变成<em>能直接交付</em>的文档。</h1>
          <p>Word / PPT / Excel / 图表 · 本地模型离线运行 · 每一份产物都附质量报告，不合格会明确告诉你为什么。</p>
        </section>

        <section class="composer">
          <textarea id="request" placeholder="例：把材料整理成一份 8 页的项目汇报 PPT，要有结论页和数据表。"></textarea>

          <div class="dropzone" id="dropzone">
            <span class="dz-icon">📎</span>
            <div>
              <strong>拖入材料</strong> 或点击选择文件
              <small>（txt / md / csv / json / 文档；可多选，也可整目录）</small>
            </div>
            <input type="file" id="file-input" multiple>
            <input type="file" id="folder-input" webkitdirectory multiple>
          </div>
          <div class="file-list" id="file-list"></div>

          <div id="env-notice">${envNotice()}</div>

          <div class="composer-foot">
            <div class="opt-group">
              <span class="opt-label">产物</span>
              ${['docx', 'pptx', 'xlsx', 'chart'].map((kind) => (
                `<button class="chip" data-type="${kind}">${KIND[kind]}</button>`
              )).join('')}
              <span class="opt-label" style="margin-left:4px">不选 = 自动判断</span>
            </div>
            <div class="spacer"></div>
            <button class="btn ghost small" id="pick-folder">选择文件夹</button>
            <select class="engine" id="engine" title="推理引擎">
              ${engineOptions.map((item) => (
                `<option value="${esc(item.key)}" ${item.key === preferred.key ? 'selected' : ''} ${item.available ? '' : 'disabled'}>
                  ${esc(item.label)}${item.recommended && item.available ? ' · 推荐' : ''}${item.available ? '' : '（不可用）'}
                </option>`
              )).join('')}
            </select>
            <button class="btn primary" id="go">开始生成 →</button>
          </div>
        </section>

        <div class="examples">
          ${(state.samples.length ? state.samples : FALLBACK_SAMPLES).map((sample) => `
            <div class="example">
              <div class="ex-kind">${esc(sample.label)}${sample.materials && sample.materials.length
                ? ` <span class="ex-badge">${sample.materials.length} 份示例材料</span>` : ''}</div>
              <p>${esc(sample.hint || sample.request)}</p>
              <div class="ex-ops">
                <button class="btn small ghost" data-fill="${esc(sample.key)}" data-text="${esc(sample.request)}">填入请求</button>
                ${sample.key ? `<button class="btn small" data-run="${esc(sample.key)}">▶ 直接运行</button>` : ''}
              </div>
            </div>`).join('')}
        </div>

        <div class="hint-strip">
          <span>提示</span><span class="sep">·</span>
          <span>材料只写入本机作业目录，不会上传到任何服务器。单个文件上限 200 MB。</span>
          <span class="sep">·</span>
          <span>生成期间可离开页面，任务在后台继续。</span>
        </div>
      </div>`;

    const textarea = el('request');
    const dropzone = el('dropzone');
    const fileInput = el('file-input');
    const folderInput = el('folder-input');

    const refreshFiles = () => {
      const list = el('file-list');
      list.innerHTML = state.files.map((file, index) => `
        <span class="file-chip">${esc(file.name)} <small>${fmtBytes(file.size)}</small>
          <button class="x" data-index="${index}" aria-label="移除">✕</button></span>`).join('');
      list.querySelectorAll('.x').forEach((node) => {
        node.addEventListener('click', () => {
          state.files.splice(Number(node.dataset.index), 1);
          refreshFiles();
        });
      });
    };

    const addFiles = (fileList) => {
      for (const file of fileList) {
        const name = file.webkitRelativePath || file.name;
        if (state.files.some((item) => item.name === name && item.size === file.size)) continue;
        state.files.push({ file, name, size: file.size });
      }
      refreshFiles();
    };

    textarea.addEventListener('input', () => {
      textarea.style.height = 'auto';
      textarea.style.height = `${Math.min(textarea.scrollHeight, 260)}px`;
    });

    dropzone.addEventListener('click', () => fileInput.click());
    fileInput.addEventListener('change', () => { addFiles(fileInput.files); fileInput.value = ''; });
    folderInput.addEventListener('change', () => { addFiles(folderInput.files); folderInput.value = ''; });
    el('pick-folder').addEventListener('click', (event) => { event.stopPropagation(); folderInput.click(); });

    ['dragenter', 'dragover'].forEach((name) => {
      dropzone.addEventListener(name, (event) => {
        event.preventDefault();
        dropzone.classList.add('drag');
      });
    });
    ['dragleave', 'drop'].forEach((name) => {
      dropzone.addEventListener(name, (event) => {
        event.preventDefault();
        dropzone.classList.remove('drag');
      });
    });
    dropzone.addEventListener('drop', (event) => {
      if (event.dataTransfer && event.dataTransfer.files.length) addFiles(event.dataTransfer.files);
    });

    document.querySelectorAll('.chip[data-type]').forEach((chip) => {
      chip.addEventListener('click', () => {
        const type = chip.dataset.type;
        if (state.types.has(type)) state.types.delete(type);
        else state.types.add(type);
        chip.classList.toggle('on', state.types.has(type));
      });
    });

    document.querySelectorAll('[data-fill]').forEach((node) => {
      node.addEventListener('click', () => {
        textarea.value = node.dataset.text || '';
        textarea.focus();
        textarea.dispatchEvent(new Event('input'));
      });
    });
    document.querySelectorAll('[data-run]').forEach((node) => {
      node.addEventListener('click', () => runSample(node.dataset.run, node));
    });

    el('go').addEventListener('click', submitNew);
  bindMiniEntry();
    textarea.addEventListener('keydown', (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') submitNew();
    });
  }

  async function runSample(key, button) {
    if (!key) return;
    const engine = el('engine');
    button.disabled = true;
    const original = button.textContent;
    button.textContent = '创建中…';
    try {
      const payload = await api.post('/api/jobs', {
        sample: key,
        engine: engine ? engine.value : '',
        start: true,
      });
      await refreshJobs();
      go(`#/job/${payload.job.id}`);
    } catch (error) {
      toast(error.message, 'err');
      button.disabled = false;
      button.textContent = original;
    }
  }

  async function submitNew() {
    const request = el('request').value.trim();
    if (!request) { toast('先写一句你要做什么文档', 'err'); el('request').focus(); return; }
    const button = el('go');
    button.disabled = true;
    button.textContent = '正在创建…';
    try {
      const payload = await api.post('/api/jobs', {
        request,
        expect: Array.from(state.types),
        engine: el('engine').value,
      });
      const job = payload.job;
      const files = state.files.slice();
      for (let index = 0; index < files.length; index += 1) {
        button.textContent = `上传材料 ${index + 1}/${files.length}…`;
        await api.putRaw(
          `/api/jobs/${job.id}/materials?name=${encodeURIComponent(files[index].name)}`,
          files[index].file,
        );
      }
      await api.post(`/api/jobs/${job.id}/start`, {});
      state.files = [];
      state.types = new Set();
      await refreshJobs();
      go(`#/job/${job.id}`);
    } catch (error) {
      toast(error.message, 'err');
      button.disabled = false;
      button.textContent = '开始生成 →';
    }
  }

  /* ---------------------------------------------------------------- 作业页 */
  async function renderJob(id) {
    let detail;
    try {
      detail = await api.get(`/api/jobs/${id}`);
    } catch (error) {
      stage.innerHTML = `<div class="view"><div class="empty">找不到这个任务：${esc(error.message)}<br><br>
        <a href="#/new">回到新任务</a></div></div>`;
      return;
    }
    state.job = detail.job;
    state.detail = detail;
    state.report = detail.report;
    state.artifacts = detail.artifacts || [];
    state.logLines = [];
    state.phases = new Set();
    state.failedPhase = '';
    state.planItems = [];
    state.itemStatus = {};
    state.lastSeq = 0;
    state.startedAt = detail.job.started_at;

    stage.innerHTML = jobShell(detail);
    bindJobActions(detail);
    const status = detail.job.status;
    if (status === 'running' || status === 'queued') {
      attachEvents(detail.job.id, 0);
    } else {
      await hydrateExistingLog(detail.job.id);
    }
    startTicker();
    renderJobList();
  }

  function jobShell(detail) {
    const job = detail.job;
    const status = STATUS[job.status] || STATUS.created;
    const isRunning = job.status === 'running' || job.status === 'queued';
    return `
      <div class="view">
        <div class="job-top">
          <button class="icon-btn" id="back" title="返回">←</button>
          <div class="job-heading">
            <h1>${esc(job.request || '未命名任务')}</h1>
            <div class="job-sub">
              <span class="status-pill ${status.cls}" id="status-pill"><span class="dot"></span>${esc(status.label)}</span>
              <span>${esc(fmtDate(job.created_at))} 创建</span>
              ${job.engine ? `<span>引擎 ${esc(job.engine)}</span>` : ''}
              <span id="elapsed"></span>
            </div>
          </div>
          <div class="job-actions">
            ${isRunning
              ? '<button class="btn small danger" id="cancel">取消</button>'
              : `<button class="btn small" id="rerun">重新运行</button>
                 <button class="btn small danger" id="remove">删除</button>`}
          </div>
        </div>

        <div class="summary-bar" id="summary">${summaryHTML(job)}</div>

        <div class="job-grid">
          <div>
            <section class="panel">
              <div class="panel-head"><h2>Agent 轨迹</h2><span class="aside" id="trace-aside"></span></div>
              <div class="request-bubble"><div class="who">你的请求</div>${esc(job.request)}</div>
              <ol class="timeline" id="timeline">${traceHTML(job)}</ol>
              <div class="log" id="log"></div>
              <details class="raw">
                <summary>运行日志（CLI 原始输出）</summary>
                <div class="log" id="raw-log" style="height:180px">加载中…</div>
              </details>
            </section>

            <section class="panel" style="margin-top:16px">
              <div class="panel-head"><h2>材料</h2><span class="aside">${detail.materials.length} 个文件</span></div>
              <div class="materials">
                ${detail.materials.length
                  ? detail.materials.map((item) => `<span class="material"><b>${esc(item.name)}</b>${fmtBytes(item.bytes)}</span>`).join('')
                  : '<span class="job-meta">本次没有上传材料（仅按请求生成）</span>'}
              </div>
            </section>
          </div>

          <div id="right-col">${rightColumnHTML(detail)}</div>
        </div>
      </div>`;
  }

  function summaryHTML(job) {
    const status = STATUS[job.status] || STATUS.created;
    const checks = job.checks || { pass: 0, fail: 0, not_checked: 0 };
    const total = (checks.pass || 0) + (checks.fail || 0) + (checks.not_checked || 0);
    return `
      <div class="summary-cell"><div class="k">状态</div><div class="v" style="font-size:15px">${esc(status.label)}</div></div>
      <div class="summary-cell"><div class="k">产物</div><div class="v">${job.artifact_count || 0}<small>份</small></div></div>
      <div class="summary-cell"><div class="k">质量检查</div><div class="v">${total ? (checks.pass || 0) : '—'}<small>${total ? '/ ' + total + ' 项通过' : '暂无'}</small></div></div>
      <div class="summary-cell"><div class="k">耗时</div><div class="v" id="duration">${job.seconds ? fmtDuration(job.seconds) : (job.status === 'running' ? '进行中' : '—')}</div></div>`;
  }

  function stepsFor(job) {
    const steps = [
      { key: 'read', label: '读取请求与材料', detail: job.material_count ? `${job.material_count} 个材料文件` : '无材料' },
      { key: 'plan', label: '拆解任务清单', detail: job.expect && job.expect.length ? `指定产物：${job.expect.map((k) => KIND[k] || k).join(' / ')}` : '自动判断产物类型' },
      { key: 'generate', label: '生成文档', detail: '本地模型逐节生成' },
      { key: 'repair', label: '补写与修复', detail: '短节补写、表格修复（按需）' },
      { key: 'conclude', label: '质量门禁与交付', detail: '逐项校验后给出结论' },
    ];
    return steps;
  }

  //: 失败步骤 → 步骤下标（`-1` = 日志里没说，调用方自行回落）
  function failedPhaseIndex() {
    const order = ['read', 'plan', 'generate', 'repair', 'conclude'];
    const key = state.failedPhase;
    return key ? order.indexOf(key) : -1;
  }

  function traceHTML(job) {
    const isRunning = job.status === 'running' || job.status === 'queued';
    const steps = stepsFor(job);
    const phaseOrder = ['read', 'plan', 'generate', 'repair', 'conclude'];
    let lastIndex = -1;
    phaseOrder.forEach((key, index) => { if (state.phases.has(key)) lastIndex = index; });
    // ★失败点优先用**日志里解析出的真实失败步骤**（`state.failedPhase`）。
    //   回落到最远 phase 只在拿不到失败步骤时使用 —— 实测反面：chart 条目在
    //   「生成文档」失败，却把红叉画在「质量门禁与交付」，用户会归因到门禁。
    const failedIndex = failedPhaseIndex();
    return steps.map((step, index) => {
      const failed = ['runtime_error', 'input_error', 'interrupted'].includes(job.status);
      let stateName = 'pending';
      if (!isRunning && failed) {
        const anchor = failedIndex >= 0 ? failedIndex : lastIndex;
        if (anchor === -1) stateName = index === 0 ? 'failed' : 'pending';
        else stateName = index < anchor ? 'done' : (index === anchor ? 'failed' : 'pending');
      } else if (!isRunning) {
        stateName = job.status === 'cancelled' && index > lastIndex ? 'pending' : 'done';
      } else if (index < lastIndex) {
        stateName = 'done';
      } else if (index === lastIndex) {
        stateName = 'active';
      } else if (lastIndex === -1 && index === 0) {
        stateName = 'active';
      }
      const extra = step.key === 'plan' ? planChipsHTML() : (step.key === 'generate' ? itemChipsHTML() : '');
      return `<li class="step ${stateName}">
        <span class="node">${stateName === 'done' ? '✓' : (stateName === 'failed' ? '!' : index + 1)}</span>
        <span><span class="label">${esc(step.label)}</span><span class="detail">${esc(step.detail)}</span>${extra}</span>
      </li>`;
    }).join('');
  }

  function planChipsHTML() {
    if (!state.planItems.length) return '';
    return `<span class="chips">${state.planItems.map((item) => (
      `<span class="pchip">${esc(item.name)} <em>${esc(KIND[item.kind] || item.kind)}</em></span>`
    )).join('')}</span>`;
  }

  function itemChipsHTML() {
    if (!state.planItems.length) return '';
    return `<span class="chips">${state.planItems.map((item) => {
      const status = state.itemStatus[item.name] || 'pending';
      const label = status === 'done' ? '已生成' : status === 'rejected' ? '门禁未过' : status === 'failed' ? '生成失败' : '生成中…';
      return `<span class="ichip ${esc(status)}"><span class="idot"></span>${esc(item.name)} · ${esc(label)}</span>`;
    }).join('')}</span>`;
  }

  function renderTrace() {
    const node = el('timeline');
    if (!node || !state.job) return;
    node.innerHTML = traceHTML(state.job);
  }

  // 缓存版本号：同一次运行内固定，重新运行后变化。
  // 用 finished_at（每次运行都会变）+ 产物字节数，不需要读文件 mtime。
  // ⚠️ 不加它就会出现「产物已更新、界面还是旧图」——实测踩到。
  function artifactStamp(job) {
    if (!job) return '0';
    const raw = `${job.finished_at || job.started_at || ''}|${job.artifact_count || 0}`;
    let hash = 0;
    for (let i = 0; i < raw.length; i += 1) {
      hash = (hash * 31 + raw.charCodeAt(i)) % 1000000007;
    }
    return String(hash);
  }

  function splitArtifacts(artifacts) {
    // internal 是过程件（number-table.json / quality-report.json / run.log）：
    // 对用户有价值（可核对数字），但不是「交付了几份文件」的计数对象。
    // 顶部统计栏用 job.artifact_count（后端已排除 internal）——
    // 这里必须同口径，否则出现「统计 1 份、列表 2 份」的自相矛盾（实测踩到）。
    const list = artifacts || [];
    return {
      main: list.filter((item) => !item.internal),
      aux: list.filter((item) => item.internal),
    };
  }

  function rightColumnHTML(detail) {
    const job = detail.job;
    const report = detail.report;
    const { main: mainArtifacts, aux: auxArtifacts } = splitArtifacts(detail.artifacts);
    return `
      <section class="panel">
        <div class="panel-head"><h2>产物</h2><span class="aside">${mainArtifacts.length} 份</span></div>
        ${mainArtifacts.length ? `<div class="artifact-grid">${mainArtifacts.map(artifactCard).join('')}</div>` : `
          <div class="empty">${job.status === 'running' ? '<span class="live-dot"></span>正在生成，产物完成后会出现在这里' : '本次没有产出文件'}</div>`}
        ${auxArtifacts.length ? `
        <details class="aux-files">
          <summary>过程文件 ${auxArtifacts.length} 个（供核对，不属于交付件）</summary>
          <div class="aux-list">
            ${auxArtifacts.map((item) => `
              <div class="aux-row">
                <a class="aux-name" href="/api/jobs/${encodeURIComponent(state.job.id)}/artifact?name=${encodeURIComponent(item.relative)}&download=1">${esc(item.name)}</a>
                <span class="aux-size">${fmtBytes(item.bytes)}</span>
              </div>`).join('')}
          </div>
        </details>` : ''}
      </section>

      <section class="panel">
        <div class="panel-head"><h2>质量报告</h2><span class="aside">${report ? `报告版本 ${esc(report.version || '')}` : ''}</span></div>
        ${qualityHTML(job, report)}
        <div class="check-block" style="margin-top:14px">
          <div class="job-meta">作业目录：<span style="font-family:var(--mono);font-size:11px">${esc(job.id)}</span></div>
        </div>
      </section>`;
  }

  function artifactCard(artifact) {
    const kind = artifact.kind || 'file';
    const stamp = artifactStamp(state.job);
    const previewUrl = `/api/jobs/${encodeURIComponent(state.job.id)}/preview?name=${encodeURIComponent(artifact.relative)}&v=${stamp}`;
    const downloadUrl = `/api/jobs/${encodeURIComponent(state.job.id)}/artifact?name=${encodeURIComponent(artifact.relative)}&download=1&v=${stamp}`;
    let thumb = `<div class="thumb ${esc(kind)}">${esc(KIND[kind] || kind.toUpperCase())}</div>`;
    if (artifact.kind === 'chart' || artifact.relative.endsWith('.svg')) {
      thumb = `<div class="thumb chart"><img src="${previewUrl}" alt="" loading="lazy" onerror="this.remove()"></div>`;
    } else if ((kind === 'docx' || kind === 'pptx') && artifact.previewable) {
      thumb = `<div class="thumb ${esc(kind)}"><img src="${previewUrl}&thumb=1" alt="" loading="lazy" onerror="this.remove()"></div>`;
    }
    return `<div class="artifact">
      ${thumb}
      <div>
        <div class="name">${esc(artifact.name)}</div>
        <div class="meta">${esc(KIND[kind] || kind)} · ${fmtBytes(artifact.bytes)}${artifact.deliverable === false ? ' · 未通过门禁' : ''}</div>
      </div>
      <div class="ops">
        ${artifact.previewable ? `<button class="btn ghost small" data-preview="${esc(artifact.relative)}">预览</button>` : ''}
        <a class="btn ghost small" href="${downloadUrl}" download>下载</a>
      </div>
    </div>`;
  }

  function qualityHTML(job, report) {
    const banners = {
      delivered: ['ok', '已通过全部门禁，可以交付', '所有质量检查项均通过或被明确记为“不适用”。'],
      rejected: ['warn', '流程正常完成，但产物未通过质量门禁', '这不是崩溃：文件已生成，但存在不能交付的问题，原因见下。'],
      input_error: ['bad', '输入有误', job.error || '请求或材料不满足要求，请修改后重试。'],
      runtime_error: ['bad', '运行失败', job.error || '生成过程中出现运行时错误，详见运行日志。'],
      cancelled: ['neutral', '已取消', '本次运行被手动终止，没有交付结论。'],
      interrupted: ['warn', '上次运行被中断',
        job.error || '控制台进程在生成过程中重启或被关闭，本次没有跑完 —— 这不是产物质量问题，请点「重新运行」。'],
      running: ['neutral', '正在生成…', 'Agent 正在读取材料、生成文档并逐项校验。'],
      queued: ['neutral', '排队中', '本地模型一次只能跑一个任务，马上开始。'],
      created: ['neutral', '待开始', ''],
    };
    const banner = banners[job.status] || banners.created;
    const artifacts = (report && report.artifacts) || [];
    const rejections = (report && report.rejections) || [];

    return `
      <div class="banner ${banner[0]}">
        <h3>${esc(banner[1])}</h3>
        ${banner[2] ? `<p>${esc(banner[2])}</p>` : ''}
      </div>

      ${rejections.length ? `
        <div class="check-block">
          <div class="cb-head"><span class="cb-name">为什么没有交付</span></div>
          ${rejections.map((item) => {
            const meta = checkLabel(item.check);
            return `
            <div class="rejection">
              <div class="r-check">${esc(meta.label)}<span class="r-id">${esc(item.check || '')}</span></div>
              ${meta.what ? `<div class="r-what">在查什么：${esc(meta.what)}</div>` : ''}
              <div class="r-text">${esc(item.reason || '')}</div>
              ${meta.how ? `<div class="r-how">怎么办：${esc(meta.how)}</div>` : ''}
            </div>`;
          }).join('')}
        </div>` : ''}

      ${artifacts.map((artifact) => `
        <div class="check-block">
          <div class="cb-head">
            <span class="cb-name">${esc(artifact.name)}</span>
            <span class="badge ${artifact.deliverable ? 'pass' : 'fail'}">${artifact.deliverable ? '可交付' : '未通过'}</span>
          </div>
          ${(artifact.checks || []).map((check) => {
            const meta = checkLabel(check.name);
            const notChecked = check.status !== 'pass' && check.status !== 'fail';
            return `
            <div class="check-row">
              <span class="badge ${esc(check.status)}">${check.status === 'pass' ? '通过' : check.status === 'fail' ? '未通过' : '未检查'}</span>
              <span title="${esc(meta.what || '')}">
                <span style="font-size:12.5px;font-weight:600">${esc(meta.label)}</span>
                <span class="r-id">${esc(check.name)}</span>
                ${check.status !== 'pass' && meta.what ? `<div class="r-what">在查什么：${esc(meta.what)}</div>` : ''}
                ${check.status === 'fail' && meta.how ? `<div class="r-how">怎么办：${esc(meta.how)}</div>` : ''}
                ${notChecked ? '<div class="r-what">本次没法判定 —— <b>不等于通过</b>：缺少可核对的依据。</div>' : ''}
                <div class="detail clamp" data-detail>${esc(check.detail || '')}</div>
                ${(check.detail || '').length > 80 ? '<button class="link-btn" data-more>展开</button>' : ''}
              </span>
            </div>`;
          }).join('')}
        </div>`).join('')}

      ${!report && job.status === 'running' ? '<div class="job-meta">质检结果将在生成完成后显示。</div>' : ''}`;
  }

  function bindMiniEntry() {
    // 小视口（<=1020px）替代入口：左侧 rail 被 CSS 隐藏，没有它就没有「新任务/历史」
    const historyBtn = document.getElementById('mini-history');
    const newBtn = document.getElementById('mini-new');
    if (historyBtn) historyBtn.addEventListener('click', () => go('#/'));
    if (newBtn) newBtn.addEventListener('click', () => go('#/new'));
  }

  function bindJobActions(detail) {
    const job = detail.job;
    el('back').addEventListener('click', () => go('#/new'));
    const cancel = el('cancel');
    if (cancel) {
      cancel.addEventListener('click', async () => {
        cancel.disabled = true;
        try {
          await api.post(`/api/jobs/${job.id}/cancel`, {});
          toast('已请求取消');
        } catch (error) { toast(error.message, 'err'); cancel.disabled = false; }
      });
    }
    const rerun = el('rerun');
    if (rerun) {
      rerun.addEventListener('click', async () => {
        rerun.disabled = true;
        rerun.textContent = '复制中…';
        try {
          const payload = await api.post(`/api/jobs/${job.id}/rerun`, {});
          await api.post(`/api/jobs/${payload.job.id}/start`, {});
          await refreshJobs();
          go(`#/job/${payload.job.id}`);
        } catch (error) { toast(error.message, 'err'); rerun.disabled = false; rerun.textContent = '重新运行'; }
      });
    }
    const remove = el('remove');
    if (remove) {
      remove.addEventListener('click', async () => {
        if (!window.confirm('删除这个任务及其全部产物？此操作不可撤销。')) return;
        try {
          await api.del(`/api/jobs/${job.id}`);
          await refreshJobs();
          go('#/new');
        } catch (error) { toast(error.message, 'err'); }
      });
    }
    stage.querySelectorAll('[data-preview]').forEach((node) => {
      node.addEventListener('click', () => openPreview(node.dataset.preview));
    });
    stage.querySelectorAll('[data-more]').forEach((node) => {
      node.addEventListener('click', () => {
        const detailNode = node.parentElement.querySelector('[data-detail]');
        detailNode.classList.toggle('open');
        node.textContent = detailNode.classList.contains('open') ? '收起' : '展开';
      });
    });
  }

  async function hydrateExistingLog(jobId) {
    try {
      const text = await (await fetch(`/api/jobs/${encodeURIComponent(jobId)}/log?source=run`)).text();
      const lines = text.split('\n').filter(Boolean);
      state.planItems = [];
      state.itemStatus = {};
      const log = el('log');
      if (log && lines.length) {
        log.innerHTML = lines.map((line) => `<div class="ln">${esc(line)}</div>`).join('');
        log.scrollTop = log.scrollHeight;
      }
      lines.forEach((line) => notePhase(line));
      renderTrace();
    } catch (error) { /* 日志可能尚未产生 */ }
  }

  /* ---------------------------------------------------------------- 事件流 */
  function notePhase(line) {
    const plan = line.match(/清单拆解：(\d+) 条\s*\(([^)]*)\)/);
    if (plan) {
      state.planItems = plan[2].split(',').map((chunk) => chunk.trim()).filter((chunk) => chunk.includes(':'))
        .map((chunk) => {
          const [name, kind] = chunk.split(':');
          return { name: name.trim(), kind: kind.trim() };
        });
      state.planItems.forEach((item) => { if (!state.itemStatus[item.name]) state.itemStatus[item.name] = 'pending'; });
      state.phases.add('plan');
      return;
    }
    // ★失败行：`条目 chart-01（chart）运行时失败：…`（无 → status=）
    //   不解析它，芯片就永远停在「生成中…」，而红叉画在最后一步（验收 B3）。
    const itemFailed = line.match(/条目 (\S+?)（([a-z]+)）运行时失败/);
    if (itemFailed) {
      state.itemStatus[itemFailed[1]] = 'failed';
      if (!state.planItems.some((entry) => entry.name === itemFailed[1])) {
        state.planItems.push({ name: itemFailed[1], kind: itemFailed[2] });
      }
      if (!state.failedPhase) state.failedPhase = 'generate';
      state.phases.add('generate');
      return;
    }
    const item = line.match(/条目 (\S+?)（([a-z]+)）→ status=([a-z_]+)/);
    if (item) {
      state.itemStatus[item[1]] = item[3];
      if (!state.planItems.some((entry) => entry.name === item[1])) {
        state.planItems.push({ name: item[1], kind: item[2] });
      }
      state.phases.add('generate');
      return;
    }
    const map = [
      ['读取 request.txt', 'read'],
      ['materials/ 只读快照', 'read'],
      ['清单拆解', 'plan'],
      ['页数语义', 'plan'],
      ['→ status=', 'generate'],
      ['补一节', 'repair'],
      ['定向补写', 'repair'],
    ];
    for (const [needle, phase] of map) {
      if (line.includes(needle)) state.phases.add(phase);
    }
    // ⚠️ 失败时 CLI 也会写「结论：运行时错误…」—— 那**不是**「跑到门禁了」。
    //   靠它把 phase 推到 conclude，红叉就会永远落在最后一步（验收 B3）。
    if (line.includes('结论：') && !line.includes('运行时错误')) {
      state.phases.add('conclude');
    }
  }

  function appendLogLine(text) {
    const log = el('log');
    if (!log) return;
    const row = document.createElement('div');
    row.className = 'ln';
    row.textContent = text;
    log.appendChild(row);
    while (log.childElementCount > 600) log.removeChild(log.firstElementChild);
    log.scrollTop = log.scrollHeight;
  }

  function attachEvents(jobId, since) {
    closeEvents();
    const source = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/events?since=${since}`);
    state.es = source;
    source.onmessage = (event) => {
      let payload;
      try { payload = JSON.parse(event.data); } catch (error) { return; }
      state.lastSeq = Math.max(state.lastSeq, payload.seq || 0);
      handleEvent(payload);
    };
    source.onerror = () => {
      closeEvents();
      if (!state.job) return;
      const status = state.job.status;
      if (status === 'running' || status === 'queued') {
        setTimeout(() => {
          if (currentJobId() === jobId) attachEvents(jobId, state.lastSeq);
        }, 1500);
      }
    };
  }

  function closeEvents() {
    if (state.es) { state.es.close(); state.es = null; }
  }

  function stopLive() {
    closeEvents();
    if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = null; }
    if (state.tickTimer) { clearInterval(state.tickTimer); state.tickTimer = null; }
  }

  function handleEvent(event) {
    if (!event || !state.job) return;
    if (event.type === 'log') {
      const text = event.text || '';
      state.logLines.push(text);
      appendLogLine(text);
      notePhase(text);
      const timeline = el('timeline');
      renderTrace();
    } else if (event.type === 'plan') {
      state.planItems = event.items || [];
      state.planItems.forEach((item) => {
        if (!state.itemStatus[item.name]) state.itemStatus[item.name] = 'pending';
      });
      state.phases.add('plan');
      renderTrace();
    } else if (event.type === 'item') {
      state.itemStatus[event.name] = event.status;
      if (!state.planItems.some((item) => item.name === event.name)) {
        state.planItems.push({ name: event.name, kind: event.kind });
      }
      state.phases.add('generate');
      renderTrace();
    } else if (event.type === 'status') {
      state.job.status = event.status || state.job.status;
      if (event.exit_code != null) state.job.exit_code = event.exit_code;
      updateStatusPill();
      const aside = el('trace-aside');
      if (aside) aside.innerHTML = ['running', 'queued'].includes(state.job.status) ? '<span class="live-dot"></span>实时' : '';
      if (['delivered', 'rejected', 'input_error', 'runtime_error', 'cancelled', 'interrupted'].includes(state.job.status)) {
        closeEvents();
        setTimeout(() => refreshJobDetail(), 250);
      }
    } else if (event.type === 'report') {
      state.report = event.report || null;
      state.artifacts = event.artifacts || [];
      renderRightColumn();
    }
  }

  function updateStatusPill() {
    const pill = el('status-pill');
    if (!pill || !state.job) return;
    const status = STATUS[state.job.status] || STATUS.created;
    pill.className = `status-pill ${status.cls}`;
    pill.innerHTML = `<span class="dot"></span>${esc(status.label)}`;
  }

  async function refreshJobDetail() {
    const id = currentJobId();
    if (!id) return;
    try {
      const detail = await api.get(`/api/jobs/${id}`);
      const keepLog = el('log') ? el('log').innerHTML : '';
      state.job = detail.job;
      state.detail = detail;
      state.report = detail.report;
      state.artifacts = detail.artifacts || [];
      stage.innerHTML = jobShell(detail);
      const log = el('log');
      if (log && keepLog) log.innerHTML = keepLog;
      if (log) log.scrollTop = log.scrollHeight;
      bindJobActions(detail);
      updateStatusPill();
      startTicker();
      await refreshJobs();
    } catch (error) { /* 忽略一次刷新失败 */ }
  }

  function renderRightColumn() {
    const column = el('right-col');
    if (!column || !state.detail) return;
    const detail = { ...state.detail, job: state.job, report: state.report, artifacts: state.artifacts };
    column.innerHTML = rightColumnHTML(detail);
    column.querySelectorAll('[data-preview]').forEach((node) => {
      node.addEventListener('click', () => openPreview(node.dataset.preview));
    });
    column.querySelectorAll('[data-more]').forEach((node) => {
      node.addEventListener('click', () => {
        const detailNode = node.parentElement.querySelector('[data-detail]');
        detailNode.classList.toggle('open');
        node.textContent = detailNode.classList.contains('open') ? '收起' : '展开';
      });
    });
  }

  function startTicker() {
    if (state.tickTimer) clearInterval(state.tickTimer);
    const tick = () => {
      const node = el('elapsed');
      if (!node || !state.job) return;
      if (state.job.status === 'running' && state.job.started_at) {
        const started = parseDate(state.job.started_at);
        const seconds = started ? Math.max(0, (Date.now() - started.getTime()) / 1000) : 0;
        node.textContent = `已用时 ${fmtDuration(seconds)}`;
      } else if (state.job.seconds) {
        node.textContent = `用时 ${fmtDuration(state.job.seconds)}`;
      }
    };
    tick();
    state.tickTimer = setInterval(tick, 1000);
  }

  /* ---------------------------------------------------------------- 预览 */
  async function openPreview(relativeName) {
    const jobId = state.job && state.job.id;
    if (!jobId) return;
    const artifact = state.artifacts.find((item) => item.relative === relativeName)
      || { name: relativeName.split('/').pop(), relative: relativeName, kind: relativeName.split('.').pop() };
    const url = `/api/jobs/${encodeURIComponent(jobId)}/preview?name=${encodeURIComponent(relativeName)}`;
    const download = `/api/jobs/${encodeURIComponent(jobId)}/artifact?name=${encodeURIComponent(relativeName)}&download=1`;
    modalTitle.textContent = artifact.name || relativeName;
    modalSub.textContent = `${KIND[artifact.kind] || artifact.kind || ''} · ${fmtBytes(artifact.bytes)}`;
    modalDownload.href = download;
    const suffix = (relativeName.split('.').pop() || '').toLowerCase();
    if (suffix === 'svg' || ['png', 'jpg', 'jpeg', 'gif'].includes(suffix)) {
      modalBody.innerHTML = `<img src="${url}" alt="${esc(artifact.name || '')}">`;
    } else if (suffix === 'xlsx') {
      modalBody.innerHTML = `<iframe src="${url}" title="表格预览"></iframe>`;
    } else {
      modalBody.innerHTML = `<iframe src="${url}" title="文档预览"></iframe>`;
    }
    modal.hidden = false;
  }

  function closeModal() {
    modal.hidden = true;
    modalBody.innerHTML = '';
  }
  document.getElementById('modal-close').addEventListener('click', closeModal);
  modal.addEventListener('click', (event) => { if (event.target === modal) closeModal(); });
  document.addEventListener('keydown', (event) => { if (event.key === 'Escape' && !modal.hidden) closeModal(); });

  /* ---------------------------------------------------------------- 启动 */
  async function boot() {
    try {
      state.health = await api.get('/api/health');
    } catch (error) {
      toast('无法连接本地服务，请确认进程还在运行', 'err');
    }
    updateEngineLine();
    try {
      const payload = await api.get('/api/samples');
      state.samples = payload.samples || [];
    } catch (error) { state.samples = []; }
    try {
      const payload = await api.get('/api/checks');
      state.labels = payload.checks || {};
    } catch (error) { state.labels = {}; }
    await refreshJobs();
    await route();
    setInterval(async () => {
      try {
        state.health = await api.get('/api/health');
        updateEngineLine();
        const box = el('env-notice');
        if (box) box.innerHTML = envNotice();
      } catch (error) { /* 忽略 */ }
    }, 20000);
    el('new-task').addEventListener('click', () => {
      state.files = [];
      state.types = new Set();
      go('#/new');
    });
    setInterval(() => { if (currentJobId()) refreshJobs(); }, 15000);
  }

  boot();
})();
